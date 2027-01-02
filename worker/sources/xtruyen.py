"""Adapter đọc truyện từ xtruyen.vn bằng HTTP thường (requests + BeautifulSoup).

Trang trả HTML server-rendered, không cần trình duyệt:
- Metadata, danh sách nhóm chương nằm trong trang truyện.
- Danh sách chương đầy đủ lấy qua ``/api/web/chapters`` (JSON) theo từng nhóm.
- Nội dung chương đầy đủ được nén zlib + base64 với bảng ký tự riêng, giấu trong
  ``window.readingChapterConfig.encodedData``; phần ``#chapter-reading-content``
  trong HTML chỉ là bản xem trước ngắn (SEO preview) nên không dùng.
"""

from __future__ import annotations

import base64
import json
import random
import re
import time
import zlib
from urllib.parse import urlencode, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .base import ChapterInfo, NovelMetadata, SourceError

DEFAULT_BASE = "https://xtruyen.vn"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_MAX_RETRIES = 4
_RETRY_BACKOFF_SEC = 2.0
_MAX_RETRY_BACKOFF_SEC = 20.0
_COVER_PLACEHOLDER = "xtruyendefault.png"
_PAGE_LIMIT = 200  # API xtruyen tối đa 200 chương/trang dù xin limit lớn hơn
_PAGE_DELAY_SEC = 0.15  # giãn nhẹ giữa các trang API khi lấy list dài

_STANDARD_B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

# Bảng chữ cái base64 biến thể của xtruyen (ký tự mã -> ký tự chuẩn), xếp theo
# đúng thứ tự index 0..63 của base64 chuẩn. Site đổi bảng này khi bump reading.js;
# bảng cũ giữ lại để giải mã được nội dung các trang còn cache bảng cũ.
XTRUYEN_B64_ALPHABET = "FTplqPUj7eivdHz-BgZ02btfNo_6Q13wDEsaJLh54GMkIKuyRXxrmYV8O9WSCcAn"
_LEGACY_XTRUYEN_B64_ALPHABET = "pNRzya673WkGnLJofwlDOEuhv4Q_CSiAxt0VgBH2d-PZsXMU8Ijbcre19qmF5KTY"


def _build_b64_map(alphabet: str) -> dict[str, str]:
    mapping = {ch: _STANDARD_B64_ALPHABET[idx] for idx, ch in enumerate(alphabet)}
    mapping["="] = "="
    return mapping


XTRUYEN_B64_MAP = _build_b64_map(XTRUYEN_B64_ALPHABET)
_LEGACY_XTRUYEN_B64_MAP = _build_b64_map(_LEGACY_XTRUYEN_B64_ALPHABET)

_RE_ENCODED_DATA = re.compile(r'encodedData\s*:\s*"([^"]+)"')


def _retry_delay(response: requests.Response | None, attempt: int) -> float:
    """Backoff có jitter; ưu tiên Retry-After khi nguồn trả 429/503."""
    if response is not None:
        retry_after = (response.headers.get("Retry-After") or "").strip()
        if retry_after:
            try:
                return max(0.0, min(float(retry_after), 120.0))
            except ValueError:
                pass
    if response is not None and response.status_code == 429:
        base = max(_RETRY_BACKOFF_SEC * (2**attempt), 10.0 * (2**attempt))
        return min(60.0, base * random.uniform(1.0, 1.5))
    base = _RETRY_BACKOFF_SEC * (2**attempt)
    return min(_MAX_RETRY_BACKOFF_SEC, base * random.uniform(1.0, 1.5))


def decode_encoded_data(encoded: str) -> str:
    """Giải mã ``encodedData`` của xtruyen -> HTML nội dung chương."""
    encoded = encoded.strip()
    unknown: KeyError | None = None
    mapped_any = False
    for mapping in (XTRUYEN_B64_MAP, _LEGACY_XTRUYEN_B64_MAP):
        try:
            standard = "".join(mapping[ch] for ch in encoded)
        except KeyError as exc:
            unknown = exc
            continue
        mapped_any = True
        standard += "=" * (-len(standard) % 4)
        try:
            raw = base64.b64decode(standard)
        except Exception:  # noqa: BLE001 - thử bảng ký tự kế tiếp
            continue
        for wbits in (zlib.MAX_WBITS, zlib.MAX_WBITS + 32, -zlib.MAX_WBITS):
            try:
                return zlib.decompress(raw, wbits).decode("utf-8")
            except (zlib.error, UnicodeDecodeError):
                continue
    if not mapped_any and unknown:
        raise ValueError(f"Ký tự lạ trong encodedData: {unknown}") from unknown
    raise ValueError("Không giải nén được encodedData của xtruyen.")


