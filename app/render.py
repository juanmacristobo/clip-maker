"""Genera el short: corta silencios, encuadra en vertical, hace zooms, pone subtítulos y título."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from fractions import Fraction
from pathlib import Path
from typing import Callable, Iterator

import cv2
import numpy as np

from app import mute
from app.config import MAX_CLIP
from app.reframe import OUT_H, OUT_W, Analyzer, compose
from app.subtitles import build_ass

RATE = 48000
END_CARD = 2.0  # segundos


def probe(video: Path) -> dict:
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)],
        capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        raise RuntimeError("No pude leer el video. ¿Está completo y es un archivo de video?")
    data = json.loads(done.stdout)
    video_stream = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if not video_stream:
        raise RuntimeError("El archivo no tiene video.")
    if not any(s["codec_type"] == "audio" for s in data["streams"]):
        raise RuntimeError("El video no tiene audio, así que no hay nada para transcribir.")
    w, h = video_stream["width"], video_stream["height"]
    turn = next((s.get("rotation", 0) for s in video_stream.get("side_data_list", []) if "rotation" in s), 0)
    if abs(int(turn)) % 180 == 90:
        w, h = h, w
    fps = float(Fraction(video_stream.get("avg_frame_rate") or "25/1")) if video_stream.get("avg_frame_rate") != "0/0" else 25.0
    while fps > 31:
        fps /= 2
    return {"width": w, "height": h, "fps": round(max(fps, 23.976), 3), "duration": float(data["format"]["duration"])}


def make_proxy(video: Path, out: Path, duration: float = 0, on_progress: Callable[[float], None] = lambda _: None) -> None:
    """Copia liviana de 720p para verla en el navegador. Prueba primero todo en la placa de video."""
    part = out.with_name("proxy.part.mp4")
    gpu = ["-c:v", "h264_nvenc", "-cq", "28", "-g", "50"]
    cpu = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "50"]
    for before, scale, codec in (
            (["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"], "scale_cuda=-2:720:format=yuv420p", gpu),
            (["-hwaccel", "auto"], "scale=-2:720,format=yuv420p", gpu),
            ([], "scale=-2:720,format=yuv420p", cpu)):
        proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", *before, "-i", str(video), "-map", "0:v:0", "-map", "0:a:0",
             "-vf", scale, *codec, "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart",
             "-progress", "pipe:1", "-nostats", str(part)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        problems: list[str] = []
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if key == "out_time_us" and value.isdigit() and duration:
                on_progress(min(1.0, int(value) / 1e6 / duration))
            elif not value:
                problems.append(line.strip())
        if proc.wait() == 0:
            os.replace(part, out)
            return
    raise RuntimeError(f"No pude preparar la vista previa: {' '.join(problems)[-300:]}")


def load_audio(video: Path, start: float, length: float) -> np.ndarray:
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-i", str(video), "-t", f"{length:.3f}",
         "-map", "0:a:0", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True)
    if done.returncode:
        raise RuntimeError(f"No pude leer el audio: {done.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(done.stdout, np.float32).reshape(-1, 2)


def quiet_parts(audio: np.ndarray, words: list[dict], min_length: float = 0.7, pad: float = 0.15) -> list[tuple[float, float]]:
    """Silencios de verdad: sin palabras Y con volumen muy por debajo de lo normal del clip."""
    hop = RATE // 20
    n = len(audio) // hop
    if not n:
        return []
    level = np.sqrt((audio[:n * hop].mean(axis=1).reshape(n, hop) ** 2).mean(axis=1)) + 1e-9
    limit = max(np.percentile(level, 80) * 0.08, 10 ** (-50 / 20))
    quiet = level < limit
    for word in words:
        quiet[max(0, int(word["start"] * 20) - 1):int(word["end"] * 20) + 2] = False
    out, begin = [], None
    for i, q in enumerate([*quiet, False]):
        if q and begin is None:
            begin = i
        elif not q and begin is not None:
            if (i - begin) / 20 >= min_length:
                out.append((begin / 20 + pad, i / 20 - pad))
            begin = None
    return out


def keep_ranges(length: float, quiet: list[tuple[float, float]], fps: float) -> list[tuple[int, int]]:
    """Lo que queda después de sacar los silencios, en cuadros (desde, hasta)."""
    total = int(length * fps)
    out, at = [], 0
    for a, b in quiet:
        first, last = round(a * fps), round(b * fps)
        if first - at >= 5:
            out.append((at, first))
            at = last
        elif at == 0:
            at = last
    if total - at >= 5:
        out.append((at, total))
    return out or [(0, total)]


def map_words(words: list[dict], ranges: list[tuple[int, int]], fps: float) -> list[dict]:
    """Pasa el tiempo de cada palabra al tiempo del short ya cortado."""
    out, base = [], 0
    for a, b in ranges:
        for w in words:
            middle = (w["start"] + w["end"]) / 2 * fps
            if a <= middle < b:
                start = base + max(w["start"] * fps, a) - a
                end = base + min(w["end"] * fps, b) - a
                out.append({**w, "start": start / fps, "end": end / fps})
        base += b - a
    return out


def zoom_plan(words: list[dict], frames: int, fps: float, cuts: list[int]) -> np.ndarray:
    """Alterna plano normal y plano más cerca en los comienzos de frase, más un avance muy lento."""
    level = np.ones(frames, np.float32)
    points, last = [], 0.0
    for before, word in zip(words, words[1:]):
        starts = before["text"].endswith((".", "!", "?")) or word["start"] - before["end"] > 0.35
        near_cut = any(abs(word["start"] * fps - c) < fps * 0.6 for c in cuts)
        if starts and word["start"] - last > 3.5 and not near_cut:
            points.append(int(word["start"] * fps))
            last = word["start"]
    for i, p in enumerate(points):
        end = points[i + 1] if i + 1 < len(points) else frames
        if i % 2 == 0:
            level[p:end] = 1.14
    ramp = np.convolve(np.pad(level, 2, mode="edge"), np.ones(5) / 5, mode="valid")
    return ramp + 0.03 * np.linspace(0, 1, frames)


def read_frames(video: Path, start: float, ranges: list[tuple[int, int]], fps: float,
                size: tuple[int, int]) -> Iterator[tuple[np.ndarray, bool]]:
    """Entrega exactamente los cuadros de cada tramo. Si al final falta alguno, repite el último."""
    w, h = size
    for a, b in ranges:
        proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-hwaccel", "auto", "-ss", f"{start + a / fps:.4f}", "-i", str(video),
             "-map", "0:v:0", "-vf", f"fps={fps},scale={w}:{h}:flags=bicubic", "-frames:v", str(b - a),
             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=w * h * 3)
        last = None
        try:
            for i in range(b - a):
                raw = proc.stdout.read(w * h * 3)
                if len(raw) == w * h * 3:
                    last = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
                if last is None:
                    raise RuntimeError("No pude leer las imágenes del video en ese tramo.")
                yield last, i == 0
        finally:
            proc.stdout.close()
            proc.kill()
            proc.wait()


def _encoder() -> list[str]:
    test = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.1",
                           "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True)
    if test.returncode == 0:
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0", "-maxrate", "16M", "-bufsize", "32M"]
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "19"]


def silence_words(audio: np.ndarray, words: list[dict], hits: set[int]) -> np.ndarray:
    """Calla un pedacito del medio de cada palabra (de 0,08 a 0,2 s): no se oye entera, pero se entiende."""
    out, soft = audio.copy(), RATE // 200
    for i in hits:
        start, length = words[i]["start"], words[i]["end"] - words[i]["start"]
        size = min(max(length * 0.4, 0.08), 0.2)
        middle = start + length * 0.5
        a, b = max(0, int((middle - size / 2) * RATE)), min(len(out), int((middle + size / 2) * RATE))
        if b - a <= 2 * soft:
            continue
        gain = np.zeros((b - a, 1), np.float32)
        gain[:soft, 0] = np.linspace(1, 0, soft)
        gain[-soft:, 0] = np.linspace(0, 1, soft)
        out[a:b] *= gain
    return out


def photo_place(position: str, card: bool) -> tuple[int, int]:
    """Altura del centro y radio de la foto. Sobre el final del short, donde no tape los subtítulos."""
    return (760, 190) if card else ({"arriba": 940, "centro": 380, "abajo": 640}[position], 150)


def load_photo(file: Path, radius: int) -> tuple[np.ndarray, np.ndarray] | None:
    """La foto redonda con un borde blanco, y cuánto tapa cada punto (0 a 1)."""
    try:
        image = cv2.imdecode(np.frombuffer(file.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    except (OSError, cv2.error):
        return None
    if image is None:
        return None
    inner = radius - 8
    y, x = np.mgrid[-radius:radius, -radius:radius] + 0.5
    away = np.hypot(x, y)
    face = np.full((2 * radius, 2 * radius, 3), 255, np.float32)
    face[8:-8, 8:-8] = cv2.resize(image, (2 * inner, 2 * inner), interpolation=cv2.INTER_AREA)
    ring = np.clip(away - inner + 0.5, 0, 1)[..., None]
    return (face * (1 - ring) + 255 * ring).astype(np.float32), np.clip(radius - away + 0.5, 0, 1)[..., None].astype(np.float32)


def put_photo(picture: np.ndarray, photo: tuple[np.ndarray, np.ndarray], center: int, strength: float = 1) -> np.ndarray:
    face, cover = photo
    radius, out = len(face) // 2, picture.copy()
    spot = out[center - radius:center + radius, OUT_W // 2 - radius:OUT_W // 2 + radius]
    cover = cover * min(1.0, max(0.0, strength))
    spot[:] = np.clip(spot * (1 - cover) + face * cover + 0.5, 0, 255).astype(np.uint8)
    return out


def render(video: Path, info: dict, clip: dict, words: list[dict], out: Path, style: dict,
           rules: list | None = None, photo_file: Path | None = None,
           on_progress: Callable[[float], None] = lambda _: None) -> dict:
    """`words` con tiempos del vlog. Escribe el short en `out` y devuelve datos del resultado."""
    fps, start, length = info["fps"], clip["start"], clip["end"] - clip["start"]
    local = [{"start": max(0.0, w["start"] - start), "end": min(length, w["end"] - start),
              "text": w["text"], "first": w.get("first", False)}
             for w in words if start <= (w["start"] + w["end"]) / 2 <= clip["end"]]
    audio = load_audio(video, start, length)
    quiet = quiet_parts(audio, local) if clip.get("cut_silence", True) else []
    ranges = keep_ranges(length, quiet, fps)
    title = clip.get("title", "") if clip.get("show_title", True) else ""
    muted = mute.find(local, rules) if rules and clip.get("mute", True) else set()
    if rules and clip.get("mute", True):
        # Después de buscar los silencios, para que una palabra tapada no cuente como silencio
        audio = silence_words(audio, local, muted)
        local = [{**w, "text": mute.hide(w["text"])} if i in muted else w for i, w in enumerate(local)]
        title = mute.hide_in_text(title, rules)
    total = sum(b - a for a, b in ranges)
    timed = map_words(local, ranges, fps)

    # Tarjeta final: se suma después del momento si entra en el máximo. Si no, el texto va sobre el final.
    end, card, photo, center, top = None, 0, None, 0, None
    has_photo = bool(photo_file and photo_file.is_file())
    if clip.get("end_card", True) and style.get("end_on") and (style.get("end_text", "").strip() or has_photo):
        card = round(END_CARD * fps) if total / fps + END_CARD <= MAX_CLIP else 0
        end = (style["end_text"], total / fps if card else max(0.0, total / fps - END_CARD), (total + card) / fps)
        if has_photo:
            center, radius = photo_place(style.get("position", "abajo"), bool(card))
            photo = load_photo(photo_file, radius)
            top = center + radius + 45 if photo else None
    fade = max(1.0, fps * 0.2)  # aparece junto con el texto

    aspect = info["width"] / info["height"]
    small = (round(360 * aspect) // 2 * 2, 360)
    analyzer = Analyzer(*small)
    for i, (frame, first) in enumerate(read_frames(video, start, ranges, fps, small)):
        analyzer.add(frame, first)
        if i % 25 == 0:
            on_progress(0.25 * i / total)
    shots = analyzer.shots(fps, aspect)
    zoom = zoom_plan(timed, total, fps, analyzer.cuts) if clip.get("zoom", True) else np.ones(total)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_name:
        tmp = Path(tmp_name)
        (tmp / "s.ass").write_text(build_ass(timed, title, total / fps, style, end, top), encoding="utf-8")
        _write_audio(audio, ranges, fps, tmp / "a.wav", card / fps)
        log = open(tmp / "log.txt", "w+b")
        proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{OUT_W}x{OUT_H}",
             "-r", str(fps), "-i", "-", "-i", "a.wav",
             "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,ass=s.ass",
             "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", *_encoder(), "-g", str(round(fps * 2)),
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
             "-c:a", "aac", "-b:a", "192k", "-ar", str(RATE), "-t", f"{(total + card) / fps:.3f}", "-movflags", "+faststart", "o.mp4"],
            stdin=subprocess.PIPE, stderr=log, cwd=tmp)
        big = (round(OUT_H * aspect) // 2 * 2, OUT_H) if aspect >= 9 / 16 else (OUT_W, round(OUT_W / aspect) // 2 * 2)
        n = 0
        try:
            for i, (frame, _) in enumerate(read_frames(video, start, ranges, fps, big)):
                while n + 1 < len(shots) and i >= shots[n].last:
                    n += 1
                picture = compose(frame, shots[n], i, float(zoom[i]))
                shown = i - round(end[1] * fps) if photo and not card else -1
                proc.stdin.write((put_photo(picture, photo, center, (shown + 1) / fade) if shown >= 0 else picture).tobytes())
                if i % 10 == 0:
                    on_progress(0.25 + 0.73 * i / total)
            if card:
                back = cv2.GaussianBlur(cv2.resize(picture, (OUT_W // 8, OUT_H // 8), interpolation=cv2.INTER_AREA), (0, 0), 5)
                back = cv2.convertScaleAbs(cv2.resize(back, (OUT_W, OUT_H)), alpha=0.45)
                full = put_photo(back, photo, center) if photo else back
                for k in range(card):
                    proc.stdin.write((put_photo(back, photo, center, (k + 1) / fade) if photo and k < fade else full).tobytes())
            proc.stdin.close()
            failed = proc.wait() != 0
        except OSError:
            failed = True
            proc.kill()
            proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            log.close()
            raise
        log.seek(0)
        message = log.read().decode(errors="replace")
        log.close()
        if failed:
            raise RuntimeError(f"No pude guardar el video: {message[-300:]}")
        # Se copia con otro nombre y recién al final se renombra, así Clip Uploader nunca ve uno a medias
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")
        shutil.copyfile(tmp / "o.mp4", part)
        try:
            patiently(lambda: os.replace(part, out))
        except PermissionError:  # el video viejo está abierto en otro programa: el nuevo no se pierde
            out = free_name(out.parent, out.stem)
            os.replace(part, out)
    on_progress(1.0)
    return {"file": str(out), "duration": round((total + card) / fps, 1), "removed": round(length - total / fps, 1), "muted": len(muted),
            "framing": [{"from": round(s.first / fps, 1), "to": round(s.last / fps, 1), "kind": s.kind} for s in shots]}


def _write_audio(audio: np.ndarray, ranges: list[tuple[int, int]], fps: float, path: Path, silence: float = 0) -> None:
    pieces = []
    for a, b in ranges:
        size = round((b - a) / fps * RATE)
        piece = audio[round(a / fps * RATE):][:size].copy()
        piece = np.pad(piece, ((0, size - len(piece)), (0, 0)))
        fade = np.linspace(0, 1, RATE // 100)[:, None]  # 10 ms, para que los cortes no hagan "clic"
        piece[:len(fade)] *= fade
        piece[-len(fade):] *= fade[::-1]
        pieces.append(piece)
    pieces.append(np.zeros((round(silence * RATE), 2), np.float32))
    data = (np.clip(np.concatenate(pieces), -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(2)
        fh.setsampwidth(2)
        fh.setframerate(RATE)
        fh.writeframes(data.tobytes())


def patiently(action: Callable[[], None], seconds: float = 5) -> None:
    """Windows no deja tocar un archivo que otro programa tiene abierto. Prueba durante unos segundos."""
    limit = time.monotonic() + seconds
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() > limit:
                raise
            time.sleep(0.3)


def same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def remove_short(video: Path) -> None:
    """Borra la versión anterior de un short y su texto, si el texto lo escribió esta app."""
    patiently(lambda: video.unlink(missing_ok=True))
    text = video.with_suffix(".json")
    if text.exists() and _our_text(text):
        text.unlink(missing_ok=True)


def free_name(folder: Path, title: str, own: Path | None = None) -> Path:
    """Nombre de archivo a partir del título, sin pisar uno que ya existe, salvo `own`: el video anterior del short."""
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip(" .")[:60] or "short"
    path, n = folder / f"{base}.mp4", 2
    while path.exists() and not (own and same_file(path, own)):
        path, n = folder / f"{base} ({n}).mp4", n + 1
    return path


def _our_text(file: Path) -> bool:
    try:
        return json.loads(file.read_text(encoding="utf-8")).get("app") == "clip-maker"
    except (OSError, ValueError, AttributeError):
        return False


def write_text_file(video: Path, title: str, description: str, hashtags: list[str]) -> None:
    """Deja el texto para publicar al lado del short. Clip Uploader lo carga cuando elegís ese clip."""
    file = video.with_suffix(".json")
    if file.exists() and not _our_text(file):
        return  # es de otro programa: no se toca
    tmp = file.with_name(file.name + ".tmp")
    tmp.write_text(json.dumps({"app": "clip-maker", "title": title, "description": description,
                               "hashtags": hashtags}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, file)


def framing(video: Path, info: dict, start: float, end: float) -> dict:
    """El encuadre vertical de un tramo, para dibujar la vista previa en el navegador."""
    fps, aspect, every = info["fps"], info["width"] / info["height"], 5
    small = (round(360 * aspect) // 2 * 2, 360)
    analyzer = Analyzer(*small)
    for frame, _ in read_frames(video, start, [(0, max(1, int((end - start) * fps)))], fps, small):
        analyzer.add(frame)
    points = lambda values: [round(float(v), 4) for v in values[::every]]  # noqa: E731
    return {"start": start, "end": end, "fps": fps, "every": every, "shots": [
        {"first": s.first, "last": s.last, "kind": s.kind, "area": s.area, "spread": s.spread,
         "cx": points(s.cx), "cy": points(s.cy)} for s in analyzer.shots(fps, aspect)]}
