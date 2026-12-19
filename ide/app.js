/* tekto IDE: file tree, Monaco editor, search, git changes, terminals (tekto + shells) and tekto's settings.
   Plain JavaScript, no build step. The server is tekto_ide.py. */
"use strict";

// ════════════════════════════════════════════════════════════════════ helpers
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style") el.style.cssText = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = !!v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, params = {}) {
  const u = new URL(path, location.origin);
  for (const [k, v] of Object.entries(params)) u.searchParams.set(k, v);
  const r = await fetch(u);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { status: r.status, data: j });
  return j;
}

async function post(path, body = {}) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Tekto": "1" },
                                body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { status: r.status, data: j });
  return j;
}

let msgTimer;
function say(text, kind = "") {
  const el = $("#st-msg");
  el.textContent = text;
  el.style.color = kind === "err" ? "var(--red)" : kind === "ok" ? "var(--green)" : "";
  clearTimeout(msgTimer);
  msgTimer = setTimeout(() => (el.textContent = ""), 6000);
}

const base = (p) => p.split("/").pop();
const dirOf = (p) => (p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : ".");
const join = (d, n) => (d === "." || !d ? n : `${d}/${n}`);

// ---- dialogs
function dialog(build) {
  return new Promise((resolve) => {
    const box = $("#dialog");
    const done = (v) => { box.hidden = true; box.replaceChildren(); document.removeEventListener("keydown", esc, true); resolve(v); };
    const esc = (e) => { if (e.key === "Escape") { e.stopPropagation(); done(null); } };
    document.addEventListener("keydown", esc, true);
    box.replaceChildren(build(done));
    box.hidden = false;
    box.onclick = (e) => { if (e.target === box) done(null); };
    const f = $("input, textarea", box) || $("button.primary", box);
    f && f.focus();
    if (f && f.select) f.select();
  });
}

function ask(title, { text = "", value = "", placeholder = "", ok = "OK", multiline = false } = {}) {
  return dialog((done) => {
    const inp = multiline ? h("textarea", { rows: 4, placeholder }) : h("input", { placeholder, spellcheck: "false" });
    inp.value = value;
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (!multiline || e.ctrlKey || e.metaKey)) { e.preventDefault(); done(inp.value.trim() || null); }
    });
    return h("div", { class: "dlg" }, h("h3", { text: title }), text && h("p", { text }), inp,
      h("div", { class: "actions" }, h("button", { onclick: () => done(null), text: "Cancel" }),
        h("button", { class: "primary", onclick: () => done(inp.value.trim() || null), text: ok })));
  });
}

function confirmDlg(title, text, ok = "OK", danger = false) {
  return dialog((done) => h("div", { class: "dlg" }, h("h3", { text: title }), text && h("p", { text }),
    h("div", { class: "actions" }, h("button", { onclick: () => done(false), text: "Cancel" }),
      h("button", { class: danger ? "primary danger" : "primary", onclick: () => done(true), text: ok }))));
}

// ---- context menu
function menu(x, y, items) {
  const m = $("#menu");
  m.replaceChildren(...items.map((it) => (it === "-" ? h("hr") :
    h("div", { onclick: () => { m.hidden = true; it[1](); }, text: it[0] }))));
  m.hidden = false;
  const r = m.getBoundingClientRect();
  m.style.left = Math.min(x, innerWidth - r.width - 6) + "px";
  m.style.top = Math.min(y, innerHeight - r.height - 6) + "px";
}
document.addEventListener("mousedown", (e) => { if (!e.target.closest("#menu")) $("#menu").hidden = true; });

// ════════════════════════════════════════════════════════════════════ state
const S = {
  info: null,
  docs: {},          // path -> {path, abs, model, mtime, saved (alt version id), conflict, gone}
  tabs: [],          // {id, kind: file|diff|settings, path, title, orig}
  active: null,
  expanded: new Set(["."]),
  dirItems: {},      // dir path -> items
  dirSig: {},
  selected: null,
  git: {},           // rel path -> M | A | D | ?
  files: null, filesAt: 0,
  langByExt: {}, langByName: {},
};
let editor, diffEditor, monacoReady;

// ════════════════════════════════════════════════════════════════════ Monaco
const SETTINGS_SCHEMA = {
  type: "object",
  properties: {
    checks: { type: "array", description: "Commands tekto runs after edits; it reports only new problems.",
      items: { type: "object", required: ["run"], properties: {
        files: { anyOf: [{ type: "string" }, { type: "array", items: { type: "string" } }], description: "Glob(s), e.g. *.py" },
        run: { type: "string", description: "The command. {file} is the changed file; without it the whole project is checked." },
        timeout: { type: "integer", description: "Seconds (default 60)" } } } },
    hooks: { type: "object", description: "Shell commands on tekto's events (exit 2 blocks, stderr says why).",
      propertyNames: { enum: ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "Notification", "SessionEnd"] },
      additionalProperties: { type: "array", items: { type: "object", properties: {
        matcher: { type: "string", description: "Regex for the tool name (tekto's or Claude Code's names, mcp__server__tool)" },
        command: { type: "string" }, timeout: { type: "integer" }, hooks: { type: "array" } } } } },
    mcpServers: { type: "object", description: "MCP servers (stdio: command/args/env; HTTP: type http + url/headers).",
      additionalProperties: { type: "object", properties: {
        type: { enum: ["stdio", "http"] }, command: { type: "string" }, args: { type: "array", items: { type: "string" } },
        env: { type: "object", additionalProperties: { type: "string" } }, url: { type: "string" },
        headers: { type: "object", additionalProperties: { type: "string" } },
        tools: { type: "array", items: { type: "string" }, description: "Only these tools (less context)" },
        allow: { anyOf: [{ const: "*" }, { type: "boolean" }, { type: "array", items: { type: "string" } }],
                 description: "Tools that run without asking" },
        timeout: { type: "integer" }, disabled: { type: "boolean" } } } },
  },
};

function initMonaco() {
  return new Promise((resolve) => {
    require.config({ paths: { vs: "/vendor/monaco/vs" } });
    require(["vs/editor/editor.main"], () => {
      monaco.editor.defineTheme("tekto", {
        base: "vs-dark", inherit: true,
        rules: [{ token: "comment", foreground: "6b6b7b", fontStyle: "italic" }, { token: "keyword", foreground: "c4b5fd" },
                { token: "string", foreground: "a7f3d0" }, { token: "number", foreground: "fcd34d" },
                { token: "type", foreground: "67e8f9" }],
        colors: { "editor.background": "#15151a", "editor.lineHighlightBackground": "#1d1d24",
                  "editorLineNumber.foreground": "#4a4a58", "editorLineNumber.activeForeground": "#a78bfa",
                  "editor.selectionBackground": "#a78bfa40", "editorCursor.foreground": "#a78bfa",
                  "editorIndentGuide.background1": "#24242c", "editorWidget.background": "#1b1b21",
                  "diffEditor.insertedTextBackground": "#86efac22", "diffEditor.removedTextBackground": "#fca5a522" },
      });
      for (const l of monaco.languages.getLanguages()) {
        for (const e of l.extensions || []) S.langByExt[e.toLowerCase()] ||= l.id;
        for (const f of l.filenames || []) S.langByName[f] ||= l.id;
      }
      monaco.languages.json.jsonDefaults.setDiagnosticsOptions({ validate: true, allowComments: false,
        schemas: [{ uri: "tekto://settings.schema.json", fileMatch: ["**/.tekto/settings.json", "**/tekto/settings.json", "**/.mcp.json"],
                    schema: SETTINGS_SCHEMA }] });
      const opts = { theme: "tekto", automaticLayout: true, fontFamily: "JetBrains Mono, Fira Code, ui-monospace, monospace",
                     fontSize: 13, fontLigatures: true, minimap: { enabled: true, scale: 1 }, smoothScrolling: true,
                     scrollBeyondLastLine: false, renderWhitespace: "selection", bracketPairColorization: { enabled: true },
                     stickyScroll: { enabled: true }, tabSize: 4 };
      editor = monaco.editor.create($("#editor"), { ...opts, model: null });
      diffEditor = monaco.editor.createDiffEditor($("#diff"), { ...opts, renderSideBySide: true, originalEditable: false,
                                                               renderGutterMenu: false, renderMarginRevertIcon: false,
                                                               hideUnchangedRegions: { enabled: false } });
      editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => save());
      diffEditor.getModifiedEditor().addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => save());
      editor.addAction({ id: "tekto.ask", label: "tekto: Ask about the selection", contextMenuGroupId: "0_tekto",
        contextMenuOrder: 1, keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyI], run: () => askTekto() });
      editor.addAction({ id: "tekto.mention", label: "tekto: Mention this file in the prompt", contextMenuGroupId: "0_tekto",
        contextMenuOrder: 2, run: () => { const t = activeTab(); t && toTekto(`@${t.path} `); } });
      editor.addAction({ id: "tekto.diff", label: "tekto: Compare with git HEAD", contextMenuGroupId: "0_tekto",
        contextMenuOrder: 3, run: () => { const t = activeTab(); t && openDiff(t.path); } });
      editor.onDidChangeCursorPosition((e) => ($("#st-pos").textContent = `Ln ${e.position.lineNumber}, Col ${e.position.column}`));
      resolve();
    });
  });
}

