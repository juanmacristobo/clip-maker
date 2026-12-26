"""Baja un vlog de YouTube a partir del link."""
from __future__ import annotations

from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse


def video_id(url: str) -> str | None:
    """Devuelve el id del video, o None si no es un link de YouTube."""
    parts = urlparse(url.strip() if "://" in url else f"https://{url.strip()}")
    host = (parts.hostname or "").removeprefix("www.").removeprefix("m.")
    path = [p for p in parts.path.split("/") if p]
    found = None
    if host == "youtu.be" and path:
        found = path[0]
    elif host == "youtube.com":
        if parts.path == "/watch":
            found = parse_qs(parts.query).get("v", [None])[0]
        elif len(path) == 2 and path[0] in ("live", "embed", "shorts"):
            found = path[1]
    ok = found and len(found) == 11 and all(c.isalnum() or c in "-_" for c in found)
    return found if ok else None


def download(url: str, folder: Path, on_progress: Callable[[float], None]) -> tuple[Path, str]:
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    vid = video_id(url)
    if not vid:
        raise RuntimeError("Ese link no parece de un video de YouTube.")

    def hook(d: dict) -> None:
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] == "downloading" and total:
            on_progress(min(0.99, d.get("downloaded_bytes", 0) / total))

    options = {
        "format": "bv*[height<=2160]+ba/b", "merge_output_format": "mkv", "noplaylist": True,
        "outtmpl": str(folder / "vlog.%(ext)s"), "progress_hooks": [hook], "quiet": True, "noprogress": True,
        "js_runtimes": {"node": {}, "deno": {}},
    }
    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
    except DownloadError as exc:
        raise RuntimeError("No pude bajar el video. Si es privado, ponelo como «no listado» o usá el archivo. "
                           f"Detalle: {str(exc)[-200:]}") from exc
    files = [p for p in folder.glob("vlog.*") if p.suffix in (".mkv", ".mp4", ".webm")]
    if not files:
        raise RuntimeError("La descarga terminó pero no encuentro el archivo.")
    return files[0], info.get("title") or "Vlog de YouTube"
