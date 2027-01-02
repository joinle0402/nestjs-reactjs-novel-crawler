"""Chuyển nội dung chương thành MP3 (edge-tts, VieNeu, ZeroTTS hoặc Vina-TTS)."""

from __future__ import annotations

import asyncio
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import edge_tts

from tts_vieneu_client import close_vieneu, synthesize_vieneu
from tts_vina_client import close_vina, synthesize_vina
from tts_zerotts_client import close_zerotts, synthesize_zerotts
from engine_client import shutdown_all_engines
from log_utils import format_duration, format_elapsed, log_message
from config import (
    BGM_EXPORT_BITRATE,
    BGM_FADE_IN_MS,
    BGM_FADE_OUT_MS,
    BGM_LOOP,
    BGM_PATH,
    BGM_VOLUME_DB,
    ENABLE_TTS_CHUNK,
    MP3_OUTPUT_DIR,
    TTS_CHUNK_CONCURRENCY,
    TTS_CHUNK_SIZE,
    TTS_CONCURRENCY,
    TTS_MAX_RETRIES,
    TTS_RATE,
    TTS_REQUEST_DELAY_SEC,
    TTS_VOICE,
    VIENEU_CHUNK_MAX_CHARS,
    VIENEU_CHUNK_MAX_SENTENCES,
    VIENEU_CHUNK_SHORT_CHARS,
    VIENEU_CHUNK_SHORT_MAX_CHARS,
    VIENEU_CHUNK_SHORT_MAX_SENTENCES,
    VIENEU_PAUSE_CLAUSE_MS,
    VIENEU_PAUSE_JITTER,
    VIENEU_PAUSE_PARAGRAPH_MS,
    VIENEU_PAUSE_SENTENCE_MS,
    SELECTORS,
)
from db import (
    Chapter,
    STATUS_FAILED,
    _mp3_needs_generation,
    chapter_has_content,
    clear_chapter_partial_mp3,
    get_chapters_for_novel,
    get_chapters_without_mp3,
    increment_tts_chars_done,
    reset_processing_tts_chapters,
    set_chapter_partial_mp3,
    sort_chapters_for_tts,
    start_tts_chapter,
    update_chapter_mp3,
    update_tts_status,
)

_ffmpeg_available: bool | None = None
_bgm_source = None
_bgm_source_path: Path | None = None
_bgm_missing_warned = False

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2060]")
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U0000FE00-\U0000FE0F"
    "]+"
)
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_HAN_PUNCT = str.maketrans(
    {
        "。": ". ",
        "！": "! ",
        "？": "? ",
        "，": ", ",
        "、": ", ",
        "：": ": ",
        "；": "; ",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
    }
)
_JUNK_PHRASES = (
    SELECTORS["placeholder_text"],
    SELECTORS["loading_text"],
)
_VIENEU_CUE_RE = re.compile(r"\[(?:cười|thở dài|hắng giọng)\]", re.IGNORECASE)

# Engine offline chạy trong process riêng (VieNeu/ZeroTTS cần Python >= 3.10, Vina-TTS gọi binary Rust),
# dùng chung cách chia câu.
OFFLINE_ENGINES = ("vieneu", "zerotts", "vina")

# Tỉ lệ ký tự đã TTS tối thiểu để công bố file MP3 tạm cho player nghe sớm.
_PARTIAL_READY_RATIO = 0.3


async def _run_blocking(func, *args):
    """Python 3.8 không có asyncio.to_thread."""
    to_thread = getattr(asyncio, "to_thread", None)
    if to_thread is not None:
        return await to_thread(func, *args)
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: func(*args))


def _normalize_tts_text(text: str) -> str:
    """Bỏ rác khiến edge-tts retry. Không viết lại câu chuyện."""
    if not text:
        return ""
    text = _HTML_TAG_RE.sub(" ", text)
    text = _URL_RE.sub(" ", text)
    text = text.translate(_HAN_PUNCT)
    text = _ZERO_WIDTH_RE.sub("", text)
    text = _CONTROL_RE.sub("", text)
    text = _EMOJI_RE.sub("", text)
    for phrase in _JUNK_PHRASES:
        text = re.sub(re.escape(phrase), "", text, flags=re.IGNORECASE)
    text = _VIENEU_CUE_RE.sub("", text)

    kept: list[str] = []
    for raw_line in text.splitlines():
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        if not line:
            kept.append("")
            continue
        han = len(_HAN_RE.findall(line))
        if han > 0 and han / len(line) >= 0.5:
            kept.append("")
            continue
        kept.append(line)

    text = "\n".join(kept)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r" {2,}", " ", text)
    return text.strip()


def _safe_filename(text: str, max_len: int = 80) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "", text).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:max_len] or "chapter"


def _tts_temp_dir() -> str:
    """Chunk WAV phải nằm trong project. Python không ghi được AppData\\Local\\Temp."""
    path = Path(__file__).resolve().parent / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def _progress_pct(current: int, total: int) -> int:
    if total <= 0:
        return 100
    return int(current * 100 / total)