function langOf(path) {
  const name = base(path);
  if (S.langByName[name]) return S.langByName[name];
  const m = name.match(/(\.[^.]+)$/);
  return (m && S.langByExt[m[1].toLowerCase()]) || "plaintext";
}

// ════════════════════════════════════════════════════════════════════ documents and tabs
async function loadDoc(path) {
  if (S.docs[path]) return S.docs[path];
  const f = await api("/api/file", { path });
  if (f.binary) throw new Error(`${path}: ${f.reason}`);
  const uri = monaco.Uri.file(f.abs);
  const model = monaco.editor.getModel(uri) || monaco.editor.createModel(f.text, langOf(path), uri);
  const d = { path, abs: f.abs, model, mtime: f.mtime, saved: model.getAlternativeVersionId(), conflict: null, gone: false };
  model.onDidChangeContent(() => renderTabs());
  return (S.docs[path] = d);
}
const isDirty = (d) => d && d.model.getAlternativeVersionId() !== d.saved;
const activeTab = () => S.tabs.find((t) => t.id === S.active);

async function openFile(path, line) {
  await monacoReady;
  try {
    await loadDoc(path);
  } catch (e) { return say(e.message, "err"); }
  let t = S.tabs.find((t) => t.kind === "file" && t.path === path);
  if (!t) S.tabs.push((t = { id: "f:" + path, kind: "file", path, title: base(path) }));
  activate(t.id);
  if (line) {
    editor.revealLineInCenter(line);
    editor.setPosition({ lineNumber: line, column: 1 });
    editor.focus();
  }
  S.selected = path;
  renderTree();
}

async function openDiff(path, origText, label) {
  await monacoReady;
  const d = await loadDoc(path).catch((e) => say(e.message, "err"));
  if (!d) return;
  if (origText == null) {
    const head = await api("/api/git/head", { path });
    origText = head.text;
    label = head.exists ? "HEAD" : "new file";
  }
  const id = "d:" + path + ":" + (label || "HEAD");
  let t = S.tabs.find((t) => t.id === id);
  if (t) t.orig.setValue(origText);
  else S.tabs.push((t = { id, kind: "diff", path, title: `${base(path)} ↔ ${label}`,
                         orig: monaco.editor.createModel(origText, langOf(path)) }));
  activate(t.id);
}

function openSettings(anchor) {
  let t = S.tabs.find((t) => t.kind === "settings");
  if (!t) S.tabs.push((t = { id: "settings", kind: "settings", title: "tekto settings" }));
  activate(t.id);
  renderSettings(anchor);
}

function activate(id) {
  const prev = activeTab();
  if (prev && prev.kind === "file" && editor.getModel()) prev.view = editor.saveViewState();
  S.active = id;
  const t = activeTab();
  $("#welcome").hidden = !!t;
  $("#editor").hidden = !t || t.kind !== "file";
  $("#diff").hidden = !t || t.kind !== "diff";
  $("#settings").hidden = !t || t.kind !== "settings";
  if (t && t.kind === "file") {
    const d = S.docs[t.path];
    editor.setModel(d.model);
    if (t.view) editor.restoreViewState(t.view);
    editor.focus();
    $("#st-lang").textContent = d.model.getLanguageId();
  } else if (t && t.kind === "diff") {
    diffEditor.setModel({ original: t.orig, modified: S.docs[t.path].model });
    $("#st-lang").textContent = S.docs[t.path].model.getLanguageId();
  } else {
    $("#st-lang").textContent = "";
    $("#st-pos").textContent = "";
    if (t && t.kind === "settings" && !settingsCache) renderSettings();
  }
  if (t && t.path) { S.selected = t.path; }
  renderTabs();
  renderBanner();
}

async function closeTab(id) {
  const i = S.tabs.findIndex((t) => t.id === id);
  if (i < 0) return;
  const t = S.tabs[i];
  const others = S.tabs.filter((o) => o !== t && o.path === t.path);
  if (t.path && !others.length && isDirty(S.docs[t.path])) {
    if (!(await confirmDlg(`Close ${base(t.path)}?`, "It has changes that are not saved. They will be lost.", "Close without saving", true))) return;
  }
  S.tabs.splice(i, 1);
  const dm = diffEditor.getModel();
  if (dm && (dm.original === t.orig || (t.path && !others.length && S.docs[t.path] && dm.modified === S.docs[t.path].model))) diffEditor.setModel(null);
  if (t.orig) t.orig.dispose();
  if (t.path && !others.length && S.docs[t.path]) {
    if (editor.getModel() === S.docs[t.path].model) editor.setModel(null);
    S.docs[t.path].model.dispose();
    delete S.docs[t.path];
  }
  if (S.active === id) activate(S.tabs[Math.min(i, S.tabs.length - 1)]?.id || null);
  else renderTabs();
}

function renderTabs() {
  const bar = $("#tabs");
  bar.replaceChildren(...S.tabs.map((t) => {
    const d = t.path && S.docs[t.path];
    const dup = t.kind === "file" && S.tabs.some((o) => o !== t && o.kind === "file" && base(o.path) === base(t.path));
    const el = h("div", { class: `tab${t.id === S.active ? " on" : ""}${t.kind !== "diff" && isDirty(d) ? " dirty" : ""}`,
                          title: t.path || t.title, onclick: () => activate(t.id),
                          onauxclick: (e) => { if (e.button === 1) closeTab(t.id); } },
      t.kind === "settings" ? h("span", { class: "mark", style: "width:14px;height:14px;font-size:9px;border-radius:3px", text: "T" }) : null,
      h("span", { text: t.title }), dup && h("em", { text: dirOf(t.path) }), d && d.gone && h("em", { text: "(deleted)" }),
      h("span", { class: "x", title: "Close", onclick: (e) => { e.stopPropagation(); closeTab(t.id); } }, h("span", { text: "×" })));
    return el;
  }));
  const on = $(".tab.on", bar);
  on && on.scrollIntoView({ block: "nearest", inline: "nearest" });
}

function renderBanner() {
  const t = activeTab();
  const d = t && t.path && S.docs[t.path];
  const b = $("#banner");
  if (!d || !d.conflict) { b.hidden = true; return; }
  b.replaceChildren(h("span", { text: `${base(d.path)} changed on disk while you have unsaved changes.` }), h("span", { class: "spacer" }),
    h("button", { text: "Compare", onclick: () => openDiff(d.path, d.conflict.text, "on disk") }),
    h("button", { text: "Keep mine", onclick: () => { d.mtime = d.conflict.mtime; d.conflict = null; renderBanner(); } }),
    h("button", { class: "danger", text: "Load from disk", onclick: () => { setText(d, d.conflict.text, d.conflict.mtime); d.conflict = null; renderBanner(); } }));
  b.hidden = false;
}

function setText(d, text, mtime) {
  if (d.model.getValue() !== text) {
    d.model.pushEditOperations([], [{ range: d.model.getFullModelRange(), text }], () => null);   // undo still works
  }
  d.saved = d.model.getAlternativeVersionId();
  d.mtime = mtime;
  renderTabs();
}

