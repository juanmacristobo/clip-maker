import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import moments, mute, render, subtitles, youtube
from app.config import MAX_CLIP, Settings
from app.main import create_app
from app.reframe import OUT_H, OUT_W, Analyzer, compose


def seg(start, end, text):
    parts = text.split()
    step = (end - start) / len(parts)
    return {"start": start, "end": end, "text": text,
            "words": [{"start": start + i * step, "end": start + (i + 1) * step, "text": t} for i, t in enumerate(parts)]}


SEGMENTS = [seg(i * 6.0, i * 6.0 + 5, f"Frase número {i} del vlog.") for i in range(20)]


@pytest.mark.parametrize("url,expected", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3", "dQw4w9WgXcQ"), ("youtu.be/dQw4w9WgXcQ?si=x", "dQw4w9WgXcQ"),
    ("https://youtube.com/live/dQw4w9WgXcQ", "dQw4w9WgXcQ"), ("https://evil.com/watch?v=dQw4w9WgXcQ", None),
    ("https://youtube.com/@canal", None), ("hola", None)])
def test_youtube_links(url, expected):
    assert youtube.video_id(url) == expected


def test_parse_answer_with_text_around():
    text = 'Claro [acá va]:\n```json\n{"momentos":[{"desde":1,"hasta":3}]}\n```'
    assert moments.parse_answer(text) == [{"desde": 1, "hasta": 3}]
    with pytest.raises(ValueError):
        moments.parse_answer("no encontré nada")


def test_clips_respect_limits():
    found = [{"desde": 0, "hasta": 15, "puntaje": 9}, {"desde": 2, "hasta": 4, "puntaje": 5},
             {"desde": 12, "hasta": 15, "puntaje": "8"}, {"desde": 18, "hasta": 99, "puntaje": 10}]
    clips = moments.to_clips(found, SEGMENTS, 120)
    assert len(clips) == 2  # uno se pisa y otro tiene líneas que no existen
    assert all(c["end"] - c["start"] <= MAX_CLIP for c in clips)


def test_candidates_have_valid_lengths():
    found = moments.candidates(SEGMENTS)
    assert found
    for a, b in found:
        assert 15 <= SEGMENTS[b]["end"] - SEGMENTS[a]["start"] <= MAX_CLIP - 2


def test_basic_engine_works_without_ai():
    assert moments.to_clips(moments.ask_basic(SEGMENTS), SEGMENTS, 120)


def test_subtitles_highlight_one_word_and_escape():
    words = [{"start": 0, "end": .5, "text": "Hola"}, {"start": .5, "end": 1, "text": "{mundo}."}]
    ass = subtitles.build_ass(words, "un título", 2)
    lines = [x for x in ass.splitlines() if ",Sub," in x and x.startswith("Dialogue")]
    assert len(lines) == 2 and all(x.count("&H0000E5FF&") == 1 for x in lines)
    assert "}mundo{" in ass and "un título" in ass


def test_retime_keeps_times():
    same = subtitles.retime(SEGMENTS[0], "Frase numero cero del blog.")
    assert [w["start"] for w in same["words"]] == [w["start"] for w in SEGMENTS[0]["words"]]
    more = subtitles.retime(SEGMENTS[0], "una frase con bastantes más palabras")
    assert len(more["words"]) == 6 and more["words"][-1]["end"] == pytest.approx(5, abs=.01)


def test_silence_cut_and_word_times():
    audio = np.random.default_rng(1).normal(0, .2, (render.RATE * 6, 2)).astype(np.float32)
    audio[render.RATE * 2:render.RATE * 4] = 0
    words = [{"start": 0.5, "end": 1, "text": "a"}, {"start": 5, "end": 5.5, "text": "b"}]
    quiet = render.quiet_parts(audio, words)
    assert len(quiet) == 1 and quiet[0] == pytest.approx((2.15, 3.85), abs=.06)
    ranges = render.keep_ranges(6, quiet, 25)
    moved = render.map_words(words, ranges, 25)
    assert moved[1]["start"] == pytest.approx(5 - 1.7, abs=.1)
    # Si alguien habla bajito en ese tramo, no se corta
    assert not render.quiet_parts(audio, words + [{"start": 2.5, "end": 3.5, "text": "susurro"}])


