"""Decide cómo pasar cada parte del video horizontal a vertical.

- cara:   una persona (o varias juntas). Recorte vertical completo que la sigue.
- grupo:  varias personas separadas. Recuadro más ancho sobre un fondo desenfocado.
- escena: no hay caras. Recuadro cuadrado sobre fondo desenfocado, para no perder lo que se muestra.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

MODEL = Path(__file__).parent / "models" / "face_detection_yunet_2023mar.onnx"
OUT_W, OUT_H = 1080, 1920
Rect = tuple[float, float, float, float]  # x, y, ancho, alto (de 0 a 1)
FULL: Rect = (0.0, 0.0, 1.0, 1.0)


@dataclass
class Look:
    """Lo que se vio en un cuadro analizado."""
    frame: int
    faces: list[Rect] = field(default_factory=list)
    area: Rect = FULL


@dataclass
class Shot:
    """Un tramo con el mismo encuadre. `cx` y `cy` tienen un valor por cuadro."""
    first: int
    last: int
    kind: str
    area: Rect
    cx: np.ndarray
    cy: np.ndarray
    spread: float = 0.0


def content_area(frame: np.ndarray) -> Rect:
    """Quita los bordes negros y, si hay, la franja de abajo con texto amarillo ya incrustado."""
    h, w = frame.shape[:2]
    bright = frame.max(axis=2)
    x0, x1, y0, y1 = 0.0, 1.0, 0.0, 1.0
    cols = np.where(np.percentile(bright, 98, axis=0) > 20)[0]
    rows = np.where(np.percentile(bright, 98, axis=1) > 20)[0]
    if len(cols) > w * 0.2 and cols[0] > w * 0.04 and w - 1 - cols[-1] > w * 0.04:
        x0, x1 = cols[0] / w, (cols[-1] + 1) / w
    if len(rows) > h * 0.2 and rows[0] > h * 0.04 and h - 1 - rows[-1] > h * 0.04:
        y0, y1 = rows[0] / h, (rows[-1] + 1) / h
    strip = frame[int(h * 0.9):, int(w * 0.2):int(w * 0.8)].astype(int)
    yellow = (strip[..., 2] > 215) & (strip[..., 1] > 215) & (strip[..., 0] < 90)
    if y1 == 1.0 and 0.004 < yellow.mean() < 0.3:
        y1 = 0.89
    return (x0, y0, x1 - x0, y1 - y0)


class Analyzer:
    """Mira los cuadros chicos de a uno: busca cortes de cámara y caras."""

    def __init__(self, width: int, height: int, every: int = 5):
        self.w, self.h, self.every = width, height, every
        self.detector = cv2.FaceDetectorYN.create(str(MODEL), "", (width, height), 0.7, 0.3, 50)
        self.looks: list[Look] = []
        self.cuts: list[int] = [0]
        self.count = 0
        self._previous: np.ndarray | None = None

    def add(self, frame: np.ndarray, new_range: bool = False) -> None:
        i = self.count
        small = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
        cut = False
        if self._previous is not None:
            diff = float(np.abs(small - self._previous).mean())
            cut = diff > 28 and i - self.cuts[-1] > 5
        self._previous = small
        if cut:
            self.cuts.append(i)
        if cut or new_range or i % self.every == 0:
            _, found = self.detector.detect(frame)
            faces = []
            for f in found if found is not None else []:
                x, y, w, h = (float(v) for v in f[:4])
                faces.append((x / self.w, y / self.h, w / self.w, h / self.h))
            big = max((f[2] * f[3] for f in faces), default=0)
            # Descarta a la gente chiquita del fondo
            faces = [f for f in faces if f[2] * f[3] >= 0.2 * big and f[3] > 0.06]
            self.looks.append(Look(i, faces, content_area(frame)))
        self.count += 1

    def shots(self, fps: float, aspect: float) -> list[Shot]:
        out: list[Shot] = []
        for a, b in zip(self.cuts, self.cuts[1:] + [self.count]):
            looks = [x for x in self.looks if a <= x.frame < b]
            if b > a:
                out += _split(a, b, looks or [Look(a)], fps, aspect)
        return out


def _span(faces: list[Rect]) -> tuple[float, float]:
    return min(f[0] for f in faces), max(f[0] + f[2] for f in faces)


def _split(a: int, b: int, looks: list[Look], fps: float, aspect: float) -> list[Shot]:
    area = tuple(float(np.median([x.area[k] for x in looks])) for k in range(4))
    if sum(x.area[3] == 0.89 for x in looks) >= max(1, len(looks) * 0.15):
        area = (area[0], area[1], area[2], min(area[3], 0.89))
    crop = min(1.0, (area[3] / aspect) * OUT_W / OUT_H)  # ancho del recorte vertical

    kinds = []
    for look in looks:
        if not look.faces:
            kinds.append(0)
        else:
            left, right = _span(look.faces)
            kinds.append(1 if right - left <= crop * 0.98 or len(look.faces) == 1 else 2)
    # Suaviza: manda lo que se ve la mayor parte de unos 2 segundos alrededor
    step = np.median(np.diff([x.frame for x in looks])) if len(looks) > 1 else 5
    half = max(1, int(fps / max(step, 1)))
    smooth = []
    for i in range(len(kinds)):
        near = kinds[max(0, i - half):i + half + 1]
        share = [near.count(k) / len(near) for k in range(3)]
        smooth.append(2 if share[2] > 0.4 else 1 if share[1] + share[2] > 0.3 else 0)
    runs: list[list[int]] = []
    for i, k in enumerate(smooth):
        if runs and runs[-1][2] == k:
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1, k])
    # Une los tramos de menos de 1,5 s con el vecino para que el encuadre no salte
    i = 0
    while len(runs) > 1 and i < len(runs):
        first, last, _ = runs[i]
        end = looks[last].frame if last < len(looks) else b
        if end - looks[first].frame < 1.5 * fps:
            if i:
                runs[i - 1][1] = last
            else:
                runs[1][0] = first
            runs.pop(i)
            merged: list[list[int]] = []
            for r in runs:
                if merged and merged[-1][2] == r[2]:
                    merged[-1][1] = r[1]
                else:
                    merged.append(r)
            runs, i = merged, 0
        else:
            i += 1

    out = []
    for n, (first, last, kind) in enumerate(runs):
        fa = a if n == 0 else looks[first].frame
        fb = b if n == len(runs) - 1 else looks[last].frame
        out.append(_track(fa, fb, looks[first:last], ("escena", "cara", "grupo")[kind], area, crop, fps))
    return out


def _track(a: int, b: int, looks: list[Look], kind: str, area: Rect, crop: float, fps: float) -> Shot:
    frames = np.arange(a, b)
    at, xs, ys, spans = [], [], [], []
    previous = None
    for look in looks:
        if not look.faces:
            continue
        left, right = _span(look.faces)
        spans.append(right - left)
        if kind == "grupo" or right - left <= crop * 0.98:
            x = (left + right) / 2
        else:  # no entran todos: sigue a la misma persona, o a la más grande
            middle = [f[0] + f[2] / 2 for f in look.faces]
            sizes = [f[2] * f[3] for f in look.faces]
            x = (min(middle, key=lambda m: abs(m - previous)) if previous is not None
                 else middle[int(np.argmax(sizes))])
        previous = x
        at.append(look.frame)
        xs.append(x)
        ys.append(float(np.mean([f[1] + f[3] / 2 for f in look.faces])))
    if kind == "escena" or not at:
        cx = np.full(len(frames), area[0] + area[2] / 2)
        cy = np.full(len(frames), area[1] + area[3] / 2)
    else:
        cx = _smooth(np.interp(frames, at, xs), fps)
        cy = _smooth(np.interp(frames, at, ys), fps)
    return Shot(a, b, kind, area, cx, cy, float(np.percentile(spans, 85)) if spans else 0.0)


def _smooth(values: np.ndarray, fps: float) -> np.ndarray:
    """Movimiento de cámara suave: promedio con forma de campana de ~1 segundo."""
    sigma = max(1.0, fps * 0.35)
    reach = int(sigma * 3)
    kernel = np.exp(-0.5 * (np.arange(-reach, reach + 1) / sigma) ** 2)
    return np.convolve(np.pad(values, reach, mode="edge"), kernel / kernel.sum(), mode="valid")


def _cut(frame: np.ndarray, area: Rect, cx: float, cy: float, ratio: float, zoom: float,
         size: tuple[int, int]) -> np.ndarray:
    """Recorta con la proporción pedida, sin salirse del área útil."""
    h, w = frame.shape[:2]
    ax, ay, aw, ah = area[0] * w, area[1] * h, area[2] * w, area[3] * h
    ch = min(ah, aw / ratio) / zoom
    cw = ch * ratio
    x = min(max(cx * w - cw / 2, ax), ax + aw - cw)
    y = min(max(cy * h - ch * 0.42, ay), ay + ah - ch)
    scale = size[0] / cw
    move = np.float32([[scale, 0, -x * scale], [0, scale, -y * scale]])
    return cv2.warpAffine(frame, move, size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def compose(frame: np.ndarray, shot: Shot, index: int, zoom: float) -> np.ndarray:
    """Arma el cuadro vertical de 1080x1920."""
    k = min(max(index - shot.first, 0), len(shot.cx) - 1)
    cx, cy = float(shot.cx[k]), float(shot.cy[k])
    h, w = frame.shape[:2]
    area_ratio = (shot.area[2] * w) / (shot.area[3] * h)
    if shot.kind == "cara" or area_ratio <= 0.75:
        return _cut(frame, shot.area, cx, cy, OUT_W / OUT_H, zoom, (OUT_W, OUT_H))
    ratio = 1.0
    if shot.kind == "grupo":
        needed = shot.spread * 1.15 * w / (shot.area[3] * h)
        ratio = min(max(1.0, needed), area_ratio)
    ratio = min(ratio, area_ratio)
    back = _cut(cv2.resize(frame, (w // 8, h // 8), interpolation=cv2.INTER_AREA), shot.area, cx, cy,
                OUT_W / OUT_H, 1.0, (OUT_W // 8, OUT_H // 8))
    back = cv2.GaussianBlur(back, (0, 0), 7)
    out = cv2.convertScaleAbs(cv2.resize(back, (OUT_W, OUT_H), interpolation=cv2.INTER_LINEAR), alpha=0.55)
    inner_h = int(OUT_W / ratio) // 2 * 2
    top = (OUT_H - inner_h) // 2
    out[top:top + inner_h] = _cut(frame, shot.area, cx, cy, OUT_W / inner_h, 1.0 + (zoom - 1.0) * 0.4,
                                  (OUT_W, inner_h))
    return out
