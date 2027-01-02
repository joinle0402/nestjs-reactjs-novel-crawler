"""Engine Vina-TTS micro (binary Rust) cho broker TTS.

Vina-TTS không phải package Python mà là binary Rust cài ngoài project
(`vina-tts.exe`). Process engine chỉ là wrapper stdlib gọi `vina-tts speak` /
`clone`; model 96 MB nạp rất nhanh (~0.01s) nên không cần giữ model trong RAM.

Contract với `tts_engine_server.py`: load_engine(), list_voices(engine),
synthesize(engine, request).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

DEFAULT_VOICE = "Hải Đăng"
# 4 thread nhanh hơn default (8 thread) trên CPU laptop vì đỡ throttle AVX2/VNNI.
# Đặt VINA_TTS_THREADS=0 để quay lại để binary tự chọn.
DEFAULT_THREADS = 4
BUILTIN_VOICES = (
    "Adam bựa",
    "Trúc Ly",
    "Thiện Minh",
    "Mai Anh",
    "Hải Đăng",
    "Thùy Dung",
    "Thiền Tâm Đức",
    "Ngọc Huyền",
    "Quang Sơn",
    "Ngọc Trân",
    "Minh Đức",
    "Phạm Tuyên",
    "Thái Sơn",
    "Xuân Vĩnh",
    "Thanh Bình",
    "Ngọc Linh",
    "Đoan Trang",
    "Thục Đoan",
    "Minh Triết",
    "Mỹ Duyên",
    "Quỳnh Anh",
    "Đức Trí",
    "Kim Thanh",
    "Adam",
    "Quốc Tuấn",
)
REF_VOICES_DIR = Path(__file__).resolve().parent / "ref_voices"
MODEL_FILES = ("speech.vina", "clone.vina")
SPEAK_TIMEOUT_SEC = 900
CLONE_TIMEOUT_SEC = 600
PULL_TIMEOUT_SEC = 1800

_INSTALL_HINT = (
    "Chưa cài vina-tts. Chạy trong PowerShell: "
    "irm https://raw.githubusercontent.com/musknguyen-dev/vina-tts/main/install.ps1 | iex"
)


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _vina_binary() -> Path:
    override = os.environ.get("VINA_TTS_BIN", "").strip()
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return path
        raise RuntimeError(f"VINA_TTS_BIN không tồn tại: {override}")

    candidates = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "Programs" / "vina-tts" / "vina-tts.exe")
    which = shutil.which("vina-tts")
    if which:
        candidates.append(Path(which))
    exe = "vina-tts.exe" if sys.platform == "win32" else "vina-tts"
    candidates.append(Path.home() / ".cargo" / "bin" / exe)
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError(_INSTALL_HINT)


def _vina_home() -> Path:
    override = os.environ.get("VINA_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".vina-tts"


def _thread_args() -> list[str]:
    raw = os.environ.get("VINA_TTS_THREADS", "").strip()
    if not raw:
        return ["--threads", str(DEFAULT_THREADS)]
    try:
        threads = int(raw)
    except ValueError:
        return ["--threads", str(DEFAULT_THREADS)]
    return ["--threads", str(threads)] if threads > 0 else []


def _slug(name: str) -> str:
    """Giống `voices::slug` của vina-tts: 'Hoài My (Clone)' -> 'hoai-my-clone'."""
    lowered = name.lower().replace("đ", "d")
    out = ""
    for char in unicodedata.normalize("NFD", lowered):
        if char.isalnum():
            out += char
        elif not unicodedata.combining(char) and out and not out.endswith("-"):
            out += "-"
    return out.rstrip("-")


def _run_vina(binary: Path, args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run([str(binary), *args], **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"vina-tts quá thời gian chờ ({timeout}s): {' '.join(args[:2])}") from exc
    except OSError as exc:
        raise RuntimeError(f"không chạy được vina-tts ({binary}): {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        if len(detail) > 600:
            detail = detail[-600:]
        raise RuntimeError(
            f"vina-tts {' '.join(args[:2])} lỗi (code={proc.returncode}): "
            f"{detail or 'không có thông báo'}"
        )
    return proc


def _ensure_model(binary: Path, home: Path) -> None:
    if all((home / name).is_file() for name in MODEL_FILES):
        return
    _log("đang tải model vina-tts-micro (~130 MB) lần đầu...")
    _run_vina(binary, ["pull"], timeout=PULL_TIMEOUT_SEC)


def _ref_voice_specs() -> list[tuple[str, Path]]:
    """(tên giọng, file mẫu) theo cùng quy ước với VieNeu trong tts_vieneu.py."""
    if not REF_VOICES_DIR.is_dir():
        return []
    specs: list[tuple[str, Path]] = []
    hoaimy_ref = REF_VOICES_DIR / "hoaimy.wav"
    if not hoaimy_ref.is_file():
        hoaimy_ref = REF_VOICES_DIR / "hoaimy.mp3"
    if hoaimy_ref.is_file():
        specs.append(("Hoài My (Clone)", hoaimy_ref))
    for ref_file in sorted(REF_VOICES_DIR.glob("*")):
        if ref_file.suffix.lower() not in (".wav", ".mp3"):
            continue
        if ref_file.stem.lower() == "hoaimy":
            continue
        specs.append((f"{ref_file.stem} (Clone)", ref_file))
    return specs


def _ensure_custom_voices(binary: Path, home: Path) -> None:
    for name, ref_file in _ref_voice_specs():
        target = home / "voices" / f"{_slug(name)}.json"
        try:
            if target.is_file() and target.stat().st_mtime >= ref_file.stat().st_mtime:
                _log(f"đã có giọng clone: {name} ({ref_file.name})")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            _log(f"đang tạo giọng clone: {name} ({ref_file.name})...")
            proc = _run_vina(
                binary,
                ["clone", *_thread_args(), name, str(ref_file), "--no-denoise"],
                timeout=CLONE_TIMEOUT_SEC,
            )
            output = "\n".join(part.strip() for part in (proc.stdout, proc.stderr) if part.strip())
            if output:
                _log(output)
            if not target.is_file():
                raise RuntimeError("không tạo được file giọng clone")
            _log(f"đã nạp giọng clone: {name}")
        except Exception as exc:
            _log(f"lỗi nạp giọng clone {name}: {exc}")


def load_engine():
    binary = _vina_binary()
    home = _vina_home()
    proc = _run_vina(binary, ["--version"], timeout=30)
    version = (proc.stdout or proc.stderr or "vina-tts").strip()
    _log(f"{version}; binary={binary}; home={home}")
    _ensure_model(binary, home)
    _ensure_custom_voices(binary, home)
    return {"binary": binary, "home": home, "version": version}


def _wav_to_mp3(wav_path: Path, output_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("Vina-TTS cần ffmpeg để xuất MP3. Cài: winget install Gyan.FFmpeg")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(wav_path),
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(output_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 or not output_path.is_file() or output_path.stat().st_size <= 0:
        tail = (result.stderr or result.stdout or "").strip()[-500:]
        raise RuntimeError(f"ffmpeg không xuất được MP3: {tail}")


def list_voices(engine) -> list:
    names: list[str] = []
    for name, _ref in _ref_voice_specs():
        if name not in names:
            names.append(name)
    for name in BUILTIN_VOICES:
        if name not in names:
            names.append(name)
    return names


def synthesize(engine, request: dict) -> None:
    text = str(request.get("text") or "").strip()
    voice = str(request.get("voice") or "").strip()
    output = str(request.get("output") or "").strip()
    if not text:
        raise ValueError("Nội dung rỗng")
    if not voice:
        raise ValueError("Thiếu giọng Vina-TTS")
    if voice.startswith("vi-VN-"):
        raise ValueError(
            f"Giọng {voice} thuộc edge-tts. Chọn giọng Vina-TTS (ví dụ Hải Đăng) trong Cài đặt TTS."
        )
    if not output:
        raise ValueError("Thiếu đường dẫn MP3")

    binary = Path(engine["binary"])
    output_path = Path(output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Chunk trung gian có thể là WAV: bỏ 1 lần encode MP3 rồi decode lại ở tts.py.
    wav_only = output_path.suffix.lower() == ".wav"
    wav_path = output_path if wav_only else output_path.with_suffix(".vina.wav")
    text_path = output_path.with_suffix(".vina.txt")
    success = False
    try:
        text_path.write_text(text, encoding="utf-8")
        _run_vina(
            binary,
            [
                "speak",
                *_thread_args(),
                "-f",
                str(text_path),
                "-v",
                voice,
                "-o",
                str(wav_path),
            ],
            timeout=SPEAK_TIMEOUT_SEC,
        )
        if not wav_path.is_file() or wav_path.stat().st_size <= 44:
            raise RuntimeError("vina-tts không tạo được file WAV")
        if not wav_only:
            _wav_to_mp3(wav_path, output_path)
        success = True
    finally:
        cleanup = [text_path]
        if not (wav_only and success):
            cleanup.append(wav_path)
        for path in cleanup:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