async function save(force = false) {
  const t = activeTab();
  if (!t || !t.path) return;
  const d = S.docs[t.path];
  try {
    const r = await post("/api/file", { path: d.path, text: d.model.getValue(), mtime: d.mtime, force });
    d.mtime = r.mtime;
    d.saved = d.model.getAlternativeVersionId();
    d.conflict = null;
    d.gone = false;
    renderTabs(); renderBanner();
    say(`Saved ${d.path}`, "ok");
    refreshGit();
    if (/(^|\/)(\.tekto\/settings\.json|\.mcp\.json|settings\.json|config\.env)$/.test(d.path)) settingsCache = null;
  } catch (e) {
    if (e.status === 409 && (await confirmDlg("The file changed on disk", `${d.path} was changed by someone else (tekto?) since you opened it. Overwrite it with your version?`, "Overwrite", true)))
      return save(true);
    if (e.status !== 409) say(`Could not save: ${e.message}`, "err");
  }
}

// ════════════════════════════════════════════════════════════════════ file tree
async function loadDir(path) {
  const r = await api("/api/tree", { path });
  S.dirItems[path] = r.items;
}

function renderTree() {
  const root = $("#tree");
  const rows = [];
  const changedDirs = new Set();
  for (const p of Object.keys(S.git)) { let d = dirOf(p); while (d !== ".") { changedDirs.add(d); d = dirOf(d); } }
  const walk = (dir, depth) => {
    for (const it of S.dirItems[dir] || []) {
      const open = it.dir && S.expanded.has(it.path);
      const g = S.git[it.path];
      const row = h("div", { class: `row${S.selected === it.path ? " sel" : ""}${g ? " git-" + g : ""}${it.dir && changedDirs.has(it.path) ? " dirgit" : ""}`,
                             style: `padding-left:${8 + depth * 14}px`, title: it.path,
                             onclick: () => (it.dir ? toggleDir(it.path) : openFile(it.path)),
                             oncontextmenu: (e) => { e.preventDefault(); treeMenu(e, it); } },
        h("span", { class: "tw", text: it.dir ? (open ? "▾" : "▸") : "" }),
        h("span", { class: "ic", text: it.dir ? "" : fileIcon(it.name) }),
        h("span", { class: "nm", text: it.name }),
        g && h("span", { class: "gs " + g, text: g === "?" ? "U" : g }));
      rows.push(row);
      if (open) walk(it.path, depth + 1);
    }
  };
  walk(".", 0);
  root.replaceChildren(...rows);
  if (!rows.length) root.replaceChildren(h("div", { class: "empty", text: "Empty folder" }));
}

function fileIcon(name) {
  const e = (name.match(/\.([^.]+)$/) || [, ""])[1].toLowerCase();
  return { py: "py", js: "js", ts: "ts", tsx: "tx", jsx: "jx", json: "{}", md: "M↓", html: "<>", css: "#", sh: "$",
           rs: "rs", go: "go", toml: "≡", yml: "≡", yaml: "≡", env: "≡", c: "c", h: "h", cpp: "c+", java: "jv",
           png: "▣", jpg: "▣", svg: "▣", gif: "▣", lock: "🔒" }[e] || "·";
}

async function toggleDir(path) {
  S.selected = path;
  if (S.expanded.has(path)) S.expanded.delete(path);
  else {
    S.expanded.add(path);
    if (!S.dirItems[path]) await loadDir(path).catch((e) => say(e.message, "err"));
  }
  renderTree();
}

function treeMenu(e, it) {
  S.selected = it.path; renderTree();
  const dir = it.dir ? it.path : dirOf(it.path);
  menu(e.clientX, e.clientY, [
    ...(it.dir ? [] : [["Open", () => openFile(it.path)], ["Compare with git HEAD", () => openDiff(it.path)]]),
    ["Mention in tekto's prompt", () => toTekto(`@${it.path} `)],
    "-",
    ["New file here…", () => newEntry(dir, false)],
    ["New folder here…", () => newEntry(dir, true)],
    ["Rename…", () => renameEntry(it)],
    ["Copy path", () => navigator.clipboard.writeText(it.path)],
    "-",
    ["Delete…", () => deleteEntry(it)],
  ]);
}

async function newEntry(dir, folder) {
  const name = await ask(folder ? "New folder" : "New file", { text: `In ${dir === "." ? S.info.name : dir}/`, placeholder: folder ? "name" : "name.ext (folders/allowed/too)" });
  if (!name) return;
  const path = join(dir, name);
  try {
    await post("/api/fs", { op: folder ? "mkdir" : "create", path });
    S.expanded.add(dir);
    for (let d = dirOf(path); d !== "." && d !== dir; d = dirOf(d)) S.expanded.add(d);
    await reloadDirs();
    if (!folder) openFile(path);
  } catch (e) { say(e.message, "err"); }
}

async function renameEntry(it) {
  const to = await ask(`Rename ${it.name}`, { value: it.path });
  if (!to || to === it.path) return;
  try {
    await post("/api/fs", { op: "rename", path: it.path, to });
    for (const t of S.tabs.filter((t) => t.path === it.path)) await closeTab(t.id);
    await reloadDirs();
    if (!it.dir) openFile(to);
  } catch (e) { say(e.message, "err"); }
}

async function deleteEntry(it) {
  if (!(await confirmDlg(`Delete ${it.name}?`, it.dir ? `The folder ${it.path} and everything in it will be deleted.` : `${it.path} will be deleted. git can restore it if it was committed.`, "Delete", true))) return;
  try {
    await post("/api/fs", { op: "delete", path: it.path });
    for (const t of S.tabs.filter((t) => t.path === it.path || (t.path || "").startsWith(it.path + "/"))) {
      const d = S.docs[t.path]; if (d) d.saved = d.model.getAlternativeVersionId();
      await closeTab(t.id);
    }
    await reloadDirs();
  } catch (e) { say(e.message, "err"); }
}

async function reloadDirs() {
  for (const d of [...S.expanded]) await loadDir(d).catch(() => S.expanded.delete(d));
  renderTree();
}

// ════════════════════════════════════════════════════════════════════ search, changes, quick open
let searchTimer;
async function runSearch() {
  const q = $("#q").value;
  const box = $("#search-results");
  if (!q) return box.replaceChildren();
  box.replaceChildren(h("div", { class: "empty", text: "Searching…" }));
  try {
    const r = await api("/api/search", { q, regex: $("#q-regex").checked ? 1 : 0, case: $("#q-case").checked ? 1 : 0 });
    const groups = {};
    for (const hit of r.hits) (groups[hit.path] ||= []).push(hit);
    let rx = null;
    try { rx = new RegExp($("#q-regex").checked ? q : q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), $("#q-case").checked ? "g" : "gi"); } catch {}
    const out = [];
    for (const [path, hits] of Object.entries(groups)) {
      out.push(h("div", { class: "hit-file", onclick: () => openFile(path) }, base(path), h("small", { text: `${dirOf(path)} · ${hits.length}` })));
      for (const hit of hits.slice(0, 50)) {
        const line = hit.text.trimStart();
        const el = h("div", { class: "hit", onclick: () => openFile(path, hit.line) }, h("i", { text: hit.line }));
        let last = 0;
        if (rx) for (const m of line.matchAll(rx)) {
          if (!m[0]) break;
          el.append(line.slice(last, m.index), h("b", { text: m[0] }));
          last = m.index + m[0].length;
        }
        el.append(line.slice(last));
        out.push(el);
      }
    }
    if (!out.length) out.push(h("div", { class: "empty", text: "No results" }));
    if (r.more) out.push(h("div", { class: "empty", text: "More than 1000 results: narrow the search" }));
    box.replaceChildren(...out);
  } catch (e) { box.replaceChildren(h("div", { class: "empty", text: e.message })); }
}

async function refreshGit() {
  try {
    const r = await api("/api/git");
    const changed = JSON.stringify(r.files) !== JSON.stringify(S.git);
    S.git = r.files;
    if (!changed) return;
    renderTree();
    const n = Object.keys(S.git).length;
    $("#changes-count").hidden = !n;
    $("#changes-count").textContent = n;
    const box = $("#changes");
    if (!r.repo) return box.replaceChildren(h("div", { class: "empty", text: "Not a git repository" }));
    box.replaceChildren(...(n ? Object.entries(S.git).sort().map(([p, g]) =>
      h("div", { class: "row", style: "padding-left:12px", title: p,
                 onclick: () => (g === "D" ? say(`${p} was deleted`) : openDiff(p)),
                 oncontextmenu: (e) => { e.preventDefault(); menu(e.clientX, e.clientY, [["Open", () => openFile(p)], ["Compare with HEAD", () => openDiff(p)], ["Mention in tekto's prompt", () => toTekto(`@${p} `)]]); } },
        h("span", { class: "ic", text: fileIcon(p) }), h("span", { class: "nm", text: base(p) }),
        h("small", { style: "color:var(--faint);overflow:hidden;text-overflow:ellipsis", text: dirOf(p) === "." ? "" : dirOf(p) }),
        h("span", { class: "gs " + g, text: g === "?" ? "U" : g }))) : [h("div", { class: "empty", text: "No changes" })]));
  } catch {}
}

