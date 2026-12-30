"use strict";

const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
const ACCEPTED = /\.(pdf|jpe?g|png|webp|bmp|tiff?)$/i;
const PREFS = "japanese-ocr-translator.settings";
const EXTRAS = "japanese-ocr-translator.extras";
const STATUS = { ready: "Not read", queued: "Waiting", running: "Reading", translating: "Translating", done: "Read", error: "Failed" };
const ROLES = { section_headings: "Heading", page_header: "Page header", page_footer: "Page footer", caption: "Caption" };

let server = { files: [], run: { active: false }, saved: [] };
let setup = null; // languages, text types and models offered by the server
let here = null; // the open page: { fid, page, part }
let result = null; // OCR result of the open page
let resultKey = "";
let zoom = null; // null = fit to the window
let stripKey = "";
let lastSaved = null;
let wasPulling = false;
let uploading = 0;
const ticked = new Set();
const seen = new Set();

/* ---------- helpers ---------- */

function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function notify(message, { bad = false, action = null } = {}) {
  const node = make("div", { className: bad ? "notice bad" : "notice" }, message);
  if (action) node.append(make("button", { type: "button", textContent: action.label, onclick: action.run }));
  const box = $("notices");
  box.append(node);
  if (box.matches(":popover-open")) box.hidePopover();
  box.showPopover(); // shown again so that it sits above an open dialog
  setTimeout(() => {
    node.remove();
    if (!box.childElementCount && box.matches(":popover-open")) box.hidePopover();
  }, bad || action ? 10000 : 4000);
}

async function call(path, init) {
  const response = await fetch(path, init);
  if (response.ok) return response;
  const problem = await response.json().catch(() => ({}));
  throw new Error(problem.error || `The request failed (${response.status}).`);
}

const send = (path, data) => call(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
});

/** Runs an action and shows its error, if any, as a notice. */
const guarded = (action) => async (...args) => {
  try { return await action(...args); } catch (error) { notify(error.message, { bad: true }); }
};

const idOf = (fid, page) => `${fid}/${page}`;
const fileOf = (fid) => server.files.find((file) => file.id === fid);
const openPage = () => here && fileOf(here.fid)?.pages[here.page];

/* ---------- files ---------- */

