"""Guarda cada vlog en data/projects/<id>/ y hace los trabajos largos de a uno, en segundo plano."""
from __future__ import annotations

import atexit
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
from app.subtitles import retime

log = logging.getLogger(__name__)


class Store:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.root = cfg.data_dir / "projects"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.items: dict[str, dict] = {}
        self.dirty: set[str] = set()
        self.saving = threading.Lock()
        self.jobs: queue.Queue[tuple[str, Callable[[], None]]] = queue.Queue()
        for file in self.root.glob("*/project.json"):
            try:
                project = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.warning("No pude leer %s", file)
                continue
            # Lo que quedó a medias al cerrar la app se marca para poder reintentarlo
            if project["status"] == "trabajando":
                project.update(status="error", error="Se cerró la app antes de terminar. Tocá Reintentar.")
            for clip in project["clips"]:
                if clip["status"] in ("en cola", "generando"):
                    clip.update(status="propuesto", progress=0)
            self.items[project["id"]] = project

    def start(self) -> None:
        threading.Thread(target=self._save_loop, daemon=True).start()
        atexit.register(self.flush)
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        while True:
            pid, job = self.jobs.get()
            try:
                job()
            except Exception as exc:  # noqa: BLE001 - se muestra en pantalla
                log.exception("Falló un trabajo")
                if pid in self.items:
                    self.update(pid, status="error", error=str(exc)[:500])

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
            if "step" in values:  # anota cuándo empezó cada paso, para mostrar los tiempos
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
        self.jobs.put((project["id"], lambda: self.prepare(project["id"])))
        return project

    def retry(self, pid: str) -> None:
        self.update(pid, status="trabajando", step="En espera", progress=0, error="", times=[])
        self.jobs.put((pid, lambda: self.prepare(pid)))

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
            self.update(pid, step="Preparando la vista previa", progress=0)
            render.make_proxy(source, folder / "proxy.mp4", project["info"]["duration"], progress)
        if project["segments"] is None:
            self.update(pid, step="Escuchando y transcribiendo", progress=0)
            wav = folder / "audio.wav"
            transcribe.extract_audio(source, wav)
            found = transcribe.transcribe_apart(wav, self.cfg.whisper_model, self.vocabulary(), progress)
            wav.unlink(missing_ok=True)
            self.update(pid, segments=found)
        self.suggest(pid, project["engine"])

    def suggest(self, pid: str, engine: str) -> None:
        self.update(pid, status="trabajando", step="Buscando los mejores momentos", progress=0, error="")
        project = self.items[pid]
        note = ""
        progress = lambda p: self.update(pid, persist=False, progress=p)  # noqa: E731
        try:
            found, used = moments.propose(self.cfg, project["segments"], project["info"]["duration"],
                                          engine, progress)
        except Exception as exc:  # noqa: BLE001
            if engine == "basico":
                raise
            log.exception("Falló el motor de IA")
            found, used = moments.propose(self.cfg, project["segments"], project["info"]["duration"], "basico")
            note = f"La IA no respondió, así que usé el modo básico. {exc}"[:300]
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
    def _new_clip(start: float, end: float, title: str = "", reason: str = "", score: int = 0) -> dict:
        return {"id": uuid.uuid4().hex[:8], "start": start, "end": end, "title": title, "reason": reason,
                "score": score, "status": "propuesto", "progress": 0, "error": "", "output": "", "result": None,
                "zoom": True, "cut_silence": True, "show_title": True, "mute": True}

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
            for key in ("title", "zoom", "cut_silence", "show_title", "mute", "status"):
                if key in changes:
                    clip[key] = changes[key]
            self.save(self.items[pid])
            return clip

    def edit_text(self, pid: str, index: int, text: str) -> None:
        with self.lock:
            segments = self.items[pid]["segments"]
            segments[index] = retime(segments[index], text)
            self.save(self.items[pid])

    def queue_clip(self, pid: str, cid: str) -> None:
        if self.clip(pid, cid)["status"] in ("en cola", "generando"):
            return
        self.update_clip(pid, cid, status="en cola", progress=0, error="")
        self.jobs.put((pid, lambda: self.make(pid, cid)))

    def make(self, pid: str, cid: str) -> None:
        if pid not in self.items:
            return
        project, clip = self.items[pid], self.clip(pid, cid)
        self.update_clip(pid, cid, status="generando")
        words = self.words(pid)
        try:
            out = render.free_name(self.cfg.output_dir, clip["title"] or project["title"])
            result = render.render(Path(project["source"]), project["info"], dict(clip), words, out, self.cfg.font,
                                   mute.parse(self.word_list()),
                                   lambda p: self.update_clip(pid, cid, persist=False, progress=p))
            self.update_clip(pid, cid, status="listo", progress=1, output=str(out), result=result)
        except Exception as exc:  # noqa: BLE001
            log.exception("No pude generar el short")
            self.update_clip(pid, cid, status="error", error=str(exc)[:400])