def _split_text_into_chunks(text: str, max_size: int = TTS_CHUNK_SIZE) -> list[str]:
    """Chia text thành chunk, ưu tiên cắt theo đoạn văn / xuống dòng."""
    text = text.strip()
    if len(text) <= max_size:
        return [text]

    min_size = max(500, max_size // 2)
    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= max_size:
            chunks.append(remaining)
            break

        window = remaining[:max_size]
        split_at = -1
        for sep in ("\n\n", "\n", "。", ". ", "! ", "? ", " "):
            pos = window.rfind(sep, min_size)
            if pos > 0:
                split_at = pos + len(sep)
                break

        if split_at <= 0:
            split_at = max_size

        chunk = remaining[:split_at].strip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[split_at:].strip()

    return chunks


_VIENEU_CLOSERS = set("\"“”‘’'»)\]】』」")
_VIENEU_QUOTES = "\"“”«»"


def _has_vieneu_quote(sentence: str) -> bool:
    """True khi câu chứa dấu ngoặc kép thoại (câu nhân vật nói)."""
    return any(ch in _VIENEU_QUOTES for ch in sentence)
_VIENEU_ABBREV_DOT = re.compile(
    r"(?:^|[\s(])(?:v\.v\.?|TS|PGS|GS|ThS|Mr|Mrs|Ms|Dr|St|No|tp)\.$",
    re.IGNORECASE,
)


def _prepare_vieneu_speech(text: str) -> str:
    """Chỉnh dấu ngắt để VieNeu nghỉ đúng chỗ. Không đổi từ của truyện."""
    if not text:
        return ""
    text = re.sub(r"\.{3,}|…+", "…", text)
    text = re.sub(r"(?<=\w)[^\S\n]*(?:—|–|--)[^\S\n]*(?=\w)", "… ", text)
    text = re.sub(r"(?m)^[^\S\n]*(?:—|–|--)[^\S\n]+", "", text)

    def _insert_speech_space(match: re.Match) -> str:
        punct, closers, nxt = match.group(1), match.group(2), match.group(3)
        # Dấu chấm trong v.v. / viết tắt viết thường không phải hết câu.
        if punct == "." and not nxt.isupper():
            return match.group(0)
        return punct + closers + " " + nxt

    text = re.sub(
        r"([.!?…])([\"“”‘’'»)\]】]*)([^\W\d_])",
        _insert_speech_space,
        text,
    )
    text = re.sub(r"[^\S\n]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _consume_vieneu_closers(text: str, index: int) -> int:
    while index < len(text) and text[index] in _VIENEU_CLOSERS:
        index += 1
    return index


def _is_decimal_dot(text: str, index: int) -> bool:
    return (
        text[index] == "."
        and index > 0
        and text[index - 1].isdigit()
        and index + 1 < len(text)
        and text[index + 1].isdigit()
    )


def _is_abbrev_dot(text: str, index: int) -> bool:
    if text[index] != ".":
        return False
    if index > 0 and text[index - 1] in "vV":
        tail = text[index - 1 : index + 4]
        if re.match(r"v\.v\.?", tail, re.IGNORECASE):
            return True
    window = text[max(0, index - 16) : index + 1]
    return _VIENEU_ABBREV_DOT.search(window) is not None


def _split_vieneu_sentences(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    sentences: list[str] = []
    start = 0
    index = 0
    length = len(text)
    while index < length:
        if text[index] == "…" or text.startswith("...", index):
            end = index + (3 if text.startswith("...", index) else 1)
            while end < length and text[end] in ".…":
                end += 1
            end = _consume_vieneu_closers(text, end)
            if end >= length or text[end].isspace():
                piece = text[start:end].strip()
                if piece:
                    sentences.append(piece)
                index = end
                while index < length and text[index].isspace():
                    index += 1
                start = index
                continue
        if text[index] in ".!?":
            if _is_decimal_dot(text, index) or _is_abbrev_dot(text, index):
                index += 1
                continue
            end = index + 1
            while end < length and text[end] in ".!?":
                end += 1
            end = _consume_vieneu_closers(text, end)
            if end >= length or text[end].isspace():
                piece = text[start:end].strip()
                if piece:
                    sentences.append(piece)
                index = end
                while index < length and text[index].isspace():
                    index += 1
                start = index
                continue
        index += 1
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def _split_overflow_sentence(sentence: str) -> list[str]:
    """Câu dài hơn ngân sách thì cắt ở dấu phẩy, không cắt giữa từ."""
    sentence = sentence.strip()
    if len(sentence) <= VIENEU_CHUNK_MAX_CHARS:
        return [sentence] if sentence else []
    parts: list[str] = []
    remaining = sentence
    while len(remaining) > VIENEU_CHUNK_MAX_CHARS:
        window = remaining[:VIENEU_CHUNK_MAX_CHARS]
        split_at = -1
        for sep in (", ", "; ", " "):
            pos = window.rfind(sep, VIENEU_CHUNK_MAX_CHARS // 2)
            if pos > 0:
                split_at = pos + len(sep)
                break
        if split_at <= 0:
            split_at = window.rfind(" ")
            split_at = split_at + 1 if split_at > 0 else VIENEU_CHUNK_MAX_CHARS
        piece = remaining[:split_at].strip()
        if piece:
            parts.append(piece)
        remaining = remaining[split_at:].strip()
    if remaining:
        parts.append(remaining)
    return parts


def _pack_vieneu_sentences(sentences: list[str]) -> list[str]:
    """Gói câu theo ngữ nghĩa: câu thoại (có ngoặc kép) dính câu kể dẫn/nối.

    Trần ký tự luôn là giới hạn cứng. Khi câu hiện tại hoặc câu trước đó là
    câu thoại thì bỏ trần số câu (chỉ còn trần ký tự), để cụm dẫn + thoại +
    nối — kể cả hội thoại liên hoàn — nằm trọn trong một infer.
    """
    chunks: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            chunks.append(" ".join(buf))
            buf.clear()

    for sentence in sentences:
        for piece in _split_overflow_sentence(sentence):
            if not buf:
                buf.append(piece)
                continue
            short = len(piece) <= VIENEU_CHUNK_SHORT_CHARS and all(
                len(item) <= VIENEU_CHUNK_SHORT_CHARS for item in buf
            )
            max_sentences = (
                VIENEU_CHUNK_SHORT_MAX_SENTENCES if short else VIENEU_CHUNK_MAX_SENTENCES
            )
            max_chars = VIENEU_CHUNK_SHORT_MAX_CHARS if short else VIENEU_CHUNK_MAX_CHARS
            joined_len = len(" ".join(buf)) + 1 + len(piece)
            # Keo ngữ nghĩa: câu nói nối với câu dẫn/nối liền kề — bỏ trần số câu.
            if _has_vieneu_quote(piece) or _has_vieneu_quote(buf[-1]):
                if joined_len > max_chars:
                    flush()
            elif len(buf) >= max_sentences or joined_len > max_chars:
                flush()
            buf.append(piece)
    flush()
    return chunks


def _split_vieneu_chunks(text: str) -> list[str]:
    """Gói theo ngữ nghĩa: thoại dính câu dẫn/nối, mỗi infer còn nhịp đọc."""
    return _split_vieneu_chunks_with_gaps(text)[0]


_VIENEU_PAUSE_BY_KIND = {
    "paragraph": VIENEU_PAUSE_PARAGRAPH_MS,
    "sentence": VIENEU_PAUSE_SENTENCE_MS,
    "clause": VIENEU_PAUSE_CLAUSE_MS,
}


def _vieneu_boundary_kind(chunk: str) -> str:
    """Loại ranh giới SAU chunk: hết câu hay mới ngắt cụm (câu bị cắt ở dấu phẩy)."""
    tail = chunk.rstrip()
    while tail and tail[-1] in _VIENEU_CLOSERS:
        tail = tail[:-1].rstrip()
    return "sentence" if tail.endswith((".", "!", "?", "…")) else "clause"


def _vieneu_gap_ms(kind: str) -> int:
    """Nghỉ giữa hai chunk, có jitter để nhịp không đều như máy."""
    base = _VIENEU_PAUSE_BY_KIND.get(kind, VIENEU_PAUSE_SENTENCE_MS)
    if VIENEU_PAUSE_JITTER > 0:
        base *= random.uniform(1 - VIENEU_PAUSE_JITTER, 1 + VIENEU_PAUSE_JITTER)
    return max(80, int(base))


def _split_vieneu_chunks_with_gaps(text: str) -> tuple[list[str], list[str]]:
    """Như _split_vieneu_chunks nhưng kèm loại ranh giới giữa các chunk.

    gaps[i] là ranh giới giữa chunks[i] và chunks[i+1]:
    ``paragraph`` (hết đoạn), ``sentence`` (hết câu), ``clause`` (cắt cụm).
    """
    chunks: list[str] = []
    gaps: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        sentences: list[str] = []
        for line in paragraph.splitlines():
            line = line.strip()
            if line:
                sentences.extend(_split_vieneu_sentences(line))
        for index, piece in enumerate(_pack_vieneu_sentences(sentences)):
            piece = piece.strip()
            if not piece:
                continue
            if chunks:
                gaps.append("paragraph" if index == 0 else _vieneu_boundary_kind(chunks[-1]))
            chunks.append(piece)
    return chunks, gaps


async def _write_vieneu_chunks(
    chunks: list[str],
    output_path: Path,
    chunk_sem: asyncio.Semaphore,
    *,
    engine: str = "vieneu",
    voice: str,
    rate: str,
    gaps: list[str] | None = None,
    on_chunk_done: Callable[[int], None] | None = None,
) -> None:
    if not chunks:
        raise ValueError("Không có đoạn nào để đọc")
    if len(chunks) == 1:
        await _text_to_mp3_with_retry(
            chunks[0], output_path, engine=engine, voice=voice, rate=rate
        )
        if on_chunk_done:
            on_chunk_done(len(chunks[0]))
        return

    with tempfile.TemporaryDirectory(prefix="tts_chunk_", dir=_tts_temp_dir()) as tmp_dir:
        tmp = Path(tmp_dir)
        # Chunk trung gian WAV (khi có ffmpeg để merge) tránh encode MP3 rồi decode lại.
        suffix = ".wav" if _ffmpeg_on_path() else ".mp3"
        chunk_paths: list[Path] = []
        tasks = []
        for i, chunk_text in enumerate(chunks):
            chunk_path = tmp / f"chunk_{i:03d}{suffix}"
            chunk_paths.append(chunk_path)
            tasks.append(
                _tts_single_chunk(
                    chunk_text,
                    chunk_path,
                    chunk_sem,
                    engine=engine,
                    voice=voice,
                    rate=rate,
                    on_chunk_done=on_chunk_done,
                )
            )
        await asyncio.gather(*tasks)
        gaps_ms = None
        if gaps and len(gaps) >= len(chunks) - 1:
            gaps_ms = [_vieneu_gap_ms(gaps[i]) for i in range(len(chunks) - 1)]
        _merge_mp3_files(
            chunk_paths,
            output_path,
            gap_ms=VIENEU_PAUSE_SENTENCE_MS,
            gaps_ms=gaps_ms,
        )


async def _text_to_mp3(
    text: str,
    output_path: Path,
    *,
    engine: str = "edge-tts",
    voice: str = TTS_VOICE,
    rate: str = TTS_RATE,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if engine == "vieneu":
        await _run_blocking(synthesize_vieneu, text, output_path, voice)
        return
    if engine == "zerotts":
        await _run_blocking(synthesize_zerotts, text, output_path, voice)
        return
    if engine == "vina":
        await _run_blocking(synthesize_vina, text, output_path, voice)
        return
    communicate = edge_tts.Communicate(text, voice, rate=rate)
    await communicate.save(str(output_path))
    if TTS_REQUEST_DELAY_SEC > 0:
        await asyncio.sleep(TTS_REQUEST_DELAY_SEC)


async def _text_to_mp3_with_retry(
    text: str,
    output_path: Path,
    *,
    engine: str = "edge-tts",
    voice: str = TTS_VOICE,
    rate: str = TTS_RATE,
) -> None:
    last_exc: Exception | None = None
    for attempt in range(TTS_MAX_RETRIES):
        try:
            await _text_to_mp3(text, output_path, engine=engine, voice=voice, rate=rate)
            return
        except Exception as exc:
            last_exc = exc
            if attempt < TTS_MAX_RETRIES - 1:
                wait = 2 ** (attempt + 1)
                log_message(
                    f"    TTS lỗi (lần {attempt + 1}): {type(exc).__name__} — "
                    f"thử lại sau {wait}s..."
                )
                await asyncio.sleep(wait)
    raise last_exc  # type: ignore[misc]


def _ffmpeg_on_path() -> bool:
    """True khi ffmpeg chạy được. which() thôi chưa đủ: alias Windows vẫn ném WinError 2."""
    global _ffmpeg_available
    if _ffmpeg_available is not None:
        return _ffmpeg_available
    exe = shutil.which("ffmpeg")
    if not exe:
        _ffmpeg_available = False
        return False
    try:
        subprocess.run(
            [exe, "-version"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _ffmpeg_available = False
        return False
    _ffmpeg_available = True
    return True


def _bgm_enabled() -> bool:
    global _bgm_missing_warned
    if not BGM_PATH:
        return False
    path = Path(BGM_PATH)
    if path.is_file():
        return True
    if not _bgm_missing_warned:
        log_message(f"Lưu ý: BGM_PATH không tồn tại ({BGM_PATH}) — bỏ qua nhạc nền.")
        _bgm_missing_warned = True
    return False


def _load_bgm_source():
    global _bgm_source, _bgm_source_path
    from pydub import AudioSegment

    path = Path(BGM_PATH).resolve()
    if _bgm_source is None or _bgm_source_path != path:
        _bgm_source = AudioSegment.from_file(str(path))
        _bgm_source_path = path
    return _bgm_source


def _fit_bgm_to_voice(bgm, voice):
    from pydub import AudioSegment

    bgm = bgm.set_frame_rate(voice.frame_rate).set_channels(voice.channels)
    bgm = bgm + BGM_VOLUME_DB

    if len(bgm) < len(voice):
        if BGM_LOOP:
            loops = (len(voice) // len(bgm)) + 1
            bgm = bgm * loops
        else:
            silence = AudioSegment.silent(
                duration=len(voice) - len(bgm),
                frame_rate=voice.frame_rate,
            )
            bgm = bgm + silence
    bgm = bgm[: len(voice)]

    fade_in = min(BGM_FADE_IN_MS, len(bgm))
    fade_out = min(BGM_FADE_OUT_MS, len(bgm))
    if fade_in > 0:
        bgm = bgm.fade_in(fade_in)
    if fade_out > 0:
        bgm = bgm.fade_out(fade_out)
    return bgm


def _prepare_bgm_for_voice(voice):
    return _fit_bgm_to_voice(_load_bgm_source(), voice)


def mix_mp3_with_bgm(voice_path: Path, bgm_path: Path, dest_path: Path) -> None:
    """Trộn nhạc nền vào bản sao MP3. Không ghi đè file giọng gốc."""
    from pydub import AudioSegment

    voice = AudioSegment.from_file(str(voice_path))
    bgm = AudioSegment.from_file(str(bgm_path))
    mixed = voice.overlay(_fit_bgm_to_voice(bgm, voice))
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mixed.export(str(dest_path), format="mp3", bitrate=BGM_EXPORT_BITRATE)
    except Exception:
        dest_path.unlink(missing_ok=True)
        raise


def _apply_loudness_norm(path: Path) -> None:
    """Chuẩn hóa âm lượng chapter theo EBU R128 (podcast/audiobook) — ghi đè cùng path.

    Lỗi chuẩn hóa không được hủy chapter: giữ file gốc nếu ffmpeg/filter lỗi.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return
    tmp = path.with_suffix(".loudnorm.mp3")
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(path),
                "-af",
                "loudnorm=I=-16:TP=-1.5:LRA=11",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                str(tmp),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(path)
        else:
            tmp.unlink(missing_ok=True)
            tail = (result.stderr or "").strip()[-300:]
            log_message(f"Lưu ý: không chuẩn hóa âm lượng ({tail or 'không rõ lỗi'}) — giữ file gốc.")
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        log_message(f"Lưu ý: không chuẩn hóa âm lượng ({exc}) — giữ file gốc.")


def _mix_background_music_or_skip(voice_path: Path, *, quiet: bool = False) -> bool:
    """Trộn nhạc nền nếu ffmpeg chạy được. Trả về True nếu đã trộn.

    Lỗi nhạc nền không được hủy file giọng: trả False và giữ file gốc.
    """
    if not _ffmpeg_on_path():
        if not quiet:
            log_message(
                "Lưu ý: không có ffmpeg — bỏ nhạc nền, giữ file giọng đọc. "
                "Cài ffmpeg (winget install Gyan.FFmpeg) rồi chạy lại nếu cần nhạc nền.",
            )
        return False
    try:
        _mix_background_music(voice_path)
        return True
    except Exception as exc:
        if not quiet:
            log_message(
                f"Lưu ý: không trộn được nhạc nền ({exc}) — giữ file giọng đọc.",
            )
        return False


def _mix_background_music(voice_path: Path) -> None:
    """Trộn nhạc nền vào file giọng đọc (ghi đè cùng path)."""
    from pydub import AudioSegment

    voice = AudioSegment.from_mp3(str(voice_path))
    bgm = _prepare_bgm_for_voice(voice)
    mixed = voice.overlay(bgm)
    mixed.export(
        str(voice_path),
        format="mp3",
        bitrate=BGM_EXPORT_BITRATE,
    )


def _room_tone_gap(duration_ms: int, *, frame_rate: int, channels: int) -> AudioSegment | None:
    """Khoảng nghỉ có noise floor rất nhỏ (~-58 dBFS) thay im lặng kỹ thuật số.

    Im lặng tuyệt đối nghe "khô" giữa hai câu; room tone nhẹ giữ cảm giác
    không gian liên tục. Trả None nếu tạo không được (dùng silent thay thế).
    """
    try:
        import array
        import random

        from pydub import AudioSegment

        if channels < 1 or channels > 2:
            return None
        sample_width = 2  # s16; chunk mp3 decode ra luôn là 16-bit
        samples = int(frame_rate * duration_ms / 1000) * channels
        amp = 42  # 16-bit full scale 32767 → ~-58 dBFS
        buf = array.array("h", bytes(sample_width * samples))
        for i in range(samples):
            buf[i] = random.randint(-amp, amp)
        seg = AudioSegment(
            data=buf.tobytes(),
            sample_width=sample_width,
            frame_rate=frame_rate,
            channels=channels,
        )
        return seg.fade_in(10).fade_out(10)
    except Exception as exc:
        log_message(f"Lưu ý: không tạo room tone ({exc}) — dùng im lặng thường.")
        return None


def _merge_mp3_files(
    chunk_paths: list[Path],
    output_path: Path,
    gap_ms: int = 0,
    gaps_ms: list[int] | None = None,
) -> None:
    """Ghép các chunk MP3 — ưu tiên pydub+ffmpeg, fallback nối byte.

    ``gaps_ms[i]`` là khoảng nghỉ trước ``chunk_paths[i+1]``; nếu bỏ trống thì
    dùng ``gap_ms`` cho mọi mối nối.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if _ffmpeg_on_path():
        try:
            from pydub import AudioSegment

            combined = AudioSegment.empty()
            for index, path in enumerate(chunk_paths):
                seg = AudioSegment.from_file(str(path))
                if index > 0:
                    duration = gaps_ms[index - 1] if gaps_ms else gap_ms
                    if duration > 0:
                        # Room tone thay im lặng kỹ thuật số để nhịp nghỉ không "khô".
                        gap = _room_tone_gap(
                            duration,
                            frame_rate=seg.frame_rate,
                            channels=seg.channels,
                        ) or AudioSegment.silent(duration=duration, frame_rate=seg.frame_rate)
                        combined += gap
                # Fade 2 đầu mỗi chunk để mối nối không phát tiếng "cạch"
                # do biên độ không về 0 tại biên file.
                seg = seg.fade_in(15).fade_out(25)
                combined += seg
            combined.export(str(output_path), format="mp3", bitrate="192k")
            return
        except Exception as exc:
            log_message(f"Ghép MP3 bằng ffmpeg lỗi ({exc}) — nối byte.")

    with open(output_path, "wb") as out:
        for path in chunk_paths:
            out.write(path.read_bytes())


def _partial_path_for(output_path: Path) -> Path:
    """File MP3 tạm cùng thư mục với file final, chỉ player đọc khi đang TTS."""
    return output_path.with_name(output_path.stem + ".partial.mp3")


def _loudnorm_pcm(raw_pcm: bytes, *, frame_rate: int, channels: int) -> bytes:
    """Chuẩn hóa EBU R128 cho một đoạn PCM ngắn (đã trộn BGM nếu có).

    loudnorm một pass chỉ nhả output khi hết stream nên không thể đặt trong
    pipeline stream dài; xử lý từng chunk rồi nối PCM đã chuẩn hóa vào encoder.
    Lỗi chuẩn hóa giữ nguyên PCM gốc để không hỏng chương.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not raw_pcm:
        return raw_pcm
    args = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "s16le",
        "-ar",
        str(frame_rate),
        "-ac",
        str(channels),
        "-i",
        "pipe:0",
        "-af",
        "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-f",
        "s16le",
        "-ar",
        str(frame_rate),
        "-ac",
        str(channels),
        "-c:a",
        "pcm_s16le",
        "pipe:1",
    ]
    try:
        result = subprocess.run(args, input=raw_pcm, capture_output=True)
    except Exception as exc:
        log_message(f"Lưu ý: không chuẩn hóa âm lượng đoạn ({exc}) — giữ PCM gốc.")
        return raw_pcm
    if result.returncode != 0 or not result.stdout:
        tail = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
        log_message(f"Lưu ý: không chuẩn hóa âm lượng đoạn ({tail or 'không rõ lỗi'}) — giữ PCM gốc.")
        return raw_pcm
    return result.stdout


class _Mp3StreamEncoder:
    """Encoder MP3 chạy suốt chương: nhận PCM liên tục, ghi dần file partial."""

    def __init__(self, partial_path: Path, frame_rate: int, channels: int) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("Không có ffmpeg để tạo MP3 stream")
        self.partial_path = partial_path
        self._reader_error: Exception | None = None
        partial_path.parent.mkdir(parents=True, exist_ok=True)
        partial_path.write_bytes(b"")
        args = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(frame_rate),
            "-ac",
            str(channels),
            "-i",
            "pipe:0",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            "-write_xing",
            "0",
            "-id3v2_version",
            "0",
            "-f",
            "mp3",
            "pipe:1",
        ]
        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._reader = threading.Thread(target=self._pump_stdout, daemon=True)
        self._reader.start()

    def _pump_stdout(self) -> None:
        try:
            while True:
                data = self._proc.stdout.read(16 * 1024)
                if not data:
                    break
                # Mở/đóng từng lần để backend (tiến trình khác) đọc file dần dễ dàng.
                with open(self.partial_path, "ab", buffering=0) as handle:
                    handle.write(data)
        except Exception as exc:
            self._reader_error = exc

    def write(self, pcm: bytes) -> None:
        if not pcm:
            return
        if self._proc.poll() is not None:
            raise RuntimeError(f"Encoder MP3 đã dừng (mã {self._proc.returncode})")
        try:
            self._proc.stdin.write(pcm)
            self._proc.stdin.flush()
        except Exception as exc:
            raise RuntimeError(f"Không ghi được PCM vào encoder MP3: {exc}") from exc

    def finish(self) -> None:
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5)
        self._reader.join(timeout=15)
        stderr = b""
        try:
            if self._proc.stderr:
                stderr = self._proc.stderr.read() or b""
        except Exception:
            pass
        if self._reader_error is not None:
            raise RuntimeError(f"Lỗi ghi file MP3 tạm: {self._reader_error}")
        if self._proc.returncode != 0:
            tail = stderr.decode("utf-8", errors="replace").strip()[-400:]
            raise RuntimeError(f"Encoder MP3 lỗi (mã {self._proc.returncode}): {tail}")
        if not self.partial_path.is_file() or self.partial_path.stat().st_size <= 0:
            raise RuntimeError(f"Không tạo được file MP3 tạm: {self.partial_path}")

    def abort(self) -> None:
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
        except Exception:
            pass
        if self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._reader.join(timeout=5)


class _ProgressiveChapterWriter:
    """Biến từng chunk MP3 thành PCM đã trộn BGM + loudnorm rồi đưa vào encoder.

    Nhờ vậy file partial luôn có BGM và chuẩn hóa âm lượng ngay khi còn đang
    TTS; file final sau khi xong chính là file partial đó (cùng một stream MP3,
    không re-encode lại toàn chương).
    """

    def __init__(self, partial_path: Path, *, use_bgm: bool, skip_loudnorm: bool = False) -> None:
        self.partial_path = partial_path
        self.use_bgm = use_bgm
        self.skip_loudnorm = skip_loudnorm
        self.has_bgm = False
        self._bgm_checked = False
        self._bgm_src = None
        self._encoder: _Mp3StreamEncoder | None = None
        self._frame_rate = 24000
        self._channels = 1
        self._fed_ms = 0

    def _start_encoder(self, frame_rate: int, channels: int) -> None:
        self._frame_rate = frame_rate
        self._channels = channels
        self._encoder = _Mp3StreamEncoder(self.partial_path, frame_rate, channels)

    def _prepare_bgm_state(self) -> bool:
        """Kiểm tra nguồn BGM một lần; lỗi thì giữ giọng đọc như nhánh cũ."""
        if not self.use_bgm:
            return False
        if not self._bgm_checked:
            self._bgm_checked = True
            try:
                _load_bgm_source()
            except Exception as exc:
                log_message(f"Lưu ý: không trộn được nhạc nền ({exc}) — giữ file giọng đọc.")
                self.use_bgm = False
        return self.use_bgm

    def _bgm_source(self):
        """Resample + giảm âm lượng BGM một lần cho cả chương (không copy mỗi chunk)."""
        if self._bgm_src is None:
            src = _load_bgm_source()
            src = src.set_frame_rate(self._frame_rate).set_channels(self._channels).set_sample_width(2)
            self._bgm_src = src + BGM_VOLUME_DB
        return self._bgm_src

    def _bgm_slice(self, duration_ms: int, *, is_last: bool):
        from pydub import AudioSegment

        frame_rate = self._frame_rate
        channels = self._channels
        offset_ms = self._fed_ms
        source = self._bgm_source()
        source_len = len(source)
        if source_len <= 0:
            return AudioSegment.silent(duration=duration_ms, frame_rate=frame_rate, channels=channels)
        if BGM_LOOP:
            remaining = duration_ms
            pos = offset_ms % source_len
            parts = []
            while remaining > 0:
                take = min(remaining, source_len - pos)
                parts.append(source[pos : pos + take])
                remaining -= take
                pos = 0
            bgm = parts[0]
            for part in parts[1:]:
                bgm = bgm + part
        elif offset_ms >= source_len:
            bgm = AudioSegment.silent(duration=duration_ms, frame_rate=frame_rate, channels=channels)
        else:
            bgm = source[offset_ms : offset_ms + duration_ms]
            if len(bgm) < duration_ms:
                bgm = bgm + AudioSegment.silent(
                    duration=duration_ms - len(bgm), frame_rate=frame_rate, channels=channels
                )
        if len(bgm) < duration_ms:
            bgm = bgm + AudioSegment.silent(
                duration=duration_ms - len(bgm), frame_rate=frame_rate, channels=channels
            )
        elif len(bgm) > duration_ms:
            bgm = bgm[:duration_ms]
        # Fade BGM ở đầu chương và cuối chương giống _fit_bgm_to_voice.
        if offset_ms == 0:
            bgm = bgm.fade_in(min(BGM_FADE_IN_MS, len(bgm)))
        if is_last:
            bgm = bgm.fade_out(min(BGM_FADE_OUT_MS, len(bgm)))
        return bgm

    def add_chunk(self, chunk_path: Path, index: int, gap_ms: int, is_last: bool) -> None:
        from pydub import AudioSegment

        seg = AudioSegment.from_file(str(chunk_path))
        if self._encoder is None:
            self._start_encoder(seg.frame_rate, seg.channels)
        frame_rate = self._frame_rate
        channels = self._channels
        seg = seg.set_frame_rate(frame_rate).set_channels(channels).set_sample_width(2)
        # Fade 2 đầu mỗi chunk cùng biên độ với _merge_mp3_files để mối nối không nổ.
        seg = seg.fade_in(15).fade_out(25)
        voice = seg
        if index > 0 and gap_ms and gap_ms > 0:
            gap = _room_tone_gap(gap_ms, frame_rate=frame_rate, channels=channels)
            if gap is None:
                gap = AudioSegment.silent(duration=gap_ms, frame_rate=frame_rate, channels=channels)
            gap = gap.set_frame_rate(frame_rate).set_channels(channels).set_sample_width(2)
            voice = gap + seg
        mixed = voice
        if self._prepare_bgm_state():
            try:
                bgm = self._bgm_slice(len(voice), is_last=is_last)
                mixed = voice.overlay(bgm)
                self.has_bgm = True
            except Exception as exc:
                log_message(f"Lưu ý: không trộn được nhạc nền ({exc}) — giữ file giọng đọc.")
                self.use_bgm = False
                mixed = voice
        if self.skip_loudnorm:
            # Vina-TTS đã tự chuẩn hóa từng chunk (~-16 LUFS) khi sinh audio.
            normalized = mixed.raw_data
        else:
            normalized = _loudnorm_pcm(
                mixed.raw_data,
                frame_rate=frame_rate,
                channels=channels,
            )
        self._encoder.write(normalized)
        self._fed_ms += len(voice)

    def finish(self) -> None:
        if self._encoder is None:
            raise RuntimeError("Không có chunk nào để tạo MP3")
        self._encoder.finish()

    def abort(self) -> None:
        if self._encoder is not None:
            self._encoder.abort()


def _wait_for_partial_file(partial_path: Path, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if partial_path.is_file() and partial_path.stat().st_size > 0:
                return True
        except OSError:
            pass
        time.sleep(0.05)
    return False


def _finalize_partial_mp3(partial_path: Path, output_path: Path) -> None:
    """Đưa file partial (đã đủ nội dung) thành file MP3 chính thức."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(str(partial_path), str(output_path))
        return
    except OSError:
        # Windows có thể không rename được file backend đang mở để stream.
        pass
    tmp_path = output_path.with_name(output_path.stem + ".final.tmp.mp3")
    shutil.copyfile(str(partial_path), str(tmp_path))
    os.replace(str(tmp_path), str(output_path))


class _TtsProgressTimer:
    def __init__(self, chapter_number: int, title: str) -> None:
        self.chapter_number = chapter_number
        self.title = title
        self.started_at = time.perf_counter()
        self.last_logged_at = self.started_at
        self.last_done = 0

    def report(self, done: int, total: int, *, quiet: bool = False) -> None:
        now = time.perf_counter()
        delta = max(0, done - self.last_done)
        execute_seconds = max(0.0, now - self.last_logged_at)
        total_seconds = max(0.0, now - self.started_at)
        self.last_done = done
        self.last_logged_at = now
        _log_tts_progress(
            self.chapter_number,
            self.title,
            done,
            total,
            delta=delta,
            execute_seconds=execute_seconds,
            total_seconds=total_seconds,
            quiet=quiet,
        )


def _log_tts_progress(
    chapter_number: int,
    title: str,
    done: int,
    total: int,
    *,
    delta: int | None = None,
    execute_seconds: float | None = None,
    total_seconds: float | None = None,
    quiet: bool = False,
) -> None:
    if quiet:
        return
    pct = _progress_pct(done, total)
    total_text = f"{total:,}"
    number_width = len(total_text)
    done_text = f"{done:,}".rjust(number_width)
    timing = ""
    if delta is not None and execute_seconds is not None and total_seconds is not None:
        delta_text = f"{delta:,}".rjust(number_width)
        timing = (
            f" | xử lý thêm: {delta_text} ký tự"
            f" | thời gian đoạn: {format_elapsed(execute_seconds):>9}"
            f" | tổng thời gian: {format_elapsed(total_seconds):>9}"
            f" ({format_duration(total_seconds)})"
        )
    title_text = title[:40].ljust(40)
    log_message(
        f"[TTS] Ch.{chapter_number:04d} {title_text} — "
        f"{done_text}/{total_text} ký tự ({pct:>3}%){timing}",
    )


async def _tts_single_chunk(
    text: str,
    output_path: Path,
    chunk_sem: asyncio.Semaphore,
    *,
    engine: str,
    voice: str,
    rate: str,
    on_chunk_done: Callable[[int], None] | None = None,
) -> None:
    async with chunk_sem:
        await _text_to_mp3_with_retry(text, output_path, engine=engine, voice=voice, rate=rate)
        if on_chunk_done:
            on_chunk_done(len(text))


async def _tts_chapter_content(
    ch: Chapter,
    content: str,
    output_path: Path,
    chunk_sem: asyncio.Semaphore,
    *,
    engine: str,
    voice: str,
    rate: str,
    quiet: bool = False,
) -> None:
    """TTS nội dung chương — 1 request hoặc chunk + merge."""
    content = _normalize_tts_text(content)
    if not content:
        raise ValueError("Nội dung chương rỗng sau khi chuẩn hóa")
    if engine in OFFLINE_ENGINES:
        content = _prepare_vieneu_speech(content)
        if not content:
            raise ValueError("Nội dung chương rỗng sau khi chuẩn hóa")
        chunks, gaps = _split_vieneu_chunks_with_gaps(content)
        if not chunks:
            raise ValueError("Nội dung chương rỗng sau khi chia câu")
        chars_total = sum(len(chunk) for chunk in chunks)
        start_tts_chapter(ch.id, chars_total)
        progress_timer = _TtsProgressTimer(ch.chapter_number, ch.title)

        def _on_vieneu_chunk_done(delta: int) -> None:
            done, total = increment_tts_chars_done(ch.id, delta)
            progress_timer.report(done, total, quiet=quiet)

        await _write_vieneu_chunks(
            chunks,
            output_path,
            chunk_sem,
            engine=engine,
            voice=voice,
            rate=rate,
            gaps=gaps,
            on_chunk_done=_on_vieneu_chunk_done,
        )
        return

    chars_total = len(content)
    start_tts_chapter(ch.id, chars_total)
    progress_timer = _TtsProgressTimer(ch.chapter_number, ch.title)

    def _on_chunk_done(delta: int) -> None:
        done, total = increment_tts_chars_done(ch.id, delta)
        progress_timer.report(done, total, quiet=quiet)

    if not ENABLE_TTS_CHUNK or chars_total <= TTS_CHUNK_SIZE:
        await _text_to_mp3_with_retry(content, output_path, engine=engine, voice=voice, rate=rate)
        _on_chunk_done(chars_total)
        return

    chunks = _split_text_into_chunks(content)
    if len(chunks) == 1:
        await _text_to_mp3_with_retry(content, output_path, engine=engine, voice=voice, rate=rate)
        _on_chunk_done(chars_total)
        return

    with tempfile.TemporaryDirectory(prefix="tts_chunk_", dir=_tts_temp_dir()) as tmp_dir:
        tmp = Path(tmp_dir)
        chunk_paths: list[Path] = []
        tasks = []
        for i, chunk_text in enumerate(chunks):
            chunk_path = tmp / f"chunk_{i:03d}.mp3"
            chunk_paths.append(chunk_path)
            tasks.append(
                _tts_single_chunk(
                    chunk_text,
                    chunk_path,
                    chunk_sem,
                    engine=engine,
                    voice=voice,
                    rate=rate,
                    on_chunk_done=_on_chunk_done,
                )
            )

        await asyncio.gather(*tasks)
        _merge_mp3_files(chunk_paths, output_path)


def _plan_progressive_chunks(
    content: str, engine: str
) -> tuple[list[str], list[int] | None] | None:
    """Trả danh sách chunk để TTS dần; None nếu chương chỉ 1 request."""
    content = _normalize_tts_text(content)
    if not content:
        return None
    if engine in OFFLINE_ENGINES:
        content = _prepare_vieneu_speech(content)
        if not content:
            return None
        chunks, gaps = _split_vieneu_chunks_with_gaps(content)
        if len(chunks) <= 1:
            return None
        gaps_ms = None
        if gaps and len(gaps) >= len(chunks) - 1:
            gaps_ms = [_vieneu_gap_ms(gaps[i]) for i in range(len(chunks) - 1)]
        return chunks, gaps_ms
    if not ENABLE_TTS_CHUNK or len(content) <= TTS_CHUNK_SIZE:
        return None
    chunks = _split_text_into_chunks(content)
    if len(chunks) <= 1:
        return None
    return chunks, None


async def _tts_chapter_progressive(
    ch: Chapter,
    chunks: list[str],
    gaps_ms: list[int] | None,
    partial_path: Path,
    chunk_sem: asyncio.Semaphore,
    *,
    engine: str,
    voice: str,
    rate: str,
    use_bgm: bool,
    quiet: bool = False,
) -> bool:
    """TTS từng chunk, ghi nối vào MP3 tạm (đã BGM + loudnorm) ngay khi chunk xong.

    Trả về True nếu BGM thực sự được trộn vào MP3.
    """
    chars_total = sum(len(chunk) for chunk in chunks)
    start_tts_chapter(ch.id, chars_total)
    progress_timer = _TtsProgressTimer(ch.chapter_number, ch.title)
    processed = 0
    published = False

    def _on_chunk_done(delta: int) -> None:
        done, total = increment_tts_chars_done(ch.id, delta)
        progress_timer.report(done, total, quiet=quiet)

    writer = _ProgressiveChapterWriter(
        partial_path, use_bgm=use_bgm, skip_loudnorm=(engine == "vina")
    )
    with tempfile.TemporaryDirectory(prefix="tts_chunk_", dir=_tts_temp_dir()) as tmp_dir:
        tmp = Path(tmp_dir)
        suffix = ".wav" if engine in OFFLINE_ENGINES else ".mp3"
        chunk_paths = [tmp / f"chunk_{i:03d}{suffix}" for i in range(len(chunks))]
        tasks = [
            asyncio.create_task(
                _tts_single_chunk(
                    chunk_text,
                    chunk_paths[i],
                    chunk_sem,
                    engine=engine,
                    voice=voice,
                    rate=rate,
                    on_chunk_done=_on_chunk_done,
                )
            )
            for i, chunk_text in enumerate(chunks)
        ]
        try:
            # Await theo đúng thứ tự chunk để file partial luôn đúng trình tự truyện,
            # kể cả khi TTS_CHUNK_CONCURRENCY > 1.
            for i, task in enumerate(tasks):
                await task
                gap_ms = 0
                if i > 0 and gaps_ms and i - 1 < len(gaps_ms):
                    gap_ms = gaps_ms[i - 1]
                await _run_blocking(
                    writer.add_chunk,
                    chunk_paths[i],
                    i,
                    gap_ms,
                    i == len(chunks) - 1,
                )
                processed += len(chunks[i])
                if (
                    not published
                    and processed >= max(1, chars_total) * _PARTIAL_READY_RATIO
                ):
                    ready = await _run_blocking(_wait_for_partial_file, partial_path)
                    if ready:
                        set_chapter_partial_mp3(ch.id, str(partial_path), has_bgm=writer.has_bgm)
                        published = True
                        if not quiet:
                            pct = _progress_pct(processed, chars_total)
                            log_message(
                                f"[TTS] Ch.{ch.chapter_number} — đã TTS {pct}%: "
                                f"có thể nghe sớm ({partial_path.name})"
                            )
            await _run_blocking(writer.finish)
            return writer.has_bgm
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
            except Exception:
                pass
            await _run_blocking(writer.abort)
            raise


async def _tts_chapter(
    ch: Chapter,
    output_path: Path,
    idx: int,
    total: int,
    chapter_sem: asyncio.Semaphore,
    chunk_sem: asyncio.Semaphore,
    *,
    engine: str,
    voice: str,
    rate: str,
    use_bgm: bool = False,
    quiet: bool = False,
) -> Path:
    async with chapter_sem:
        if not quiet:
            pct = _progress_pct(idx, total)
            log_message(f"  [{idx}/{total}] ({pct}%) TTS: {ch.title}")
        partial_path = _partial_path_for(output_path)
        completed = False
        try:
            clear_chapter_partial_mp3(ch.id)
            try:
                partial_path.unlink()
            except OSError:
                pass
            plan = _plan_progressive_chunks(ch.content, engine)
            if plan is not None and _ffmpeg_on_path():
                chunks, gaps_ms = plan
                has_bgm = await _tts_chapter_progressive(
                    ch,
                    chunks,
                    gaps_ms,
                    partial_path,
                    chunk_sem,
                    engine=engine,
                    voice=voice,
                    rate=rate,
                    use_bgm=use_bgm,
                    quiet=quiet,
                )
                _finalize_partial_mp3(partial_path, output_path)
                if not output_path.is_file() or output_path.stat().st_size <= 0:
                    raise RuntimeError(f"Không tạo được file MP3: {output_path}")
                update_chapter_mp3(ch.id, str(output_path), has_bgm=has_bgm)
                completed = True
                try:
                    partial_path.unlink()
                except OSError:
                    pass
                return output_path

            await _tts_chapter_content(
                ch,
                ch.content,
                output_path,
                chunk_sem,
                engine=engine,
                voice=voice,
                rate=rate,
                quiet=quiet,
            )
            mixed = False
            if use_bgm:
                mixed = _mix_background_music_or_skip(output_path, quiet=quiet)
            # Chuẩn hóa âm lượng sau BGM để mọi chương (có/không nhạc) cùng mức nghe.
            # Vina-TTS đã tự chuẩn hóa từng chunk về ~-16 LUFS nên bỏ lượt chuẩn hóa này.
            if engine != "vina":
                _apply_loudness_norm(output_path)
            if not output_path.is_file() or output_path.stat().st_size <= 0:
                raise RuntimeError(f"Không tạo được file MP3: {output_path}")
            update_chapter_mp3(ch.id, str(output_path), has_bgm=mixed)
            completed = True
            return output_path
        except Exception as exc:
            update_tts_status(ch.id, STATUS_FAILED)
            if not quiet:
                log_message(f"[TTS Lỗi] Ch.{ch.chapter_number} ({ch.title}): {exc}")
            raise
        finally:
            if not completed:
                try:
                    clear_chapter_partial_mp3(ch.id)
                except Exception:
                    pass
                try:
                    partial_path.unlink()
                except OSError:
                    pass


async def _generate_all_mp3(
    chapters: list[Chapter],
    novel_dir: Path,
    *,
    engine: str,
    voice: str,
    rate: str,
    use_bgm: bool = False,
    quiet: bool = False,
    chapter_supplier: Callable[[], list[Chapter]] | None = None,
    poll_interval: float = 2.0,
) -> tuple[list[Path], list[Chapter]]:
    """Tạo MP3 song song, có thể đổi danh sách chương ngay giữa chừng.

    Khi có ``chapter_supplier``, vòng lặp đọc lại danh sách chương của job mỗi
    ``poll_interval`` giây: chương mới được thêm vào hàng đợi, chương chưa bắt
    đầu bị bỏ khỏi hàng đợi. Chương đang chạy vẫn hoàn thành để không bỏ dở
    file MP3.
    """
    chapter_sem = asyncio.Semaphore(TTS_CONCURRENCY)
    chunk_sem = asyncio.Semaphore(TTS_CHUNK_CONCURRENCY)

    queue: list[Chapter] = list(chapters)
    running: dict[int, asyncio.Task] = {}
    running_chapters: dict[int, Chapter] = {}
    success: list[Path] = []
    failed: list[Chapter] = []
    settled: set[int] = set()
    started = 0
    total_hint = len(chapters)

    def poll_scope() -> dict[int, Chapter] | None:
        """None = giữ kế hoạch cũ (đọc lỗi); {} = job không còn chương."""
        if chapter_supplier is None:
            return None
        try:
            fresh = chapter_supplier()
        except Exception as exc:  # DB chập chờn: giữ nguyên kế hoạch hiện tại
            if not quiet:
                log_message(f"[TTS] Không đọc lại phạm vi chương: {exc}")
            return None
        return {
            ch.chapter_number: ch
            for ch in fresh
            if _mp3_needs_generation(ch.mp3_path) and chapter_has_content(ch.content)
        }

    while True:
        if chapter_supplier is not None:
            desired = poll_scope()
            if desired is not None:
                queued_numbers = {ch.chapter_number for ch in queue}
                kept = [ch for ch in queue if ch.chapter_number in desired]
                removed = [ch.chapter_number for ch in queue if ch.chapter_number not in desired]
                added = [
                    desired[number]
                    for number in sorted(desired)
                    if number not in queued_numbers
                    and number not in running
                    and number not in settled
                ]
                queue = sort_chapters_for_tts(kept + added)
                if (added or removed) and not quiet:
                    parts: list[str] = []
                    if added:
                        parts.append("thêm " + ", ".join(str(ch.chapter_number) for ch in added))
                    if removed:
                        parts.append("bỏ " + ", ".join(str(n) for n in sorted(removed)))
                    log_message(f"[TTS] Cập nhật phạm vi: {'; '.join(parts)}")

        while queue and len(running) < max(1, TTS_CONCURRENCY):
            ch = queue.pop(0)
            if ch.chapter_number in settled or ch.chapter_number in running:
                continue
            started += 1
            total_hint = max(total_hint, started + len(queue) + len(running))
            filename = f"{ch.chapter_number:04d}_{_safe_filename(ch.title)}.mp3"
            output_path = novel_dir / filename
            running[ch.chapter_number] = asyncio.create_task(
                _tts_chapter(
                    ch,
                    output_path,
                    started,
                    total_hint,
                    chapter_sem,
                    chunk_sem,
                    engine=engine,
                    voice=voice,
                    rate=rate,
                    use_bgm=use_bgm,
                    quiet=quiet,
                )
            )
            running_chapters[ch.chapter_number] = ch

        if not running:
            break

        finished_tasks, _ = await asyncio.wait(
            running.values(),
            timeout=poll_interval if chapter_supplier is not None else None,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for number, task in list(running.items()):
            if task not in finished_tasks:
                continue
            del running[number]
            ch = running_chapters.pop(number)
            settled.add(number)
            result = task.exception()
            if result is not None:
                if not quiet:
                    log_message(f"  Lỗi TTS: {ch.title} — {result}")
                failed.append(ch)
            else:
                success.append(task.result())

    return success, failed


def release_engines_if_not_kept(settings: dict | None = None) -> None:
    """Tắt engine offline khi xong việc nếu người dùng không bật "giữ engine ấm".

    Tắt = lần chạy sau nạp lại model (chậm hơn) nhưng RAM/VRAM được giải phóng ngay.
    """
    if settings is None:
        from config import load_tts_settings

        settings = load_tts_settings()
    if settings.get("keepEngineWarm"):
        return
    shutdown_all_engines()


def synthesize_clip(
    text: str,
    output_path: Path,
    *,
    engine: str,
    voice: str,
    rate: str,
    release_engine: bool = True,
) -> None:
    """Một đoạn ngắn, không nhạc nền. Dùng cho nút nghe thử trên trang cài đặt."""
    from config import load_tts_settings

    settings = load_tts_settings()
    try:
        _synthesize_clip(text, output_path, engine=engine, voice=voice, rate=rate)
    finally:
        if release_engine:
            release_engines_if_not_kept(settings)


def _synthesize_clip(
    text: str,
    output_path: Path,
    *,
    engine: str,
    voice: str,
    rate: str,
) -> None:
    normalized = _normalize_tts_text(text)
    if not normalized:
        raise ValueError("Văn bản thử giọng rỗng sau khi chuẩn hóa")
    if engine in OFFLINE_ENGINES:
        chunks, gaps = _split_vieneu_chunks_with_gaps(_prepare_vieneu_speech(normalized))

        async def _render_clip() -> None:
            # Semaphore phải tạo trong loop của asyncio.run (Python 3.8).
            await _write_vieneu_chunks(
                chunks,
                output_path,
                asyncio.Semaphore(TTS_CHUNK_CONCURRENCY),
                engine=engine,
                voice=voice,
                rate=rate,
                gaps=gaps,
            )

        asyncio.run(_render_clip())
        return
    asyncio.run(_text_to_mp3(normalized, output_path, engine=engine, voice=voice, rate=rate))


def chapter_to_mp3(text: str, output_path: Path) -> None:
    from config import load_tts_settings

    settings = load_tts_settings()
    text = _normalize_tts_text(text)
    if not text:
        raise ValueError("Nội dung chương rỗng sau khi chuẩn hóa")
    engine = str(settings["engine"])
    voice = str(settings["voice"])
    rate = str(settings["rate"])
    if engine in OFFLINE_ENGINES:
        chunks, gaps = _split_vieneu_chunks_with_gaps(_prepare_vieneu_speech(text))

        async def _render_chapter() -> None:
            # Semaphore phải tạo trong loop của asyncio.run (Python 3.8).
            await _write_vieneu_chunks(
                chunks,
                output_path,
                asyncio.Semaphore(TTS_CHUNK_CONCURRENCY),
                engine=engine,
                voice=voice,
                rate=rate,
                gaps=gaps,
            )

        asyncio.run(_render_chapter())
    else:
        asyncio.run(
            _text_to_mp3_with_retry(
                text,
                output_path,
                engine=engine,
                voice=voice,
                rate=rate,
            )
        )


def generate_mp3_for_novel(
    novel_id: int,
    novel_title: str,
    chapter_numbers: frozenset[int] | None = None,
    voice: str | None = None,
    rate: str | None = None,
    *,
    engine: str | None = None,
    quiet: bool = False,
    use_bgm: bool | None = None,
    chapter_supplier: Callable[[], list[Chapter]] | None = None,
) -> list[Path]:
    """Tạo 1 file MP3 cho mỗi chương chưa có audio hợp lệ (song song).

    ``chapter_supplier`` (job web dùng) trả về danh sách chương hiện tại của
    job; worker đọc lại định kỳ để thêm/bớt chương khi người dùng sửa phạm vi
    mà không phải dừng job.

    use_bgm=None đọc bật/tắt từ tts_settings.json. Khi bật, nhạc nền được trộn
    thẳng vào MP3 chương và chương được đánh dấu has_bgm để player không chồng thêm.
    """
    from config import load_tts_settings

    settings = load_tts_settings()
    engine = engine or str(settings["engine"])
    voice = voice or str(settings["voice"])
    rate = rate or str(settings["rate"])
    if use_bgm is None:
        use_bgm = bool(settings["bgmEnabled"])
    mix_bgm = bool(use_bgm) and _bgm_enabled() and _ffmpeg_on_path()
    if use_bgm and _bgm_enabled() and not mix_bgm and not quiet:
        log_message(
            "Lưu ý: không có ffmpeg — bỏ nhạc nền, vẫn tạo MP3 giọng đọc. "
            "Cài ffmpeg: winget install Gyan.FFmpeg"
        )
    if mix_bgm and not quiet:
        log_message(f"Nhạc nền: {BGM_PATH} ({BGM_VOLUME_DB} dB, loop={BGM_LOOP})")

    all_chapters = get_chapters_for_novel(novel_id)
    if chapter_supplier is not None:
        need_mp3 = [ch for ch in chapter_supplier() if _mp3_needs_generation(ch.mp3_path)]
    else:
        need_mp3 = get_chapters_without_mp3(novel_id)
        if chapter_numbers is not None:
            need_mp3 = [ch for ch in need_mp3 if ch.chapter_number in chapter_numbers]

    empty_skipped: list[Chapter] = []
    chapters: list[Chapter] = []
    for ch in need_mp3:
        if not chapter_has_content(ch.content):
            empty_skipped.append(ch)
            continue
        chapters.append(ch)

    chapters = sort_chapters_for_tts(chapters)

    if chapter_supplier is None:
        already_have = len(all_chapters) - len(need_mp3)
        if already_have > 0 and not quiet:
            log_message(f"Bỏ qua {already_have} chương đã có MP3 hợp lệ.")

    if not chapters:
        if not quiet:
            log_message("Không có chương nào cần tạo MP3.")
        return []

    if ENABLE_TTS_CHUNK and not _ffmpeg_on_path() and not quiet:
        log_message(
            "Lưu ý: chưa cài ffmpeg — ghép chunk MP3 bằng nối byte "
            "(vẫn nghe được, chất lượng tương đương)."
        )
    chunk_info = ""
    if ENABLE_TTS_CHUNK:
        chunk_info = f", chunk concurrency={TTS_CHUNK_CONCURRENCY}"
    if not quiet:
        if engine in OFFLINE_ENGINES:
            log_message(f"Tạo MP3 cho {len(chapters)} chương ({engine}, voice={voice}{chunk_info})...")
        else:
            log_message(
                f"Tạo MP3 cho {len(chapters)} chương "
                f"(song song, tối đa {TTS_CONCURRENCY}{chunk_info}, voice={voice}, rate={rate})..."
            )

    novel_dir = Path(MP3_OUTPUT_DIR) / _safe_filename(novel_title)
    try:
        try:
            success, failed = asyncio.run(
                _generate_all_mp3(
                    chapters,
                    novel_dir,
                    engine=engine,
                    voice=voice,
                    rate=rate,
                    use_bgm=mix_bgm,
                    quiet=quiet,
                    chapter_supplier=chapter_supplier,
                )
            )
        except KeyboardInterrupt:
            close_vieneu()
            close_zerotts()
            close_vina()
            reset_processing_tts_chapters(novel_id)
            if not quiet:
                log_message("[TTS] Đã dừng. Chạy lại để resume các chương chưa hoàn thành.")
            return []
    finally:
        release_engines_if_not_kept(settings)

    if not quiet:
        log_message(
            f"Tổng kết TTS: {len(success)} thành công, "
            f"{len(empty_skipped)} bỏ qua (rỗng), {len(failed)} lỗi"
        )
        if failed:
            log_message("Chương lỗi:")
            for ch in failed:
                log_message(f"  - [{ch.chapter_number}] {ch.title}")

    return success