@pytest.mark.parametrize("size", [(640, 360), (360, 640), (480, 360)])
def test_vertical_output_for_any_shape(size):
    w, h = size
    frame = np.random.default_rng(2).integers(0, 255, (h, w, 3), np.uint8)
    analyzer = Analyzer(w, h)
    for _ in range(60):
        analyzer.add(frame)
    shots = analyzer.shots(25, w / h)
    assert shots[0].first == 0 and shots[-1].last == 60
    assert compose(frame, shots[0], 10, 1.1).shape == (OUT_H, OUT_W, 3)


def test_free_name_never_overwrites(tmp_path):
    (tmp_path / "hola qué tal.mp4").write_text("x")
    assert render.free_name(tmp_path, "hola: ¿qué tal?").name == "hola ¿qué tal.mp4"
    assert render.free_name(tmp_path, "hola qué tal").name == "hola qué tal (2).mp4"


@pytest.fixture
def client(tmp_path):
    cfg = Settings(0, tmp_path / "data", tmp_path / "vlogs", tmp_path / "out", tmp_path / "yt", "x", "http://127.0.0.1:1", "x", "no-existe", "Arial")
    app = create_app(cfg, start_worker=False)
    return TestClient(app)


def test_api_flow(client):
    store = client.app.state.store
    assert client.post("/api/projects", json={"file": "C:/no/existe.mp4"}).status_code == 400
    assert client.post("/api/projects", json={"url": "https://evil.com"}).status_code == 400
    pid = client.post("/api/projects", json={"url": "https://youtu.be/dQw4w9WgXcQ"}).json()["id"]
    assert client.get(f"/api/projects/{pid}/prompt").status_code == 409
    store.update(pid, status="listo", segments=SEGMENTS, info={"duration": 120.0}, used="pegar")
    answer = json.dumps({"momentos": [{"desde": 0, "hasta": 4, "titulo": "t", "motivo": "m", "puntaje": 8}]})
    assert client.post(f"/api/projects/{pid}/answer", json={"text": answer}).json() == {"count": 1}
    clip = client.get(f"/api/projects/{pid}").json()["clips"][0]
    base = f"/api/projects/{pid}/clips/{clip['id']}"
    assert client.post(base, json={"end": 90}).status_code == 400
    assert client.post(base, json={"title": "nuevo", "zoom": False}).json()["zoom"] is False
    client.post(base + "/make", json={})
    assert client.post(base, json={"title": "otro"}).status_code == 400
    # Al reabrir la app, lo que quedó a medias se puede volver a aprobar
    store.flush()
    again = type(store)(store.cfg)
    assert again.items[pid]["clips"][0]["status"] == "propuesto"


def test_other_hosts_are_rejected(client):
    assert client.get("/api/state", headers={"host": "evil.com"}).status_code == 400


def test_mute_rules():
    rules = mute.parse("mierda\npelotud*\nme voy a matar\ncogí\n#blog\n\n*")
    find = lambda text: sorted(mute.find([{"text": t} for t in text.split()], rules))  # noqa: E731
    assert find("¡Qué Mierda, pelotudos!") == [1, 2]
    assert find("ay me voy a matar") == [4]  # de una frase, solo las palabras con peso
    assert find("me voy a casa del blog") == []
    assert mute.hide("¡Mierda!") == "¡M**rda!" and mute.hide("puto") == "p*to"
    # No toca palabras que solo se parecen
    default = mute.parse(mute.DEFAULT)
    text = "la reputación del computadora disputa conchabado torta negro mataron"
    assert not mute.find([{"text": t} for t in text.split()], default)
    assert len(mute.find([{"text": t} for t in "Puto, puta trolo ¡trola!".split()], default)) == 4


