"""Transcripción local con faster-whisper, con el tiempo de cada palabra.

Usa la placa de video si puede; si falla, sigue con el procesador (más lento).
La app lo corre como un programa aparte: al terminar, devuelve toda la memoria que usó.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class Word:
    start: float
    end: float
    text: str
    p: float = 1.0  # qué tan segura está la IA de haber escuchado bien (0 a 1)


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word]

    def to_dict(self) -> dict:
        return asdict(self)


# Ayuda a reconocer el habla rioplatense. Se edita desde la pantalla de inicio, por ejemplo con nombres.
VOCABULARY = ("che, boludo, boluda, pelotudo, re, posta, tipo, trola, trolo, chapar, chapó, esguincé, egresados, "
              "seño, profe, sabés, tenés, mirá, vení, dale, pibe, mina, quilombo, bardo, laburo, joda, birra")


def add_cuda_dlls() -> None:
    """En Windows las DLL de CUDA vienen dentro del entorno de Python: hay que decirle dónde están."""
    if sys.platform != "win32":
        return
    base = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for folder in base.glob("*/bin"):
        os.add_dll_directory(str(folder))
        os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"


def extract_audio(video: Path, wav: Path, ffmpeg: str = "ffmpeg") -> None:
    """Saca el audio en mono a 16 kHz, que es lo que usa Whisper, y empareja el volumen para que se
    entiendan las voces bajas. No toca el video original."""
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-i", str(video), "-map", "0:a:0", "-vn",
         "-af", "highpass=f=80,dynaudnorm=f=250:g=15:m=8", "-ac", "1", "-ar", "16000", str(wav)],
        check=True,
    )


def read_wav(wav: Path) -> np.ndarray:
    """Lee un WAV mono de 16 bits como números entre -1 y 1."""
    with wave.open(str(wav), "rb") as fh:
        raw = fh.readframes(fh.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


MIN_GAP = 2.0  # segundos sin texto a partir de los que vale la pena volver a escuchar
# Lo que Whisper suele inventar cuando hay música o ruido
INVENTED = re.compile(r"amara\.org|subt[ií]tul|suscr[ií]b|gracias por ver", re.I)


def find_gaps(spans: list[tuple[float, float]], duration: float) -> list[tuple[float, float]]:
    """Partes largas sin ninguna frase, incluidos el comienzo y el final."""
    out, at = [], 0.0
    for start, end in [*sorted(spans), (duration, duration)]:
        if start - at >= MIN_GAP:
            out.append((at, start))
        at = max(at, end)
    return out


def inside(words: list[Word], gap: tuple[float, float]) -> list[Word]:
    """Solo las palabras que caen en el hueco, sin pisar las frases de al lado."""
    a, b = gap
    kept = [w for w in words if a + 0.05 < (w.start + w.end) / 2 < b - 0.05]
    return [Word(max(w.start, a), min(w.end, b), w.text, w.p) for w in kept]


def _listen(whisper, audio: np.ndarray, gap: tuple[float, float], language: str | None, vocabulary: str) -> list[Segment]:
    """Whisper a veces se saltea diálogo en el borde de sus bloques de 30 segundos. Escuchado aparte, aparece."""
    begin = max(0.0, gap[0] - 0.5)
    piece = audio[int(begin * 16000):int((gap[1] + 0.5) * 16000)]
    found, _info = whisper.transcribe(
        piece, language=language, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False, hotwords=vocabulary[:600] or None,
    )
    out: list[Segment] = []
    for s in found:
        if s.avg_logprob < -0.9 or s.no_speech_prob > 0.6 or s.compression_ratio > 2.4 or INVENTED.search(s.text):
            continue  # ruido o música: mejor sin texto que con uno inventado
        out += phrases(inside([Word(round(begin + w.start, 3), round(begin + w.end, 3), w.word.strip(), round(w.probability, 2))
                               for w in (s.words or []) if w.word.strip()], gap))
    return [s for s in out if sum(w.p for w in s.words) / len(s.words) >= 0.35]


def _run(wav: Path, model: str, device: str, compute: str, language: str | None, vocabulary: str,
         on_progress: Callable[[float], None], gaps: list[tuple[float, float]] | None = None) -> list[Segment]:
    from faster_whisper import WhisperModel

    whisper = WhisperModel(model, device=device, compute_type=compute)
    audio = read_wav(wav)
    if gaps is not None:  # solo los huecos de un vlog ya transcripto
        extra: list[Segment] = []
        for n, gap in enumerate(gaps):
            on_progress(n / len(gaps))
            extra += _listen(whisper, audio, gap, language, vocabulary)
        return extra
    found, _info = whisper.transcribe(
        audio, language=language, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False, hotwords=vocabulary[:600] or None,
    )
    out: list[Segment] = []
    for s in found:  # se va calculando a medida que se recorre
        # Cada bloque por separado: ahí Whisper ya notó un cambio de frase, aunque no ponga el punto
        out += phrases([Word(round(w.start, 3), round(w.end, 3), w.word.strip(), round(w.probability, 2))
                        for w in (s.words or []) if w.word.strip()])
        on_progress(min(0.95, s.end * 16000 / max(1, len(audio))))
    for gap in find_gaps([(s.start, s.end) for s in out], len(audio) / 16000):
        out += _listen(whisper, audio, gap, language, vocabulary)
    return sorted(out, key=lambda s: s.start)


def phrases(words: list[Word]) -> list[Segment]:
    """Arma frases cortas: corta en puntos, pausas, comas (si ya es larga) o a las 14 palabras."""
    groups: list[list[Word]] = []
    for word in words:
        cur = groups[-1] if groups else None
        if (cur is None or cur[-1].text.endswith((".", "?", "!")) or word.start - cur[-1].end > 0.45
                or (len(cur) >= 6 and cur[-1].text.endswith(",")) or len(cur) >= 14):
            groups.append([word])
        else:
            cur.append(word)
    return [Segment(g[0].start, g[-1].end, " ".join(w.text for w in g), g) for g in groups]


def transcribe(wav: Path, model: str = "large-v3-turbo", language: str | None = "es",
               vocabulary: str = VOCABULARY,
               on_progress: Callable[[float], None] = lambda _: None,
               gaps: list[tuple[float, float]] | None = None) -> list[Segment]:
    add_cuda_dlls()
    try:
        return _run(wav, model, "cuda", "int8", language, vocabulary, on_progress, gaps)
    except (RuntimeError, OSError) as exc:
        log.warning("No pude usar la placa de video (%s). Sigo con el procesador.", exc)
        return _run(wav, model, "cpu", "int8", language, vocabulary, on_progress, gaps)


def transcribe_apart(wav: Path, model: str, vocabulary: str,
                     on_progress: Callable[[float], None] = lambda _: None,
                     gaps: list[tuple[float, float]] | None = None) -> list[dict]:
    """Igual que `transcribe`, pero en otro proceso. Con `gaps`, escucha solo esas partes."""
    out = wav.with_suffix(".json")
    out.unlink(missing_ok=True)
    proc = subprocess.Popen([sys.executable, "-m", "app.transcribe", str(wav), str(out), model, vocabulary, json.dumps(gaps)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", cwd=Path(__file__).resolve().parent.parent,
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    problems: list[str] = []
    for line in proc.stdout:
        if line.startswith("AVANCE "):
            on_progress(float(line.split()[1]))
        else:
            problems.append(line)
    if proc.wait() or not out.exists():
        raise RuntimeError(f"No pude transcribir el audio: {''.join(problems)[-300:]}")
    found = json.loads(out.read_text(encoding="utf-8"))
    out.unlink()
    return found


if __name__ == "__main__":
    _wav, _out, _model, _vocabulary, _gaps = [*sys.argv[1:6], "null"][:5]  # sin huecos: todo el vlog
    _found = transcribe(Path(_wav), _model, vocabulary=_vocabulary, gaps=json.loads(_gaps),
                        on_progress=lambda p: print(f"AVANCE {p:.3f}", flush=True))
    Path(_out).write_text(json.dumps([s.to_dict() for s in _found], ensure_ascii=False), encoding="utf-8")
    sys.stdout.flush()
    os._exit(0)  # evita un cuelgue conocido de CUDA al cerrar en Windows