async function quickOpen() {
  const pal = $("#palette"), input = $("#palette-input"), list = $("#palette-list");
  pal.hidden = false;
  input.value = "";
  input.focus();
  if (!S.files || Date.now() - S.filesAt > 30000) {
    list.replaceChildren(h("div", { class: "empty", text: "Loading…" }));
    try { S.files = (await api("/api/files")).files; S.filesAt = Date.now(); } catch (e) { return say(e.message, "err"); }
  }
  let sel = 0, shown = [];
  const score = (p, q) => {          // fuzzy: every letter in order; bonus for the file name and for runs
    let i = 0, s = 0, run = 0, pos = [];
    const lp = p.toLowerCase(), start = lp.lastIndexOf("/") + 1;
    for (let j = 0; j < lp.length && i < q.length; j++) {
      if (lp[j] === q[i]) { s += 1 + run * 2 + (j >= start ? 2 : 0); run++; i++; pos.push(j); } else run = 0;
    }
    return i === q.length ? [s - p.length * 0.01, pos] : null;
  };
  const draw = () => {
    const q = input.value.trim().toLowerCase().replace(/\s+/g, "");
    shown = q ? S.files.map((p) => [p, score(p, q)]).filter((x) => x[1]).sort((a, b) => b[1][0] - a[1][0]).slice(0, 60)
              : S.files.slice(0, 60).map((p) => [p, [0, []]]);
    sel = Math.min(sel, Math.max(0, shown.length - 1));
    list.replaceChildren(...shown.map(([p, [, pos]], i) => {
      const name = base(p), off = p.length - name.length, set = new Set(pos);
      const nm = h("span");
      [...name].forEach((c, j) => nm.append(set.has(off + j) ? h("b", { text: c }) : c));
      return h("div", { class: "pi" + (i === sel ? " on" : ""), onmousedown: (e) => { e.preventDefault(); pick(i); } }, nm, h("small", { text: dirOf(p) === "." ? "" : dirOf(p) }));
    }));
    if (!shown.length) list.replaceChildren(h("div", { class: "empty", text: "No matching files" }));
    $(".pi.on", list)?.scrollIntoView({ block: "nearest" });
  };
  const close = () => { pal.hidden = true; input.oninput = input.onkeydown = input.onblur = null; };
  const pick = (i) => { const p = shown[i]; close(); p && openFile(p[0]); };
  input.oninput = () => { sel = 0; draw(); };
  input.onblur = close;
  input.onkeydown = (e) => {
    if (e.key === "ArrowDown") { sel = Math.min(sel + 1, shown.length - 1); draw(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); draw(); e.preventDefault(); }
    else if (e.key === "Enter") { e.preventDefault(); pick(sel); }
    else if (e.key === "Escape") { close(); }
  };
  draw();
}

// ════════════════════════════════════════════════════════════════════ live sync: tekto's edits show up as it makes them
async function poll() {
  if (document.hidden) return;
  try {
    const r = await post("/api/stat", { files: Object.keys(S.docs), dirs: [...S.expanded] });
    for (const [path, m] of Object.entries(r.files)) {
      const d = S.docs[path];
      if (!d) continue;
      if (m == null) { if (!d.gone) { d.gone = true; renderTabs(); } continue; }
      if (d.gone) { d.gone = false; renderTabs(); }
      if (m > d.mtime + 0.0005 && (!d.conflict || m > d.conflict.mtime + 0.0005)) {
        const f = await api("/api/file", { path });
        if (f.binary) continue;
        if (!isDirty(d)) { setText(d, f.text, f.mtime); say(`${path} changed on disk: reloaded`); }
        else { d.conflict = { text: f.text, mtime: f.mtime }; renderBanner(); }
      }
    }
    let dirs = false;
    for (const [p, sig] of Object.entries(r.dirs)) {
      if (sig && S.dirSig[p] && S.dirSig[p] !== sig) { await loadDir(p).catch(() => {}); dirs = true; S.files = null; }
      S.dirSig[p] = sig;
    }
    if (dirs) renderTree();
  } catch {}
}

// ════════════════════════════════════════════════════════════════════ terminals
const T = {};        // id -> {id, kind, term, fit, ws, el, overlay, title}
let activeTerm = null;
const XTERM_THEME = { background: "#101014", foreground: "#d7d7de", cursor: "#a78bfa", cursorAccent: "#101014",
  selectionBackground: "#a78bfa44", black: "#23232b", red: "#f87171", green: "#86efac", yellow: "#fcd34d", blue: "#93c5fd",
  magenta: "#c4b5fd", cyan: "#67e8f9", white: "#d7d7de", brightBlack: "#5d5d6a", brightRed: "#fca5a5",
  brightGreen: "#bbf7d0", brightYellow: "#fde68a", brightBlue: "#bfdbfe", brightMagenta: "#ddd6fe",
  brightCyan: "#a5f3fc", brightWhite: "#ffffff" };

function addTerm(id, kind) {
  if (T[id]) return showTerm(id);
  const el = h("div", { class: "term" });
  $("#terms").append(el);
  const term = new Terminal({ fontFamily: "JetBrains Mono, Fira Code, ui-monospace, monospace", fontSize: 13,
                              lineHeight: 1.15, theme: XTERM_THEME, cursorBlink: true, scrollback: 10000,
                              allowProposedApi: false, macOptionIsMeta: true });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(el);
  const t = T[id] = { id, kind, term, fit, el, ws: null, overlay: null, retry: 0,
                      title: kind === "tekto" ? "tekto" : "shell " + id.replace(/\D/g, "") };
  term.onData((d) => t.ws && t.ws.readyState === 1 && t.ws.send(JSON.stringify({ t: "in", d })));
  term.onResize(({ cols, rows }) => t.ws && t.ws.readyState === 1 && t.ws.send(JSON.stringify({ t: "resize", cols, rows })));
  new ResizeObserver(() => { if (el.offsetParent) try { fit.fit(); } catch {} }).observe(el);
  term.attachCustomKeyEventHandler((e) => {
    if (e.type === "keydown" && e.ctrlKey && e.key === "`") { e.preventDefault(); editor && editor.focus(); return false; }
    return true;
  });
  connect(t);
  showTerm(id);
  renderTermTabs();
}

function connect(t) {
  try { t.fit.fit(); } catch {}
  const q = new URLSearchParams({ id: t.id, kind: t.kind, cols: t.term.cols, rows: t.term.rows });
  const ws = new WebSocket(`ws://${location.host}/ws/term?${q}`);
  ws.binaryType = "arraybuffer";
  t.ws = ws;
  ws.onopen = () => { t.retry = 0; t.term.reset(); setOverlay(t, null); ws.send(JSON.stringify({ t: "resize", cols: t.term.cols, rows: t.term.rows })); };
  ws.onmessage = (e) => {
    if (typeof e.data === "string") {
      const m = JSON.parse(e.data);
      if (m.t === "exit" && !t.restarting) setOverlay(t, `${t.kind === "tekto" ? "tekto" : "The shell"} exited${m.code != null ? ` (code ${m.code})` : ""}.`, true);
      return;
    }
    t.term.write(new Uint8Array(e.data));
  };
  ws.onclose = () => {
    if (t.ws !== ws || t.closed) return;
    setOverlay(t, "Disconnected from the tekto IDE server. Reconnecting…");
    setTimeout(() => !t.closed && t.ws === ws && connect(t), Math.min(5000, 800 * ++t.retry));
  };
}

function setOverlay(t, text, restart = false) {
  t.overlay && t.overlay.remove();
  t.overlay = null;
  if (!text) return;
  t.overlay = h("div", { class: "term-overlay" }, h("div", {}, h("div", { text }),
    restart && h("button", { class: "primary", text: t.kind === "tekto" ? "Start tekto again" : "Start a new shell", onclick: () => restartTerm(t.id) })));
  t.el.append(t.overlay);
}

