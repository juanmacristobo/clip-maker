"""Guarda cada vlog en data/projects/<id>/ y hace los trabajos largos de a uno, en segundo plano."""
from __future__ import annotations

import atexit
import ctypes
import hashlib
import itertools
import json
import logging
import os
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from app import moments, mute, render, transcribe, youtube
from app.config import MAX_CLIP, Settings
from app.prefs import Style, Taste
from app.subtitles import retime

log = logging.getLogger(__name__)
SOON, LATER = 0, 1  # los shorts aprobados pasan antes que los vlogs en espera


def keep_awake(on: bool) -> None:
    """Mientras trabaja, le pide a Windows que no suspenda la PC. La pantalla se puede apagar igual."""
    if hasattr(ctypes, "windll"):
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


class Store:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.root = cfg.data_dir / "projects"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.items: dict[str, dict] = {}
        self.dirty: set[str] = set()
        self.saving = threading.Lock()
        self.jobs: queue.PriorityQueue[tuple[int, int, str, Callable[[], None]]] = queue.PriorityQueue()
        self.order = itertools.count()
        self.tickets: dict[str, int] = {}
        self.style = Style(cfg.data_dir, cfg.font)
        self.taste = Taste(cfg.data_dir)
        self.frames: dict[tuple, dict] = {}
        self.framing_lock = threading.Lock()
        for file in self.root.glob("*/project.json"):
            try:
                project = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.warning("No pude leer %s", file)
                continue
            # Lo que quedó a medias al cerrar la app sigue solo. Si ya falló dos veces, espera un Reintentar.
            if project["status"] == "trabajando":
                project["resumed"] = project.get("resumed", 0) + 1
                project.update(step="En espera", progress=0, times=[])
                if project["resumed"] > 2:
                    project.update(status="error", error="Se cerró la app antes de terminar. Tocá Reintentar.")
            project["listening"] = False
            for clip in project["clips"]:
                clip["writing"] = False
                if clip["status"] in ("en cola", "generando"):
                    clip.update(status="listo" if clip["output"] else "propuesto", progress=0)
            self.items[project["id"]] = project
        if self.taste.new:  # la primera vez aprende de lo que ya se aprobó o descartó
            for pid, project in self.items.items():
                for clip in project["clips"]:
                    if clip["status"] in ("listo", "descartado"):
                        self.taste.mark(f"{pid}/{clip['id']}", clip["status"] == "listo", self.clip_text(pid, clip))

    def start(self) -> None:
        for project in sorted(self.items.values(), key=lambda p: p["created"]):
            if project["status"] == "trabajando":
                self.save(project)
                self._line_up(project["id"])
        threading.Thread(target=self._save_loop, daemon=True).start()
        atexit.register(self.flush)
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        while True:
            _, _, pid, job = self.jobs.get()
            keep_awake(True)
            self._run(pid, job)
            keep_awake(False)

    def _run(self, pid: str, job: Callable[[], None]) -> None:
        """Si un trabajo falla, queda anotado en ese vlog y la cola sigue con el próximo."""
        try:
            job()
        except Exception as exc:  # noqa: BLE001 - se muestra en pantalla
            log.exception("Falló un trabajo")
            if pid in self.items:
                self.update(pid, status="error", error=str(exc)[:500])

    def put(self, priority: int, pid: str, job: Callable[[], None]) -> None:
        self.jobs.put((priority, next(self.order), pid, job))

    def _urgent(self) -> None:
        """Entre paso y paso de un vlog, genera los shorts que se aprobaron mientras tanto."""
        while True:
            with self.jobs.mutex:
                ready = bool(self.jobs.queue) and self.jobs.queue[0][0] == SOON
            if not ready:
                return
            _, _, pid, job = self.jobs.get_nowait()
            self._run(pid, job)

    def _line_up(self, pid: str) -> None:
        """Pone el vlog en la cola. El número evita que se haga dos veces si se saca y se vuelve a poner."""
        ticket = self.tickets[pid] = next(self.order)

        def job() -> None:
            if self.tickets.get(pid) == ticket and self.items[pid]["status"] == "trabajando":
                self.prepare(pid)
        self.put(LATER, pid, job)

    def leave_queue(self, pid: str) -> None:
        with self.lock:
            if self.items[pid]["status"] != "trabajando" or self.items[pid]["step"] != "En espera":
                raise ValueError("Este vlog ya se está procesando.")
            self.tickets.pop(pid, None)
            if self.items[pid]["segments"] is not None:  # ya estaba listo: solo esperaba otra búsqueda
                self.update(pid, status="listo", step="")
            else:
                self.update(pid, status="error", error="Lo sacaste de la cola.")

    # --- Vocabulario para la transcripción ---

    def vocabulary(self) -> str:
        file = self.cfg.data_dir / "vocabulario.txt"
        return file.read_text(encoding="utf-8") if file.exists() else transcribe.VOCABULARY

    def save_vocabulary(self, text: str) -> None:
        (self.cfg.data_dir / "vocabulario.txt").write_text(" ".join(text.split()), encoding="utf-8")

    # --- Palabras a silenciar ---

    def word_list(self) -> str:
        file = self.cfg.data_dir / "palabras.txt"
        return file.read_text(encoding="utf-8") if file.exists() else mute.DEFAULT

    def save_word_list(self, text: str) -> None:
        (self.cfg.data_dir / "palabras.txt").write_text(text, encoding="utf-8")

    def muted_words(self, pid: str) -> dict[str, list[str]]:
        """Qué se silencia en cada momento, para mostrarlo antes de generar."""
        rules, words = mute.parse(self.word_list()), self.words(pid)
        out = {}
        for clip in self.items[pid]["clips"]:
            inside = [w for w in words if clip["start"] <= (w["start"] + w["end"]) / 2 <= clip["end"]]
            out[clip["id"]] = [inside[i]["text"].strip(".,;:!?¡¿") for i in sorted(mute.find(inside, rules))]
        return out

    def words(self, pid: str) -> list[dict]:
        return [{**w, "first": i == 0} for s in self.items[pid]["segments"] or [] for i, w in enumerate(s["words"])]

    def folder(self, pid: str) -> Path:
        return self.root / pid

    def save(self, project: dict) -> None:
        """Lo deja anotado y vuelve enseguida: si el disco está ocupado, los botones no esperan."""
        self.dirty.add(project["id"])

    def flush(self) -> None:
        with self.saving:
            with self.lock:
                pending = {pid: json.dumps(self.items[pid], ensure_ascii=False) for pid in self.dirty}
                self.dirty.clear()
            for pid, text in pending.items():
                file = self.folder(pid) / "project.json"
                try:
                    file.parent.mkdir(exist_ok=True)
                    tmp = file.with_suffix(".tmp")
                    tmp.write_text(text, encoding="utf-8")
                    os.replace(tmp, file)
                except OSError:
                    log.exception("No pude guardar %s, vuelvo a probar", file)
                    self.dirty.add(pid)

    def _save_loop(self) -> None:
        while True:
            time.sleep(0.4)
            if self.dirty:
                self.flush()

    def update(self, pid: str, persist: bool = True, **values) -> None:
        with self.lock:
            self.items[pid].update(values)
            if values.get("step", "En espera") != "En espera":  # anota cuándo empezó cada paso, para mostrar los tiempos
                self.items[pid].setdefault("times", []).append([values["step"], time.time()])
            if persist:
                self.save(self.items[pid])

    def clip(self, pid: str, cid: str) -> dict:
        return next(c for c in self.items[pid]["clips"] if c["id"] == cid)

    def update_clip(self, pid: str, cid: str, persist: bool = True, **values) -> None:
        with self.lock:
            self.clip(pid, cid).update(values)
            if persist:
                self.save(self.items[pid])

    # --- Vlogs ---

    def create(self, title: str, source: str = "", url: str = "", engine: str = "auto") -> dict:
        project = {"id": uuid.uuid4().hex[:10], "title": title, "source": source, "url": url, "engine": engine,
                   "created": time.time(), "status": "trabajando", "step": "En espera", "progress": 0, "error": "",
                   "info": None, "segments": None, "clips": [], "times": []}
        with self.lock:
            self.items[project["id"]] = project
            self.save(project)
        self._line_up(project["id"])
        return project

    def retry(self, pid: str) -> None:
        self.update(pid, status="trabajando", step="En espera", progress=0, error="", times=[], resumed=0)
        self._line_up(pid)

    def prepare(self, pid: str) -> None:
        """Baja (si hace falta), transcribe y propone. Lo que ya está hecho no se repite."""
        project, folder = self.items[pid], self.folder(pid)
        folder.mkdir(exist_ok=True)
        progress = lambda p: self.update(pid, persist=False, progress=p)  # noqa: E731
        if project["url"] and not (project["source"] and Path(project["source"]).exists()):
            self.update(pid, step="Bajando el vlog de YouTube", progress=0)
            target = self.cfg.downloads_dir / pid
            target.mkdir(parents=True, exist_ok=True)
            path, title = youtube.download(project["url"], target, progress)
            self.update(pid, source=str(path), title=title)
        source = Path(project["source"])
        if not source.exists():
            raise RuntimeError(f"No encuentro el archivo {source}")
        if not project["info"]:
            self.update(pid, info=render.probe(source))
        if not (folder / "proxy.mp4").exists():
            self._urgent()
            self.update(pid, step="Preparando la vista previa", progress=0)
            render.make_proxy(source, folder / "proxy.mp4", project["info"]["duration"], progress)
        if project["segments"] is None:
            self._urgent()
            self.update(pid, step="Escuchando y transcribiendo", progress=0)
            wav = folder / "audio.wav"
            transcribe.extract_audio(source, wav)
            found = transcribe.transcribe_apart(wav, self.cfg.whisper_model, self.vocabulary(), progress)
            wav.unlink(missing_ok=True)
            self.update(pid, segments=found, heard=-1)  # los huecos ya se volvieron a escuchar
        self._urgent()
        self.suggest(pid, project["engine"])

    def gaps(self, pid: str) -> list[tuple[float, float]]:
        project = self.items[pid]
        if project["segments"] is None:
            return []
        return transcribe.find_gaps([(s["start"], s["end"]) for s in project["segments"]], project["info"]["duration"])

    def listen_again(self, pid: str) -> None:
        self.update(pid, listening=True, progress=0, note="")
        self.put(SOON, pid, lambda: self._listen_again(pid))

    def _listen_again(self, pid: str) -> None:
        """Busca diálogo en las partes sin texto de un vlog ya transcripto. No cambia ninguna frase que ya esté."""
        project, wav = self.items[pid], self.folder(pid) / "huecos.wav"
        try:
            gaps = self.gaps(pid)
            source = Path(project["source"])
            found = []
            if gaps:
                transcribe.extract_audio(source if source.exists() else self.folder(pid) / "proxy.mp4", wav)
                found = transcribe.transcribe_apart(wav, self.cfg.whisper_model, self.vocabulary(),
                                                    lambda p: self.update(pid, persist=False, progress=p), gaps)
            self.update(pid, heard=self.add_lines(pid, found))
        except Exception as exc:  # noqa: BLE001 - el vlog sigue sirviendo igual
            log.exception("No pude volver a escuchar")
            self.update(pid, note=f"No pude volver a escuchar las partes sin subtítulos. {exc}"[:300])
        finally:
            wav.unlink(missing_ok=True)
            self.update(pid, listening=False)

    def add_lines(self, pid: str, found: list[dict]) -> int:
        with self.lock:
            segments = self.items[pid]["segments"]
            if segments is None:
                return 0
            free = [f for f in found if not any(f["start"] < s["end"] - 0.05 and f["end"] > s["start"] + 0.05 for s in segments)]
            self.items[pid]["segments"] = sorted(segments + free, key=lambda s: s["start"])
            self.save(self.items[pid])
            return len(free)

    def search_again(self, pid: str, engine: str) -> None:
        self.update(pid, status="trabajando", step="En espera", progress=0)
        self.put(LATER, pid, lambda: self.suggest(pid, engine) if self.items[pid]["status"] == "trabajando" else None)

    def suggest(self, pid: str, engine: str) -> None:
        self.update(pid, status="trabajando", step="Buscando los mejores momentos", progress=0, error="")
        project = self.items[pid]
        note = ""
        progress = lambda p: self.update(pid, persist=False, progress=p)  # noqa: E731
        try:
            found, used = moments.propose(self.cfg, project["segments"], project["info"]["duration"],
                                          engine, progress, self.taste.examples())
        except Exception as exc:  # noqa: BLE001
            if engine == "basico":
                raise
            log.exception("Falló el motor de IA")
            found, used = moments.propose(self.cfg, project["segments"], project["info"]["duration"], "basico")
            note = f"La IA no respondió, así que usé el modo básico. {exc}"[:300]
        if used == "ollama":
            self.update(pid, step="Escribiendo títulos y descripciones", progress=0)
            try:
                for n, clip in enumerate(found):
                    progress(n / len(found))
                    new = moments.write_texts(self.cfg, self.clip_text(pid, clip), project["title"])
                    clip.update({k: v for k, v in new.items() if v})
            except Exception:  # noqa: BLE001 - sin textos, los momentos sirven igual
                log.exception("No pude escribir los textos")
                note = "Encontré los momentos, pero no pude escribir todas las descripciones."
            moments.unload(self.cfg)
        self.set_clips(pid, found, used, note)

    def set_clips(self, pid: str, found: list[dict], engine: str, note: str = "") -> None:
        """Reemplaza las propuestas sin tocar. Los clips ya generados o en marcha se conservan."""
        with self.lock:
            project = self.items[pid]
            keep = [c for c in project["clips"] if c["status"] in ("listo", "en cola", "generando")]
            project["clips"] = keep + [self._new_clip(**c) for c in found]
            project.update(status="listo", step="", progress=1, error="", used=engine, note=note)
            project.setdefault("times", []).append(["", time.time()])
            self.save(project)

    @staticmethod
    def _new_clip(start: float, end: float, title: str = "", reason: str = "", score: int = 0,
                  titles: list[str] | None = None, description: str = "", hashtags: list[str] | None = None) -> dict:
        return {"id": uuid.uuid4().hex[:8], "start": start, "end": end, "title": title, "reason": reason,
                "score": score, "status": "propuesto", "progress": 0, "error": "", "output": "", "result": None,
                "zoom": True, "cut_silence": True, "show_title": True, "mute": True, "end_card": True,
                "titles": titles or [], "description": description, "hashtags": hashtags or [], "writing": False}

    def add_clip(self, pid: str, start: float) -> dict:
        end = min(self.items[pid]["info"]["duration"], start + 30)
        clip = self._new_clip(round(max(0.0, min(start, end - 5)), 2), round(end, 2), "", "Agregado por vos.")
        with self.lock:
            self.items[pid]["clips"].append(clip)
            self.save(self.items[pid])
        return clip

    def edit_clip(self, pid: str, cid: str, changes: dict) -> dict:
        with self.lock:
            clip, duration = self.clip(pid, cid), self.items[pid]["info"]["duration"]
            if clip["status"] in ("en cola", "generando"):
                raise ValueError("Este short se está generando. Esperá a que termine para cambiarlo.")
            start = max(0.0, float(changes.get("start", clip["start"])))
            end = min(duration, float(changes.get("end", clip["end"])))
            if not 1 <= end - start <= MAX_CLIP + 0.01:
                raise ValueError(f"El short tiene que durar entre 1 y {int(MAX_CLIP)} segundos.")
            clip.update(start=round(start, 2), end=round(end, 2))
            if "hashtags" in changes:
                changes = changes | {"hashtags": moments.clean_tags(changes["hashtags"])}
            for key in ("title", "zoom", "cut_silence", "show_title", "mute", "end_card", "description", "hashtags"):
                if key in changes:
                    clip[key] = changes[key]
            if "status" in changes and clip["status"] != "listo":
                clip["status"] = changes["status"]
                gone = clip["status"] == "descartado"
                self.taste.mark(f"{pid}/{cid}", False if gone else None, self.clip_text(pid, clip))
            self.save(self.items[pid])
            if clip["status"] == "listo" and {"title", "description", "hashtags"} & set(changes):
                self.write_text_file(clip)
            return clip

    def clip_text(self, pid: str, clip: dict) -> str:
        return " ".join(w["text"] for w in self.words(pid) if clip["start"] <= (w["start"] + w["end"]) / 2 <= clip["end"])

    def write_text_file(self, clip: dict) -> None:
        """Actualiza el texto que lee Clip Uploader. Lleva la misma censura que el video."""
        out = Path(clip["output"])
        if not clip["output"] or not out.exists():
            return
        rules = mute.parse(self.word_list()) if clip.get("mute", True) else []
        title, text = (mute.hide_in_text(clip.get(k, ""), rules) for k in ("title", "description"))
        try:
            render.write_text_file(out, title, text, clip.get("hashtags", []))
        except OSError:
            log.exception("No pude guardar el texto de %s", out)

    def write(self, pid: str, cids: list[str]) -> None:
        """Pide textos nuevos para momentos que ya existen. No cambia el título que está puesto."""
        for cid in cids:
            self.update_clip(pid, cid, writing=True)
        self.put(SOON, pid, lambda: self._write(pid, cids))

    def _write(self, pid: str, cids: list[str]) -> None:
        note = ""
        for cid in cids:
            clip = next((c for c in self.items[pid]["clips"] if c["id"] == cid), None)
            if not clip:
                continue
            new = {}
            try:
                if not note:
                    new = moments.write_texts(self.cfg, self.clip_text(pid, clip), self.items[pid]["title"])
            except Exception as exc:  # noqa: BLE001
                log.exception("No pude escribir los textos")
                note = f"No pude escribir los textos. {exc}"[:300]
            new = {k: v for k, v in new.items() if v and not (k == "title" and clip["title"])}
            self.update_clip(pid, cid, writing=False, **new)
            if clip["status"] == "listo" and new:
                self.write_text_file(clip)
        moments.unload(self.cfg)
        self.update(pid, note=note)

    def framing(self, pid: str, start: float, end: float) -> dict:
        key = (pid, round(start, 1), round(end, 1))
        with self.framing_lock:  # de a uno, y queda guardado hasta cerrar la app
            if key not in self.frames:
                if len(self.frames) > 40:
                    self.frames.clear()
                self.frames[key] = render.framing(self.folder(pid) / "proxy.mp4", self.items[pid]["info"], *key[1:])
            return self.frames[key]

    def edit_text(self, pid: str, index: int, text: str, start: float | None = None) -> None:
        with self.lock:
            segments = self.items[pid]["segments"]
            if start is not None:  # si se sumaron frases, el número de línea de la pantalla quedó viejo
                index = next((i for i, s in enumerate(segments) if abs(s["start"] - start) < 0.002), -1)
            if not 0 <= index < len(segments):
                raise ValueError("Ese subtítulo cambió. Recargá la página y probá de nuevo.")
            segments[index] = retime(segments[index], text)
            self.save(self.items[pid])

    def queue_clip(self, pid: str, cid: str) -> None:
        if self.clip(pid, cid)["status"] in ("en cola", "generando"):
            return
        self.update_clip(pid, cid, status="en cola", progress=0, error="")
        self.taste.mark(f"{pid}/{cid}", True, self.clip_text(pid, self.clip(pid, cid)))
        self.put(SOON, pid, lambda: self.make(pid, cid))

    def own_video(self, clip: dict) -> Path | None:
        """El video anterior de este short, solo si sigue siendo el que generó la app."""
        video = Path(clip["output"]) if clip["output"] else None
        if not video or not video.is_file() or not render.same_file(video.parent, self.cfg.output_dir):
            return None
        stat = video.stat()
        return video if clip.get("stamp") in (None, [stat.st_size, stat.st_mtime]) else None

    def fingerprint(self, pid: str, clip: dict) -> str:
        """Resume todo lo que cambia el video, para avisar si quedaron cambios sin aplicar."""
        keys = ("start", "end", "title", "zoom", "cut_silence", "show_title", "mute", "end_card")
        data = [[clip.get(k, True) for k in keys], self.clip_text(pid, clip), self.style.read(), self.word_list()]
        photo = self.style.photo_id()
        if photo and data[2]["end_on"] and clip.get("end_card", True):
            data.append(photo)  # solo si hay foto, para no marcar como cambiados los shorts de antes
        return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def changed(self, pid: str) -> list[str]:
        return [c["id"] for c in self.items[pid]["clips"]
                if c["status"] == "listo" and c.get("used") and c["used"] != self.fingerprint(pid, c)]

    def make(self, pid: str, cid: str) -> None:
        if pid not in self.items:
            return
        project, clip = self.items[pid], self.clip(pid, cid)
        self.update_clip(pid, cid, status="generando", leftover="")
        old, used = self.own_video(clip), self.fingerprint(pid, clip)
        words = self.words(pid)
        try:
            out = render.free_name(self.cfg.output_dir, clip["title"] or project["title"], old)
            result = render.render(Path(project["source"]), project["info"], dict(clip), words, out, self.style.read(),
                                   mute.parse(self.word_list()), self.style.photo,
                                   lambda p: self.update_clip(pid, cid, persist=False, progress=p))
            # Recién con el video nuevo terminado se saca el anterior
            out, leftover = Path(result["file"]), ""
            stat = out.stat()
            self.update_clip(pid, cid, output=str(out), result=result, used=used, stamp=[stat.st_size, stat.st_mtime])
            self.write_text_file(clip)
            if old and not render.same_file(old, out):
                try:
                    render.remove_short(old)
                except OSError:
                    leftover = old.name
            self.update_clip(pid, cid, status="listo", progress=1, leftover=leftover)
        except Exception as exc:  # noqa: BLE001
            log.exception("No pude generar el short")
            self.update_clip(pid, cid, status="error", error=str(exc)[:400])