def test_only_the_middle_of_the_word_is_muted():
    audio = np.ones((render.RATE * 3, 2), np.float32)
    out = render.silence_words(audio, [{"start": 1.0, "end": 1.4, "text": "x"}], {0})
    at = lambda s: out[int(render.RATE * s), 0]  # noqa: E731
    assert at(1.2) == 0 and at(1.15) == 0 and at(1.25) == 0
    assert at(1.05) == at(1.35) == at(0.9) == at(1.5) == 1
    assert audio.min() == 1


def test_word_list_is_saved(client):
    assert "trola" in client.get("/api/words").json()["text"]
    client.post("/api/words", json={"text": "vlog"})
    store = client.app.state.store
    pid = client.post("/api/projects", json={"url": "https://youtu.be/dQw4w9WgXcQ"}).json()["id"]
    store.update(pid, status="listo", segments=SEGMENTS, info={"duration": 120.0})
    clip = store.add_clip(pid, 0)
    assert client.get(f"/api/projects/{pid}").json()["muted"][clip["id"]] == ["vlog"] * 5


def test_phrases_are_short_and_keep_every_word():
    from app.transcribe import Word, phrases
    text = ("Pobre Maxi, es el trauma de muchos niños como yo, buscar a su familia. ¿Dónde están? " + "bla " * 30).split()
    words = [Word(i * .3, i * .3 + .25, t) for i, t in enumerate(text)]
    found = phrases(words)
    assert [w.text for s in found for w in s.words] == text
    assert max(len(s.words) for s in found) <= 14
    assert "¿Dónde están?" in [s.text for s in found]


def test_live_stats(client):
    found = client.get("/api/stats").json()
    assert 0 <= found["cpu"] <= 100 and found["ram"]["total"] > 0 and "gpu" in found


def test_step_times_are_recorded(client):
    store = client.app.state.store
    pid = client.post("/api/projects", json={"url": "https://youtu.be/dQw4w9WgXcQ"}).json()["id"]
    store.update(pid, step="Preparando la vista previa")
    store.update(pid, persist=False, progress=0.5)
    found = client.get(f"/api/projects/{pid}").json()
    assert [t[0] for t in found["times"]] == ["Preparando la vista previa"] and found["now"] >= found["times"][0][1]


VID = "https://youtu.be/dQw4w9WgXc"


def ready_project(client):
    store = client.app.state.store
    pid = client.post("/api/projects", json={"url": VID + "Q"}).json()["id"]
    store.update(pid, status="listo", segments=SEGMENTS, info={"duration": 120.0}, used="pegar")
    return store, pid


def test_texts_are_cleaned():
    got = moments.texts({"titulos": ["«Uno»", "uno", 3, "dos"], "titulo": "tres", "descripcion": "Hola. #vlog",
                         "hashtags": ["#Colegio Viejo", "vlog", "vlog", "123", None]})
    assert got == {"title": "Uno", "titles": ["Uno", "dos", "tres"], "description": "Hola.", "hashtags": ["colegioviejo", "vlog"]}
    assert moments.texts({"titulos": "mal", "hashtags": "mal"})["titles"] == []


def test_style_changes_subtitles(client):
    assert client.post("/api/style", json={"font": "Inventada"}).status_code == 400
    assert client.post("/api/style", json={"color": "rojo"}).status_code == 400
    style = client.post("/api/style", json={"highlight": "#112233", "position": "arriba", "size": "grande"}).json()
    ass = subtitles.build_ass([{"start": 0, "end": 1, "text": "hola"}], "", 2, style, ("vlog completo", 2, 4))
    assert "&H00332211&" in ass and "pos(540,620)" in ass and ",102," in ass
    assert "0:00:02.00,0:00:04.00,Final" in ass and "pos(540,960)" in ass
    assert client.get("/api/style").json()["style"] == style


def test_taste_learns_and_forgets(client):
    store, pid = ready_project(client)
    a, b = store.add_clip(pid, 0), store.add_clip(pid, 60)
    client.post(f"/api/projects/{pid}/clips/{a['id']}/make", json={})
    base = f"/api/projects/{pid}/clips/{b['id']}"
    client.post(base, json={"status": "descartado"})
    assert client.get("/api/state").json()["taste"] == {"liked": 1, "disliked": 1}
    assert "Aprobó: «Frase número 0" in client.get(f"/api/projects/{pid}/prompt").json()["text"]
    assert type(store)(store.cfg).taste.counts() == {"liked": 1, "disliked": 1}
    client.post(base, json={"status": "propuesto"})
    assert store.taste.counts() == {"liked": 1, "disliked": 0}
    client.post("/api/taste/forget")
    assert store.taste.examples() == "" and type(store)(store.cfg).taste.counts()["liked"] == 0


