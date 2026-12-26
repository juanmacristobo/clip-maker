"""Servidor local: la pantalla y las acciones de Clip Maker."""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import moments, stats, youtube
from app.config import MAX_CLIP, VIDEO_EXT, Settings, load_settings
from app.prefs import POSITIONS, SIZES
from app.projects import Store

STATIC = Path(__file__).parent / "static"


class NewProject(BaseModel):
    file: str = ""
    url: str = ""
    engine: str = Field("auto", pattern="^(auto|ollama|claude|basico)$")


class Engine(BaseModel):
    engine: str = Field("auto", pattern="^(auto|ollama|claude|basico)$")


class Answer(BaseModel):
    text: str


class Links(BaseModel):
    text: str = Field(max_length=10000)


MAX_PHOTO = 20 * 1024 * 1024


class StyleEdit(BaseModel):
    highlight: str | None = Field(None, max_length=7)
    color: str | None = Field(None, max_length=7)
    font: str | None = Field(None, max_length=60)
    size: str | None = None
    position: str | None = None
    end_on: bool | None = None
    end_text: str | None = Field(None, max_length=70)


class Text(BaseModel):
    index: int = Field(ge=0)
    start: float | None = None
    text: str = Field(min_length=1, max_length=1000)


class Words(BaseModel):
    text: str = Field(max_length=20000)


class At(BaseModel):
    start: float


class ClipEdit(BaseModel):
    start: float | None = None
    end: float | None = None
    title: str | None = Field(None, max_length=80)
    zoom: bool | None = None
    cut_silence: bool | None = None
    show_title: bool | None = None
    mute: bool | None = None
    end_card: bool | None = None
    description: str | None = Field(None, max_length=1500)
    hashtags: list[str] | None = Field(None, max_length=15)
    status: str | None = Field(None, pattern="^(propuesto|descartado)$")


