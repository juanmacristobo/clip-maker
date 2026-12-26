"""Configuración: lee .env (opcional) y define rutas y valores por defecto."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
MAX_CLIP = 40.0  # segundos
MIN_CLIP = 5.0


@dataclass
class Settings:
    port: int
    data_dir: Path
    vlogs_dir: Path
    output_dir: Path
    whisper_model: str
    ollama_url: str
    ollama_model: str
    claude_path: str
    font: str


def _folder(var: str, preferred: str, fallback: Path) -> Path:
    value = os.environ.get(var, "").strip()
    if value:
        return Path(value)
    return Path(preferred) if Path(preferred).is_dir() else fallback


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    env = lambda key, default: os.environ.get(key, "").strip() or default  # noqa: E731
    videos = Path.home() / "Videos"
    return Settings(
        port=int(env("PORT", "8010")),
        data_dir=Path(env("DATA_DIR", str(ROOT / "data"))),
        vlogs_dir=_folder("VLOGS_FOLDER", r"D:\videitos\vlogs mios\editados", videos),
        output_dir=_folder("OUTPUT_FOLDER", r"D:\videitos\clips\editados", videos / "Clips"),
        whisper_model=env("WHISPER_MODEL", "large-v3-turbo"),
        ollama_url=env("OLLAMA_URL", "http://127.0.0.1:11434"),
        ollama_model=env("OLLAMA_MODEL", "qwen3:8b"),
        claude_path=env("CLAUDE_PATH", "claude"),
        font=env("SUBTITLE_FONT", "Segoe UI Black"),
    )