def test_queue_of_links(client):
    store = client.app.state.store
    assert client.post("/api/queue", json={"text": VID + "Q\nhttps://evil.com"}).status_code == 400
    assert not store.items
    ids = client.post("/api/queue", json={"text": f"{VID}Q\n{VID}Q\n {VID}R"}).json()["ids"]
    assert len(ids) == 2
    done = []
    store.prepare = done.append
    client.post(f"/api/projects/{ids[0]}/leave-queue")
    client.post(f"/api/projects/{ids[0]}/retry")  # vuelve al final, sin hacerse dos veces
    store.put(0, ids[1], lambda: done.append("short"))
    while not store.jobs.empty():
        _, _, pid, job = store.jobs.get_nowait()
        store._run(pid, job)
    assert done == ["short", ids[1], ids[0]]


def test_one_failure_does_not_stop_the_queue(client):
    store = client.app.state.store
    ids = client.post("/api/queue", json={"text": f"{VID}Q {VID}R"}).json()["ids"]
    done = []

    def prepare(pid):
        if pid == ids[0]:
            raise RuntimeError("falló")
        done.append(pid)
    store.prepare = prepare
    while not store.jobs.empty():
        _, _, pid, job = store.jobs.get_nowait()
        store._run(pid, job)
    assert store.items[ids[0]]["error"] == "falló" and done == [ids[1]]


def test_unfinished_vlogs_continue_but_not_forever(client):
    store = client.app.state.store
    pid = client.post("/api/projects", json={"url": VID + "Q"}).json()["id"]
    for expected in ("trabajando", "trabajando", "error"):
        store.flush()
        store = type(store)(store.cfg)
        store.save(store.items[pid])
        assert store.items[pid]["status"] == expected


def test_text_file_next_to_the_short(client, tmp_path):
    store, pid = ready_project(client)
    clip = store.add_clip(pid, 0)
    out = tmp_path / "corto.mp4"
    out.write_bytes(b"x")
    store.update_clip(pid, clip["id"], status="listo", output=str(out))
    client.post(f"/api/projects/{pid}/clips/{clip['id']}", json={"title": "un puto título", "description": "Qué día", "hashtags": ["#Vlog", "a b"]})
    side = tmp_path / "corto.json"
    assert json.loads(side.read_text(encoding="utf-8")) == {"app": "clip-maker", "title": "un p*to título", "description": "Qué día", "hashtags": ["vlog", "ab"]}
    side.write_text('{"de": "otro"}')
    client.post(f"/api/projects/{pid}/clips/{clip['id']}", json={"description": "Otra"})
    assert side.read_text() == '{"de": "otro"}'


def test_writing_texts_keeps_the_chosen_title(client, monkeypatch):
    store, pid = ready_project(client)
    clip = store.add_clip(pid, 0)
    store.update_clip(pid, clip["id"], title="mío")
    assert client.post(f"/api/projects/{pid}/write").status_code == 409  # sin Ollama avisa
    monkeypatch.setattr(moments, "write_texts", lambda *a: {"title": "a", "titles": ["a", "b"], "description": "d", "hashtags": ["x"]})
    monkeypatch.setattr(moments, "unload", lambda cfg: None)
    store._write(pid, [clip["id"]])
    assert (clip["title"], clip["titles"], clip["description"], clip["writing"]) == ("mío", ["a", "b"], "d", False)