async function addFiles(list) {
  const usable = [...list].filter((file) => ACCEPTED.test(file.name));
  const refused = list.length - usable.length;
  if (refused) notify(`${refused} file(s) skipped: this format is not supported.`, { bad: true });
  let newest = null;
  uploading += usable.length;
  for (const file of usable) {
    $("status").textContent = `Adding ${file.name}`;
    try {
      const answer = await call(`/api/files?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
      newest = (await answer.json()).id;
    } catch (error) {
      notify(error.message, { bad: true });
    }
    uploading -= 1;
  }
  await poll();
  if (newest) goTo(newest, 0);
}

const dropFile = guarded(async (fid) => {
  await call(`/api/files/${fid}`, { method: "DELETE" });
  for (const set of [ticked, seen]) for (const id of set) if (id.startsWith(`${fid}/`)) set.delete(id);
  if (here?.fid === fid) here = null;
  await poll();
  if (!here && server.files.length) goTo(server.files[0].id, 0);
  else await loadResult(true);
});

/* ---------- server state ---------- */

async function poll() {
  try {
    server = await (await call("/api/state")).json();
  } catch {
    $("status").textContent = "The app has stopped. Start it again, then reload this page.";
    return;
  }
  for (const file of server.files) {
    for (const page of file.pages) {
      const id = idOf(file.id, page.index);
      if (!seen.has(id)) { seen.add(id); ticked.add(id); }
    }
  }
  drawStrip();
  drawRun();
  drawPull();
  announceFiles();
  await loadResult();
}

function drawRun() {
  const { run, device } = server;
  $("start").hidden = run.active;
  $("stop").hidden = !run.active;
  $("runBar").hidden = !run.active;
  $("runBar").value = run.total ? run.done / run.total : 0;
  if (device) $("device").textContent = `Running on ${device}, files stay on this computer`;
  if (uploading) return;
  const pages = server.files.flatMap((file) => file.pages);
  const read = pages.filter((page) => page.status === "done").length;
  $("status").textContent = run.active ? `${run.label} (${run.done} of ${run.total} finished)`
    : pages.length ? `${read} of ${pages.length} pages read` : "Ready";
}

function pageLabel(page) {
  if (page.status !== "done") return STATUS[page.status];
  if (page.translate_error) return "Not translated";
  return page.translated ? "Translated" : STATUS.done;
}

function drawStrip() {
  const key = JSON.stringify([server.files.map((f) => [f.id, f.pages.map(pageLabel)]), here, [...ticked]]);
  if (key === stripKey) return;
  stripKey = key;
  const reels = server.files.map((file) => {
    const frames = file.pages.map((page) => {
      const id = idOf(file.id, page.index);
      const bad = page.status === "error" || page.translate_error;
      const tick = make("input", { type: "checkbox", checked: ticked.has(id), title: "Include in the next run" });
      tick.setAttribute("aria-label", `Include page ${page.index + 1} of ${file.name}`);
      tick.onchange = () => { if (tick.checked) ticked.add(id); else ticked.delete(id); drawTickAll(); };
      const pick = make("button", { type: "button", className: "frame-pick", title: page.error || page.translate_error || "", onclick: () => goTo(file.id, page.index) },
        make("img", { alt: "", loading: "lazy", src: `/api/page/${file.id}/${page.index}/thumb` }),
        make("span", { textContent: `${page.index + 1}. ${pageLabel(page)}` }));
      const frame = make("div", { className: `frame${bad ? " bad" : page.status === "done" ? " finished" : ""}` }, pick, tick);
      frame.setAttribute("aria-current", String(here?.fid === file.id && here.page === page.index));
      return frame;
    });
    return make("div", { className: "reel" },
      make("div", { className: "reel-name" },
        make("b", { textContent: file.name, title: file.name }),
        make("button", { type: "button", textContent: "Remove", onclick: () => dropFile(file.id) })),
      make("div", { className: "frames" }, ...frames));
  });
  const roll = $("filmRoll");
  const offset = roll.scrollLeft;
  roll.replaceChildren(...(reels.length ? reels : [make("p", { className: "film-none", textContent: "Pages you add appear here." })]));
  roll.scrollLeft = offset;
  drawTickAll();
}

const everyPage = () => server.files.flatMap((file) => file.pages.map((page) => idOf(file.id, page.index)));
const allTicked = () => everyPage().every((id) => ticked.has(id));
function drawTickAll() {
  $("tickAll").hidden = !server.files.length;
  $("tickAll").textContent = allTicked() ? "Untick all" : "Tick all";
}

/* ---------- open page ---------- */

function goTo(fid, page, part = 0) {
  here = { fid, page, part };
  zoom = null;
  drawStrip();
  return loadResult(true);
}

async function loadResult(force = false) {
  const page = openPage();
  const key = page ? JSON.stringify([here, page.status, page.seconds, page.translated, page.translate_error]) : "";
  if (!force && key === resultKey) return;
  resultKey = key;
  let next = null;
  if (page?.status === "done") {
    try {
      next = await (await call(`/api/page/${here.fid}/${here.page}/result?k=${here.part}`)).json();
    } catch (error) {
      notify(error.message, { bad: true });
    }
    if (resultKey !== key) return; // another page was opened in the meantime
  }
  result = next;
  drawPage();
  drawReader();
}

function drawPage() {
  const page = openPage();
  $("welcome").hidden = !!page;
  $("paper").hidden = !page;
  $("closeup").hidden = true;
  drawParts();
  const image = $("pageImage");
  if (!page) {
    image.onload = image.onerror = null;
    image.removeAttribute("src");
    return;
  }
  const base = `/api/page/${here.fid}/${here.page}`;
  const source = result ? `${base}/image?k=${here.part}&v=${page.seconds}` : `${base}/preview`;
  if (image.getAttribute("src") === source && image.complete) return resizePaper();
  image.onload = () => { resizePaper(); if (view() === "figures") drawReader(); };
  image.onerror = () => notify("The page image could not be loaded.", { bad: true });
  image.src = source;
}

function drawParts() {
  const count = result?.count || 1;
  $("parts").hidden = count < 2;
  $("parts").replaceChildren("Pages in this scan:", ...Array.from({ length: count }, (_, part) => {
    const button = make("button", { type: "button", textContent: part + 1, onclick: () => goTo(here.fid, here.page, part) });
    button.setAttribute("aria-pressed", String(part === here?.part));
    return button;
  }));
}

function pageSize() {
  const image = $("pageImage");
  return result ? [result.width, result.height] : [image.naturalWidth || 1, image.naturalHeight || 1];
}

function currentZoom() {
  if (zoom) return zoom;
  const [width, height] = pageSize();
  const room = $("sheetScroll").getBoundingClientRect();
  return Math.max(0.02, Math.min((room.width - 4) / width, (room.height - 4) / height));
}

function resizePaper() {
  if ($("paper").hidden) return;
  const [width, height] = pageSize();
  const scale = currentZoom();
  $("paper").style.width = `${Math.floor(width * scale)}px`;
  $("paper").style.height = `${Math.floor(height * scale)}px`;
  $("zoomFit").textContent = zoom ? `${Math.round(scale * 100)}%, fit` : "Fit";
  drawMarks();
}

function zoomBy(factor) {
  zoom = Math.min(8, Math.max(0.05, currentZoom() * factor));
  resizePaper();
}

/* ---------- blocks and marks ---------- */

/** Paragraphs, tables and figures of the open page in reading order. */
function blocks() {
  if (!result) return [];
  const { paragraphs, tables, figures } = result.result;
  const list = [["p", paragraphs], ["t", tables], ["f", figures]]
    .flatMap(([type, items]) => items.map((item, index) => ({ type, index, item, ref: type + index })));
  return list.sort((a, b) => (a.item.order ?? Infinity) - (b.item.order ?? Infinity) || 0);
}

const figureText = (figure) => (figure.paragraphs || []).map((p) => p.contents || "").join("\n");

function blockText({ type, item }) {
  if (type === "p") return item.contents || "";
  if (type === "f") return figureText(item);
  return tableRows(item).map((row) => row.join("\t")).join("\n");
}

function tableRows(table) {
  const rows = Array.from({ length: table.n_row }, () => new Array(table.n_col).fill(""));
  for (const cell of table.cells) {
    if (rows[cell.row - 1]) rows[cell.row - 1][cell.col - 1] = (cell.contents || "").replace(/\s+/g, " ");
  }
  return rows;
}

function corners(item) {
  if (item.points) return item.points;
  const [left, top, right, bottom] = item.box;
  return [[left, top], [right, top], [right, bottom], [left, bottom]];
}

function extent(item) {
  const points = corners(item);
  const xs = points.map(([x]) => x);
  const ys = points.map(([, y]) => y);
  return { x: Math.min(...xs), y: Math.min(...ys), right: Math.max(...xs), bottom: Math.max(...ys) };
}

function findRef(ref) {
  const [, type, index, cell] = ref.match(/^([ptfw])(\d+)(?:c(\d+))?$/) || [];
  if (!type || !result) return null;
  const { paragraphs: p, tables: t, figures: f, words: w } = result.result;
  const item = { p, t, f, w }[type][index];
  return cell === undefined ? item : item?.cells[cell];
}

function svgNode(tag, attributes) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

function drawMarks() {
  const svg = $("marks");
  svg.replaceChildren();
  if (!result) return;
  const shown = (mark) => document.querySelector(`[data-mark="${mark}"]`).checked;
  const outline = (mark, item, ref) => {
    if (shown(mark)) svg.append(svgNode("polygon", { class: mark, points: corners(item).join(" "), "data-ref": ref }));
  };
  svg.setAttribute("viewBox", `0 0 ${result.width} ${result.height}`);
  const { paragraphs, tables, figures, words } = result.result;
  figures.forEach((figure, i) => outline("figure", figure, `f${i}`));
  tables.forEach((table, i) => {
    outline("table", table, `t${i}`);
    table.cells.forEach((cell, j) => outline("cell", cell, `t${i}c${j}`));
  });
  paragraphs.forEach((paragraph, i) => outline("paragraph", paragraph, `p${i}`));
  words.forEach((word, i) => outline("word", word, `w${i}`));
  if (!shown("order")) return;
  const px = 1 / currentZoom(); // one screen pixel in page units
  blocks().forEach(({ item }, i) => {
    const { x, y } = extent(item);
    const width = (12 + 7 * String(i + 1).length) * px;
    const left = Math.max(0, x - width - 3 * px); // in the margin, so no text is covered
    const label = svgNode("text", { class: "flag-no", x: left + width / 2, y: y + 8 * px, "font-size": 11 * px });
    label.textContent = i + 1;
    svg.append(svgNode("rect", { class: "flag", x: left, y, width, height: 16 * px }), label);
  });
}

function highlight(ref) {
  document.querySelectorAll(".lit").forEach((node) => node.classList.remove("lit"));
  const item = ref && findRef(ref);
  if (item) document.querySelectorAll(`[data-ref="${ref}"]`).forEach((node) => node.classList.add("lit"));
  drawCloseup(item);
}

/** Cuts an area out of the page image. */
function crop(canvas, area, maxWidth, maxHeight, maxScale) {
  const image = $("pageImage");
  if (!result || !image.complete || !image.naturalWidth) return false;
  const ratio = image.naturalWidth / result.width;
  const width = Math.max(1, area.right - area.x);
  const height = Math.max(1, area.bottom - area.y);
  const scale = Math.min(maxWidth / width, maxHeight / height, maxScale);
  canvas.width = Math.max(1, width * scale);
  canvas.height = Math.max(1, height * scale);
  canvas.getContext("2d").drawImage(image, area.x * ratio, area.y * ratio, width * ratio, height * ratio, 0, 0, canvas.width, canvas.height);
  return true;
}

function drawCloseup(item) {
  const sheet = $("sheetScroll");
  $("closeup").hidden = !item || !crop($("closeup"), extent(item), sheet.clientWidth * 0.6, sheet.clientHeight * 0.3, 2.5);
}

/* ---------- reading column ---------- */

const view = () => $("viewPick").value;
const nothing = (text) => make("p", { className: "nothing", textContent: text });

function tableNode(table, index) {
  const grid = make("table", {}, make("caption", { textContent: `Table ${index + 1}` }));
  const cells = table.cells.map((cell, j) => ({ cell, j })).sort((a, b) => a.cell.row - b.cell.row || a.cell.col - b.cell.col);
  let row = null;
  let rowNo = null;
  for (const { cell, j } of cells) {
    if (cell.row !== rowNo) { row = grid.insertRow(); rowNo = cell.row; }
    const td = row.insertCell();
    td.textContent = cell.contents || "";
    td.rowSpan = cell.row_span;
    td.colSpan = cell.col_span;
    td.dataset.ref = `t${index}c${j}`;
  }
  return make("div", { className: "grid-wrap" }, grid);
}

function passage(ref, note, text, title = false) {
  const node = make("div", { className: title ? "passage title" : "passage" });
  if (note) node.append(make("small", { textContent: note }));
  node.append(text);
  node.dataset.ref = ref;
  return node;
}

function translationNodes() {
  const page = openPage();
  const nodes = [];
  if (page?.translate_error) nodes.push(make("p", { className: "trouble", textContent: `The translation failed: ${page.translate_error}` }));
  if (!result.translation) {
    return nodes.length ? nodes : [nothing("This page is not translated yet. Choose a translation task at the top and press Start.")];
  }
  const used = result.translation_settings || {};
  const about = [setup?.languages[used.lang], setup?.genres[used.genre], used.model].filter(Boolean).join(", ");
  nodes.push(make("p", { className: "hint", textContent: about }));
  const list = make("ol", { className: "pairs" });
  for (const segment of result.translation) {
    const original = make("p", { className: "ja", lang: "ja", textContent: segment.text });
    if (segment.skip) {
      list.append(make("li", { className: "omitted" }, `Left out (${segment.skip})`, original));
      continue;
    }
    const text = make("p");
    for (const run of segment.runs) {
      const span = make("span", { textContent: run.text });
      Object.assign(span.style, {
        color: run.color || "", background: run.bg || "", fontWeight: run.bold ? "700" : "", fontStyle: run.italic ? "italic" : "",
      });
      text.append(span);
    }
    list.append(make("li", { value: segment.no }, text, original));
  }
  nodes.push(list);
  return nodes;
}

const views = {
  text: () => blocks().map(({ type, index, item, ref }) => {
    if (type === "t") return tableNode(item, index);
    if (type === "f") return passage(ref, `Figure ${index + 1}`, figureText(item));
    return passage(ref, item.role === "section_headings" ? "" : ROLES[item.role], item.contents || "", item.role === "section_headings");
  }),
  translation: translationNodes,
  tables: () => result.result.tables.map(tableNode),
  figures: () => result.result.figures.map((figure, i) => {
    const node = passage(`f${i}`, `Figure ${i + 1}`, "");
    const canvas = make("canvas");
    if (crop(canvas, extent(figure), 640, 480, 1)) node.append(canvas);
    node.append(figureText(figure));
    return node;
  }),
  order: () => {
    const items = blocks().map((block) => {
      const names = { p: ROLES[block.item.role] || "Paragraph", t: "Table", f: "Figure" };
      const node = make("li", { textContent: blockText(block).replace(/\s+/g, " ").slice(0, 80) || names[block.type] });
      node.dataset.ref = block.ref;
      return node;
    });
    return items.length ? [make("ol", { className: "sequence" }, ...items)] : [];
  },
  markdown: () => [make("pre", { className: "source", textContent: result.markdown })],
  json: () => [make("pre", { className: "source", textContent: JSON.stringify(result.result, null, 2) })],
};

function drawReader() {
  const body = $("readerBody");
  const page = openPage();
  if (page?.status === "error") {
    body.replaceChildren(make("p", { className: "trouble", textContent: `This page could not be read: ${page.error}` }));
  } else if (!result) {
    const waiting = { queued: "This page is waiting for its turn.", running: "Reading this page.", translating: "Translating this page." };
    body.replaceChildren(nothing(!page ? "The text of your pages appears here." : waiting[page.status] || "Press Start to read this page."));
  } else {
    const nodes = views[view()]();
    body.replaceChildren(...(nodes.length ? nodes : [nothing("Nothing of this kind was found on the page.")]));
  }
}

function plainText() {
  if (!result) return "";
  if (view() === "json") return JSON.stringify(result.result, null, 2);
  if (view() === "markdown") return result.markdown;
  if (view() === "translation") return (result.translation || []).filter((s) => !s.skip).map((s) => s.translation).join("\n\n");
  const wanted = { tables: "t", figures: "f" }[view()];
  return blocks().filter((block) => !wanted || block.type === wanted).map(blockText).join("\n\n");
}

/* ---------- run and export ---------- */

function translationSettings() {
  if ($("task").value === "ocr") return null;
  return {
    mode: $("task").value, model: $("model").value || null, lang: $("lang").value, genre: $("genre").value,
    context: $("context").value, glossary: $("glossary").value, position: $("position").value, align: $("align").value,
    numbered: $("numbered").checked, include_original: $("includeOriginal").checked, match_style: $("matchStyle").checked,
    skip_sfx: $("skipSfx").checked, out_dir: $("outDir").value.trim(), base_name: $("baseName").value.trim(),
  };
}

const startRun = guarded(async () => {
  const pages = everyPage().filter((id) => ticked.has(id)).map((id) => { const [fid, page] = id.split("/"); return [fid, Number(page)]; });
  if (!pages.length) throw new Error(server.files.length ? "Tick at least one page first." : "Add a file first.");
  $("start").disabled = true;
  try {
    await send("/api/run", {
      pages,
      options: {
        lite: $("quality").value === "lite", reading_order: $("readingOrder").value, dpi: Number($("dpi").value),
        dewarp: $("dewarp").checked, ignore_ruby: $("ignoreRuby").checked, ignore_meta: $("ignoreMeta").checked,
      },
      translation: translationSettings(),
    });
    if ($("task").value !== "ocr") $("viewPick").value = "translation";
  } finally {
    $("start").disabled = false;
  }
  await poll();
  drawReader();
});

const exportFiles = guarded(async () => {
  const single = $("saveScope").value === "current";
  if (single && !here) throw new Error("Open a page first.");
  $("save").disabled = true;
  try {
    const answer = await send("/api/export", {
      format: $("saveFormat").value, files: single ? [here.fid] : null,
      position: $("position").value, align: $("align").value, numbered: $("numbered").checked,
      figures: $("saveFigures").checked, figure_letter: $("saveLetters").checked, ignore_line_break: $("saveJoin").checked,
    });
    const url = URL.createObjectURL(await answer.blob());
    const name = decodeURIComponent(answer.headers.get("X-Filename") || "export");
    make("a", { href: url, download: name }).click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    $("saveDialog").close();
    notify(`Exported ${name}`);
  } finally {
    $("save").disabled = false;
  }
});

function announceFiles() {
  const newest = server.saved.at(-1)?.id || 0;
  if (lastSaved !== null) {
    for (const file of server.saved.filter((entry) => entry.id > lastSaved)) {
      if (file.error) notify(file.error, { bad: true });
      else notify(`Saved ${file.name}`, { action: { label: "Open folder", run: guarded(() => send("/api/open-folder", { path: file.folder })) } });
    }
  }
  lastSaved = newest;
}

/* ---------- settings ---------- */

const REMEMBERED = ["task", "lang", "genre", "quality", "readingOrder", "dpi", "dewarp", "ignoreRuby", "ignoreMeta", "context", "glossary",
  "matchStyle", "skipSfx", "position", "align", "numbered", "includeOriginal", "outDir", "baseName"];
const slot = (id) => ($(id).type === "checkbox" ? "checked" : "value");

function remember() {
  localStorage.setItem(PREFS, JSON.stringify(Object.fromEntries(REMEMBERED.map((id) => [id, $(id)[slot(id)]]))));
  drawTask();
}

function restore() {
  const stored = JSON.parse(localStorage.getItem(PREFS) || "{}");
  $("outDir").value = setup.default_out_dir;
  for (const id of REMEMBERED) {
    const field = $(id);
    if (stored[id] === undefined || (id === "outDir" && !stored[id])) continue;
    if (field.tagName === "SELECT" && ![...field.options].some((o) => o.value === stored[id])) continue;
    field[slot(id)] = stored[id];
  }
}

function drawTask() {
  const task = $("task").value;
  document.querySelectorAll('[data-needs="translation"]').forEach((node) => { node.hidden = task === "ocr"; });
  const base = $("baseName").value.trim();
  $("namePreview").textContent = base ? `Saved as ${base}_001_translated, ${base}_002_translated and so on.` : "Saved as the original name followed by _translated.";
}

const fillSelect = (id, entries) => $(id).replaceChildren(...entries.map(([value, label]) => new Option(label, value)));

async function loadSetup() {
  const first = !setup;
  try {
    setup = await (await call(`/api/translation${localStorage.getItem(EXTRAS) ? "?extras=1" : ""}`)).json();
  } catch (error) {
    $("modelNote").textContent = `The translation setup could not be read: ${error.message}`;
    return;
  }
  const genre = $("genre").value;
  fillSelect("genre", Object.entries(setup.genres));
  if (genre) $("genre").value = genre;
  if (first) {
    fillSelect("lang", Object.entries(setup.languages));
    restore();
    drawTask();
  }
  drawModels();
}

const hasModel = (name) => setup.installed_models.includes(name) || setup.installed_models.includes(`${name}:latest`);

function drawModels() {
  const entries = new Map(setup.tiers.map((tier) => {
    const notes = [hasModel(tier.model) ? "ready" : `${tier.download} download`];
    if (tier.id === setup.recommended.id) notes.push("suggested");
    return [tier.model, `${tier.model} (${notes.join(", ")})`];
  }));
  for (const name of [...setup.installed_models, setup.model]) if (!entries.has(name)) entries.set(name, name);
  fillSelect("model", [...entries]);
  $("model").value = setup.model;
  const card = setup.gpu ? `${setup.gpu.name} with ${setup.gpu.vram_gb} GB` : "No graphics card found, so translation will be slow";
  const state = !setup.ollama.installed ? "Ollama is missing. Install it from ollama.com or run the installer again."
    : !setup.ollama.running ? "Ollama starts with the first translation."
      : hasModel(setup.model) ? "The model is ready." : "The model must be downloaded once.";
  $("modelNote").textContent = `${card}. ${state}`;
  $("pull").hidden = !setup.ollama.installed || hasModel(setup.model) || !!server.pull?.model;
}

function drawPull() {
  const { model, status, fraction, error } = server.pull;
  $("pullBar").hidden = !model;
  if (model) {
    wasPulling = true;
    $("pull").hidden = true;
    if (fraction == null) $("pullBar").removeAttribute("value"); else $("pullBar").value = fraction;
    $("modelNote").textContent = `Downloading ${model}: ${status}`;
  } else if (wasPulling) {
    wasPulling = false;
    notify(error ? `The model download failed: ${error}` : status, { bad: !!error });
    loadSetup();
  }
}

/* ---------- events ---------- */

function connect() {
  for (const id of ["addFiles", "welcomeAdd"]) $(id).onclick = () => $("pickFiles").click();
  $("addFolder").onclick = () => $("pickFolder").click();
  for (const id of ["pickFiles", "pickFolder"]) $(id).onchange = async ({ target }) => { await addFiles([...target.files]); target.value = ""; };
  $("tickAll").onclick = () => {
    const clear = allTicked();
    for (const id of everyPage()) if (clear) ticked.delete(id); else ticked.add(id);
    drawStrip();
  };

  $("start").onclick = startRun;
  $("stop").onclick = guarded(async () => { await send("/api/cancel", {}); notify("Stopping after the current page."); await poll(); });
  $("save").onclick = exportFiles;
  $("saveFormat").onchange = () => {
    const translated = $("saveFormat").value === "translated";
    $("saveExtras").hidden = translated;
    $("saveNote").hidden = !translated;
  };
  $("openSettings").onclick = () => { $("settingsDialog").showModal(); loadSetup(); };
  $("openSave").onclick = () => $("saveDialog").showModal();
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.onclick = ({ target }) => { if (target === dialog || target.closest("[data-close]")) dialog.close(); };
  }

  $("zoomIn").onclick = () => zoomBy(1.3);
  $("zoomOut").onclick = () => zoomBy(1 / 1.3);
  $("zoomFit").onclick = () => { zoom = null; resizePaper(); };
  $("sheetScroll").addEventListener("wheel", (event) => {
    if (!event.ctrlKey) return;
    event.preventDefault();
    zoomBy(event.deltaY < 0 ? 1.12 : 1 / 1.12);
  }, { passive: false });
  new ResizeObserver(() => { if (!zoom) resizePaper(); }).observe($("sheetScroll"));
  document.querySelectorAll("[data-mark]").forEach((box) => { box.onchange = drawMarks; });

  $("viewPick").onchange = drawReader;
  $("copy").onclick = guarded(async () => {
    const text = plainText();
    if (!text) throw new Error("There is nothing to copy yet.");
    await navigator.clipboard.writeText(text);
    notify("Copied.");
  });
  for (const area of [$("marks"), $("readerBody")]) {
    area.onmouseover = ({ target }) => highlight(target.closest("[data-ref]")?.dataset.ref);
    area.onmouseleave = () => highlight(null);
  }
  $("marks").onclick = ({ target }) => {
    if (target.dataset.ref) $("readerBody").querySelector(`[data-ref="${target.dataset.ref}"]`)?.scrollIntoView({ block: "center" });
  };

  for (const id of REMEMBERED) $(id).addEventListener("input", remember);
  $("model").onchange = guarded(async () => { await send("/api/translation/model", { model: $("model").value }); await loadSetup(); });
  $("pull").onclick = guarded(async () => { await send("/api/translation/pull", { model: $("model").value }); await poll(); });
  $("showDir").onclick = guarded(() => send("/api/open-folder", { path: $("outDir").value.trim() || null }));

  let taps = 0;
  $("seal").onclick = () => {
    taps += 1;
    if (taps < 7) return;
    taps = 0;
    if (localStorage.getItem(EXTRAS)) localStorage.removeItem(EXTRAS); else localStorage.setItem(EXTRAS, "1");
    notify(localStorage.getItem(EXTRAS) ? "お疲れさま！" : "またね！");
    loadSetup();
  };

  let depth = 0;
  const carriesFiles = (event) => event.dataTransfer?.types.includes("Files");
  const hover = (change) => (event) => {
    if (!carriesFiles(event)) return;
    event.preventDefault();
    depth = Math.max(0, depth + change);
    $("drop").hidden = !depth;
  };
  addEventListener("dragenter", hover(1));
  addEventListener("dragleave", hover(-1));
  addEventListener("dragover", hover(0));
  addEventListener("drop", (event) => {
    if (!carriesFiles(event)) return;
    event.preventDefault();
    depth = 0;
    $("drop").hidden = true;
    addFiles([...event.dataTransfer.files]);
  });
}

async function keepPolling() {
  await poll();
  setTimeout(keepPolling, 800);
}

connect();
drawTask();
drawReader();
loadSetup();
poll().then(() => { if (server.files.length) goTo(server.files[0].id, 0); keepPolling(); });