async function restartTerm(id) {
  const t = T[id];
  if (!t) return;
  t.restarting = true;
  try {
    await post("/api/term/restart", { id, kind: t.kind, cols: t.term.cols, rows: t.term.rows });
    const old = t.ws; t.ws = null; old && old.close();
    connect(t);
    showTerm(id);
    t.term.focus();
  } catch (e) { say(e.message, "err"); }
  setTimeout(() => (t.restarting = false), 1500);
}

async function closeTerm(id) {
  const t = T[id];
  if (!t || t.kind === "tekto") return;
  t.closed = true;
  t.ws && t.ws.close();
  await post("/api/term/close", { id }).catch(() => {});
  t.term.dispose(); t.el.remove();
  delete T[id];
  if (activeTerm === id) showTerm("tekto");
  renderTermTabs();
}

function showTerm(id) {
  activeTerm = id;
  for (const t of Object.values(T)) t.el.hidden = t.id !== id;
  const t = T[id];
  if (t) requestAnimationFrame(() => { try { t.fit.fit(); } catch {} });
  renderTermTabs();
}

function renderTermTabs() {
  const bar = $("#termtabs");
  bar.replaceChildren(...Object.values(T).map((t) =>
    h("div", { class: "tab" + (t.id === activeTerm ? " on" : ""), onclick: () => { showTerm(t.id); t.term.focus(); } },
      t.kind === "tekto" && h("span", { class: "mark", style: "width:14px;height:14px;font-size:9px;border-radius:3px", text: "T" }),
      h("span", { text: t.title }),
      t.kind !== "tekto" && h("span", { class: "x", title: "Close", onclick: (e) => { e.stopPropagation(); closeTerm(t.id); } }, h("span", { text: "×" })))),
    h("button", { class: "ghost icon", title: "New shell", text: "+", onclick: () => {
      let n = 1; while (T["shell-" + n]) n++;
      addTerm("shell-" + n, "shell");
    } }),
    h("span", { class: "grow" }),
    h("button", { class: "ghost", title: "Restart tekto with the settings from Settings → Session", text: "Restart tekto",
                  onclick: async () => {
                    if (await confirmDlg("Restart tekto?", "The running tekto stops (its conversation is saved, and continues with \"continue last session\" on) and starts again with your session settings.", "Restart")) restartTerm("tekto");
                  } }));
}

function toTekto(text, submit = false) {
  const t = T.tekto;
  if (!t || !t.ws || t.ws.readyState !== 1) return say("tekto's terminal is not connected", "err");
  showTerm("tekto");
  t.ws.send(JSON.stringify({ t: "in", d: text + (submit ? "\r" : "") }));
  t.term.focus();
  if (!submit) say("Added to tekto's prompt: press Enter in the terminal to send it");
}

async function askTekto() {
  const t = activeTab();
  if (!t || !t.path) return;
  const sel = editor.getSelection();
  const a = sel.startLineNumber, b = sel.endLineNumber - (sel.endColumn === 1 && sel.endLineNumber > a ? 1 : 0);
  const where = sel.isEmpty() ? `line ${a} of @${t.path}` : a === b ? `line ${a} of @${t.path}` : `lines ${a}-${b} of @${t.path}`;
  const q = await ask("Ask tekto", { text: `About ${where.replace("@", "")}`, placeholder: "e.g. explain this, fix the bug here, add tests for it" });
  if (!q) return;
  toTekto(`${q.replace(/\s+/g, " ")} (${where}) `);
}

// ════════════════════════════════════════════════════════════════════ settings
let settingsCache = null;
const MODES = [["ask", "ask before edits and commands"], ["accept-edits", "edit freely, ask before commands"], ["yolo", "never ask"]];
const EFFORTS = [["off", "no thinking (fastest)"], ["low", "low"], ["high", "high (default)"], ["xhigh", "extra high"]];
const WEBS = [["ask", "ask per site"], ["auto", "never ask"], ["off", "no internet"]];
const CONFIG_HELP = { PORT: "the model server's port", HOST: "where it listens", CTX: "context window in tokens",
  BACKEND: "auto tries Strata, then llama.cpp", EFFORT: "the server's default thinking effort",
  STRATA_BUILD: "Strata model build", STRATA_KV: "KV cache type (int8 is required on the iGPU)",
  STRATA_SOURCE: "model download source", VISION: "1 = load the picture reader (llama.cpp)", THREADS: "CPU threads (llama.cpp)" };
const CONFIG_CHOICES = { BACKEND: ["auto", "strata", "llamacpp"], EFFORT: ["off", "low", "high", "xhigh"], VISION: ["0", "1"],
  STRATA_BUILD: ["Compact", "Balanced", "Ultra", "UD-Q4_K_XL"], STRATA_SOURCE: ["huggingface", "modelscope", "auto"] };

const sel = (opts, value, onchange) => h("select", { onchange: (e) => onchange(e.target.value) },
  opts.map(([v, label]) => h("option", { value: v, selected: v === value ? "" : null, text: label })));
const field = (label, input, help) => h("label", { class: "field" }, h("span", { text: label }), input, help && h("small", { text: help }));
const checkbox = (label, value, onchange, help) => h("label", { class: "check", title: help || "" },
  h("input", { type: "checkbox", checked: value, onchange: (e) => onchange(e.target.checked) }), h("span", { text: label }));
const note = (el, text, kind = "") => { el.textContent = text; el.className = "note " + kind; };

function argvOf(p) {
  const a = ["--mode", p.mode];
  if (p.plan) a.push("--plan");
  if (p.effort === "off") a.push("--no-think"); else a.push("--effort", p.effort);
  a.push("--web", p.web);
  if (!p.memory) a.push("--no-memory");
  if (!p.check) a.push("--no-check");
  if (!p.hooks) a.push("--no-hooks");
  if (!p.mcp) a.push("--no-mcp");
  if (p.showBrowser) a.push("--show-browser");
  if (p.continue) a.push("-c");
  return a;
}

async function renderSettings(anchor) {
  const host = $("#settings");
  if (!settingsCache) {
    host.replaceChildren(h("div", { class: "settings" }, h("p", { class: "sub", text: "Loading…" })));
    try { settingsCache = await api("/api/settings"); } catch (e) { return host.replaceChildren(h("div", { class: "settings" }, h("p", { text: e.message }))); }
  }
  const s = settingsCache;
  const page = h("div", { class: "settings" },
    h("h1", { text: "tekto settings" }),
    h("p", { class: "sub", text: `For ${S.info.root}. Everything here is stored in plain files you can also edit by hand.` }),
    h("nav", { class: "snav" }, [["session", "Session"], ["server", "Model server"], ["checks", "Checks"], ["hooks", "Hooks"],
      ["mcp", "MCP servers"], ["notes", "Instructions & memory"]].map(([id, t]) =>
        h("a", { href: "#", text: t, onclick: (e) => { e.preventDefault(); $("#s-" + id).scrollIntoView({ behavior: "smooth" }); } }))),
    sessionCard(s), serverCard(s), checksCard(s), hooksCard(s), mcpCard(s), notesCard(s));
  host.replaceChildren(page);
  if (anchor) requestAnimationFrame(() => $("#s-" + anchor)?.scrollIntoView());
}

function card(id, title, desc, ...body) {
  return h("section", { class: "card", id: "s-" + id }, h("h2", {}, title), desc && h("p", { class: "desc", text: desc }), ...body);
}

