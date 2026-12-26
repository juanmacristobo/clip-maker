"use strict";
const view = document.getElementById("view");
const ENGINE = { claude: "Claude, con tu suscripción", ollama: "IA de tu PC (Ollama)", basico: "Básico, sin IA", pegar: "Respuesta pegada" };
const STEPS = ["Bajando el vlog de YouTube", "Preparando la vista previa", "Escuchando y transcribiendo", "Buscando los mejores momentos", "Escribiendo títulos y descripciones"];
let state = null, project = null, selected = null, timer = null, stopAt = null, lastDraw = "";

// Crea un elemento. El texto siempre va como texto, nunca como HTML.
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter(k => k !== null && k !== undefined && k !== false));
  return el;
}
function toast(text) {
  const t = document.getElementById("toast");
  t.textContent = text; t.className = "show";
  clearTimeout(toast.t); toast.t = setTimeout(() => t.className = "", 4500);
}
async function api(path, body) {
  const res = await fetch("/api/" + path, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Algo no salió bien. Probá de nuevo.");
  return data;
}
const act = fn => async e => {
  const b = e.currentTarget; if (b?.tagName === "BUTTON") b.disabled = true;
  try { await fn(e); } catch (err) { toast(err.message === "Failed to fetch" ? "Clip Maker está cerrado. Abrilo con iniciar.bat." : err.message); }
  if (b) b.disabled = false;
};
const show = (...kids) => view.replaceChildren(...kids.flat().filter(Boolean));
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

async function home() {
  clearTimeout(timer); project = null; selected = null; stopAt = null; lastDraw = ""; location.hash = "";
  state = await api("state");
  look = await api("style").catch(() => null);
  const url = h("textarea", { className: "links", rows: 2, placeholder: "https://www.youtube.com/watch?v=…", "aria-label": "Links de YouTube, uno por línea" });
  const start = body => act(async () => { location.hash = (await api("projects", body())).id; });
  const go = act(async () => {
    const { ids } = await api("queue", { text: url.value });
    if (ids.length === 1) { location.hash = ids[0]; return; }
    toast(`${ids.length} vlogs en la cola. Se procesan de a uno.`); await home();
  });
  const vocab = h("textarea", { value: (await api("vocabulary").catch(() => ({ text: "" }))).text, "aria-label": "Palabras que usás en tus vlogs" });
  const words = h("textarea", { value: (await api("words")).text, "aria-label": "Palabras a censurar" });
  const path = h("input", { type: "text", placeholder: "D:\\videitos\\…\\video.mp4", "aria-label": "Ruta del archivo" });
  const projects = h("section", {}, projectList());
  show(
    h("h1", {}, "¿De qué vlog sacamos shorts?"),
    h("p", { className: "muted" }, "Pegá un link o elegí un archivo. Te propongo momentos y vos decidís cuáles se generan."),
    url, h("div", { className: "row" }, h("button", { className: "primary", onclick: go }, "Buscar momentos"),
      h("span", { className: "muted small" }, "Podés pegar varios links, uno por línea, y dejarlos procesando a la noche. La PC no se suspende mientras trabaja.")),
    projects,
    h("h2", {}, "Vlogs en tu carpeta"),
    h("p", { className: "muted small" }, state.vlogs_dir),
    state.files.length ? h("div", { className: "list" }, state.files.map(f =>
      h("button", { className: "item", onclick: start(() => ({ file: f.path })) },
        h("span", {}, f.name), h("span", { className: "muted small" }, f.mb > 999 ? `${(f.mb / 1000).toFixed(1)} GB` : `${f.mb} MB`))))
      : h("p", {}, "No hay videos en esta carpeta."),
    h("details", {}, h("summary", {}, "Usar un archivo de otra carpeta"),
      h("div", { className: "row" }, path, h("button", { onclick: start(() => ({ file: path.value })) }, "Usar este archivo"))),
    look ? styleSettings() : null,
    state.taste ? tasteSettings() : null,
    h("details", {}, h("summary", {}, "Palabras que usás en tus vlogs"),
      h("p", { className: "muted small" }, "Ayudan a transcribir mejor. Sumá nombres de amigos, lugares y expresiones, separados por comas. Vale para los próximos vlogs."),
      vocab, h("button", { onclick: act(async () => { await api("vocabulary", { text: vocab.value }); toast("Vocabulario guardado."); }) }, "Guardar vocabulario")),
    h("details", {}, h("summary", {}, "Palabras que se censuran"),
      h("p", { className: "muted small" }, "A estas palabras se les corta un pedacito del audio y del subtítulo (p*to): no se escuchan enteras, pero se entienden. TikTok no publica una lista oficial, así que ajustala a lo que te pase. Una palabra o frase por línea. Con * al final vale cualquier terminación. Las que empiezan con # están apagadas."),
      words, h("button", { onclick: act(async () => { await api("words", { text: words.value }); toast("Lista guardada."); }) }, "Guardar lista")));
  const watch = async () => {
    if (!projects.isConnected) return;
    if (!document.hidden) try { state = await api("state"); projects.replaceChildren(...projectList()); } catch { /* se prueba de nuevo */ }
    if (state.projects.some(p => p.status === "trabajando")) timer = setTimeout(watch, 3000);
  };
  if (state.projects.some(p => p.status === "trabajando")) timer = setTimeout(watch, 3000);
}
function projectList() {
  if (!state.projects.length) return [];
  const waiting = p => p.status === "trabajando" && p.step === "En espera";
  const detail = p => waiting(p) ? "En la cola" : p.status === "trabajando" ? p.step + (p.progress > 0 ? `, ${Math.floor(p.progress * 100)} %` : "")
    : p.status === "error" ? p.error || "Con error" : `${p.clips} momentos, ${p.done} ${p.done === 1 ? "generado" : "generados"}`;
  return [h("h2", {}, "Tus vlogs"), h("div", { className: "list" }, state.projects.map(p => h("div", { className: "entry" },
    h("button", { className: "item", onclick: () => location.hash = p.id }, h("span", {}, p.title), h("span", { className: "muted small" }, detail(p))),
    waiting(p) ? h("button", { className: "small", "aria-label": `Sacar de la cola ${p.title}`, onclick: act(async () => { await api(`projects/${p.id}/leave-queue`, {}); await home(); }) }, "Sacar") : null)))];
}

let look = null;  // estilo de los subtítulos
const THIN = ["Verdana", "Comic Sans MS", "Georgia"];
function styleSettings() {
  const s = { ...look.style };
  const word = t => h("span", {}, t), sample = h("p", { className: "sample" }, word("así se van"), " ", word("a ver"));
  const paint = () => {
    const [a, b] = sample.querySelectorAll("span");
    Object.assign(sample.style, { fontFamily: `"${s.font}"`, fontSize: look.sizes[s.size] / 2.6 + "px", fontWeight: THIN.includes(s.font) ? 700 : 400 });
    a.style.color = s.color; b.style.color = s.highlight;
  };
  const set = (key, value) => act(async e => { s[key] = value(e.target); paint(); paintCard(); look.style = await api("style", { [key]: s[key] }); Object.assign(s, look.style); });
  const color = (key, label) => h("label", { className: "field" }, label, h("input", { type: "color", value: s[key], onchange: set(key, t => t.value) }));
  const pick = (key, label, options) => { const el = h("select", { onchange: set(key, t => t.value) }, options.map(([v, t]) => h("option", { value: v }, t))); el.value = s[key]; return h("label", { className: "field" }, label, el); };
  const check = (key, label) => h("label", { className: "check" }, h("input", { type: "checkbox", checked: s[key], onchange: set(key, t => t.checked) }), label);
  // Foto de la tarjeta final. Con la app sin reiniciar todavía no existe, y no se muestra.
  const card = h("div", { className: "endcard", role: "img", "aria-label": "Así se ve la tarjeta final" }), buttons = h("div", { className: "row" });
  const file = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", hidden: true, onchange: act(async () => {
    const chosen = file.files[0]; file.value = ""; if (!chosen) return;
    const res = await fetch("/api/style/photo", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: chosen }), data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "No pude guardar la foto. Probá de nuevo.");
    look.photo = data.photo; paintCard(); toast("Foto guardada.");
  }) });
  function paintCard() {
    card.hidden = !s.end_on || !(look.photo || s.end_text.trim());
    card.style.fontFamily = `"${s.font}"`;
    card.replaceChildren(...[look.photo ? h("img", { src: "/api/style/photo?" + look.photo, alt: "" }) : null, h("span", {}, s.end_text)].filter(Boolean));
    buttons.replaceChildren(...[h("button", { onclick: () => file.click() }, look.photo ? "Cambiar la foto" : "Elegir foto de perfil"),
      look.photo ? h("button", { onclick: act(async () => { look.photo = (await api("style/photo/remove", {})).photo; paintCard(); }) }, "Sacar la foto") : null].filter(Boolean));
  }
  paint(); paintCard();
  return h("details", { open: openCards.has("style"), ontoggle: e => e.target.open ? openCards.add("style") : openCards.delete("style") },
    h("summary", {}, "Estilo de los subtítulos y tarjeta final"),
    h("p", { className: "muted small" }, "Se guarda solo y vale para los shorts que generes desde ahora. Los subtítulos van en minúscula y sin puntuación, salvo el signo «?»."), sample,
    h("div", { className: "options" }, color("highlight", "Palabra que se dice"), color("color", "Resto del texto"),
      pick("font", "Tipografía", look.fonts.map(f => [f, f])), pick("size", "Tamaño", [["chico", "Chico"], ["normal", "Normal"], ["grande", "Grande"]]),
      pick("position", "Posición", [["arriba", "Arriba"], ["centro", "Centro"], ["abajo", "Abajo"]])),
    h("div", { style: "margin-top:14px" }, check("end_on", "Agregar tarjeta final de 2 segundos")),
    h("label", { className: "field" }, "Texto de la tarjeta", h("input", { type: "text", maxLength: 70, value: s.end_text, onchange: set("end_text", t => t.value) })),
    look.photo === undefined ? null : [file, buttons, card],
    h("p", { className: "muted small" }, "Si el short ya llega a 40 segundos, la tarjeta aparece sobre el final en vez de sumar tiempo. También se puede apagar en cada short."));
}
function tasteSettings() {
  const { liked, disliked } = state.taste;
  return h("details", {}, h("summary", {}, "Lo que aprendió de tu gusto"),
    h("p", { className: "small" }, liked + disliked ? `Aprobaste ${liked} y descartaste ${disliked}. Los últimos se usan como ejemplo para puntuar los momentos nuevos.`
      : "Todavía nada. Cuando apruebes o descartes momentos, se usan como ejemplo para elegir los próximos."),
    liked + disliked ? h("button", { onclick: act(async () => { if (confirm("¿Olvidar lo aprendido? No borra ningún short.")) { await api("taste/forget", {}); await home(); } }) }, "Olvidar lo aprendido") : null);
}

