"""Tạo một MP3 ngắn để nghe thử giọng. Gọi từ API, không trộn nhạc nền.

--fill-cache ghi sẵn câu mẫu vào worker/output/tts-samples.
Tên file phải khớp ttsSampleCacheName() trong backend.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if _reconfigure is not None:
        _reconfigure(encoding="utf-8", errors="replace")

from tts import release_engines_if_not_kept, synthesize_clip
from log_utils import log_message

# Đổi câu thì sửa cả TTS_SAVED_SAMPLE_TEXT trong tts-sample.service.ts.
CANONICAL_TEXT = "Xin chào. Đây là đoạn thử giọng đọc. Nếu bạn nghe rõ câu này, giọng đã chọn đang hoạt động."
CACHE_DIR = Path(__file__).resolve().parent / "output" / "tts-samples"
_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*]')
_EDGE_RATES = ("+50%", "+0%")


def cache_filename(engine: str, voice: str, rate: str) -> str:
    voice_part = _INVALID_FILENAME.sub("_", voice)
    if engine in ("vieneu", "zerotts", "vina"):
        return f"{engine}__{voice_part}.mp3"
    rate_part = rate.replace("+", "plus").replace("-", "minus").replace("%", "")
    return f"edge-tts__{voice_part}__{rate_part}.mp3"


def _voice_ids(const_name: str) -> list[str]:
    entity = Path(__file__).resolve().parent.parent / "backend" / "src" / "tts" / "entities" / "tts-job.entity.ts"
    source = entity.read_text(encoding="utf-8")
    alias = re.search(rf"export const {const_name}[^=]*=\s*([A-Z][A-Z0-9_]*)\s*;", source)
    if alias:
        return _voice_ids(alias.group(1))
    match = re.search(rf"export const {const_name}[^=]*=\s*\[(.*?)\];", source, re.S)
    if match:
        return re.findall(r"id:\s*'([^']+)'", match.group(1))
    raise RuntimeError(f"Không thấy {const_name} trong {entity}")


def _ready(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 100


def _write_one(engine: str, voice: str, rate: str, *, release_engine: bool = True) -> None:
    path = CACHE_DIR / cache_filename(engine, voice, rate)
    if _ready(path):
        log_message(f"có sẵn {path.name}")
        return
    tmp = path.with_name(f"{path.stem}.part.mp3")
    log_message(f"đang lưu {path.name}")
    try:
        synthesize_clip(CANONICAL_TEXT, tmp, engine=engine, voice=voice, rate=rate, release_engine=release_engine)
        if not _ready(tmp):
            raise RuntimeError(f"File rỗng: {path.name}")
        tmp.replace(path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    log_message(f"đã lưu {path.name}")


def fill_cache(engine: str | None = None) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    # Giữ engine trong suốt lượt lưu cache để không nạp lại model cho từng giọng.
    try:
        if not engine or engine == "edge-tts":
            for voice in _voice_ids("EDGE_TTS_VOICES"):
                for rate in _EDGE_RATES:
                    _write_one("edge-tts", voice, rate, release_engine=False)
        if not engine or engine == "vieneu":
            for voice in _voice_ids("VIENEU_VOICES"):
                _write_one("vieneu", voice, "+0%", release_engine=False)
        if not engine or engine == "zerotts":
            for voice in _voice_ids("ZEROTTS_VOICES"):
                _write_one("zerotts", voice, "+0%", release_engine=False)
        if not engine or engine == "vina":
            for voice in _voice_ids("VINA_VOICES"):
                _write_one("vina", voice, "+0%", release_engine=False)
    finally:
        release_engines_if_not_kept()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fill-cache", action="store_true")
    parser.add_argument("--engine")
    parser.add_argument("--voice")
    parser.add_argument("--rate")
    parser.add_argument("--text")
    parser.add_argument("--output")
    args = parser.parse_args()
    if args.fill_cache:
        fill_cache(args.engine)
        return
    if not all([args.engine, args.voice, args.rate, args.text, args.output]):
        raise SystemExit("Thiếu --engine --voice --rate --text --output")
    output = Path(args.output)
    synthesize_clip(args.text, output, engine=args.engine, voice=args.voice, rate=args.rate)
    if not output.is_file() or output.stat().st_size == 0:
        raise SystemExit("Không tạo được file âm thanh")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log_message(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