// ---- session: how the tekto terminal starts
function sessionCard(s) {
  const p = { ...s.profile };
  const cmd = h("div", { class: "cmdline" });
  const upd = () => (cmd.textContent = "tekto " + argvOf(p).join(" "));
  const set = (k) => (v) => { p[k] = v; upd(); };
  const msg = h("span", { class: "note" });
  const saveP = async (restart) => {
    try {
      const r = await post("/api/profile", p);
      s.profile = p;
      $("#st-argv").textContent = "tekto " + r.argv.join(" ");
      note(msg, restart ? "Saved. tekto restarts…" : "Saved: applies when tekto starts next.", "ok");
      if (restart) restartTerm("tekto");
    } catch (e) { note(msg, e.message, "err"); }
  };
  upd();
  return card("session", "Session", "How the tekto terminal starts. tekto reads these when it starts: save and restart it to apply.",
    h("div", { class: "grid" },
      field("Permissions", sel(MODES.map(([v, d]) => [v, `${v}: ${d}`]), p.mode, set("mode"))),
      field("Thinking effort", sel(EFFORTS, p.effort, set("effort"))),
      field("Internet", sel(WEBS.map(([v, d]) => [v, `${v}: ${d}`]), p.web, set("web")))),
    h("div", { class: "grid", style: "margin-top:14px" },
      checkbox("Start in plan mode", p.plan, set("plan"), "research and present a plan; change nothing until you approve"),
      checkbox("Continue the last session", p.continue, set("continue"), "tekto -c: keep the conversation across restarts"),
      checkbox("Memory", p.memory, set("memory")),
      checkbox("Checks after edits", p.check, set("check")),
      checkbox("Hooks", p.hooks, set("hooks")),
      checkbox("MCP servers", p.mcp, set("mcp")),
      checkbox("Show the browser window", p.showBrowser, set("showBrowser"))),
    cmd,
    h("div", { class: "actions" }, h("button", { text: "Save", onclick: () => saveP(false) }),
      h("button", { class: "primary", text: "Save and restart tekto", onclick: () => saveP(true) }), msg));
}

// ---- the model server and config.env
function serverCard(s) {
  const vals = { ...s.config.values };
  const status = h("div", { class: "status-line" });
  const msg = h("span", { class: "note" });
  const drawStatus = (st) => {
    status.replaceChildren(h("i", { class: "dot" + (st.busy ? " busy" : st.up ? " up" : "") }),
      h("b", { text: st.busy ? "starting or stopping…" : st.up ? "running" : "stopped" }),
      h("span", { class: "mono", style: "color:var(--dim)", text: [st.url, st.model, st.backend].filter(Boolean).join(" · ") }),
      h("span", { class: "spacer" }),
      h("button", { text: "Start", disabled: st.up || st.busy, onclick: () => serverAction("start") }),
      h("button", { class: "danger", text: "Stop", disabled: !st.up || st.busy, onclick: () => serverAction("stop") }));
  };
  serverStatusHook = drawStatus;
  drawStatus(lastServer);
  const fields = Object.keys(vals).map((k) => field(k, CONFIG_CHOICES[k]
      ? sel([...new Set([...CONFIG_CHOICES[k], vals[k]])].map((v) => [v, v]), vals[k], (v) => (vals[k] = v))
      : h("input", { value: vals[k], spellcheck: "false", oninput: (e) => (vals[k] = e.target.value) }),
    CONFIG_HELP[k] || s.config.notes[k]));
  return card("server", "Model server", "tekto starts the local model server when it needs it and stops it when the last tekto exits.",
    status,
    s.config.exists ? h("div", { class: "grid" }, fields) : h("p", { class: "desc", text: "No config.env found." }),
    h("div", { class: "actions" },
      s.config.exists && h("button", { class: "primary", text: "Save config.env", onclick: async () => {
        try { await post("/api/config", { values: vals }); note(msg, "Saved: applies when the server starts next (stop and start it).", "ok"); }
        catch (e) { note(msg, e.message, "err"); }
      } }),
      s.config.exists && h("button", { text: "Open config.env", onclick: () => openFile(s.config.path) }), msg));
}

async function serverAction(action) {
  try { await post("/api/server", { action }); lastServer = { ...lastServer, busy: true }; serverStatusHook && serverStatusHook(lastServer); pollServer(); }
  catch (e) { say(e.message, "err"); }
}

// ---- JSON settings: shared by checks, hooks and MCP
const SCOPES = { global: ["Global", "all projects"], project: ["Project", ".tekto/settings.json"], mcp: ["Project", ".mcp.json"] };

function scoped(s, scopes, key, render) {
  let scope = scopes.find((sc) => s.files[sc].data[key] && Object.keys(s.files[sc].data[key]).length) || scopes[0];
  const wrap = h("div");
  const draw = () => {
    const file = s.files[scope];
    wrap.replaceChildren(
      h("div", { class: "scopes" }, scopes.map((sc) => h("button", { class: sc === scope ? "on" : "", onclick: () => { scope = sc; draw(); } },
        SCOPES[sc][0], h("small", { text: SCOPES[sc][1] })))),
      render(file, async (value, msg) => {     // save: re-read the file so other keys and outside edits survive
        try {
          const fresh = (await api("/api/settings")).files[scope].data;
          if (value == null || (Array.isArray(value) && !value.length) || (typeof value === "object" && !Object.keys(value).length)) delete fresh[key];
          else fresh[key] = value;
          await post("/api/settings", { which: scope, data: fresh });
          file.data = fresh; file.exists = true;
          note(msg, `Saved to ${file.path}`, "ok");
          return true;
        } catch (e) { note(msg, e.message, "err"); }
      }, () => openJson(file)));
  };
  draw();
  return wrap;
}

async function openJson(file) {
  if (!file.exists) {
    await post("/api/settings", { which: Object.keys(settingsCache.files).find((k) => settingsCache.files[k] === file), data: {} }).catch(() => {});
    file.exists = true;
  }
  openFile(file.path);
}

const rowsTable = (head, rows) => h("table", { class: "rows" }, h("tr", {}, head.map((t) => h("th", { text: t }))), rows);
const delBtn = (fn) => h("td", { class: "del" }, h("button", { class: "ghost icon danger", title: "Remove", text: "×", onclick: fn }));

// ---- checks
function checksCard(s) {
  return card("checks", "Checks after edits",
    "After tekto edits a file it runs these and shows the model only the new problems. {file} is the changed file; " +
    "without it the command checks the whole project once per step. tekto also checks that Python, JSON, TOML, shell and JS files still parse.",
    scoped(s, ["global", "project"], "checks", (file, saveKey, open) => {
      const rows = (file.data.checks || []).map((c) => ({ files: [].concat(c.files || "*").join(", "), run: c.run || "", timeout: c.timeout || "" , rest: c }));
      const msg = h("span", { class: "note" });
      const body = h("tbody");
      const draw = () => body.replaceChildren(...rows.map((r, i) => h("tr", {},
        h("td", { style: "width:180px" }, h("input", { value: r.files, placeholder: "*.py", oninput: (e) => (r.files = e.target.value) })),
        h("td", {}, h("input", { class: "mono", value: r.run, placeholder: "ruff check --quiet {file}", oninput: (e) => (r.run = e.target.value) })),
        h("td", { class: "narrow" }, h("input", { value: r.timeout, placeholder: "60 s", oninput: (e) => (r.timeout = e.target.value) })),
        delBtn(() => { rows.splice(i, 1); draw(); }))));
      draw();
      return h("div", {}, rowsTable(["Files", "Command", "Timeout", ""], body),
        h("div", { class: "actions" },
          h("button", { text: "+ Add check", onclick: () => { rows.push({ files: "*.py", run: "", timeout: "" }); draw(); } }),
          h("button", { class: "primary", text: "Save", onclick: () => saveKey(rows.filter((r) => r.run.trim()).map((r) => {
            const globs = r.files.split(",").map((x) => x.trim()).filter(Boolean);
            const c = { ...(r.rest || {}), files: globs.length === 1 ? globs[0] : globs.length ? globs : "*", run: r.run.trim() };
            if (+r.timeout > 0) c.timeout = +r.timeout; else delete c.timeout;
            return c;
          }), msg) }),
          h("button", { class: "ghost", text: "Edit JSON", onclick: open }), msg));
    }));
}