def create_app(cfg: Settings, start_worker: bool = True) -> FastAPI:
    app = FastAPI(title="Clip Maker")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
    store = Store(cfg)
    app.state.store = store
    if start_worker:
        store.start()

    def project(pid: str) -> dict:
        if pid not in store.items:
            raise HTTPException(404, "No encuentro ese vlog.")
        return store.items[pid]

    def ready(pid: str) -> dict:
        found = project(pid)
        if found["segments"] is None or found["status"] == "trabajando":
            raise HTTPException(409, "Esperá a que termine de prepararse el vlog.")
        return found

    def clip(pid: str, cid: str) -> dict:
        project(pid)
        try:
            return store.clip(pid, cid)
        except StopIteration:
            raise HTTPException(404, "No encuentro ese momento.") from None

    @app.get("/api/state")
    def state():
        files = []
        if cfg.vlogs_dir.is_dir():
            for p in cfg.vlogs_dir.iterdir():
                if p.is_file() and p.suffix.lower() in VIDEO_EXT:
                    files.append({"path": str(p), "name": p.name, "mb": round(p.stat().st_size / 1e6), "t": p.stat().st_mtime})
        files.sort(key=lambda f: -f["t"])
        items = sorted(store.items.values(), key=lambda p: -p["created"])
        return {"files": files, "vlogs_dir": str(cfg.vlogs_dir), "output_dir": str(cfg.output_dir),
                "engines": moments.engines(cfg), "ollama_model": cfg.ollama_model, "max_clip": MAX_CLIP, "taste": store.taste.counts(),
                "projects": [{k: p[k] for k in ("id", "title", "status", "step", "created", "progress", "error")}
                             | {"clips": len(p["clips"]), "done": sum(c["status"] == "listo" for c in p["clips"])}
                             for p in items]}

    @app.post("/api/projects")
    def new_project(body: NewProject):
        if body.url.strip():
            if not youtube.video_id(body.url):
                raise HTTPException(400, "Ese link no parece de un video de YouTube.")
            return {"id": store.create("Vlog de YouTube", url=body.url.strip(), engine=body.engine)["id"]}
        path = Path(body.file.strip().strip('"'))
        if not body.file.strip() or not path.is_absolute() or path.suffix.lower() not in VIDEO_EXT or not path.is_file():
            raise HTTPException(400, "No encuentro ese archivo de video. Revisá la ruta.")
        return {"id": store.create(path.stem, source=str(path), engine=body.engine)["id"]}

    @app.post("/api/queue")
    def new_queue(body: Links):
        """Varios links juntos. Si alguno está mal no carga ninguno, así no queda la lista a medias."""
        links = {}
        for link in body.text.split():
            vid = youtube.video_id(link)
            if not vid:
                raise HTTPException(400, f"Este link no parece de un video de YouTube: {link[:80]}")
            links.setdefault(vid, link)
        if not links:
            raise HTTPException(400, "Pegá al menos un link.")
        if len(links) > 30:
            raise HTTPException(400, "Son muchos juntos. Cargá hasta 30 links.")
        return {"ids": [store.create(f"Vlog de YouTube ({vid})", url=link)["id"] for vid, link in links.items()]}

    @app.post("/api/projects/{pid}/leave-queue")
    def leave_queue(pid: str):
        project(pid)
        try:
            store.leave_queue(pid)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.get("/api/projects/{pid}/framing")
    def framing(pid: str, start: float, end: float):
        found = ready(pid)
        start, end = max(0.0, start), min(found["info"]["duration"], end)
        if not 1 <= end - start <= 120 or not (store.folder(pid) / "proxy.mp4").exists():
            raise HTTPException(400, "No puedo preparar la vista vertical de ese tramo.")
        return store.framing(pid, start, end)

    @app.post("/api/projects/{pid}/write")
    def write_missing(pid: str):
        return write_clips(pid, [c["id"] for c in ready(pid)["clips"]
                                 if c["status"] != "descartado" and not c.get("description") and not c.get("writing")])

    @app.post("/api/projects/{pid}/clips/{cid}/write")
    def write_one(pid: str, cid: str):
        ready(pid)
        return write_clips(pid, [cid] if not clip(pid, cid).get("writing") else [])

    def write_clips(pid: str, cids: list[str]) -> dict:
        if not moments.engines(cfg)["ollama"]:
            moments.start_ollama(cfg)
            raise HTTPException(409, "Los textos los escribe la IA de tu PC y no la encuentro. Si tenés Ollama instalado, "
                                     "lo estoy abriendo: probá de nuevo en unos segundos.")
        if cids:
            store.write(pid, cids)
        return {"count": len(cids)}

    @app.get("/api/projects/{pid}")
    def get_project(pid: str):
        return project(pid) | {"muted": store.muted_words(pid), "changed": store.changed(pid),
                               "gaps": len(store.gaps(pid)) if project(pid).get("heard") is None else 0, "now": time.time()}

    @app.post("/api/projects/{pid}/retry")
    def retry(pid: str):
        if project(pid)["status"] != "error":
            raise HTTPException(409, "Este vlog no tiene un error para reintentar.")
        store.retry(pid)
        return {"ok": True}

    @app.post("/api/projects/{pid}/retranscribe")
    def retranscribe(pid: str):
        if any(c["status"] in ("en cola", "generando") for c in ready(pid)["clips"]):
            raise HTTPException(409, "Esperá a que terminen de generarse los shorts.")
        store.update(pid, segments=None)
        store.retry(pid)
        return {"ok": True}

    @app.post("/api/projects/{pid}/listen")
    def listen(pid: str):
        if not ready(pid).get("listening"):
            store.listen_again(pid)
        return {"ok": True}

    @app.post("/api/projects/{pid}/suggest")
    def suggest(pid: str, body: Engine):
        ready(pid)
        store.search_again(pid, body.engine)
        return {"ok": True}

    @app.get("/api/projects/{pid}/prompt")
    def prompt(pid: str):
        return {"text": moments.build_prompt(ready(pid)["segments"], store.taste.examples())}

    @app.post("/api/projects/{pid}/answer")
    def answer(pid: str, body: Answer):
        found = ready(pid)
        try:
            clips = moments.to_clips(moments.parse_answer(body.text), found["segments"], found["info"]["duration"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not clips:
            raise HTTPException(400, "La respuesta no trae ningún momento válido para este vlog.")
        store.set_clips(pid, clips, "pegar")
        return {"count": len(clips)}

    @app.post("/api/projects/{pid}/text")
    def edit_text(pid: str, body: Text):
        ready(pid)
        if not body.text.strip():
            raise HTTPException(400, "No puedo guardar ese texto.")
        try:
            store.edit_text(pid, body.index, body.text, body.start)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/projects/{pid}/clips")
    def add_clip(pid: str, body: At):
        ready(pid)
        return store.add_clip(pid, body.start)

    @app.post("/api/projects/{pid}/clips/{cid}")
    def edit_clip(pid: str, cid: str, body: ClipEdit):
        clip(pid, cid)
        try:
            return store.edit_clip(pid, cid, body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/projects/{pid}/clips/{cid}/make")
    def make(pid: str, cid: str):
        ready(pid)
        clip(pid, cid)
        store.queue_clip(pid, cid)
        return {"ok": True}

    @app.get("/api/projects/{pid}/proxy")
    def proxy(pid: str):
        project(pid)
        file = store.folder(pid) / "proxy.mp4"
        if not file.exists():
            raise HTTPException(404, "La vista previa todavía no está lista.")
        return FileResponse(file, media_type="video/mp4")

    @app.get("/api/projects/{pid}/clips/{cid}/video")
    def video(pid: str, cid: str):
        output = clip(pid, cid)["output"]
        if not output or not Path(output).exists():
            raise HTTPException(404, "El archivo ya no está en la carpeta.")
        return FileResponse(output, media_type="video/mp4", headers={"Cache-Control": "no-store"})

    @app.get("/api/stats")
    def pc_stats():
        return stats.read()

    @app.get("/api/style")
    def style():
        return {"style": store.style.read(), "fonts": store.style.fonts, "sizes": SIZES, "positions": POSITIONS,
                "photo": store.style.photo_id()}

    @app.post("/api/style")
    def save_style(body: StyleEdit):
        try:
            return store.style.save(body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/style/photo")
    def photo():
        if not store.style.photo.is_file():
            raise HTTPException(404, "Todavía no elegiste una foto.")
        return FileResponse(store.style.photo, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/style/photo")
    async def save_photo(request: Request):
        data = bytearray()
        async for piece in request.stream():
            data += piece
            if len(data) > MAX_PHOTO:
                raise HTTPException(413, "Esa imagen es muy pesada. Probá con una de menos de 20 MB.")
        try:
            store.style.save_photo(bytes(data))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"photo": store.style.photo_id()}

    @app.post("/api/style/photo/remove")
    def remove_photo():
        store.style.remove_photo()
        return {"photo": ""}

    @app.post("/api/taste/forget")
    def forget_taste():
        store.taste.forget()
        return {"ok": True}

    @app.get("/api/vocabulary")
    def vocabulary():
        return {"text": store.vocabulary()}

    @app.post("/api/vocabulary")
    def save_vocabulary(body: Words):
        store.save_vocabulary(body.text)
        return {"ok": True}

    @app.get("/api/words")
    def words():
        return {"text": store.word_list()}

    @app.post("/api/words")
    def save_words(body: Words):
        store.save_word_list(body.text)
        return {"ok": True}

    @app.post("/api/open-output")
    def open_output():
        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(cfg.output_dir)
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/", StaticFiles(directory=STATIC))
    return app


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_settings()
    url = f"http://127.0.0.1:{cfg.port}"  # con "localhost" Windows pierde 0,2 s en cada conexión nueva
    with socket.socket() as probe:
        probe.settimeout(0.5)
        if probe.connect_ex(("127.0.0.1", cfg.port)) == 0:
            print(f"\n  Clip Maker ya está abierto (o el puerto {cfg.port} está ocupado). Abro {url}\n")
            webbrowser.open(url)
            return
    moments.start_ollama(cfg)
    print(f"\n  Clip Maker está en {url}\n  Dejá esta ventana abierta mientras lo usás.\n")
    if os.environ.get("NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(cfg), host="127.0.0.1", port=cfg.port, log_level="warning")
