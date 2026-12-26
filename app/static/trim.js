"use strict";
// Recorte fino: arrastrás el comienzo y el final, y ves el cuadro vertical con subtítulos antes de generar.
let trim = null;

function closeTrim() {
  if (!trim) return;
  cancelAnimationFrame(trim.frame); trim.video.removeEventListener("seeked", trim.seeked); trim.box.remove(); trim.video.hidden = false; trim = null;
}

async function openTrim(c) {
  closeTrim();
  const video = view.querySelector(".player video"), src = `/api/projects/${project.id}/proxy`, total = project.info.duration;
  const from = Math.max(0, c.start - 15), to = Math.min(total, c.end + 15);
  const canvas = h("canvas", { width: 405, height: 720, className: "tall", "aria-label": "Vista previa vertical. Tocá para reproducir o pausar.", role: "img" });
  const note = h("p", { className: "small", role: "status" }, "Preparando el encuadre vertical…");
  const range = h("div", { className: "range" }), head = h("div", { className: "head", role: "slider", tabIndex: 0, "aria-label": "Cabezal de reproducción" });
  const talk = () => project.segments.filter(s => s.end > from && s.start < to).map(s => {
    const a = Math.max(s.start, from), b = Math.min(s.end, to);
    return h("div", { className: "talk", style: `left:${100 * (a - from) / (to - from)}%;width:${100 * (b - a) / (to - from)}%` });
  });
  const t = trim = { clip: c, video, canvas, from, to, start: c.start, end: c.end, framing: null, frame: 0 };
  const handle = (key, label) => {
    const el = h("div", { className: "handle " + key, role: "slider", tabIndex: 0, "aria-label": label });
    el.addEventListener("pointerdown", e => { e.preventDefault(); e.stopPropagation(); el.focus(); el.setPointerCapture(e.pointerId); video.pause(); });
    el.addEventListener("pointermove", e => { if (!el.hasPointerCapture(e.pointerId)) return;
      const r = track.getBoundingClientRect(); move(key, from + (to - from) * (e.clientX - r.left) / r.width); });
    el.addEventListener("pointerup", () => { land(); saveSoon(); });
    el.addEventListener("keydown", e => { const step = { ArrowLeft: -.1, ArrowRight: .1, ArrowDown: -.1, ArrowUp: .1 }[e.key]; if (!step) return;
      e.preventDefault(); video.pause(); move(key, t[key] + step * (e.shiftKey ? 10 : 1)); saveSoon(); });
    return el;
  };
  const handles = { start: handle("start", "Comienzo del short"), end: handle("end", "Final del short") };
  const track = h("div", { className: "track" }, talk(), range, head, handles.start, handles.end);
  // Tocar o arrastrar fuera de los bordes mueve solo el cabezal
  const time = e => { const r = track.getBoundingClientRect(); return Math.min(to, Math.max(from, from + (to - from) * (e.clientX - r.left) / r.width)); };
  let resume = false;
  track.addEventListener("pointerdown", e => { if (e.button) return; e.preventDefault(); head.focus({ preventScroll: true }); track.setPointerCapture(e.pointerId);
    resume = !video.paused; video.pause(); seek(time(e)); });
  track.addEventListener("pointermove", e => { if (track.hasPointerCapture(e.pointerId)) seek(time(e)); });
  track.addEventListener("pointerup", () => { const at = t.want ?? video.currentTime; land(); if (resume && at >= t.start && at < t.end) video.play().catch(() => {}); resume = false; });
  track.addEventListener("pointercancel", () => { land(); resume = false; });
  head.addEventListener("keydown", e => {
    if (e.key === " ") { e.preventDefault(); return toggle(); }
    const step = { ArrowLeft: -.1, ArrowRight: .1, ArrowDown: -.1, ArrowUp: .1 }[e.key]; if (!step) return;
    e.preventDefault(); video.pause(); seek(Math.min(to, Math.max(from, (t.want ?? video.currentTime) + step * (e.shiftKey ? 10 : 1)))); });
  const label = h("span", {}), now = h("span", { className: "now" }), playing = h("button", { onclick: () => toggle() }, "Reproducir");
  t.box = h("div", { className: "trim" }, canvas, track, h("div", { className: "row" }, playing, now, label, h("button", { onclick: closeTrim }, "Cerrar")),
    h("p", { className: "muted small" }, "Arrastrá los bordes amarillos para recortar y la línea blanca para moverte por el video. También funcionan las flechas del teclado. Las partes claras son donde alguien habla."), note);

  // Los subtítulos del corte, que se actualizan mientras movés los bordes
  const subs = h("div", { className: "lines subs", role: "group", "aria-label": "Subtítulos de este corte" }), inputs = new Map();
  const subsTitle = h("p", { className: "small" });
  t.box.querySelector(".row").after(subsTitle, subs);
  let known = project.segments.length;
  function sync() {
    if (known !== project.segments.length) {  // se sumaron frases: aparecen también en la línea de tiempo
      known = project.segments.length; track.querySelectorAll(".talk").forEach(x => x.remove()); track.prepend(...talk());
    }
    const lines = linesIn(t.start, t.end), current = project.clips.find(x => x.id === c.id), busy = ["en cola", "generando"].includes(current?.status);
    if (current) t.clip = current;  // por si cambió el título en la tarjeta
    if (lines.length !== inputs.size || lines.some(s => !inputs.has(s.start))) {
      const old = new Map(inputs); inputs.clear();
      for (const s of lines) inputs.set(s.start, old.get(s.start) || h("input", { type: "text", value: s.text, "aria-label": `Subtítulo en ${clock(s.start)}`,
        onfocus: () => { if (restoring) return; video.pause(); seek(Math.max(t.start, s.start) + .05); },
        onchange: saveLine(s.start, async () => { lastDraw = ""; await open(project.id); }) }));
      subs.replaceChildren(...inputs.values());
      subsTitle.textContent = lines.length ? "Subtítulos de este corte. Tocá uno para verlo en el video y corregirlo." : "En este corte no se escuchó a nadie hablar.";
    }
    const at = t.want ?? video.currentTime;
    for (const s of lines) { const el = inputs.get(s.start);
      if (el !== document.activeElement && el.value !== s.text) el.value = s.text;
      el.disabled = busy; el.className = (doubtful(s) ? "doubt" : "") + (at >= s.start && at < s.end ? " on" : ""); }
  }

  let timer = null;
  function saveSoon() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try { Object.assign(c, await api(`projects/${project.id}/clips/${c.id}`, { start: t.start, end: t.end })); lastDraw = ""; await open(project.id); }
      catch (err) { toast(err.message); }
    }, 500);
  }
  // Mientras el video busca un cuadro, guarda el último pedido y lo aplica al terminar
  function seek(value) { t.want = value; if (!video.seeking) video.currentTime = value; }
  function land() { if (t.want !== null) video.currentTime = t.want; }
  t.want = null;
  t.seeked = () => { if (t.want === null) return; if (Math.abs(video.currentTime - t.want) > .02) video.currentTime = t.want; else t.want = null; };
  video.addEventListener("seeked", t.seeked);
  function move(key, value) {
    const max = state.max_clip || 40;
    value = key === "start" ? Math.min(Math.max(value, from, t.end - max), t.end - 1) : Math.max(Math.min(value, to, t.start + max), t.start + 1);
    t[key] = Math.round(value * 100) / 100;
    seek(t[key]);
    place();
  }
  function place() {
    const at = s => 100 * (s - from) / (to - from);
    handles.start.style.left = at(t.start) + "%"; handles.end.style.left = at(t.end) + "%";
    range.style.left = at(t.start) + "%"; range.style.width = at(t.end) - at(t.start) + "%";
    for (const k of ["start", "end"]) { const el = handles[k];
      el.setAttribute("aria-valuemin", from.toFixed(1)); el.setAttribute("aria-valuemax", to.toFixed(1));
      el.setAttribute("aria-valuenow", t[k].toFixed(1)); el.setAttribute("aria-valuetext", `${clock(t[k])}, dura ${(t.end - t.start).toFixed(1)} segundos`); }
    label.textContent = `Short: ${clock(t.start)} a ${clock(t.end)}, ${(t.end - t.start).toFixed(1)} s`;
  }
  function toggle() {
    if (!video.paused) return video.pause();
    land(); t.want = null;
    if (video.currentTime < t.start - .05 || video.currentTime >= t.end - .1) video.currentTime = t.start;
    video.play().catch(() => {});
  }
  canvas.onclick = toggle;
  const loop = () => {
    if (trim !== t || !project) return;
    if (!video.paused && video.currentTime >= t.end) video.pause();
    playing.textContent = video.paused ? "Reproducir" : "Pausar";
    const at = t.want ?? video.currentTime, shown = `${clock(at)}.${Math.floor(at * 10 % 10)}`;
    head.style.left = Math.min(100, Math.max(0, 100 * (at - from) / (to - from))) + "%";
    if (now.textContent !== shown) { now.textContent = shown;
      head.setAttribute("aria-valuemin", from.toFixed(1)); head.setAttribute("aria-valuemax", to.toFixed(1)); head.setAttribute("aria-valuenow", at.toFixed(1)); head.setAttribute("aria-valuetext", shown); }
    if (video.readyState >= 2) paintVertical(t);
    sync();
    t.frame = requestAnimationFrame(loop);
  };

  stopAt = null; video.pause(); video.classList.remove("tall"); video.hidden = true; video.after(t.box); place();
  const begin = () => { if (trim === t) video.currentTime = t.start; };
  if (video.getAttribute("src") !== src) { video.src = src; video.addEventListener("loadedmetadata", begin, { once: true }); } else begin();
  loop();
  if (innerWidth <= 820) t.box.scrollIntoView({ block: "start" });
  try {
    const found = await api(`projects/${project.id}/framing?start=${from}&end=${to}`);
    t.framing = found; note.textContent = "Así va a quedar el encuadre. Los cortes de silencio, los zooms, la censura y la tarjeta final se ven recién al generar.";
  } catch (err) { note.textContent = "No pude preparar el encuadre vertical. Igual podés recortar. " + err.message; }
}