// ---- hooks
function hooksCard(s) {
  return card("hooks", "Hooks",
    "Your shell commands on tekto's events. They get the event as JSON on stdin ($TEKTO_FILE and $TEKTO_TOOL are set). " +
    "Exit code 2 blocks the action, and the command's stderr tells the model why. Restart tekto to apply.",
    scoped(s, ["global", "project"], "hooks", (file, saveKey, open) => {
      const rows = [];
      for (const [ev, entries] of Object.entries(file.data.hooks || {})) {
        for (const e of entries || []) for (const hk of (Array.isArray(e.hooks) ? e.hooks : [e])) {
          if (hk && hk.command) rows.push({ event: ev, matcher: e.matcher || "", command: hk.command, timeout: hk.timeout || "" });
        }
      }
      const msg = h("span", { class: "note" });
      const body = h("tbody");
      const draw = () => body.replaceChildren(...rows.map((r, i) => h("tr", {},
        h("td", { class: "ev" }, sel(s.hookEvents.map((e) => [e, e]), r.event, (v) => { r.event = v; draw(); })),
        h("td", { style: "width:170px" }, ["PreToolUse", "PostToolUse"].includes(r.event)
          ? h("input", { value: r.matcher, placeholder: "all tools (or bash|edit_file)", oninput: (e) => (r.matcher = e.target.value) })
          : h("span", { style: "color:var(--faint)", text: "(every time)" })),
        h("td", {}, h("input", { class: "mono", value: r.command, placeholder: "notify-send tekto done", oninput: (e) => (r.command = e.target.value) })),
        h("td", { class: "narrow" }, h("input", { value: r.timeout, placeholder: "60 s", oninput: (e) => (r.timeout = e.target.value) })),
        delBtn(() => { rows.splice(i, 1); draw(); }))));
      draw();
      return h("div", {}, rowsTable(["Event", "Tools", "Command", "Timeout", ""], body),
        h("div", { class: "actions" },
          h("button", { text: "+ Add hook", onclick: () => { rows.push({ event: "PostToolUse", matcher: "edit_file|write_file", command: "", timeout: "" }); draw(); } }),
          h("button", { class: "primary", text: "Save", onclick: async () => {
            const out = {};
            for (const r of rows) {
              if (!r.command.trim()) continue;
              const e = { command: r.command.trim() };
              if (["PreToolUse", "PostToolUse"].includes(r.event) && r.matcher.trim()) e.matcher = r.matcher.trim();
              if (+r.timeout > 0) e.timeout = +r.timeout;
              (out[r.event] ||= []).push(e);
            }
            if (await saveKey(out, msg)) restartHint(msg);
          } }),
          h("button", { class: "ghost", text: "Edit JSON", onclick: open }), msg));
    }));
}

function restartHint(msg) {
  msg.append(" ", h("button", { class: "ghost", style: "padding:0 6px", text: "Restart tekto now", onclick: () => restartTerm("tekto") }));
}

// ---- MCP servers
function mcpCard(s) {
  const lines = (o, sep) => Object.entries(o || {}).map(([k, v]) => `${k}${sep}${v}`).join("\n");
  const parse = (t, sep) => Object.fromEntries(t.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
    const i = l.indexOf(sep.trim()); return i < 0 ? [l, ""] : [l.slice(0, i).trim(), l.slice(i + sep.trim().length).trim()];
  }));
  return card("mcp", "MCP servers",
    "Tools from MCP servers: local programs (stdio) or URLs (HTTP). Their tools become mcp__server__tool for the model, " +
    "and tekto asks before calls unless a tool is read-only or listed under \"run without asking\". ${VAR} reads an environment variable. Restart tekto to apply.",
    scoped(s, ["global", "project", "mcp"], "mcpServers", (file, saveKey, open) => {
      const rows = Object.entries(file.data.mcpServers || {}).map(([name, c]) => ({ name, c: { ...c } }));
      const msg = h("span", { class: "note" });
      const list = h("div");
      const draw = () => list.replaceChildren(...(!rows.length ? [h("p", { class: "desc", text: "No MCP servers here yet." })] : []), ...rows.map((r, i) => {
        const c = r.c, http = c.type === "http" || (!!c.url && !c.command);
        const t = (k, ph, v) => h("input", { class: "mono", value: v ?? c[k] ?? "", placeholder: ph, oninput: (e) => (c[k] = e.target.value) });
        return h("div", { class: "mcp" },
          h("div", { class: "mcp-head" },
            h("input", { class: "name", value: r.name, placeholder: "name", oninput: (e) => (r.name = e.target.value.replace(/[^\w.-]/g, "")) }),
            sel([["stdio", "local program (stdio)"], ["http", "URL (HTTP)"]], http ? "http" : "stdio", (v) => {
              if (v === "http") { c.type = "http"; } else { delete c.type; } draw(); }),
            checkbox("off", !!c.disabled, (v) => (v ? (c.disabled = true) : delete c.disabled)),
            h("span", { class: "spacer", style: "flex:1" }),
            h("button", { class: "ghost danger", text: "Remove", onclick: () => { rows.splice(i, 1); draw(); } })),
          h("div", { class: "grid" },
            ...(http ? [
              field("URL", t("url", "https://example.com/mcp")),
              field("Headers", h("textarea", { placeholder: "Authorization: Bearer ${TOKEN}", oninput: (e) => (c.headers = parse(e.target.value, ": ")) }, lines(c.headers, ": "))),
            ] : [
              field("Command", t("command", "npx")),
              field("Arguments (one per line)", h("textarea", { placeholder: "-y\n@modelcontextprotocol/server-filesystem\n.", oninput: (e) => (c.args = e.target.value.split("\n").map((x) => x.trim()).filter(Boolean)) }, (c.args || []).join("\n"))),
              field("Environment (KEY=value)", h("textarea", { placeholder: "API_KEY=${MY_API_KEY}", oninput: (e) => (c.env = parse(e.target.value, "=")) }, lines(c.env, "="))),
            ]),
            field("Only these tools", h("input", { value: (c.tools || []).join(", "), placeholder: "all tools", oninput: (e) => (c.tools = e.target.value.split(",").map((x) => x.trim()).filter(Boolean)) }),
                  "fewer tools = less context per request"),
            field("Run without asking", h("input", { value: c.allow === "*" || c.allow === true ? "*" : (c.allow || []).join(", "), placeholder: "tool names, or *",
                  oninput: (e) => { const v = e.target.value.trim(); c.allow = v === "*" ? "*" : v.split(",").map((x) => x.trim()).filter(Boolean); } })),
            field("Timeout (s)", t("timeout", "300"))));
      }));
      draw();
      return h("div", {}, list,
        h("div", { class: "actions" },
          h("button", { text: "+ Add server", onclick: () => { rows.push({ name: "server" + (rows.length + 1), c: { command: "", args: [] } }); draw(); } }),
          h("button", { class: "primary", text: "Save", onclick: async () => {
            const out = {};
            for (const r of rows) {
              if (!r.name) continue;
              const c = { ...r.c };
              for (const k of ["args", "tools", "allow"]) if (Array.isArray(c[k]) && !c[k].length) delete c[k];
              for (const k of ["env", "headers"]) if (c[k] && !Object.keys(c[k]).length) delete c[k];
              for (const k of ["command", "url"]) if (!c[k]) delete c[k];
              if (c.type === "http") { delete c.command; delete c.args; delete c.env; } else { delete c.url; delete c.headers; }
              if (c.timeout === "" || c.timeout == null) delete c.timeout; else c.timeout = +c.timeout || undefined;
              out[r.name] = JSON.parse(JSON.stringify(c));
            }
            if (await saveKey(out, msg)) restartHint(msg);
          } }),
          h("button", { class: "ghost", text: "Edit JSON", onclick: open }), msg),
        scopesNote());
    }));
}

const scopesNote = () => h("p", { class: "desc", style: "margin:12px 0 0;font-size:12px",
  text: "A project's hooks and MCP servers run only after you trust them: tekto asks in its terminal the next time it starts." });