async function open(id) {
  clearTimeout(timer);
  state = state || await api("state");
  look = look || await api("style").catch(() => null);
  try { project = await api("projects/" + id); } catch (e) { toast(e.message); return home(); }
  if (location.hash.slice(1) !== id) return;
  // No redibuja mientras estás escribiendo, ni si no cambió nada
  const now = JSON.stringify(project), typing = [...view.querySelectorAll("input:focus:not([type=checkbox]), textarea:focus")].some(x => !x.closest(".player"));
  if (now !== lastDraw && !(typing && project.status === "listo")) { lastDraw = now; draw(); }
  const busy = project.status === "trabajando" || project.clips.some(c => project.listening || c.writing || ["en cola", "generando"].includes(c.status));
  if (busy) timer = setTimeout(() => open(id), 1200);
}
const refresh = () => { lastDraw = ""; document.activeElement?.blur(); return open(project.id); };

const span = s => s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${String(Math.round(s % 60)).padStart(2, "0")} s`;
// Los pasos, con el tiempo que llevó cada uno y lo que falta del actual
function stages(p) {
  const times = p.times || [], now = p.now || Date.now() / 1000, spent = {};
  times.forEach(([step, at], i) => { spent[step] = (spent[step] || 0) + ((times[i + 1]?.[1] ?? now) - at); });
  const steps = p.url ? STEPS : STEPS.slice(1), current = steps.indexOf(p.step);
  return h("div", {},
    current < 0 ? h("p", {}, "En la cola: hay otro trabajo antes.") : null,
    current < 0 && p.step === "En espera" ? h("button", { onclick: act(async () => { await api(`projects/${p.id}/leave-queue`, {}); await refresh(); }) }, "Sacar de la cola") : null,
    h("ol", { className: "stages" }, steps.map((s, i) => {
      const on = i === current, used = spent[s], left = on && p.progress > 0.05 && used > 5 ? used * (1 - p.progress) / p.progress : 0;
      return h("li", { className: on ? "on" : i < current ? "done" : "" },
        h("div", { className: "top" }, h("span", {}, s),
          h("span", { className: "muted small" }, on ? `${p.progress > 0 ? Math.floor(p.progress * 100) + " %, " : ""}${used ? span(used) : ""}`
            : i < current ? (used ? `Listo en ${span(used)}` : "Listo") : "Pendiente")),
        on ? h("progress", p.progress > 0 ? { value: p.progress, max: 1 } : {}) : null,
        left ? h("p", { className: "muted small" }, `Faltan unos ${span(left)} de este paso.`) : null);
    })),
    times.length ? h("p", { className: "muted small" }, `Tiempo total: ${span(now - times[0][1])}.`) : null);
}

// Uso de la PC en vivo. Se actualiza solo mientras está en pantalla.
const pc = h("section", { className: "pc", "aria-label": "Uso de la PC" });
async function measure() {
  if (pc.isConnected && !document.hidden) {
    try {
      const s = await api("stats");
      const meter = (name, percent, detail) => h("div", {}, h("div", { className: "top small" }, h("span", {}, name), h("span", { className: "muted" }, detail)),
        percent === null ? null : h("meter", { min: 0, max: 100, value: percent, "aria-label": name }));
      pc.replaceChildren(h("h2", {}, "Tu PC ahora"), h("div", { className: "meters" },
        meter("Procesador", s.cpu, `${Math.round(s.cpu)} %`),
        meter("Memoria", s.ram.percent, `${s.ram.used} de ${s.ram.total} GB`),
        s.gpu ? meter("Placa de video", s.gpu.percent, `${Math.round(s.gpu.percent)} %`) : "",
        s.gpu ? meter("Memoria de la placa", 100 * s.gpu.used / s.gpu.total, `${s.gpu.used} de ${s.gpu.total} GB`) : "",
        meter("Discos", null, `Lee ${Math.round(s.disk.read)} MB/s, escribe ${Math.round(s.disk.write)} MB/s`)),
        h("p", { className: "muted small" }, "Es el uso total, con todos tus programas."));
    } catch { pc.replaceChildren(); }
  }
  setTimeout(measure, 2000);
}
measure();

function draw() {
  const p = project;
  if (p.status !== "listo") {
    show(h("h1", {}, p.title),
      p.status === "error"
        ? h("div", {}, h("p", { className: "bad" }, p.error),
            h("button", { className: "primary", onclick: act(async () => { await api(`projects/${p.id}/retry`, {}); await refresh(); }) }, "Reintentar"))
        : h("div", {}, stages(p),
            h("p", { className: "muted small" }, "Podés cerrar esta página y volver más tarde, pero dejá abierta la ventana negra."), pc));
    return;
  }
  const old = view.querySelector(".player");
  const player = old && old.dataset.id === p.id ? old : makePlayer();
  const shown = p.clips.filter(c => c.status !== "descartado"), gone = p.clips.length - shown.length;
  const pending = shown.filter(c => c.status === "propuesto");
  const list = h("section", {},
    p.note ? h("p", { className: "bad small" }, p.note) : null,
    p.listening ? h("div", {}, h("p", { className: "small" }, "Escuchando las partes sin subtítulos…"), h("progress", p.progress > 0 ? { value: p.progress, max: 1 } : {}))
      : p.gaps ? h("div", {}, h("p", { className: "small" }, `Hay ${p.gaps} ${p.gaps === 1 ? "parte" : "partes"} del vlog sin subtítulos. Puede ser silencio o música, o diálogo que no se escuchó. Tus correcciones y tus shorts quedan como están.`),
        h("p", {}, h("button", { onclick: act(async () => { await api(`projects/${p.id}/listen`, {}); await refresh(); }) }, "Volver a escucharlas"))) : null,
    p.heard >= 0 && !p.listening ? h("p", { className: "muted small" }, p.heard ? `Al volver a escuchar encontré ${p.heard} ${p.heard === 1 ? "frase nueva" : "frases nuevas"}. Revisalas en los momentos donde aparezcan.` : "Volví a escuchar las partes sin subtítulos y no encontré más diálogo.") : null,
    shown.length ? null : h("p", {}, "No quedaron momentos propuestos. Podés buscar de nuevo o agregar uno a mano."),
    shown.map(card),
    shown.some(c => !c.description && !c.writing) && look ? h("p", {}, h("button", { onclick: act(async () => { await api(`projects/${p.id}/write`, {}); await refresh(); }) }, "Escribir los títulos y descripciones que faltan")) : null,
    pending.length > 1 ? h("button", { onclick: act(async () => {
      for (const c of pending) await api(`projects/${p.id}/clips/${c.id}/make`, {});
      await refresh(); }) }, `Aprobar y generar los ${pending.length}`) : null,
    gone ? h("p", { className: "small" }, h("button", { onclick: act(async () => {
      for (const c of p.clips) if (c.status === "descartado") await api(`projects/${p.id}/clips/${c.id}`, { status: "propuesto" });
      await refresh(); }) }, `Recuperar descartados (${gone})`)) : null,
    more(), again());
  const top = window.scrollY, focused = document.activeElement;
  show(h("h1", {}, p.title),
    h("p", { className: "muted" }, `${shown.length} momentos. Elegidos con: ${ENGINE[p.used] || p.used}.`),
    h("div", { className: "work" }, player, list), p.clips.some(c => ["en cola", "generando"].includes(c.status)) ? pc : null);
  window.scrollTo(0, top);
  if (player.contains(focused)) { restoring = true; focused.focus({ preventScroll: true }); restoring = false; }  // para seguir recortando con el teclado
}

let restoring = false;
// Las frases que caen dentro de un corte, para mostrarlas y corregirlas
const linesIn = (start, end) => project.segments.filter(s => s.end > start + .2 && s.start < end - .2);
const doubtful = s => s.words.some(w => w.p !== undefined && w.p < 0.4);
// Cada frase se reconoce por su comienzo: el número de línea cambia si se suman frases
const lineAt = start => project.segments.find(s => s.start === start);
const saveLine = (start, after) => act(async e => {
  const text = e.target.value.trim(), line = lineAt(start);
  if (!line) throw new Error("Ese subtítulo cambió. Recargá la página y probá de nuevo.");
  if (!text) { e.target.value = line.text; throw new Error("El subtítulo no puede quedar vacío."); }
  await api(`projects/${project.id}/text`, { index: project.segments.indexOf(line), start, text }); line.text = text; toast("Subtítulo guardado."); await after?.();
});

function makePlayer() {
  const video = h("video", { controls: true, preload: "metadata", src: `/api/projects/${project.id}/proxy` });
  video.addEventListener("timeupdate", () => { if (stopAt !== null && video.currentTime >= stopAt) { video.pause(); stopAt = null; } });
  const wait = h("p", { className: "small", hidden: true }, "Cargando el video…");
  for (const e of ["waiting", "seeking", "loadstart"]) video.addEventListener(e, () => { wait.hidden = false; });
  for (const e of ["playing", "seeked", "canplay", "error"]) video.addEventListener(e, () => { wait.hidden = true; });
  const box = h("div", { className: "player" }, video, wait,
    h("p", { className: "muted small" }, "Acá ves el vlog original. Para verlo en vertical, tocá «Recortar en vertical» en un momento."),
    h("button", { onclick: act(async () => {
      if (video.classList.contains("tall")) throw new Error("Tocá Ver momento en alguna propuesta para volver al vlog.");
      const c = await api(`projects/${project.id}/clips`, { start: video.currentTime });
      selected = c.id; await refresh(); }) }, "Agregar un momento desde acá"));
  box.dataset.id = project.id;
  return box;
}
function play(src, from, to) {
  const video = view.querySelector(".player video"), tall = src.includes("/clips/");
  closeTrim();
  const go = () => { video.currentTime = from; stopAt = to; video.play().catch(() => {}); };
  video.classList.toggle("tall", tall);
  if (video.getAttribute("src") !== src) { video.src = src; video.addEventListener("loadedmetadata", go, { once: true }); } else go();
  if (innerWidth <= 820) video.scrollIntoView({ block: "center" });
}

function card(c) {
  const base = `projects/${project.id}/clips/${c.id}`, busy = ["en cola", "generando"].includes(c.status);
  const save = body => act(async () => { Object.assign(c, await api(base, body())); lastDraw = ""; await open(project.id); });
  const length = h("span", {}, `${(c.end - c.start).toFixed(0)} s`);
  const time = (key, label) => h("label", { className: "field" }, label,
    h("input", { type: "number", step: 0.1, min: 0, value: c[key], disabled: busy, onchange: e => save(() => ({ [key]: +e.target.value }))(e) }));
  const check = (key, label) => h("label", { className: "check" },
    h("input", { type: "checkbox", checked: c[key] !== false, disabled: busy, onchange: e => save(() => ({ [key]: e.target.checked }))(e) }), label);
  const lines = linesIn(c.start, c.end);
  const unsure = lines.filter(doubtful).length;
  const make = act(async () => { await api(base + "/make", {}); await refresh(); });
  const box = h("article", { className: "clip" + (selected === c.id ? " active" : "") },
    h("div", { className: "top muted small" }, h("span", {}, `${clock(c.start)} a ${clock(c.end)}, `, length),
      c.score ? h("span", {}, `Puntaje ${c.score} de 10`) : null),
    h("label", { className: "field" }, "Título al inicio",
      h("input", { type: "text", value: c.title, maxLength: 80, disabled: busy, onchange: e => save(() => ({ title: e.target.value }))(e) })),
    c.titles?.some(t => t !== c.title) && !busy ? h("div", { className: "titles", role: "group", "aria-label": "Otros títulos" },
      c.titles.filter(t => t !== c.title).map(t => h("button", { className: "small", title: "Usar este título", onclick: save(() => ({ title: t })) }, t))) : null,
    c.reason ? h("p", { className: "reason small" }, c.reason) : null,
    c.mute !== false && project.muted?.[c.id]?.length ? h("p", { className: "small" }, `Se censuran: ${project.muted[c.id].join(", ")}`) : null,
    unsure && !busy ? h("p", { className: "small" }, `${unsure} ${unsure === 1 ? "frase para revisar" : "frases para revisar"} en los subtítulos.`) : null,
    c.status === "listo" ? h("p", { className: "ok small" }, `Listo: ${c.output.split("\\").pop()} (${c.result.duration} s). Ya está en tu carpeta de shorts.`) : null,
    c.status === "listo" && project.changed?.includes(c.id) ? h("p", { className: "small" }, "Hay cambios que todavía no están en el video. Tocá «Actualizar el video» para aplicarlos.") : null,
    c.leftover ? h("p", { className: "small" }, `No pude borrar la versión anterior porque está abierta en otro programa: ${c.leftover}. Cerralo y borrala de la carpeta.`) : null,
    c.status === "error" ? h("p", { className: "bad small" }, c.error) : null,
    busy ? h("div", {}, h("p", { className: "small" }, c.status === "en cola" ? "En cola…" : "Generando el short…"),
      h("progress", { value: c.progress, max: 1 })) : null,
    h("div", { className: "row" },
      h("button", { onclick: () => { selected = c.id; view.querySelectorAll(".clip").forEach(x => x.classList.toggle("active", x.dataset.id === c.id));
        play(`/api/projects/${project.id}/proxy`, c.start, c.end); } }, "Ver momento"),
      busy || !look ? null : h("button", { onclick: act(async () => { selected = c.id; view.querySelectorAll(".clip").forEach(x => x.classList.toggle("active", x.dataset.id === c.id)); await openTrim(c); }) }, "Recortar en vertical"),
      c.status === "listo" ? h("button", { onclick: () => play(`/api/${base}/video?n=${encodeURIComponent(c.output + (c.stamp || ""))}`, 0, null) }, "Ver short") : null,
      busy ? null : h("button", { className: c.status === "listo" && !project.changed?.includes(c.id) ? "" : "primary", onclick: make }, c.status === "listo" ? (project.changed ? "Actualizar el video" : "Generar otra versión") : "Aprobar y generar"),
      busy || c.status === "listo" ? null : h("button", { onclick: async () => {
        c.status = "descartado"; draw();  // se saca al toque y se guarda después
        try { await api(base, { status: "descartado" }); lastDraw = ""; } catch (e) { c.status = "propuesto"; draw(); toast(e.message); } } }, "Descartar")),
    look ? h("details", { open: openCards.has("t" + c.id), ontoggle: e => e.target.open ? openCards.add("t" + c.id) : openCards.delete("t" + c.id) },
      h("summary", { className: "small" }, "Descripción y hashtags" + (c.description ? "" : " (sin escribir)")),
      h("label", { className: "field" }, "Descripción", h("textarea", { className: "short", value: c.description || "", maxLength: 1500, disabled: busy, onchange: e => save(() => ({ description: e.target.value }))(e) })),
      h("label", { className: "field" }, "Hashtags", h("input", { type: "text", value: (c.hashtags || []).map(t => "#" + t).join(" "), disabled: busy,
        onchange: e => save(() => ({ hashtags: e.target.value.split(/[\s,#]+/).filter(Boolean).slice(0, 15) }))(e) })),
      h("p", { className: "muted small" }, "Se guardan al lado del short, para que Clip Uploader los cargue solos."),
      busy ? null : h("button", { disabled: !!c.writing, onclick: act(async () => { await api(base + "/write", {}); await refresh(); }) }, c.writing ? "Escribiendo…" : c.description ? "Proponer otros textos" : "Escribir textos")) : null,
    h("details", { open: openCards.has(c.id), ontoggle: e => e.target.open ? openCards.add(c.id) : openCards.delete(c.id) },
      h("summary", { className: "small" }, "Tiempos, efectos y subtítulos"),
      h("div", { className: "times" }, time("start", "Empieza (segundo)"), time("end", "Termina (segundo)")),
      check("zoom", "Zooms"), check("cut_silence", "Cortar silencios"), check("show_title", "Mostrar título"), check("mute", "Censurar palabras"), look?.style.end_on ? check("end_card", "Tarjeta final") : null,
      h("p", { className: "muted small" }, "Subtítulos: corregí lo que se haya entendido mal." + (unsure ? " Las frases con borde amarillo tienen palabras que no se escucharon bien." : "")),
      h("div", { className: "lines" }, lines.map(s => h("input", { type: "text", value: s.text, disabled: busy, className: doubtful(s) ? "doubt" : "", "aria-label": `Subtítulo en ${clock(s.start)}`,
        onchange: saveLine(s.start) })))));
  box.dataset.id = c.id;
  return box;
}
const openCards = new Set();

function again() {
  return h("details", {}, h("summary", {}, "Transcribir de nuevo"),
    h("p", { className: "muted small" }, "Sirve si sumaste vocabulario o si los subtítulos salieron mal. Se pierden las correcciones a mano y las propuestas sin generar. Los shorts ya hechos quedan."),
    h("button", { onclick: act(async () => { await api(`projects/${project.id}/retranscribe`, {}); await refresh(); }) }, "Transcribir de nuevo"));
}
function more() {
  const engine = h("select", { "aria-label": "Con qué buscar" }, Object.entries(state.engines).map(([k, ok]) =>
    h("option", { value: k, disabled: !ok }, ENGINE[k] + (ok ? "" : " (no instalado)"))));
  engine.value = ["claude", "ollama", "basico"].find(k => state.engines[k]);
  const answer = h("textarea", { placeholder: "Pegá acá la respuesta completa", "aria-label": "Respuesta de la IA" });
  return h("details", { open: openCards.has("more"), ontoggle: e => e.target.open ? openCards.add("more") : openCards.delete("more") },
    h("summary", {}, "Buscar momentos de nuevo"),
    h("p", { className: "muted small" }, "Reemplaza las propuestas que no generaste. Los shorts ya hechos quedan."),
    h("div", { className: "row" }, engine, h("button", { onclick: act(async () => {
      await api(`projects/${project.id}/suggest`, { engine: engine.value }); await refresh(); }) }, "Buscar")),
    h("p", { className: "small", style: "margin-top:18px" }, "También podés usar cualquier chat de IA, aunque sea gratis: copiá el pedido, pegalo en el chat y traé la respuesta."),
    h("button", { onclick: act(async () => {
      await navigator.clipboard.writeText((await api(`projects/${project.id}/prompt`)).text); toast("Pedido copiado. Pegalo en el chat de IA."); }) }, "Copiar pedido"),
    answer,
    h("button", { onclick: act(async () => { const r = await api(`projects/${project.id}/answer`, { text: answer.value });
      toast(`Listo: ${r.count} momentos.`); await refresh(); }) }, "Usar esta respuesta"));
}

function route() {
  const id = location.hash.slice(1);
  (id ? open(id) : home()).catch(e => { view.replaceChildren(h("p", { className: "bad" }, "No pude conectar con Clip Maker. Abrilo con iniciar.bat y recargá la página.")); console.error(e); });
}
document.getElementById("home").onclick = () => location.hash ? location.hash = "" : route();
document.getElementById("open-folder").onclick = act(() => api("open-output", {}));
addEventListener("hashchange", () => { closeTrim(); lastDraw = ""; stopAt = null; route(); });
route();