// La misma cuenta que app/reframe.py, para que la vista previa coincida con el short
function cropBox(video, area, cx, cy, ratio) {
  const w = video.videoWidth, hh = video.videoHeight, [ax, ay, aw, ah] = [area[0] * w, area[1] * hh, area[2] * w, area[3] * hh];
  const ch = Math.min(ah, aw / ratio), cw = ch * ratio;
  return [Math.min(Math.max(cx * w - cw / 2, ax), ax + aw - cw), Math.min(Math.max(cy * hh - ch * .42, ay), ay + ah - ch), cw, ch];
}
const tiny = document.createElement("canvas"); tiny.width = 27; tiny.height = 48;
function paintVertical(t) {
  const { canvas, video, framing: f } = t, g = canvas.getContext("2d"), W = canvas.width, H = canvas.height, now = video.currentTime;
  let shot = { kind: "escena", area: [0, 0, 1, 1], spread: 0 }, cx = .5, cy = .5;
  if (f) {
    const i = Math.max(0, (now - f.start) * f.fps);
    shot = f.shots.find(s => i < s.last) || f.shots.at(-1);
    const k = Math.min(shot.cx.length - 1, Math.max(0, (i - shot.first) / f.every)), a = Math.floor(k), b = Math.min(a + 1, shot.cx.length - 1);
    cx = shot.cx[a] + (shot.cx[b] - shot.cx[a]) * (k - a); cy = shot.cy[a] + (shot.cy[b] - shot.cy[a]) * (k - a);
  }
  const areaRatio = shot.area[2] * video.videoWidth / (shot.area[3] * video.videoHeight);
  if (shot.kind === "cara" || areaRatio <= .75) g.drawImage(video, ...cropBox(video, shot.area, cx, cy, W / H), 0, 0, W, H);
  else {
    let ratio = 1;
    if (shot.kind === "grupo") ratio = Math.max(1, shot.spread * 1.15 * video.videoWidth / (shot.area[3] * video.videoHeight));
    ratio = Math.min(ratio, areaRatio);
    tiny.getContext("2d").drawImage(video, ...cropBox(video, shot.area, cx, cy, W / H), 0, 0, 27, 48);
    g.imageSmoothingQuality = "high"; g.drawImage(tiny, 0, 0, W, H);
    g.fillStyle = "rgba(0,0,0,.45)"; g.fillRect(0, 0, W, H);
    const inner = W / ratio; g.drawImage(video, ...cropBox(video, shot.area, cx, cy, ratio), 0, (H - inner) / 2, W, inner);
  }
  const c = t.clip, k = W / 1080;
  if (c.show_title !== false && c.title && now >= t.start - .05 && now < t.start + 3.5) textLines(g, wrap(c.title, 28).slice(0, 2), 283 * k, 66 * k, fontFor(g, "Segoe UI Semibold", 66 * k), W, 3 * k);
  if (now >= t.start - .05 && now <= t.end) paintWords(g, t, now, W, k);
}
// En los subtítulos el tamaño es el alto total de la letra. En el navegador hay que convertirlo.
function fontFor(g, name, size, weight = "") {
  g.font = `${weight}100px "${name}"`;
  const m = g.measureText("Ag");
  return `${weight}${size * 100 / (m.fontBoundingBoxAscent + m.fontBoundingBoxDescent)}px "${name}"`;
}
function wrap(text, max) {
  const lines = [""];
  for (const w of text.split(/\s+/)) { const last = lines.length - 1; if (lines[last] && (lines[last] + " " + w).length > max) lines.push(w); else lines[last] = (lines[last] + " " + w).trim(); }
  return lines;
}
function textLines(g, lines, y, size, font, W, border) {
  g.font = font; g.textAlign = "center"; g.textBaseline = "middle"; g.lineJoin = "round"; g.lineWidth = border * 2; g.strokeStyle = "#000"; g.fillStyle = "#fff";
  lines.forEach((l, i) => { g.strokeText(l, W / 2, y + i * size); g.fillText(l, W / 2, y + i * size); });
}
// En minúscula y sin puntuación, salvo "?". Igual que `plain` en subtitles.py.
const plain = text => text.toLowerCase().replace(/(?<=[\p{L}\p{N}])[-–—](?=[\p{L}\p{N}])/gu, " ")
  .replace(/(?!(?<=\p{N})[.,:](?=\p{N}))[^\p{L}\p{N}\p{M}\s?*%$€&+@#/°]/gu, "").replace(/\s+/g, " ").trim();
function paintWords(g, t, now, W, k) {
  const s = look.style, size = look.sizes[s.size], max = Math.floor(20 * 84 / size), groups = [];
  for (const seg of project.segments) {
    if (seg.end < t.start || seg.start > t.end) continue;
    seg.words.forEach((w, i) => {
      const mid = (w.start + w.end) / 2; if (mid < t.start || mid > t.end) return;
      const cur = groups.at(-1);
      if (!cur || i === 0 || cur.length >= 4 || cur.reduce((n, x) => n + x.text.length + 1, 0) + w.text.length > max || w.start - cur.at(-1).end > .6 || /[.!?,]$/.test(cur.at(-1).text)) groups.push([w]);
      else cur.push(w);
    });
  }
  const at = groups.findIndex((gr, i) => now >= gr[0].start && now < Math.min(gr.at(-1).end + .35, groups[i + 1]?.[0].start ?? Infinity));
  if (at < 0) return;
  const words = groups[at], spoken = words.findLastIndex(w => now >= w.start);
  g.font = fontFor(g, s.font, size * k, THIN.includes(s.font) ? "700 " : ""); g.textAlign = "left"; g.textBaseline = "middle"; g.lineJoin = "round"; g.lineWidth = 14 * k; g.strokeStyle = "#000";
  const parts = words.map(w => plain(w.text)), gap = g.measureText(" ").width;
  // En dos renglones si no entra, igual que en el video
  const lines = [[]]; let width = 0;
  parts.forEach((p, i) => { if (!p) return; const n = g.measureText(p).width; if (width && width + gap + n > W - 180 * k) { lines.push([]); width = 0; } lines.at(-1).push([p, i, n]); width += (width ? gap : 0) + n; });
  lines.forEach((line, row) => {
    let x = (W - line.reduce((n, p) => n + p[2], 0) - gap * (line.length - 1)) / 2; const y = (look.positions[s.position] + (row - (lines.length - 1) / 2) * size) * k;
    for (const [p, i, n] of line) { g.strokeText(p, x, y); g.fillStyle = i === spoken ? s.highlight : s.color; g.fillText(p, x, y); x += n + gap; }
  });
}