@pytest.fixture
def maker(client, monkeypatch):
    store, pid = ready_project(client)
    store.cfg.output_dir.mkdir(exist_ok=True)
    clip = store.add_clip(pid, 0)
    count = iter(range(1, 99))

    def fake(video, info, clip, words, out, *_):
        part = out.with_name(out.name + ".part")
        part.write_text("v" * next(count))
        try:
            render.patiently(lambda: render.os.replace(part, out), 0.5)
        except PermissionError:
            out = render.free_name(out.parent, out.stem)
            render.os.replace(part, out)
        return {"file": str(out), "duration": 1}
    monkeypatch.setattr(render, "render", fake)

    def make(**changes):
        if changes:
            store.edit_clip(pid, clip["id"], changes)
        store.make(pid, clip["id"])
        return clip, sorted(p.name for p in store.cfg.output_dir.iterdir())
    return store, pid, make, monkeypatch


def test_new_version_replaces_the_old_one(maker):
    store, pid, make, monkeypatch = maker
    out = store.cfg.output_dir
    (out / "ajeno.mp4").write_text("no tocar")
    assert make(title="uno")[1] == ["ajeno.mp4", "uno.json", "uno.mp4"]
    store.edit_clip(pid, store.items[pid]["clips"][0]["id"], {"zoom": False})
    assert len(store.changed(pid)) == 1
    clip, files = make()
    assert files == ["ajeno.mp4", "uno.json", "uno.mp4"] and (out / "uno.mp4").read_text() == "vv"
    assert store.changed(pid) == []
    assert make(title="dos")[1] == ["ajeno.mp4", "dos.json", "dos.mp4"]
    assert make(title="ajeno")[1] == ["ajeno (2).json", "ajeno (2).mp4", "ajeno.mp4"]
    assert (out / "ajeno.mp4").read_text() == "no tocar"

    # Si el nuevo falla, el anterior queda
    def fail(*_):
        raise RuntimeError("falló")
    monkeypatch.setattr(render, "render", fail)
    clip, files = make(title="tres")
    assert clip["status"] == "error" and "ajeno (2).mp4" in files and clip["output"].endswith("ajeno (2).mp4")


def test_a_file_changed_by_someone_else_is_kept(maker):
    store, _, make, _ = maker
    make(title="uno")
    (store.cfg.output_dir / "uno.mp4").write_text("editado a mano en otro programa")
    assert "uno (2).mp4" in make()[1]
    assert (store.cfg.output_dir / "uno.mp4").read_text().startswith("editado")


@pytest.mark.skipif(render.os.name != "nt", reason="solo Windows bloquea archivos abiertos")
def test_old_video_open_in_a_player(maker):
    store, _, make, monkeypatch = maker
    wait = render.patiently
    monkeypatch.setattr(render, "patiently", lambda action, seconds=0: wait(action, 0.4))
    make(title="uno")
    with open(store.cfg.output_dir / "uno.mp4"):
        clip, files = make()
        assert clip["status"] == "listo" and {"uno.mp4", "uno (2).mp4"} <= set(files) and clip["leftover"] == "uno.mp4"


def test_gaps_between_phrases():
    from app.transcribe import Word, find_gaps, inside
    assert find_gaps([(3, 5), (5.5, 9), (20, 22)], 23) == [(0.0, 3), (9, 20)]
    assert find_gaps([], 10) == [(0.0, 10)] and find_gaps([(0, 10)], 10) == []
    words = [Word(8.6, 8.95, "vieja"), Word(8.9, 9.4, "nueva"), Word(19.8, 20.3, "vieja")]
    assert [(w.text, w.start) for w in inside(words, (9, 20))] == [("nueva", 9)]


