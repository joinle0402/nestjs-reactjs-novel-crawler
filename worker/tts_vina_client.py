"""Client Vina-TTS: engine sống trong process dùng chung (xem engine_client.py).

Process engine giữ cấu hình binary/model và dùng lại giữa các job TTS, lần nghe
thử và crawl. close_vina() chỉ ngắt các kết nối đang chờ, không tắt engine.
"""

from __future__ import annotations

from pathlib import Path

from engine_client import EngineClient, engine_python, shutdown_engine

_client = EngineClient("vina")


def vina_python() -> Path:
    return engine_python("vina")


def synthesize_vina(text: str, output_path: Path, voice: str) -> None:
    _client.synthesize(text, output_path, voice)


def list_vina_voices() -> list:
    return _client.list_voices()


def close_vina() -> None:
    """Ngắt kết nối đang chờ (dừng job); engine vẫn ấm cho lần chạy sau."""
    _client.close()


def shutdown_vina() -> None:
    """Tắt hẳn process engine, giải phóng process wrapper."""
    shutdown_engine("vina")