// ---- instructions and memory
function notesCard(s) {
  const msg = h("span", { class: "note" });
  const mem = h("div", { class: "list" });
  const drawMem = () => mem.replaceChildren(...(s.memories.length ? s.memories.map((m) => h("div", { class: "item" },
    h("span", { class: "tag" + (m.scope === "global" ? " g" : ""), text: m.scope }), h("span", { class: "tag", text: m.type }),
    h("b", { text: m.name }), h("span", { class: "grow meta", text: m.description }),
    h("button", { class: "ghost", text: "Open", onclick: () => openFile(m.path) }),
    h("button", { class: "ghost danger", text: "Forget", onclick: async () => {
      if (!(await confirmDlg(`Forget ${m.name}?`, m.description, "Forget", true))) return;
      try { await post("/api/memory/delete", { name: m.name, scope: m.scope }); s.memories = s.memories.filter((x) => x !== m); drawMem(); }
      catch (e) { say(e.message, "err"); }
    } }))) : [h("p", { class: "desc", text: "Nothing yet. Tell tekto \"# I prefer pnpm\" or use /remember." })]));
  drawMem();
  return card("notes", "Instructions & memory",
    "Instructions are part of every prompt (share them with your team in the repository). Memory is tekto's own notes about you and this project.",
    h("div", { class: "list" }, s.instructions.map((f) => h("div", { class: "item" },
      h("span", { class: "tag" + (f.global ? " g" : ""), text: f.global ? "global" : "project" }),
      h("span", { class: "grow mono", text: f.path }),
      f.exists ? h("button", { class: "ghost", text: "Open", onclick: () => openFile(f.path) })
               : h("button", { class: "ghost", text: "Create", onclick: async () => {
                   try { await post("/api/file", { path: f.path, text: "# Instructions for tekto\n\n- \n" }); f.exists = true; openFile(f.path); }
                   catch (e) { note(msg, e.message, "err"); } } })))),
    h("div", { class: "actions" }, h("button", { text: "Let tekto write AGENTS.md (/init)", onclick: () => toTekto("/init", false) }), msg),
    h("h2", { style: "margin-top:22px", text: "Memory" }), mem);
}

// ════════════════════════════════════════════════════════════════════ model server status
let lastServer = { up: false };
let serverStatusHook = null;     // redraws the status line on the settings page
async function pollServer() {
  try {
    lastServer = await api("/api/server");
    const pill = $("#srv");
    $(".dot", pill).className = "dot" + (lastServer.busy ? " busy" : lastServer.up ? " up" : "");
    $("span", pill).textContent = lastServer.busy ? "model server: busy" : lastServer.up ? (lastServer.model || "model server") : "model server off";
    pill.title = lastServer.up ? `${lastServer.url} · ${lastServer.backend || ""}` : "The model server is not running; tekto starts it when needed";
    if (serverStatusHook && $(".status-line")) serverStatusHook(lastServer);
  } catch {}
}

// ════════════════════════════════════════════════════════════════════ layout, keys, start
function splitter(id, cssVar, axis, min, max, invert) {
  const el = $(id);
  el.addEventListener("mousedown", (e) => {
    e.preventDefault();
    el.classList.add("drag");
    const start = axis === "x" ? e.clientX : e.clientY;
    const v0 = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(cssVar())) || 300;
    const move = (m) => {
      const d = (axis === "x" ? m.clientX : m.clientY) - start;
      const v = Math.max(min, Math.min(max(), v0 + (invert() ? -d : d)));
      document.documentElement.style.setProperty(cssVar(), v + "px");
    };
    const up = () => {
      el.classList.remove("drag");
      removeEventListener("mousemove", move); removeEventListener("mouseup", up);
      localStorage.setItem("tekto-ide:" + cssVar(), getComputedStyle(document.documentElement).getPropertyValue(cssVar()).trim());
    };
    addEventListener("mousemove", move); addEventListener("mouseup", up);
  });
}

function setLayout(bottom) {
  $("#app").classList.toggle("term-bottom", bottom);
  $("#app").classList.toggle("term-right", !bottom);
  localStorage.setItem("tekto-ide:layout", bottom ? "bottom" : "right");
  setTimeout(() => Object.values(T).forEach((t) => { try { t.fit.fit(); } catch {} }), 50);
}

function showPanel(name) {
  for (const b of $$("#activity button")) b.classList.toggle("on", b.dataset.panel === name);
  for (const p of $$("#side .panel")) p.hidden = p.id !== "panel-" + name;
  if (name === "search") { $("#q").focus(); $("#q").select(); }
  if (name === "changes") refreshGit();
}

document.addEventListener("keydown", (e) => {
  const mod = e.ctrlKey || e.metaKey;
  const inTerm = !!document.activeElement?.closest?.("#termpane");
  if (mod && e.key === "`") { e.preventDefault(); const t = T[activeTerm] || T.tekto; t && t.term.focus(); return; }
  if (inTerm) return;                      // the terminal keeps its own keys (Ctrl+P, Ctrl+R, …)
  if (mod && !e.shiftKey && e.key.toLowerCase() === "p") { e.preventDefault(); quickOpen(); }
  else if (mod && e.shiftKey && e.key.toLowerCase() === "f") { e.preventDefault(); showPanel("search"); }
  else if (mod && e.key === ",") { e.preventDefault(); openSettings(); }
  else if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); save(); }
}, true);

addEventListener("beforeunload", (e) => {
  if (Object.values(S.docs).some(isDirty)) { e.preventDefault(); e.returnValue = ""; }
});

async function main() {
  for (const k of ["--side", "--term", "--term-h"]) {
    const v = localStorage.getItem("tekto-ide:" + k);
    if (v) document.documentElement.style.setProperty(k, v);
  }
  setLayout(localStorage.getItem("tekto-ide:layout") === "bottom");
  splitter("#split-side", () => "--side", "x", 160, () => innerWidth * 0.45, () => false);
  splitter("#split-term", () => ($("#app").classList.contains("term-bottom") ? "--term-h" : "--term"),
           "x", 220, () => innerWidth * 0.7, () => true);
  // the bottom layout drags vertically
  const st = $("#split-term");
  st.addEventListener("mousedown", (e) => {
    if (!$("#app").classList.contains("term-bottom")) return;
    e.stopImmediatePropagation(); e.preventDefault();
    const y0 = e.clientY, h0 = $("#termpane").getBoundingClientRect().height;
    const move = (m) => document.documentElement.style.setProperty("--term-h", Math.max(120, Math.min(innerHeight * 0.8, h0 - (m.clientY - y0))) + "px");
    const up = () => { removeEventListener("mousemove", move); removeEventListener("mouseup", up);
      localStorage.setItem("tekto-ide:--term-h", getComputedStyle(document.documentElement).getPropertyValue("--term-h").trim()); };
    addEventListener("mousemove", move); addEventListener("mouseup", up);
  }, true);

  $$("#activity button").forEach((b) => (b.onclick = () => showPanel(b.dataset.panel)));
  $("#btn-settings").onclick = () => openSettings();
  $("#srv").onclick = () => openSettings("server");
  $("#srv").style.cursor = "pointer";
  $("#quick").onclick = quickOpen;
  $("#btn-layout").onclick = () => setLayout(!$("#app").classList.contains("term-bottom"));
  $("[data-act=new-file]").onclick = () => newEntry(S.selected && S.dirItems[S.selected] ? S.selected : (S.selected ? dirOf(S.selected) : "."), false);
  $("[data-act=new-folder]").onclick = () => newEntry(S.selected && S.dirItems[S.selected] ? S.selected : (S.selected ? dirOf(S.selected) : "."), true);
  $("[data-act=refresh]").onclick = () => { S.files = null; reloadDirs(); refreshGit(); };
  $("[data-act=refresh-git]").onclick = refreshGit;
  $("#q").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, 300); });
  $("#q").addEventListener("keydown", (e) => e.key === "Enter" && runSearch());
  $("#q-regex").onchange = $("#q-case").onchange = runSearch;
  $("#tree").addEventListener("contextmenu", (e) => {
    if (e.target.closest(".row")) return;
    e.preventDefault();
    menu(e.clientX, e.clientY, [["New file…", () => newEntry(".", false)], ["New folder…", () => newEntry(".", true)]]);
  });

  S.info = await api("/api/info");
  document.title = `${S.info.name} · tekto`;
  $("#proj").textContent = S.info.root.replace(S.info.home, "~");
  if (S.info.branch) { $("#branch").hidden = false; $("#branch").textContent = "⎇ " + S.info.branch; }
  monacoReady = initMonaco();
  await loadDir(".").catch((e) => say(e.message, "err"));
  renderTree();
  refreshGit();
  pollServer();
  api("/api/settings").then((s) => { settingsCache = s; $("#st-argv").textContent = "tekto " + s.argv.join(" "); }).catch(() => {});

  addTerm("tekto", "tekto");
  for (const t of await api("/api/terms").catch(() => [])) if (t.kind === "shell" && t.alive) addTerm(t.id, "shell");
  showTerm("tekto");
  setTimeout(() => T.tekto && T.tekto.term.focus(), 300);

  setInterval(poll, 1500);
  setInterval(refreshGit, 4000);
  setInterval(pollServer, 5000);
  await monacoReady;
}

main().catch((e) => { console.error(e); say(e.message, "err"); });
