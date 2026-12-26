"""Transcripción local con faster-whisper, con el tiempo de cada palabra.

Usa la placa de video si puede; si falla, sigue con el procesador (más lento).
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import wave
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word]

    def to_dict(self) -> dict:
        return asdict(self)


def add_cuda_dlls() -> None:
    """En Windows las DLL de CUDA vienen dentro del entorno de Python: hay que decirle dónde están."""
    if sys.platform != "win32":
        return
    base = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for folder in base.glob("*/bin"):
        os.add_dll_directory(str(folder))
        os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"


def extract_audio(video: Path, wav: Path, ffmpeg: str = "ffmpeg") -> None:
    """Saca el audio en mono a 16 kHz, que es lo que usa Whisper. No toca el video original."""
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-i", str(video), "-map", "0:a:0", "-vn",
         "-ac", "1", "-ar", "16000", str(wav)],
        check=True,
    )


def read_wav(wav: Path) -> np.ndarray:
    """Lee un WAV mono de 16 bits como números entre -1 y 1."""
    with wave.open(str(wav), "rb") as fh:
        raw = fh.readframes(fh.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _run(wav: Path, model: str, device: str, compute: str, language: str | None) -> list[Segment]:
    from faster_whisper import WhisperModel

    whisper = WhisperModel(model, device=device, compute_type=compute)
    found, _info = whisper.transcribe(
        read_wav(wav), language=language, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False,
    )
    return [
        Segment(s.start, s.end, s.text.strip(),
                [Word(w.start, w.end, w.word.strip()) for w in (s.words or [])])
        for s in found
    ]


def transcribe(wav: Path, model: str = "large-v3-turbo", language: str | None = "es") -> list[Segment]:
    add_cuda_dlls()
    try:
        return _run(wav, model, "cuda", "int8", language)
    except (RuntimeError, OSError) as exc:
        log.warning("No pude usar la placa de video (%s). Sigo con el procesador.", exc)
        return _run(wav, model, "cpu", "int8", language)
