"""Lo que la app recuerda entre vlogs: el estilo de los subtítulos, la tarjeta final y el gusto de quien edita."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

import cv2
import numpy as np

FONTS = ["Segoe UI Black", "Arial Black", "Impact", "Verdana", "Comic Sans MS", "Georgia"]
SIZES = {"chico": 68, "normal": 84, "grande": 102}
POSITIONS = {"arriba": 620, "centro": 1060, "abajo": 1390}  # altura en un video de 1920
DEFAULT = {"highlight": "#ffe500", "color": "#ffffff", "font": FONTS[0], "size": "normal", "position": "abajo",
           "end_on": True, "end_text": "vlog completo en mi canal"}


def _read(file: Path, kind: type):
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, kind) else None


def _write(file: Path, data) -> None:
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, file)


class Style:
    def __init__(self, folder: Path, font: str):
        self.file = folder / "estilo.json"
        self.photo = folder / "foto.png"  # la foto de la tarjeta final, solo en esta PC
        self.fonts = FONTS if font in FONTS else [font, *FONTS]
        self.base = DEFAULT | {"font": font}

    def read(self) -> dict:
        saved = _read(self.file, dict) or {}
        return self.base | {k: v for k, v in saved.items() if k in self.base}

    def save(self, changes: dict) -> dict:
        new = self.read() | changes
        if new["font"] not in self.fonts:
            raise ValueError("Esa tipografía no está en la lista.")
        if new["size"] not in SIZES or new["position"] not in POSITIONS:
            raise ValueError("Ese tamaño o esa posición no existen.")
        if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", new[k]) for k in ("highlight", "color")):
            raise ValueError("Ese color no es válido.")
        new["end_text"] = " ".join(new["end_text"].split())
        _write(self.file, new)
        return new

    def save_photo(self, data: bytes) -> None:
        """Guarda una copia cuadrada y chica. La imagen original no se toca."""
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
        if image is None:
            raise ValueError("No pude abrir esa imagen. Probá con una JPG o PNG.")
        side = min(image.shape[:2])
        top, left = (image.shape[0] - side) // 2, (image.shape[1] - side) // 2
        image = cv2.resize(image[top:top + side, left:left + side], (480, 480), interpolation=cv2.INTER_AREA)
        tmp = self.photo.with_suffix(".tmp")
        tmp.write_bytes(cv2.imencode(".png", image)[1].tobytes())
        os.replace(tmp, self.photo)

    def remove_photo(self) -> None:
        self.photo.unlink(missing_ok=True)

    def photo_id(self) -> str:
        """Cambia cuando cambia la foto. Vacío si no hay."""
        try:
            return hashlib.sha1(self.photo.read_bytes()).hexdigest()[:12]
        except OSError:
            return ""


class Taste:
    """Momentos aprobados y descartados. Los últimos van como ejemplo en el pedido a la IA."""

    def __init__(self, folder: Path):
        self.file = folder / "gusto.json"
        self.lock = threading.Lock()
        self.new = not self.file.exists()
        self.items: list[dict] = [x for x in _read(self.file, list) or [] if isinstance(x, dict) and "id" in x]

    def mark(self, key: str, liked: bool | None, text: str = "") -> None:
        """`liked=None` borra lo anotado, por ejemplo al recuperar un descartado."""
        with self.lock:
            self.items = [x for x in self.items if x["id"] != key]
            if liked is not None and text.strip():
                self.items.append({"id": key, "ok": liked, "text": text.strip()[:400], "at": time.time()})
            self.items = self.items[-300:]
            _write(self.file, self.items)

    def forget(self) -> None:
        with self.lock:
            self.items = []
            _write(self.file, [])

    def counts(self) -> dict:
        liked = sum(bool(x["ok"]) for x in self.items)
        return {"liked": liked, "disliked": len(self.items) - liked}

    def examples(self, each: int = 3, size: int = 160) -> str:
        """Pocos y cortos, para que entren en la memoria de un modelo chico."""
        out = []
        for liked, label in ((True, "Aprobó"), (False, "Descartó")):
            texts = [x["text"] for x in self.items if x["ok"] is liked][-each:]
            out += [f"- {label}: «{t[:size]}{'…' if len(t) > size else ''}»" for t in texts]
        if not out:
            return ""
        return ("\nGUSTO DE QUIEN EDITA. Son momentos de antes, solo para orientar el puntaje. No los mezcles "
                "con el material de abajo:\n" + "\n".join(out) + "\n")