def test_listening_again_only_adds(client, monkeypatch):
    from app import transcribe
    store, pid = ready_project(client)
    lines = [seg(0, 5, "uno dos"), seg(20, 25, "tres cuatro")]
    store.update(pid, segments=lines, source="no está")
    base = f"/api/projects/{pid}"
    assert client.get(base).json()["gaps"] == 2
    client.post(base + "/text", json={"index": 1, "start": 20, "text": "corregido a mano"})
    clip = store.add_clip(pid, 10)
    asked = []

    def fake(wav, model, vocabulary, on_progress, gaps):
        asked.extend(gaps)
        return [seg(8, 10, "frase nueva"), seg(21, 23, "se pisa")]
    monkeypatch.setattr(transcribe, "extract_audio", lambda *a: None)
    monkeypatch.setattr(transcribe, "transcribe_apart", fake)
    client.post(base + "/listen", json={})
    assert client.get(base).json()["listening"]
    store._listen_again(pid)
    got = client.get(base).json()
    assert asked == [(5, 20), (25, 120.0)]
    assert [s["text"] for s in got["segments"]] == ["uno dos", "frase nueva", "corregido a mano"]
    assert got["heard"] == 1 and got["gaps"] == 0 and not got["listening"] and got["clips"] == [clip]
    # La pantalla vieja manda el número de línea anterior: igual corrige la frase correcta
    client.post(base + "/text", json={"index": 1, "start": 20, "text": "otra vez"})
    assert [s["text"] for s in store.items[pid]["segments"]] == ["uno dos", "frase nueva", "otra vez"]
    assert client.post(base + "/text", json={"index": 1, "start": 99, "text": "x"}).status_code == 400

    # Si falla, queda todo como estaba y el botón sigue disponible
    def fail(*_):
        raise RuntimeError("sin placa")
    store.update(pid, heard=None)
    monkeypatch.setattr(transcribe, "transcribe_apart", fail)
    store._listen_again(pid)
    got = client.get(base).json()
    assert len(got["segments"]) == 3 and "sin placa" in got["note"] and got["gaps"] and got["status"] == "listo"


def test_photo_for_the_end_card(client):
    import cv2
    store, pid = ready_project(client)
    clip = store.add_clip(pid, 0)
    assert client.get("/api/style").json()["photo"] == ""
    assert client.get("/api/style/photo").status_code == 404
    before = store.fingerprint(pid, clip)
    assert client.post("/api/style/photo", content=b"no es una imagen").status_code == 400
    assert client.post("/api/style/photo", content=b"").status_code == 400
    assert client.post("/api/style/photo", content=b"x" * (20 * 1024 * 1024 + 1)).status_code == 413
    wide = np.zeros((300, 700, 3), np.uint8)
    wide[:, 200:500] = (0, 0, 255)  # el centro, en rojo
    got = client.post("/api/style/photo", content=cv2.imencode(".jpg", wide)[1].tobytes()).json()["photo"]
    assert got and client.get("/api/style").json()["photo"] == got
    saved = cv2.imread(str(store.style.photo))
    assert saved.shape == (480, 480, 3) and saved[240, 10, 2] > 200
    assert store.fingerprint(pid, clip) != before  # avisa que el short se puede actualizar

    photo = render.load_photo(store.style.photo, 150)
    picture = render.put_photo(np.zeros((1920, 1080, 3), np.uint8), photo, 640)
    assert picture[640, 540, 2] > 200 and picture[640, 540, 1] < 30      # la foto
    assert picture[640 - 147, 540].min() > 240                          # el borde blanco
    assert not picture[640 - 140, 540 - 140].any()                      # afuera del círculo no toca nada
    ass = subtitles.build_ass([], "", 2, None, ("vlog completo", 2, 4), 995)
    assert "\\an8\\pos(540,995)" in ass

    client.post("/api/style/photo/remove")
    assert store.fingerprint(pid, clip) == before and render.load_photo(store.style.photo, 150) is None


def test_subtitles_are_plain():
    cases = {"¿Qué": "qué", "Hola,": "hola", "hacés?": "hacés?", "¡No!": "no", "«Ñandú»...": "ñandú", "P*to.": "p*to",
             "10:30,": "10:30", "3,5": "3,5", "50%": "50%", "ex-novio": "ex novio", "—": "", "...": "", "{mundo}": "mundo"}
    assert {k: subtitles.plain(k) for k in cases} == cases
    words = [{"start": 0, "end": 1, "text": "¿Venís"}, {"start": 1, "end": 2, "text": "Vos?"}, {"start": 2, "end": 3, "text": "—"}]
    ass = subtitles.build_ass(words, "El Título, igual.", 3)
    assert "venís" in ass and "vos?" in ass and "¿" not in ass and "El Título, igual." in ass