def _html_to_text(fragment: str) -> str:
    soup = BeautifulSoup(fragment, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    for break_tag in soup.find_all("br"):
        break_tag.replace_with("\n")
    paragraphs = soup.find_all("p")
    if paragraphs:
        chunks = [paragraph.get_text() for paragraph in paragraphs]
    else:
        chunks = soup.get_text("\n").splitlines()
    return "\n".join(chunk.strip() for chunk in chunks if chunk and chunk.strip())


class XtruyenSource:
    name = "xtruyen"

    def __init__(self, url: str, *, timeout: float = 30.0) -> None:
        self.url = url
        parsed = urlparse(url)
        self._base = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else DEFAULT_BASE
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Language": "vi,en;q=0.9",
            }
        )
        self._novel_html: str | None = None
        self._post_id: str | None = None
        self._slug: str | None = None
        self._chapter_groups: list[dict[str, str]] = []
        self._chapters: list[ChapterInfo] | None = None
        self._api_calls = 0

    # ------------------------------------------------------------------ HTTP

    def _get(
        self,
        url: str,
        *,
        referer: str | None = None,
        accept: str | None = None,
        ajax: bool = False,
    ) -> str:
        headers: dict[str, str] = {}
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"
        if accept:
            headers["Accept"] = accept
        elif ajax:
            headers["Accept"] = "text/html, */*; q=0.01"
        if referer:
            headers["Referer"] = referer
        last_error: Exception | None = None
        for attempt in range(_MAX_RETRIES):
            response: requests.Response | None = None
            try:
                response = self._session.get(url, headers=headers, timeout=self._timeout)
            except requests.RequestException as exc:
                last_error = exc
            else:
                if response.status_code == 200:
                    if not response.encoding:
                        response.encoding = "utf-8"
                    return response.text
                last_error = SourceError(f"HTTP {response.status_code} khi tải {url}")
                if response.status_code not in (403, 429, 500, 502, 503, 504):
                    break
            if attempt < _MAX_RETRIES - 1:
                time.sleep(_retry_delay(response, attempt))
        raise SourceError(f"Không tải được {url}: {last_error}")

    # -------------------------------------------------------------- metadata

    def fetch_metadata(self) -> NovelMetadata:
        html = self._get(self.url)
        self._novel_html = html
        soup = BeautifulSoup(html, "html.parser")

        title_el = soup.select_one(".xt-story-title")
        title = title_el.get_text(" ", strip=True) if title_el else ""

        author = ""
        for row in soup.select(".xt-meta-row"):
            label = row.select_one(".xt-meta-label")
            if label and "tác giả" in label.get_text(" ", strip=True).lower():
                value = row.select_one(".xt-meta-val")
                if value:
                    author = value.get_text(" ", strip=True)
                break
        if not author:
            author_el = soup.select_one("a[href*='/tacgia/']")
            if author_el:
                author = author_el.get_text(" ", strip=True)

        summary = ""
        summary_el = soup.select_one("#xtSynopsisBody")
        if summary_el:
            raw_summary = summary_el.get_text("\n", strip=True)
            summary = "\n".join(line.strip() for line in raw_summary.splitlines() if line.strip())

        cover = ""
        cover_el = soup.select_one(".xt-cover-box img")
        if cover_el and cover_el.get("src"):
            candidate = urljoin(self._base + "/", cover_el["src"].strip())
            if _COVER_PLACEHOLDER not in candidate.lower():
                cover = candidate

        section = soup.select_one("#chapterListSection")
        if section:
            self._post_id = (section.get("data-post-id") or "").strip() or self._post_id
            self._slug = (section.get("data-slug") or "").strip() or self._slug
            groups: list[dict[str, str]] = []
            for detail in section.select("details.chap-group"):
                groups.append(
                    {
                        "volume_id": (detail.get("data-volume-id") or "").strip(),
                        "offset": (detail.get("data-offset") or "0").strip(),
                        "limit": (detail.get("data-limit") or "100").strip(),
                    }
                )
            if groups:
                self._chapter_groups = groups
        if not self._slug:
            parts = [part for part in urlparse(self.url).path.split("/") if part]
            if len(parts) >= 2 and parts[0] == "truyen":
                self._slug = parts[1]
        if not self._slug:
            raise SourceError("Không đọc được slug truyện xtruyen.")

        return NovelMetadata(
            url=self.url,
            title=title,
            author=author,
            summary=summary,
            cover=cover,
        )

    # ---------------------------------------------------------- chapter list

    def fetch_chapter_list(self) -> tuple[list[ChapterInfo], int]:
        if self._chapters is not None:
            return self._chapters, 0
        if not self._novel_html:
            self.fetch_metadata()

        soup = BeautifulSoup(self._novel_html or "", "html.parser")
        chapters: list[ChapterInfo] = []
        seen: set[str] = set()

        def add_chapter(site_id: str, title: str) -> None:
            site_id = (site_id or "").strip()
            title = " ".join((title or "").split())
            if not site_id or not title or site_id in seen:
                return
            if site_id.startswith("http://") or site_id.startswith("https://"):
                site_id = urlparse(site_id).path
            seen.add(site_id)
            chapters.append(ChapterInfo(site_id=site_id, title=title, url=self.chapter_url(site_id)))

        def add_items(items: list[dict]) -> None:
            for item in items:
                site_id = self._site_id_from_item(item)
                add_chapter(site_id, str(item.get("title") or ""))

        if self._chapter_groups and self._post_id:
            if any(self._is_volume_group(group) for group in self._chapter_groups):
                for group in self._chapter_groups:
                    if self._is_volume_group(group):
                        self._paginate_chapters(add_items, volume_id=group["volume_id"])
                    else:
                        add_items(
                            self._fetch_chapters_page(
                                offset=group.get("offset", "0"),
                                limit=group.get("limit", "100"),
                            )
                        )
            else:
                self._paginate_chapters(add_items)
        else:
            for anchor in soup.select("a[href*='/chuong-']"):
                add_chapter(anchor.get("href") or "", anchor.get_text(" ", strip=True))
            if not chapters and self._post_id:
                self._paginate_chapters(add_items)

        if not chapters:
            raise SourceError("Trang nguồn trả danh sách chương rỗng.")

        self._chapters = chapters
        return chapters, 0

    @staticmethod
    def _is_volume_group(group: dict[str, str]) -> bool:
        volume_id = group.get("volume_id", "")
        try:
            return bool(volume_id) and int(volume_id) >= 0
        except ValueError:
            return False

    def _site_id_from_item(self, item: dict) -> str:
        site_id = str(item.get("url") or "").strip()
        if site_id.startswith("http://") or site_id.startswith("https://"):
            site_id = urlparse(site_id).path
        if not site_id and item.get("slug") and self._slug:
            site_id = f"/truyen/{self._slug}/{str(item['slug']).strip()}/"
        return site_id.split("?", 1)[0].split("#", 1)[0]

    def _fetch_chapters_page(
        self,
        *,
        offset: str = "0",
        limit: str = "100",
        volume_id: str | None = None,
    ) -> list[dict]:
        assert self._post_id and self._slug
        params: dict[str, str] = {
            "post_id": self._post_id,
            "order": "asc",
            "slug": self._slug,
            "offset": offset,
            "limit": limit,
        }
        if volume_id is not None:
            params["volume_id"] = volume_id
        if self._api_calls > 0:
            time.sleep(_PAGE_DELAY_SEC)
        self._api_calls += 1
        url = f"{self._base}/api/web/chapters?{urlencode(params)}"
        body = self._get(
            url,
            referer=self.url,
            accept="application/json, text/plain, */*",
            ajax=True,
        )
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise SourceError("Không đọc được JSON danh sách chương xtruyen.") from exc
        if not isinstance(payload, dict) or not payload.get("ok") or not isinstance(payload.get("items"), list):
            raise SourceError("API danh sách chương xtruyen trả dữ liệu không hợp lệ.")
        return payload["items"]

    def _paginate_chapters(self, add_items, *, volume_id: str | None = None) -> None:
        offset = 0
        limit = _PAGE_LIMIT
        while True:
            items = self._fetch_chapters_page(offset=str(offset), limit=str(limit), volume_id=volume_id)
            add_items(items)
            if len(items) < limit:
                break
            offset += limit

    # --------------------------------------------------------------- content

    def chapter_url(self, site_id: str) -> str:
        return f"{self._base}/{site_id.lstrip('/')}"

    def fetch_chapter_content(self, chapter: ChapterInfo) -> str:
        html = self._get(chapter.url, referer=self.url)
        match = _RE_ENCODED_DATA.search(html)
        if match:
            try:
                content_html = decode_encoded_data(match.group(1))
            except Exception as exc:  # noqa: BLE001 - đổi sang lỗi nguồn có ngữ cảnh
                raise SourceError(f"Không giải mã được nội dung chương xtruyen: {exc}") from exc
            text = _html_to_text(content_html)
        else:
            soup = BeautifulSoup(html, "html.parser")
            body = soup.select_one("#chapter-reading-content") or soup.select_one("#reading-content")
            if body is None:
                raise SourceError("Không tìm thấy nội dung chương trên trang nguồn.")
            if body.get("data-seo-preview"):
                raise SourceError("Nội dung chương xtruyen bị khoá hoặc thiếu encodedData.")
            text = _html_to_text(str(body))
        if len(text) < 50:
            raise SourceError("Nội dung chương quá ngắn hoặc đang bị khoá.")
        return text

    def close(self) -> None:
        self._session.close()
