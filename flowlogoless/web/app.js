(() => {
"use strict";
/* =====================================================================
   Flowlogoless Downloader UI
   - Inside the app this talks to the Python engine over a local connection
     and gets progress back as events (window.flowEvent).
   - Opened in a normal browser it falls back to a small demo engine, so the design
     can still be previewed and clicked through.
   ===================================================================== */
const $ = id => document.getElementById(id);
const esc = t => String(t).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));

/* ---------- bridge ---------- */
let API = null, DEMO = false;
const EV = {};
window.flowEvent = (name, p) => { try { if (EV[name]) EV[name](p); } catch (e) { console.error(name, e); } };
async function call(name, ...a) {
  try { return await API[name](...a); }
  catch (e) { console.error(name, e); toast("Something went wrong: " + ((e && e.message) || e), "err"); return null; }
}

/* ---------- toast ---------- */
let toastT;
function toast(text, kind) {
  const t = $("toast"); t.textContent = text; t.className = "toast show " + (kind || "info");
  clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove("show"), kind === "err" ? 6500 : 3800);
}
EV.toast = p => toast(p.text, p.kind);

/* ---------- state ---------- */
const S = {
  settings: { folder: "", login: false, browser: "", notify: true, overwrite: false, embed: true, subs: false, parallel: 3, turbo: false,
              fmt: { container: "MP4", vcodec: "Auto", acodec: "Auto", quality: "Best", audio_only: false } },
  ffmpeg: true, ytdlp: "?", frozen: false, browsers: [],
  lists: { history: { Videos: [], Audio: [], Playlists: [] }, saved: [], plhist: [] },
};
let LOGS = [];
let saveT;
const saveSettings = patch => { const { fmt, ...rest } = patch; Object.assign(S.settings, rest); if (fmt) S.settings.fmt = { ...S.settings.fmt, ...fmt }; call("set_settings", patch); if (fmt) updSize(); };
const setFmt = (k, v) => saveSettings({ fmt: { [k]: v } });
const saveLists = () => { clearTimeout(saveT); saveT = setTimeout(() => call("set_lists", S.lists), 150); };

/* ---------- segmented selector with a sliding highlight ---------- */
function makeSeg(el, items, start, onpick) {
  el.style.setProperty("--n", items.length);
  const ind = document.createElement("span"); ind.className = "ind"; el.appendChild(ind);
  const btns = items.map((t, i) => {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = t; b.setAttribute("role", "radio");
    b.onclick = () => { select(i); if (onpick) onpick(i, t); };
    el.appendChild(b); return b;
  });
  function select(i) {
    ind.style.transform = `translateX(${i * 100}%)`;
    btns.forEach((b, k) => { b.classList.toggle("on", k === i); b.setAttribute("aria-checked", k === i); });
  }
  ind.style.transition = "none"; select(start); ind.offsetWidth; ind.style.transition = "";
  return {
    set(v, instant) {
      const i = typeof v === "number" ? v : items.indexOf(v); if (i < 0) return;
      if (instant) { ind.style.transition = "none"; select(i); ind.offsetWidth; ind.style.transition = ""; } else select(i);
    },
    value() { return (el.querySelector(".on") || {}).textContent || ""; },
  };
}
function bindSwitch(el, on, cb) {
  el.setAttribute("aria-pressed", on ? "true" : "false");
  el.onclick = () => { const v = el.getAttribute("aria-pressed") !== "true"; el.setAttribute("aria-pressed", v ? "true" : "false"); if (cb) cb(v); };
}
const isOn = el => el.getAttribute("aria-pressed") === "true";
function setSwitch(el, v) { el.setAttribute("aria-pressed", v ? "true" : "false"); }

const segCont = makeSeg($("conts"), ["MP4", "MKV", "WebM", "MOV"], 0, (i, t) => setFmt("container", t));
const segVc = makeSeg($("codecs"), ["Auto", "H.265", "H.264", "VP9", "AV1"], 0, (i, t) => setFmt("vcodec", t));
const segAc = makeSeg($("acodecs"), ["Auto", "AAC", "Opus", "MP3", "FLAC"], 0, (i, t) => setFmt("acodec", t));
const segQ = makeSeg($("chips"), ["Best", "8K", "4K", "1440p", "1080p+", "1080p", "720p", "480p", "360p"], 0, (i, t) => setFmt("quality", t));

/* ---------- scaling the 1219x686 layout to the window, fullscreen ---------- */
const app = $("app");
function fit() { const h = innerHeight - 46, s = Math.min(innerWidth / 1219, h / 686); app.style.top = 46 + h / 2 + "px"; app.style.transform = `translate(-50%,-50%) scale(${s})`; }
addEventListener("resize", fit); fit();
function toggleFs() {
  if (window.__FLOW__) { call("fullscreen"); return; }   // the app window
  document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen().catch(() => {});
}
$("fs").onclick = toggleFs;
const typing = e => /INPUT|TEXTAREA|SELECT/.test(e.target.tagName) || e.target.isContentEditable;
addEventListener("keydown", e => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "F11") { e.preventDefault(); toggleFs(); }
});

/* ---------- menu drawer and pages ---------- */
const info = $("info"), drawer = $("drawer");
const VIEWS = { "Download": null, "Playlists": "playlists", "Converter": "converter", "History": "history", "Saved Links": "saved", "Speed Test": "speed", "Logs": "logs", "Settings": "settings" };
let currentView = null;
function showView(name) {
  currentView = name;
  document.querySelectorAll(".view").forEach(v => v.hidden = v.id !== "view-" + name);
  if (name === "logs") drawLogs();
  if (name === "history") drawHist();
  if (name === "settings") refreshAbout();
}
drawer.querySelectorAll("a").forEach(a => a.addEventListener("click", e => {
  e.preventDefault();
  drawer.querySelector(".active")?.classList.remove("active"); a.classList.add("active");
  showView(VIEWS[a.textContent.replace(/\d+$/, "").trim()]);
  if (!navMoving && trail[at] !== a) { trail.splice(at + 1, Infinity, a); at++; }
  syncNav();
}));
const trail = [drawer.querySelector("a")]; let at = 0, navMoving = false;
function syncNav() { $("nav-back").disabled = at === 0; $("nav-fwd").disabled = at === trail.length - 1; }
function step(n) { at += n; navMoving = true; trail[at].click(); navMoving = false; }
$("nav-back").onclick = () => step(-1);
$("nav-fwd").onclick = () => step(1);
function toDownload(url) {
  drawer.querySelector("a").click();
  if (url) { urlIn.value = url; urlIn.dispatchEvent(new Event("input", { bubbles: true })); }
}

/* ---------- small helpers ---------- */
function item(title, sub, btns) {
  const d = document.createElement("div"); d.className = "li";
  d.innerHTML = `<div class="lt"><b>${esc(title)}</b><span>${esc(sub)}</span></div>`;
  btns.forEach(([label, fn]) => { const b = document.createElement("button"); b.type = "button"; b.textContent = label; b.onclick = fn; d.append(b); });
  return d;
}
const XSVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';
const DLSVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/></svg>';
function iconBtn(svg, label, fn) {
  const b = document.createElement("button"); b.type = "button"; b.className = "xbtn"; b.innerHTML = svg;
  b.title = label; b.setAttribute("aria-label", label); b.onclick = fn; return b;
}
function when(ts) {
  if (!ts) return "";
  const d = new Date(ts), now = new Date(), day = 864e5;
  const t0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  if (ts >= t0) return "Today " + hm;
  if (ts >= t0 - day) return "Yesterday";
  if (ts >= t0 - 6 * day) return d.toLocaleDateString([], { weekday: "short" });
  return d.toLocaleDateString();
}
const mbs = v => v ? (v / 1048576).toFixed(1) + " MB/s" : "";
const mmss = s => (s == null || s < 0) ? "" : (s >= 3600 ? Math.floor(s / 3600) + ":" + String(Math.floor(s % 3600 / 60)).padStart(2, "0") : String(Math.floor(s / 60)).padStart(2, "0")) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
function copyText(txt, done) {
  const fallback = () => { const t = document.createElement("textarea"); t.value = txt; t.style.cssText = "position:fixed;opacity:0"; document.body.append(t); t.select(); try { document.execCommand("copy"); } catch (e) {} t.remove(); done(); };
  try { navigator.clipboard.writeText(txt).then(done, fallback); } catch (e) { fallback(); }
}

/* =====================================================================
   DOWNLOAD PAGE: link, preview strip, tracks
   ===================================================================== */
const urlIn = $("url"), vtitle = $("vtitle"), vsub = $("vsub"), thumbEl = $("thumb"), spill = $("spill");
const elist = $("e-list"), eaudio = $("e-audio"), esubs = $("e-subs"), llabel = $("llabel");
const list = $("list"), count = $("count"), tog = $("tog"), tbody = $("tbody");
const BASE = { title: "Paste a link to begin", sub: "Its title, picture and best quality show up here" };
const MAXROWS = 40;           // a playlist this short is shown as tickable videos in TRACKS
let L = null;                 // the link as the engine described it
let rid = 0, debounce = null, wasList = false, AO = false;
let pageRows = [], vidRows = [], audRows = [];

const looksLikeUrl = u => /^https?:\/\/\S+\.\S+/i.test(u);
const steamMatch = u => u.match(/store\.steampowered\.com\/app\/(\d+)/i);
const isListUrl = u => (/\/playlist(\?|\/|$)/i.test(u) && !/[?&]v=/i.test(u)) || /[?&]list=/i.test(u) || !!steamMatch(u);

function setPill(kind, text) { spill.className = "pill " + kind; spill.textContent = text || ""; spill.hidden = kind === "idle"; }
function renderStrip() {
  if (!L) {
    vtitle.textContent = BASE.title; vsub.textContent = BASE.sub; thumbEl.dataset.dur = "";
    thumbEl.style.backgroundImage = ""; setPill("idle"); return;
  }
  vtitle.textContent = L.title || ""; vsub.textContent = L.sub || "";
  thumbEl.dataset.dur = L.state === "ready" ? (L.playlist ? `${L.n} videos` : (L.dur || "")) : "";
  thumbEl.style.backgroundImage = L.thumb ? `url("${L.thumb}")` : "";
  if (L.state === "checking") setPill("busy", "Checking…");
  else if (L.state === "ready") setPill("ok", "✓ Ready");
  else setPill("err", "✕ Not found");
}

const hq = v => (v.h ? v.h + "p" : "video") + (v.fps > 30 ? v.fps : "");
function mkRow(text, tag, tagCls, drm, data) {
  const l = document.createElement("label"); l.className = "it" + (drm ? " drm" : "");
  const c = document.createElement("input"); c.type = "checkbox"; c.disabled = !!drm; Object.assign(c.dataset, data || {});
  const s = document.createElement("span"); s.textContent = text; l.append(c, s);
  if (tag) { const g = document.createElement("span"); g.className = "tag " + (tagCls || ""); g.textContent = tag; l.append(g); }
  list.appendChild(l); c.onchange = onTrackChange; return c;
}
function sec(t) { const d = document.createElement("div"); d.className = "sec"; d.textContent = t; list.appendChild(d); }
function line(t, cls) { const d = document.createElement("div"); d.className = cls; d.textContent = t; list.appendChild(d); }

function renderTracks() {
  list.replaceChildren(); pageRows = []; vidRows = []; audRows = [];
  $("surbtn").hidden = true;
  if (!L || L.state !== "ready") { line(L && L.state === "checking" ? "Looking up this link…" : "Paste a link and its tracks show up here.", "empty-list"); updateCount(); return; }
  if (L.playlist) {
    if (L.entries.length && L.entries.length <= MAXROWS) {
      sec(steamMatch(urlIn.value) ? "VIDEOS" : "PLAYLIST VIDEOS");
      L.entries.forEach(e => pageRows.push(mkRow(e.title, e.dur || "", "", false, { i: e.i })));
      pageRows.forEach(c => c.checked = true);
    } else line(`${L.n} videos. Turn on "Download whole playlist", or pick videos on the Playlists page.`, "empty-list");
  } else {
    if (L.vids.length) {
      sec("VIDEO · optional, replaces the quality chips");
      L.vids.forEach(v => {
        const text = [hq(v), v.codec, v.tbr ? v.tbr + " kbps" : "", v.audio ? "with audio" : "", v.ext].filter(Boolean).join(" · ");
        vidRows.push(mkRow(text, v.drm ? "DRM protected" : (v.premium ? "Premium" : (v.hdr || "")), v.hdr ? "hdr" : "", v.drm, { id: v.id, audio: v.audio ? "1" : "" }));
      });
    }
    if (L.auds.length) {
      sec("AUDIO");
      L.auds.forEach(a => {
        const text = [a.lang, a.codec, a.tbr ? a.tbr + " kbps" : "", a.ext].filter(Boolean).join(" · ");
        const cls = a.rank >= 4 ? "atmos" : a.rank >= 1 ? "sur" : "";
        audRows.push(mkRow(text, a.drm ? "DRM protected" : (a.layout || ""), cls, a.drm, { id: a.id, lang: a.lang || "", rank: a.rank || 0 }));
      });
      line("Tick nothing and the best audio is picked for you. Tick several to merge them into one file.", "hintline");
      $("surbtn").hidden = !L.auds.some(a => a.rank >= 2 && !a.drm);
    }
    if (!L.vids.length && !L.auds.length) line("No separate tracks were reported for this link.", "empty-list");
    if (!S.ffmpeg && (L.vids.length || L.auds.length)) line("Merging tracks needs ffmpeg. Without it only single-file formats work.", "note");
  }
  updateCount();
}
function updateCount() {
  if (!L || L.state !== "ready") { count.textContent = ""; return; }
  if (pageRows.length) { count.textContent = `${pageRows.length} videos (${pageRows.filter(r => r.checked).length} selected)`; return; }
  const a = audRows.filter(r => r.checked).length, v = vidRows.filter(r => r.checked).length;
  count.textContent = (vidRows.length || audRows.length) ? `${vidRows.length} video · ${audRows.length} audio` + (a + v ? ` · ${a + v} selected` : "") : "";
}
function onTrackChange() {
  if (pageRows.length) setSwitch(elist, pageRows.every(c => c.checked));
  updateCount(); if (!metapop.hidden) renderMeta();
  updSize();
}
$("surbtn").onclick = () => { audRows.forEach(c => { if (!c.disabled && +c.dataset.rank >= 2) c.checked = true; }); onTrackChange(); };

function setTracks(o) {
  tbody.classList.toggle("closed", !o); tbody.toggleAttribute("inert", !o);
  tog.setAttribute("aria-expanded", o); tog.setAttribute("aria-label", o ? "Hide tracks" : "Show tracks");
}
tog.onclick = () => setTracks(tog.getAttribute("aria-expanded") !== "true");

function renderAll() { renderStrip(); renderTracks(); if (!metapop.hidden) renderMeta(); updSize(); }

/* size of the download with the current choices, next to the + button */
let sizeT, sizeRun = 0;
function updSize() {
  const el = $("vsize"), run = ++sizeRun;
  clearTimeout(sizeT);
  if (!L || L.state !== "ready" || L.playlist) { el.textContent = ""; return; }
  sizeT = setTimeout(async () => {
    const text = await call("estimate_size", rid, specFor({ url: urlIn.value.trim(), title: L.title, exact: true }));
    if (run === sizeRun) el.textContent = text || "Size unknown";
  }, 150);
}

function syncList() {
  const u = urlIn.value, steam = steamMatch(u), isList = isListUrl(u);
  if (isList && !wasList) setSwitch(elist, !!steam || (/\/playlist(\?|\/|$)/i.test(u) && !/[?&]v=/i.test(u)));
  elist.hidden = !isList; wasList = isList;
  llabel.textContent = steam ? "Download all trailers" : "Download whole playlist";
}
function checkLink() {
  clearTimeout(debounce);
  const url = urlIn.value.trim();
  if (!url) { rid++; L = null; renderAll(); return; }
  if (!looksLikeUrl(url)) return;
  const my = ++rid;
  L = { state: "checking", title: url, sub: "Looking up this link…" };
  renderAll();
  call("check_link", url, isOn(elist) && isListUrl(url), my);
}
urlIn.addEventListener("input", () => { syncList(); clearTimeout(debounce); debounce = setTimeout(checkLink, 650); });
addEventListener("paste", e => {
  if (typing(e) || currentView) return;
  const t = ((e.clipboardData || window.clipboardData).getData("text") || "").trim();
  if (t) { urlIn.value = t; urlIn.focus(); urlIn.dispatchEvent(new Event("input", { bubbles: true })); }
});
EV.link = p => {
  if (p.rid !== rid) return;
  L = p;
  if (p.state === "ready" && p.playlist && !isOn(elist)) setSwitch(elist, true);
  renderAll();
};
EV.thumb = p => { if (p.rid !== rid || !L) return; L.thumb = p.data; renderStrip(); };

bindSwitch(elist, false, on => {
  if (pageRows.length) { pageRows.forEach((c, i) => c.checked = on || i === 0); onTrackChange(); }
  else if (urlIn.value.trim() && looksLikeUrl(urlIn.value.trim())) checkLink();   // single video <-> whole playlist
});
function setAudioOnly(on) {
  AO = on;
  ["conts", "codecs", "chips"].forEach(id => $(id).classList.toggle("off", on));
  $("dlbtn").lastChild.textContent = on ? "Download audio" : "Download";
}
bindSwitch(eaudio, false, on => { setAudioOnly(on); setFmt("audio_only", on); });
bindSwitch(esubs, false, on => saveSettings({ subs: on }));

/* ---------- metadata popover ---------- */
const metabtn = $("metabtn"), metapop = $("metapop");
const nf = n => n.toLocaleString("en-US");
function renderMeta() {
  const rows = [];
  if (!L || L.state !== "ready") rows.push(["h", "NO LINK YET"], ["Paste a link", "to see its details"]);
  else if (L.playlist) rows.push(["h", "PLAYLIST"], ["Title", L.title], ["Videos", String(L.n)], ["Selected", String(pageRows.filter(r => r.checked).length || "-")]);
  else {
    const vids = L.vids.filter(v => !v.drm);
    const best = vids.reduce((a, b) => (b.h > a.h || (b.h === a.h && b.tbr > a.tbr)) ? b : a, vids[0] || null);
    const sel = audRows.filter(r => r.checked).map(r => L.auds.find(a => a.id === r.dataset.id)).filter(Boolean);
    const uniq = a => [...new Set(a.filter(Boolean))];
    rows.push(["h", "SOURCE"], ["Duration", L.dur || "-"], ["Channel", L.uploader || "-"],
      ["Best video", best ? hq(best) + (best.codec ? " · " + best.codec : "") + (best.hdr ? " · " + best.hdr : "") : "-"],
      ["Video bitrate (best)", best && best.tbr ? nf(best.tbr) + " kbps" : "-"],
      ["Video codecs", uniq(vids.map(v => v.codec)).join(", ") || "-"],
      ["Audio tracks detected", String(L.auds.length)], ["s"],
      ["h", sel.length ? "SELECTED AUDIO" : "AUDIO (automatic)"]);
    const shown = sel.length ? sel : L.auds.filter(a => !a.drm).slice(0, 1);
    rows.push(["Audio bitrate", shown.length ? (shown.reduce((n, a) => n + (a.tbr || 0), 0) ? nf(shown.reduce((n, a) => n + (a.tbr || 0), 0)) + " kbps" + (shown.length > 1 ? " (total)" : "") : "-") : "-"],
      ["Audio codec", uniq(shown.map(a => a.codec)).join(", ") || "-"],
      ["Channels", uniq(shown.map(a => a.layout || "Stereo")).join(", ") || "-"],
      ["Language", uniq(shown.map(a => a.lang)).join(", ") || "-"]);
  }
  rows.push(["s"], ["h", "OUTPUT"], ["Format", describeFmt()]);
  metapop.replaceChildren();
  rows.forEach(([k, v]) => {
    if (k === "s") { const d = document.createElement("div"); d.className = "sep"; metapop.append(d); return; }
    if (k === "h") { const d = document.createElement("div"); d.className = "mh"; d.textContent = v; metapop.append(d); return; }
    const dt = document.createElement("dt"), dd = document.createElement("dd"); dt.textContent = k; dd.textContent = v; metapop.append(dt, dd);
  });
}
function setMeta(o) { if (o) renderMeta(); metapop.hidden = !o; metabtn.setAttribute("aria-expanded", o); }
metabtn.onclick = e => { e.stopPropagation(); setMeta(metapop.hidden); };
metapop.onclick = e => e.stopPropagation();
addEventListener("click", e => { if (!e.target.closest(".tbody")) setMeta(false); });   // ticking tracks keeps it open so you see the numbers change
addEventListener("keydown", e => {
  if (e.key !== "Escape") return;
  if (!metapop.hidden) setMeta(false);                 // first Esc closes the popover
  else if (window.__FLOW__) call("leave_fullscreen");  // the app window (browsers do this themselves)
});

/* =====================================================================
   DOWNLOAD QUEUE
   "Add to queue" remembers the current choices; Download starts everything queued.
   ===================================================================== */
const queue = $("queue"), qempty = $("qempty"), qcount = $("qcount"), qclear = $("qclear");
const items = [], byId = {};
let seq = 0;
const newId = () => "j" + Date.now().toString(36) + (++seq);
const ACTIVE = ["running", "pausing", "waiting", "cancelling"];

function describeFmt() {
  const f = S.settings.fmt;
  return AO ? ["Audio only", f.acodec !== "Auto" ? f.acodec : "best quality"].join(" · ")
            : [f.container, f.vcodec !== "Auto" && f.vcodec, f.acodec !== "Auto" && f.acodec, f.quality].filter(Boolean).join(" · ");
}
function setCount() {
  const n = s => items.filter(i => i.state === s).length;
  const run = ACTIVE.filter(s => s !== "waiting").reduce((a, s) => a + n(s), 0), wait = n("waiting");
  qcount.textContent = [n("queued") && `${n("queued")} queued`, run && `${run} running`, wait && `${wait} waiting`, n("paused") && `${n("paused")} paused`, n("error") && `${n("error")} failed`].filter(Boolean).join(" · ") || "Nothing running";
  qempty.hidden = queue.querySelector(".qi") !== null;
  qclear.hidden = !items.some(i => ["done", "cancelled", "error"].includes(i.state));
}
qclear.onclick = () => {
  for (let k = items.length - 1; k >= 0; k--) if (["done", "cancelled", "error"].includes(items[k].state)) { delete byId[items[k].id]; items[k].el.remove(); items.splice(k, 1); }
  setCount();
};

function specFor(t) {
  const f = S.settings.fmt;
  const vids = t.exact ? vidRows.filter(r => r.checked) : [], auds = t.exact ? audRows.filter(r => r.checked) : [];
  const langs = {}; auds.forEach(r => langs[r.dataset.id] = r.dataset.lang);
  return {
    kind: AO ? "audio" : "video", url: t.url, title: t.title, folder: $("dir").value.trim(),
    container: f.container, vcodec: f.vcodec, acodec: f.acodec, quality: f.quality, audio_only: AO,
    playlist: !!t.playlist, playlist_items: t.items || null,
    video_ids: vids.map(r => r.dataset.id), audio_ids: auds.map(r => r.dataset.id), audio_langs: langs,
    video_has_audio: vids.some(r => r.dataset.audio === "1"), thumb_url: (L && L.thumb_url) || "",
  };
}
// what a click on Add / Download acts on
function targets() {
  const url = urlIn.value.trim();
  if (!url) return [];
  if (L && L.state === "ready" && L.playlist) {
    if (pageRows.length) {
      return pageRows.filter(c => c.checked).map(c => {
        const e = L.entries.find(x => x.i === +c.dataset.i);
        return e.url ? { url: e.url, title: `${L.title} — ${e.title}` } : { url, playlist: true, items: String(e.i), title: `${L.title} — ${e.title}` };
      }).map(t => ({ ...t, thumb: L.thumb }));
    }
    return [{ url, title: L.title, playlist: true, items: isOn(elist) ? null : "1", thumb: L.thumb }];
  }
  return [{ url, title: (L && L.state === "ready" ? L.title : url), exact: true, thumb: L && L.thumb }];
}

function buildItem(spec, state, thumb) {
  const el = document.createElement("div"); el.className = "qi " + state;
  const th = document.createElement("div"); th.className = "th"; th.setAttribute("aria-hidden", "true");
  if (thumb) th.style.backgroundImage = `url("${thumb}")`;
  const n = document.createElement("div"); n.className = "n"; n.textContent = spec.kind === "thumb" ? "Thumbnail · " + spec.title : spec.title; n.title = spec.title;
  const d = document.createElement("div"); d.className = "d";
  d.textContent = spec.kind === "thumb" ? "Picture" : (spec.audio_only ? ["Audio only", spec.acodec !== "Auto" && spec.acodec].filter(Boolean).join(" · ") : [spec.container, spec.vcodec !== "Auto" && spec.vcodec, spec.acodec !== "Auto" && spec.acodec, spec.quality].filter(Boolean).join(" · ")) + (spec.audio_ids.length ? ` · ${spec.audio_ids.length} audio` : "") + (spec.playlist && !spec.playlist_items ? " · whole playlist" : "");
  const x = document.createElement("button"); x.type = "button"; x.className = "x"; x.textContent = "✕"; x.setAttribute("aria-label", "Remove from queue");
  const pz = document.createElement("button"); pz.type = "button"; pz.className = "pz"; pz.hidden = true; pz.textContent = "❚❚"; pz.setAttribute("aria-label", "Pause"); pz.title = "Pause";
  const pb = document.createElement("div"); pb.className = "pb"; const bar = document.createElement("i"); pb.append(bar);
  const st = document.createElement("div"); st.className = "st";
  el.append(th, n, pz, x, d, pb, st); queue.prepend(el);
  const it = { id: newId(), spec, el, st, bar, x, pz, state, pct: 0, path: "" };
  byId[it.id] = it; items.push(it);
  pz.onclick = () => {
    if (it.state === "running" || it.state === "waiting") { it.state = "pausing"; st.textContent = "Pausing…"; call("pause", it.id); }
    else if (it.state === "paused") { it.state = "running"; el.classList.remove("paused"); setPz(it, "❚❚", "Pause"); st.textContent = "Resuming…"; call("resume", it.id); setCount(); }
    else if (it.state === "done" && it.path) call("show_file", it.path);
  };
  x.onclick = () => {
    if (it.state === "queued") { el.remove(); items.splice(items.indexOf(it), 1); delete byId[it.id]; }
    else if (ACTIVE.includes(it.state) || it.state === "paused") {
      if (spec.kind === "thumb") { it.state = "cancelled"; el.classList.add("cancelled"); st.textContent = "Cancelled"; x.remove(); pz.remove(); }
      else { it.state = "cancelling"; st.textContent = "Cancelling…"; call("cancel", it.id); }
    }
    setCount();
  };
  return it;
}
function setPz(it, glyph, label) { it.pz.textContent = glyph; it.pz.setAttribute("aria-label", label); it.pz.title = label; }
function startItem(it) {
  it.state = "running"; it.el.classList.remove("queued"); it.pz.hidden = it.spec.kind === "thumb"; it.st.textContent = "Starting…"; setCount();
  call("start", it.id, it.spec).then(ok => { if (ok === false && it.state === "running") { /* the engine sends the reason as an event */ } });
}
function addHistory(it) {
  const s = it.spec; if (s.kind === "thumb") return;
  const kind = s.audio_only ? "Audio" : (s.playlist && !s.playlist_items ? "Playlists" : "Videos");
  const desc = s.audio_only ? ["Audio", s.acodec !== "Auto" && s.acodec].filter(Boolean).join(" · ") : [s.container, s.quality].join(" · ");
  S.lists.history[kind].unshift({ t: s.title, d: desc, ts: Date.now(), url: s.url, path: it.path });
  S.lists.history[kind].length = Math.min(S.lists.history[kind].length, 200);
  saveLists(); if (currentView === "history") drawHist();
}
EV.job = p => {
  const it = byId[p.id]; if (!it) return;
  const bar = it.bar;
  switch (p.state) {
    case "waiting":
      if (it.state === "pausing") break;
      it.state = "waiting"; it.st.textContent = p.text || "Waiting…"; break;
    case "running": {
      if (it.state === "pausing" || it.state === "cancelling") break;
      if (it.state !== "running") { it.state = "running"; it.el.classList.remove("paused", "queued"); setPz(it, "❚❚", "Pause"); }
      if (p.pct != null) { it.pct = p.pct; bar.style.width = p.pct + "%"; }
      bar.classList.toggle("busy", !!p.busy);
      const bits = [p.busy ? "" : Math.round(it.pct) + "%", mbs(p.speed), p.eta != null ? mmss(p.eta) + " left" : ""].filter(Boolean);
      it.st.textContent = p.busy ? p.text : ((p.text || "") + bits.join(" · ")) || "Starting…";
      break;
    }
    case "paused":
      it.state = "paused"; it.el.classList.add("paused"); setPz(it, "▶", "Resume"); it.pz.hidden = false;
      it.st.textContent = p.text || `Paused at ${Math.round(it.pct)}%`; break;
    case "done":
      it.state = "done"; it.path = p.path || ""; bar.classList.remove("busy"); bar.style.width = "100%";
      it.el.classList.remove("paused"); it.el.classList.add("done"); it.st.textContent = "✓ Done";
      it.x.remove(); if (it.path) { it.pz.hidden = false; it.pz.className = "pz open"; it.pz.textContent = "↗"; it.pz.title = "Show in folder"; it.pz.setAttribute("aria-label", "Show in folder"); } else it.pz.remove();
      addHistory(it);
      if (S.settings.notify) toast("Finished: " + it.spec.title, "ok");
      break;
    case "error":
      it.state = "error"; it.el.classList.remove("paused"); it.el.classList.add("err"); bar.classList.remove("busy");
      it.st.textContent = "✕ " + (p.text || "Failed"); it.pz.remove(); it.x.textContent = "✕"; it.x.onclick = () => { it.el.remove(); items.splice(items.indexOf(it), 1); delete byId[it.id]; setCount(); };
      toast(p.text || "A download failed", "err"); break;
    case "cancelled":
      it.state = "cancelled"; it.el.classList.remove("paused"); it.el.classList.add("cancelled"); bar.classList.remove("busy");
      it.st.textContent = "Cancelled"; it.x.remove(); it.pz.remove(); break;
  }
  setCount();
};

const qbtn = $("qbtn");
qbtn.onclick = () => {
  const ts = targets();
  if (!ts.length) { if (!urlIn.value.trim()) { toast("Paste a link first.", "warn"); urlIn.focus(); } else setTracks(true); return; }
  if (!checkBlock()) return;
  ts.slice().reverse().forEach(t => { const it = buildItem(specFor(t), "queued", t.thumb); it.st.textContent = "Queued · starts when you press Download"; });
  setCount();
  const icon = qbtn.querySelector("path");
  icon.setAttribute("d", "M5 12.5l4.5 4.5L19 7.5"); qbtn.title = "Added";
  clearTimeout(qbtn._t); qbtn._t = setTimeout(() => { icon.setAttribute("d", "M12 5v14M5 12h14"); qbtn.title = "Add to queue"; }, 1200);
};
function checkBlock() {
  // several tracks are merged by ffmpeg, so without it only a single pick works
  const n = vidRows.filter(r => r.checked).length + audRows.filter(r => r.checked).length;
  if (!S.ffmpeg && n > 1) { toast("Merging tracks needs ffmpeg. Pick a single track or install ffmpeg.", "warn"); return false; }
  return true;
}
$("dlbtn").onclick = () => {
  const waiting = items.filter(i => i.state === "queued").reverse();   // oldest first
  if (waiting.length) { waiting.forEach(startItem); return; }
  const ts = targets();
  if (!ts.length) {
    if (!urlIn.value.trim()) { toast("Paste a link first.", "warn"); urlIn.focus(); }
    else { toast("Tick at least one video in Tracks.", "warn"); setTracks(true); }
    return;
  }
  if (!checkBlock()) return;
  ts.slice().reverse().forEach(t => startItem(buildItem(specFor(t), "running", t.thumb)));
};
// thumbnail download: runs straight away as its own item in the queue
$("tbtn").onclick = () => {
  if (!L || L.state !== "ready" || !L.thumb_url) { toast("No thumbnail yet. Paste a link first.", "warn"); return; }
  const it = buildItem({ kind: "thumb", title: L.title, url: urlIn.value.trim(), folder: $("dir").value.trim(), thumb_url: L.thumb_url, audio_ids: [] }, "queued", L.thumb);
  startItem(it);
};

// downloads left over from last time come back paused
function restoreItem(u) {
  if (byId[u.id]) return;
  const it = buildItem(u.spec, "paused", u.spec.thumb_url);
  delete byId[it.id]; it.id = u.id; byId[it.id] = it;
  it.pct = u.pct || 0; it.bar.style.width = it.pct + "%";
  setPz(it, "▶", "Resume"); it.pz.hidden = false;
  it.st.textContent = `Paused at ${Math.round(it.pct)}%`;
}

/* save-to folder */
$("browse").onclick = async () => {
  const d = await call("pick_folder", $("dir").value.trim());
  if (d) { $("dir").value = d; saveSettings({ folder: d }); $("set-dir").textContent = d; }
};
$("dir").addEventListener("change", () => { saveSettings({ folder: $("dir").value.trim() }); $("set-dir").textContent = $("dir").value.trim(); });

/* ffmpeg status line */
function setFfmpeg(ok) {
  S.ffmpeg = ok; $("ffs").classList.toggle("err", !ok);
  $("fft").textContent = ok ? "ffmpeg ready · MP3 and HD enabled" : "ffmpeg not found · MP3 and HD disabled";
  $("ab-ff").textContent = ok ? "Found. MP3, HD merging and the Converter are available" : "Not found. Put ffmpeg.exe next to the app (or install ffmpeg) for MP3, HD and the Converter";
}

/* =====================================================================
   PLAYLISTS PAGE
   ===================================================================== */
let PL = null, PLrid = 0;
function drawPlh() {
  const l = $("pl-hist"); l.innerHTML = "";
  const rows = S.lists.plhist;
  if (!rows.length) { l.innerHTML = '<div class="vempty">No recent playlists yet. Ones you load show up here.</div>'; return; }
  rows.forEach((r, i) => {
    const row = item(r.t, `${r.u} · ${r.n} videos · ${when(r.ts)}`, []);
    row.classList.add("pick"); row.title = "Click to load this playlist";
    row.onclick = () => { $("pl-url").value = r.u; $("pl-load").click(); };
    const x = document.createElement("button"); x.type = "button"; x.className = "xbtn"; x.setAttribute("aria-label", "Remove " + r.t); x.title = "Remove"; x.innerHTML = XSVG;
    x.onclick = e => { e.stopPropagation(); rows.splice(i, 1); saveLists(); drawPlh(); };
    row.append(x); l.append(row);
  });
}
$("plh-clear").onclick = () => { S.lists.plhist = []; saveLists(); drawPlh(); };
function plCount() {
  const n = document.querySelectorAll("#pl-list input:checked").length, t = PL ? PL.entries.length : 0;
  $("pl-count").textContent = n + " of " + t + " selected"; $("pl-all").textContent = n === t ? "Select none" : "Select all";
}
function renderPl(msg) {
  const l = $("pl-list"); l.innerHTML = "";
  if (!PL) { l.innerHTML = `<div class="vempty">${esc(msg || "No playlist loaded yet. Paste a link above and press Download.")}</div>`; $("pl-actions").hidden = true; return; }
  PL.entries.forEach((e, i) => {
    const lb = document.createElement("label"); lb.className = "li"; lb.style.cursor = "pointer";
    lb.innerHTML = `<input type="checkbox" checked data-i="${i}"><div class="lt"><b>${esc(e.title)}</b><span>Video ${e.i}${e.dur ? " · " + esc(e.dur) : ""}</span></div>`;
    lb.querySelector("input").onchange = plCount; l.append(lb);
  });
  $("pl-actions").hidden = false; plCount();
}
$("pl-load").onclick = () => {
  const u = $("pl-url").value.trim();
  if (!u) { $("pl-url").focus(); return; }
  PL = null; renderPl("Loading the playlist…"); $("pl-actions").hidden = true;
  call("load_playlist", u, ++PLrid);
};
$("pl-url").onkeydown = e => { if (e.key === "Enter") $("pl-load").click(); };
EV.playlist = p => {
  if (p.rid !== PLrid) return;
  if (p.state === "error") { PL = null; renderPl("Couldn't load that playlist: " + p.error); return; }
  const u = $("pl-url").value.trim();
  PL = { url: u, title: p.title, entries: p.entries };
  S.lists.plhist = S.lists.plhist.filter(r => r.u !== u);
  S.lists.plhist.unshift({ t: p.title, u, n: p.entries.length, ts: Date.now() }); S.lists.plhist.length = Math.min(S.lists.plhist.length, 30);
  saveLists(); drawPlh(); renderPl();
};
$("pl-all").onclick = () => { const boxes = [...document.querySelectorAll("#pl-list input")]; const all = boxes.every(b => b.checked); boxes.forEach(b => b.checked = !all); plCount(); };
$("pl-send").onclick = () => {
  if (!PL) return;
  const picked = [...document.querySelectorAll("#pl-list input:checked")].map(b => PL.entries[+b.dataset.i]);
  if (!picked.length) { toast("Tick at least one video.", "warn"); return; }
  picked.slice().reverse().forEach(e => {
    const t = e.url ? { url: e.url, title: e.title } : { url: PL.url, playlist: true, items: String(e.i), title: e.title };
    startItem(buildItem(specFor(t), "running", null));
  });
  toast(`Added ${picked.length} video${picked.length > 1 ? "s" : ""} to the downloads.`, "ok");
  toDownload();
};

/* =====================================================================
   CONVERTER PAGE
   ===================================================================== */
const cvFile = $("cv-file");
let cvCur = null, cvSrc = null, cvBusy = false;
function cvSet(o) {
  cvCur = o || null; cvSrc = null;
  $("cv-dt").textContent = o ? o.name : "Drop a file here or";
  $("cv-pick").textContent = o ? "change" : "choose one";
  setCvStatus("", ""); if (!$("cv-prev").hidden) cvRender();
}
$("cv-pick").onclick = async () => {
  if (DEMO) { cvFile.click(); return; }
  const r = await call("pick_file"); if (r) cvSet(r);
};
cvFile.onchange = () => { const f = cvFile.files[0]; if (f) cvSet({ name: f.name, size: f.size, file: f }); };
const drop = $("cv-drop");
drop.ondragover = e => { e.preventDefault(); drop.style.borderColor = "#fff"; };
drop.ondragleave = () => drop.style.borderColor = "";
drop.ondrop = async e => {
  e.preventDefault(); drop.style.borderColor = "";
  const f = e.dataTransfer.files[0]; if (!f) return;
  if (DEMO) { cvSet({ name: f.name, size: f.size, file: f }); return; }
  toast("Reading " + f.name + "…", "info");
  try {
    const r = await fetch("/upload?name=" + encodeURIComponent(f.name), { method: "POST", headers: { "X-Token": window.__FLOW__ }, body: f });
    const o = await r.json(); if (o) cvSet(o); else toast("Couldn't read that file.", "warn");
  } catch (err) { toast("Couldn't read that file.", "warn"); }
};
EV.dropfile = p => {
  if (!p) return;
  if (currentView === "converter") cvSet(p); else toast("Open the Converter page, then drop the file there.", "info");
};
addEventListener("dragover", e => e.preventDefault());   // never let a stray drop navigate away from the app
addEventListener("drop", e => e.preventDefault());
const segCvFmt = makeSeg($("cv-fmt"), ["MP4", "MKV", "WebM", "MP3"], 0);
const segCvQ = makeSeg($("cv-q"), ["Best", "High", "Medium", "Small", "Custom"], 0);
function setCvStatus(kind, text, path) {
  const b = $("cv-status"); b.hidden = !text; b.textContent = text || ""; b.className = "pill " + kind; b._path = path || "";
  b.title = path ? "Show the file" : "";
}
$("cv-status").onclick = () => { const p = $("cv-status")._path; if (p) call("show_file", p); };
$("cv-go").onclick = () => {
  const b = $("cv-go");
  if (cvBusy) { call("conv_cancel"); return; }
  if (!cvCur) { b.textContent = "Choose a file first"; clearTimeout(b._t); b._t = setTimeout(() => b.textContent = "Convert", 1800); return; }
  if (!cvCur.path && !DEMO) { toast("Couldn't read that file's location. Choose it again.", "warn"); return; }
  call("convert", { path: cvCur.path || "", fmt: segCvFmt.value(), quality: segCvQ.value(), custom: +$("cv-slide").value });
};
EV.conv = p => {
  const b = $("cv-go");
  if (p.state === "running") { cvBusy = true; b.textContent = "Cancel"; setCvStatus("", "Converting… " + (p.text || ""), ""); }
  else {
    cvBusy = false; b.textContent = "Convert";
    if (p.state === "done") { setCvStatus("ok", "✓ " + p.text, p.path); toast("Converted: " + (p.text || ""), "ok"); }
    else setCvStatus(p.state === "error" ? "err" : "", p.text || "", "");
    if (p.state === "error") toast(p.text, "err");
  }
};

// quality preview: shows roughly how the picture looks at each quality
const Q = { Best: { f: 1, j: 1, pct: 100, kbps: 320 }, High: { f: .75, j: .85, pct: 60, kbps: 192 }, Medium: { f: .5, j: .55, pct: 35, kbps: 128 }, Small: { f: .3, j: .3, pct: 18, kbps: 64 } };
const W = 640, H = 360;
function customQ() {
  const t = $("cv-slide").value / 100;
  return { f: .2 + .8 * t, j: .15 + .85 * t, pct: Math.round(5 + 95 * t * t), kbps: Math.round((32 + 288 * t) / 8) * 8 };
}
function sampleFrame() {
  const c = document.createElement("canvas"); c.width = W; c.height = H; const g = c.getContext("2d");
  const sky = g.createLinearGradient(0, 0, 0, H); sky.addColorStop(0, "#1b2a6b"); sky.addColorStop(.6, "#e0764a"); sky.addColorStop(1, "#f6c667");
  g.fillStyle = sky; g.fillRect(0, 0, W, H);
  g.fillStyle = "#fff6d0"; g.beginPath(); g.arc(470, 150, 46, 0, 7); g.fill();
  g.fillStyle = "#1a1d33"; g.beginPath(); g.moveTo(0, H); g.lineTo(0, 250); g.quadraticCurveTo(160, 170, 320, 250); g.quadraticCurveTo(480, 180, W, 240); g.lineTo(W, H); g.fill();
  g.strokeStyle = "rgba(255,255,255,.55)"; g.lineWidth = 1;
  for (let x = 0; x <= W; x += 16) { g.beginPath(); g.moveTo(x, 270); g.lineTo(x, H); g.stroke(); }
  for (let y = 270; y <= H; y += 12) { g.beginPath(); g.moveTo(0, y); g.lineTo(W, y); g.stroke(); }
  g.fillStyle = "#fff"; g.font = "600 26px sans-serif"; g.fillText("Sample frame", 24, 52);
  g.font = "13px sans-serif"; g.fillText("Fine detail like this text and lines gets soft at lower quality", 24, 76);
  return c;
}
function fitFrame(src, sw, sh) {
  const c = document.createElement("canvas"); c.width = W; c.height = H; const g = c.getContext("2d");
  g.fillStyle = "#000"; g.fillRect(0, 0, W, H);
  const r = Math.max(W / sw, H / sh); g.drawImage(src, (W - sw * r) / 2, (H - sh * r) / 2, sw * r, sh * r);
  return c;
}
function loadSource() {
  return new Promise(res => {
    if (cvSrc) return res(cvSrc);
    const o = cvCur;
    if (!o) return res(cvSrc = sampleFrame());
    if (o.frame) { const im = new Image(); im.onload = () => res(cvSrc = fitFrame(im, im.width, im.height)); im.onerror = () => res(cvSrc = "audio"); im.src = o.frame; return; }
    const f = o.file;
    if (!f) return res(cvSrc = o.path ? "audio" : sampleFrame());
    const url = URL.createObjectURL(f);
    if (f.type.startsWith("image/")) { const im = new Image(); im.onload = () => { res(cvSrc = fitFrame(im, im.width, im.height)); URL.revokeObjectURL(url); }; im.onerror = () => res(cvSrc = sampleFrame()); im.src = url; }
    else if (f.type.startsWith("video/")) { const v = document.createElement("video"); v.muted = true; v.preload = "metadata"; v.onloadedmetadata = () => { v.currentTime = Math.min(1, (v.duration || 2) / 2); }; v.onseeked = () => { res(cvSrc = fitFrame(v, v.videoWidth, v.videoHeight)); URL.revokeObjectURL(url); }; v.onerror = () => res(cvSrc = sampleFrame()); v.src = url; }
    else res(cvSrc = "audio");
  });
}
const mb = n => n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
async function cvRender() {
  const fmt = segCvFmt.value(), q = segCvQ.value(), o = q === "Custom" ? customQ() : Q[q];
  const prev = $("cv-prev"), inf = $("cv-info");
  prev.querySelectorAll(".cvaudio").forEach(n => n.remove());
  const src = await loadSource();
  const audioOnly = fmt === "MP3" || src === "audio";
  prev.querySelectorAll("figure").forEach(f => f.hidden = audioOnly);
  if (audioOnly) {
    const d = document.createElement("div"); d.className = "cvaudio";
    d.textContent = fmt === "MP3" ? "MP3 is audio only, so there's no picture. " + q + " quality means about " + o.kbps + " kbps." : "This file has no picture to show.";
    prev.insertBefore(d, inf);
    inf.textContent = cvCur ? "Estimated size: about " + o.pct + "% of the original (" + mb(cvCur.size * o.pct / 100) + ")." : "";
    return;
  }
  const a = $("cv-a"); a.width = W; a.height = H; a.getContext("2d").drawImage(src, 0, 0);
  const t = document.createElement("canvas"); t.width = Math.round(W * o.f); t.height = Math.round(H * o.f);
  t.getContext("2d").drawImage(src, 0, 0, t.width, t.height);
  $("cv-b").src = t.toDataURL("image/jpeg", o.j);
  $("cv-bc").textContent = "After conversion · " + fmt + " · " + q;
  inf.textContent = "Rough preview of the picture at this quality. " + (cvCur ? "Estimated size: about " + o.pct + "% of the original (" + mb(cvCur.size * o.pct / 100) + ")." : "Estimated size: about " + o.pct + "% of the original.");
}
$("cv-prev-btn").onclick = () => {
  const prev = $("cv-prev"), open = prev.hidden;
  prev.hidden = !open; $("cv-prev-btn").setAttribute("aria-expanded", open);
  if (open) cvRender();
};
["cv-fmt", "cv-q"].forEach(id => $(id).addEventListener("click", () => {
  $("cv-cust").hidden = segCvQ.value() !== "Custom";
  if (!$("cv-prev").hidden) cvRender();
}));
$("cv-slide").oninput = () => { $("cv-sv").textContent = $("cv-slide").value + "%"; if (!$("cv-prev").hidden) cvRender(); };

/* =====================================================================
   HISTORY, SAVED LINKS, LOGS
   ===================================================================== */
const segHi = makeSeg($("hi-tabs"), ["Videos", "Audio", "Playlists"], 0);
const NONE = { Videos: "No video downloads yet.", Audio: "No audio downloads yet.", Playlists: "No playlist downloads yet." };
function drawHist() {
  const tab = segHi.value(), l = $("hi-list"), rows = S.lists.history[tab] || [];
  l.innerHTML = ""; $("hi-clear").textContent = "Clear " + tab.toLowerCase(); $("hi-clear").hidden = !rows.length;
  if (!rows.length) { l.innerHTML = '<div class="vempty">' + NONE[tab] + ' Finished downloads show up here.</div>'; return; }
  rows.forEach((r, i) => {
    const row = item(r.t, [r.d, when(r.ts)].filter(Boolean).join(" · "), []);
    const name = row.querySelector("b");
    if (r.path) {
      name.className = "open"; name.title = "Show in folder"; name.tabIndex = 0; name.setAttribute("role", "button");
      name.onclick = () => call("show_file", r.path);
      name.onkeydown = e => { if (e.key === "Enter") name.onclick(); };
    }
    row.append(iconBtn(DLSVG, "Download again", () => toDownload(r.url)),
               iconBtn(XSVG, "Remove", () => { rows.splice(i, 1); saveLists(); drawHist(); }));
    l.append(row);
  });
}
$("hi-tabs").addEventListener("click", drawHist);
$("hi-clear").onclick = () => { S.lists.history[segHi.value()] = []; saveLists(); drawHist(); };

function drawSaved() {
  const l = $("sv-list"); l.innerHTML = "";
  if (!S.lists.saved.length) { l.innerHTML = '<div class="vempty">No saved links yet.</div>'; return; }
  S.lists.saved.forEach((u, i) => {
    const row = item(u, "Saved link", []);
    row.append(iconBtn(DLSVG, "Download", () => toDownload(u)),
               iconBtn(XSVG, "Delete", () => { S.lists.saved.splice(i, 1); saveLists(); drawSaved(); }));
    l.append(row);
  });
}
$("sv-add").onclick = () => {
  const v = $("sv-url").value.trim(); if (!v) { $("sv-url").focus(); return; }
  S.lists.saved = S.lists.saved.filter(x => x !== v); S.lists.saved.unshift(v); $("sv-url").value = ""; saveLists(); drawSaved();
};
$("sv-url").onkeydown = e => { if (e.key === "Enter") $("sv-add").click(); };

const segLg = makeSeg($("lg-tabs"), ["All", "Info", "Warnings", "Errors"], 0);
const LV = { Info: "INFO", Warnings: "WARN", Errors: "ERROR" };
function drawLogs() {
  const f = LV[segLg.value()], box = $("lg-box");
  const rows = LOGS.filter(r => !f || r.l === f);
  box.innerHTML = rows.length ? rows.map(r => `<div class="${r.l}"><span class="t">${esc(r.t)}</span>  <span class="lv">${r.l}</span> ${esc(r.m)}</div>`).join("") : '<div class="INFO">Nothing here.</div>';
  box.scrollTop = box.scrollHeight;
}
EV.log = r => { LOGS.push(r); if (LOGS.length > 1500) LOGS.shift(); if (currentView === "logs") drawLogs(); };
$("lg-tabs").addEventListener("click", drawLogs);
$("lg-clear").onclick = () => { LOGS = []; call("clear_logs"); drawLogs(); };
$("lg-copy").onclick = () => { const b = $("lg-copy"); copyText(LOGS.map(r => `${r.t}  ${r.l}  ${r.m}`).join("\n"), () => { b.textContent = "Copied"; setTimeout(() => b.textContent = "Copy", 1200); }); };

/* =====================================================================
   KEYBOARD SHORTCUTS AND UNINSTALL
   ===================================================================== */
const ACTIONS = [
  ["download", "Download", "Enter", () => $("dlbtn").click()],
  ["fullscreen", "Fullscreen", "F", toggleFs],
  ["back", "Back", "Alt+ArrowLeft", () => $("nav-back").click()],
  ["forward", "Forward", "Alt+ArrowRight", () => $("nav-fwd").click()],
  ["settings", "Open Settings", "Ctrl+,", () => [...drawer.querySelectorAll("a")].pop().click()],
  ["folder", "Open download folder", "Ctrl+O", () => $("set-open").click()],
];
let recording = null;
const keyOf = id => { const k = (S.settings.keys || {})[id]; return k !== undefined ? k : ACTIONS.find(a => a[0] === id)[2]; };
function combo(e) {
  if (["Control", "Alt", "Shift", "Meta", "AltGraph"].includes(e.key)) return "";
  const k = e.key === " " ? "Space" : e.key.length === 1 ? e.key.toUpperCase() : e.key;
  return (e.ctrlKey ? "Ctrl+" : "") + (e.altKey ? "Alt+" : "") + (e.shiftKey ? "Shift+" : "") + k;
}
function drawKeys() {
  const box = $("keys"); box.innerHTML = "";
  ACTIONS.forEach(([id, label]) => {
    const row = document.createElement("div"); row.className = "row srow";
    const name = document.createElement("div"); name.textContent = label;
    const b = document.createElement("button"); b.type = "button"; b.className = "btn-s";
    b.textContent = recording === id ? "Press keys…" : keyOf(id).replace("Arrow", "") || "Not set";
    b.onclick = () => { recording = id; drawKeys(); };
    row.append(name, b); box.append(row);
  });
}
addEventListener("keydown", e => {
  if (recording) {                       // choosing a new shortcut
    e.preventDefault(); e.stopImmediatePropagation();
    const c = e.key === "Escape" ? null : e.key === "Backspace" ? "" : combo(e);
    if (c === "" && e.key !== "Backspace") return;                    // only Ctrl/Alt/Shift so far
    if (c === "Tab" || c === "F11") { toast("That key is reserved.", "warn"); return; }
    if (c !== null) {
      const keys = { ...(S.settings.keys || {}) };
      if (c) ACTIONS.forEach(a => { if (a[0] !== recording && keyOf(a[0]) === c) keys[a[0]] = ""; });   // one key, one action
      keys[recording] = c; saveSettings({ keys });
    }
    recording = null; drawKeys(); return;
  }
  const c = combo(e); if (!c || e.repeat) return;
  const act = ACTIONS.find(a => keyOf(a[0]) === c); if (!act) return;
  const plain = !e.ctrlKey && !e.altKey;
  if (plain && typing(e) && !(act[0] === "download" && e.target === urlIn && c === "Enter")) return;   // let people type
  if ((c === "Enter" || c === "Space") && /BUTTON|^A$/.test(e.target.tagName)) return;               // that key presses the button
  if (act[0] === "download" && currentView) return;                   // only on the Download page
  e.preventDefault(); act[3]();
}, true);
$("keys-reset").onclick = () => { recording = null; saveSettings({ keys: {} }); drawKeys(); };
document.addEventListener("click", e => { if (recording && !e.composedPath().includes($("keys"))) { recording = null; drawKeys(); } });
$("ab-uninstall").onclick = async () => { const r = await call("uninstall_app"); if (r && !r.ok) toast(r.text, "warn"); };

/* =====================================================================
   APP UPDATES
   ===================================================================== */
let upState = null;   // the newer version found, if any
let upTold = "";   // the version already announced
async function checkUpdate(manual) {
  const b = $("ab-check"); if (b.disabled) return;   // a check or an update is already running
  b.disabled = true;
  if (manual) b.textContent = "Checking…";
  const r = await call("check_app_update");
  b.disabled = false;
  upState = r && r.state === "new" ? r : null;
  b.textContent = upState ? (r.installed ? "Update now" : "Get update") : "Check for updates";
  $("ab-up").textContent = upState ? "A new version is available" : "";
  if (upState && upTold !== r.version) {
    upTold = r.version;
    toast(`Version ${r.version} is available. Open Settings to update.`, "info");   // fades by itself
  }
  if (manual && r && !upState) toast({ current: "You have the newest version.", off: "Update checks only work in the GitHub build.", error: r.text }[r.state], r.state === "current" ? "ok" : "warn");
}
$("ab-check").onclick = async () => {
  if (!upState) return checkUpdate(true);
  if (items.some(i => ACTIVE.includes(i.state)) && !confirm("Updating closes the app and stops your downloads. Continue?")) return;
  const b = $("ab-check"), label = b.textContent; b.disabled = true; b.textContent = "Downloading…";
  const r = await call("install_update");
  if (r) toast(r.text, r.ok ? "info" : "err");
  if (!r || !r.ok || !upState.installed) { b.disabled = false; b.textContent = label; }
};

/* =====================================================================
   SPEED TEST PAGE
   ===================================================================== */
let stBusy = false;
const stSpeed = v => v == null ? "-" : v + " Mbps (" + (v / 8).toFixed(1) + " MB/s)";
$("st-go").onclick = () => { call(stBusy ? "speed_cancel" : "speed_test"); };
EV.speed = p => {
  stBusy = p.state === "running";
  $("st-go").textContent = stBusy ? "Cancel" : "Start test";
  if (p.state === "running") {
    if (p.phase === "ping" && p.ping == null) ["st-down", "st-up", "st-ping"].forEach(id => $(id).textContent = "-");
    if (p.ping != null) $("st-ping").textContent = p.ping + " ms";
    if (p.mbps != null) $("st-" + p.phase).textContent = stSpeed(p.mbps);
    $("st-msg").textContent = ({ ping: "Checking ping…", down: "Testing download…", up: "Testing upload…" })[p.phase];
  } else if (p.state === "done") {
    $("st-down").textContent = stSpeed(p.down); $("st-up").textContent = stSpeed(p.up); $("st-ping").textContent = p.ping + " ms";
    $("st-msg").textContent = "Done.";
  } else $("st-msg").textContent = p.state === "error" ? p.text : "Cancelled.";
};

/* =====================================================================
   SETTINGS PAGE
   ===================================================================== */
const login = $("login"), brRow = $("br-row"), brStat = $("br-stat"), brSel = $("br-sel");
const CHECK = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const WARN = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 8v5M12 17h.01"/><circle cx="12" cy="12" r="9"/></svg>';
let brRun = 0;
async function checkBrowsers(rescan) {
  const run = ++brRun;
  brStat.className = "bstat"; brStat.textContent = "Checking for browsers…"; brSel.hidden = true;
  if (rescan) { const r = await call("scan_browsers"); if (r) S.browsers = r.browsers; }
  await sleep(250);
  if (run !== brRun) return;
  const found = S.browsers;
  brSel.innerHTML = ""; found.forEach(n => brSel.add(new Option(n, n)));
  if (S.settings.browser && found.includes(S.settings.browser)) brSel.value = S.settings.browser;
  else if (found.length) saveSettings({ browser: found[0] });
  if (!found.length) { brStat.className = "bstat none"; brStat.innerHTML = WARN + "No supported browser found"; }
  else if (found.length === 1) brStat.innerHTML = CHECK + "Using " + found[0];
  else { brStat.innerHTML = CHECK + "Found " + found.length + " browsers. Pick one:"; brSel.hidden = false; }
}
brSel.onchange = () => saveSettings({ browser: brSel.value });
$("br-again").onclick = () => checkBrowsers(true);
function syncBrowser() { const on = isOn(login); brRow.hidden = !on; info.classList.toggle("on", on); if (on) checkBrowsers(false); }
bindSwitch(login, false, on => { saveSettings({ login: on }); syncBrowser(); if (urlIn.value.trim()) checkLink(); });

bindSwitch($("s-tray"), true, on => saveSettings({ tray: on }));
bindSwitch($("s-turbo"), false, on => saveSettings({ turbo: on }));
bindSwitch($("s-notify"), true, on => saveSettings({ notify: on }));
bindSwitch($("s-over"), false, on => saveSettings({ overwrite: on }));
bindSwitch($("s-embed"), true, on => saveSettings({ embed: on }));
$("s-par").onchange = () => saveSettings({ parallel: +$("s-par").value });
$("set-open").onclick = () => call("open_folder", $("dir").value.trim());

function refreshAbout() {
  $("ab-yt").textContent = "Version " + S.ytdlp + (S.frozen ? " · built into this app" : "");
  $("ab-app").textContent = "Alpha" + (S.appVersion ? " · " + S.appVersion : "");
}
$("ab-upd").onclick = () => call("update_ytdlp");
EV.update = p => {
  const b = $("ab-upd");
  if (p.state === "running") { b.disabled = true; b.textContent = "Updating…"; return; }
  b.disabled = false; b.textContent = "Update yt-dlp";
  if (p.text) toast(p.text, p.state === "done" ? "ok" : "err");
};

/* =====================================================================
   START-UP
   ===================================================================== */
async function boot(api, demo) {
  API = api; DEMO = demo;
  const d = await call("init");
  if (d) {
    S.settings = { ...S.settings, ...d.settings, fmt: { ...S.settings.fmt, ...(d.settings.fmt || {}) } };
    S.ytdlp = d.ytdlp; S.frozen = d.frozen; if (!d.installed) $("ab-un").textContent = "Only for the installed app. A portable .exe can just be deleted"; S.browsers = d.browsers || []; S.appVersion = d.app_version;
    S.lists = { history: { Videos: [], Audio: [], Playlists: [], ...(d.lists.history || {}) }, saved: d.lists.saved || [], plhist: d.lists.plhist || [] };
    LOGS = d.logs || [];
    (d.unfinished || []).forEach(restoreItem);
    setFfmpeg(!!d.ffmpeg);
  }
  const s = S.settings, f = s.fmt;
  segCont.set(f.container, true); segVc.set(f.vcodec, true); segAc.set(f.acodec, true); segQ.set(f.quality, true);
  $("dir").value = s.folder || ""; $("set-dir").textContent = s.folder || "Where finished files are saved";
  setSwitch(esubs, !!s.subs); setSwitch(eaudio, !!f.audio_only); setAudioOnly(!!f.audio_only);
  setSwitch(login, !!s.login); setSwitch($("s-notify"), s.notify !== false); setSwitch($("s-over"), !!s.overwrite); setSwitch($("s-turbo"), !!s.turbo); setSwitch($("s-tray"), s.tray !== false); setSwitch($("s-embed"), s.embed !== false);
  $("s-par").value = String(s.parallel || 3);
  syncBrowser(); refreshAbout(); drawKeys(); drawPlh(); drawHist(); drawSaved(); drawLogs(); renderAll(); setCount(); renderPl();
  if (!DEMO) { checkUpdate(false); setInterval(() => checkUpdate(false), 60 * 60 * 1000); }   // at start, then hourly
  if (DEMO) toast("Preview mode: this is the design with sample data. Open the app to download for real.", "info");
}

/* ---------- demo engine (used only when this page is opened in a plain browser) ---------- */
function demoApi() {
  const mkV = (id, h, fps, codec, tbr, hdr, audio, drm) => ({ id, h, fps, codec, tbr, hdr: hdr || "", audio: !!audio, drm: !!drm, ext: codec === "VP9" ? "webm" : "mp4" });
  const mkA = (id, lang, codec, tbr, layout, rank) => ({ id, lang, codec, tbr, layout, rank, drm: false, ext: "m4a" });
  const VIDS = [mkV("137", 2160, 60, "H.265", 17578, "HDR10"), mkV("313", 2160, 60, "VP9", 17578), mkV("308", 1440, 60, "VP9", 5716), mkV("299", 1080, 60, "H.264", 3508), mkV("22", 720, 30, "H.264", 1496, "", true), mkV("drm1", 2160, 30, "H.265", 0, "Dolby Vision", false, true)];
  const AUDS = [mkA("a-atmos", "en", "E-AC-3", 768, "Atmos", 4), mkA("a-71", "en", "AC-3", 640, "7.1", 3), mkA("a-51", "en", "E-AC-3", 640, "5.1", 2), mkA("a-st", "en", "AAC", 129, "Stereo", 0), mkA("a-fr", "fr", "E-AC-3", 448, "5.1", 2), mkA("a-ro", "ro", "AAC", 128, "Stereo", 0)];
  const STEAM = [["Official Trailer", "1:42"], ["Gameplay Trailer", "2:15"], ["Launch Trailer", "1:10"], ["Story Trailer", "1:55"], ["Developer Diary", "4:32"]];
  const t0 = Date.now(), hr = 36e5;
  const state = { settings: { folder: "C:\\Users\\you\\Downloads", login: false, browser: "Microsoft Edge", notify: true, overwrite: false, embed: true, subs: false, parallel: 3, fmt: { container: "MP4", vcodec: "Auto", acodec: "Auto", quality: "Best", audio_only: false } },
    lists: { history: { Videos: [{ t: "Avengers: Doomsday | Final Trailer", d: "MP4 · 1080p", ts: t0 - 2 * hr, url: "https://example.com/a" }, { t: "Hades II – Early Access Trailer", d: "MP4 · 1080p", ts: t0 - 30 * hr, url: "https://example.com/b" }], Audio: [{ t: "Lo-fi study mix", d: "Audio · MP3", ts: t0 - 80 * hr, url: "https://example.com/c" }], Playlists: [] },
      saved: ["https://store.steampowered.com/app/1145350/Hades_II/"], plhist: [{ t: "Hades II – Trailers", u: "https://youtube.com/playlist?list=PLhades2", n: 6, ts: t0 - 3 * hr }] } };
  const logs = [["14:02:03", "INFO", "App started"], ["14:02:04", "INFO", "ffmpeg ready · MP3 and HD enabled"], ["14:03:40", "WARN", "1608p not available for one video, using 1080p"], ["14:06:30", "ERROR", "Could not reach the video server. Check your connection and try again"]].map(([t, l, m]) => ({ t, l, m }));
  const timers = {};
  const emit = (n, p) => setTimeout(() => window.flowEvent(n, p), 0);
  const tick = (id, from) => {
    let pct = from || 0;
    timers[id] = setInterval(() => {
      pct = Math.min(100, pct + 2 + Math.random() * 5);
      if (pct >= 100) { clearInterval(timers[id]); emit("job", { id, state: "done", pct: 100, path: "" }); return; }
      emit("job", { id, state: "running", pct, speed: (6 + Math.random() * 6) * 1048576, eta: Math.round((100 - pct) / 7), text: "" });
    }, 250);
  };
  return {
    async init() { return { app_version: "demo", ytdlp: "2026.12.01", ffmpeg: !/[?&]ffmpeg=(missing|off|0)\b/i.test(location.search), frozen: false, settings: state.settings, browsers: ["Microsoft Edge", "Google Chrome", "Firefox"], lists: state.lists, logs }; },
    async set_settings() { return true; }, async set_lists() { return true; }, async clear_logs() { return true; },
    async pick_folder() { return null; }, async pick_file() { return null; }, async probe() { return null; },
    async open_folder() { emit("toast", { text: "Preview mode: this opens your folder in the real app.", kind: "info" }); return true; },
    async show_file() { emit("toast", { text: "Preview mode: this shows the file in the real app.", kind: "info" }); return true; },
    async fullscreen() { toggleFs(); return true; }, async leave_fullscreen() { return false; },
    async scan_browsers() { return { browsers: ["Microsoft Edge", "Google Chrome", "Firefox"], default: "Microsoft Edge" }; },
    async check_link(url, wantPl, id) {
      await sleep(550);
      const c = document.createElement("canvas"); c.width = 640; c.height = 360;
      const thumb = (() => { const g = c.getContext("2d"), s = g.createLinearGradient(0, 0, 640, 360); s.addColorStop(0, "#1b2a6b"); s.addColorStop(1, "#e0764a"); g.fillStyle = s; g.fillRect(0, 0, 640, 360); return c.toDataURL("image/jpeg", .7); })();
      if (!/^https?:\/\/\S+\.\S+/.test(url)) return;
      const steam = steamMatch(url);
      if (steam || (wantPl && isListUrl(url))) {
        const ents = steam ? STEAM.map(([t, d], i) => ({ i: i + 1, title: t, dur: d, url: null })) : Array.from({ length: 6 }, (_, i) => ({ i: i + 1, title: ["Opening cinematic", "Gameplay trailer", "Behind the scenes", "Soundtrack preview", "Launch announcement", "Developer diary #1"][i], dur: "3:1" + i, url: "https://example.com/v" + i }));
        const slug = steam ? decodeURIComponent((url.match(/\/app\/\d+\/([^/?#]*)/) || [])[1] || "Steam game").replace(/_/g, " ") : "Demo playlist";
        emit("link", { rid: id, state: "ready", playlist: true, n: ents.length, entries: ents, title: slug, uploader: "", sub: (steam ? "Steam · " : "Playlist · ") + ents.length + " videos", dur: "", vids: [], auds: [], thumb_url: "x" });
      } else emit("link", { rid: id, state: "ready", playlist: false, n: 1, entries: [], title: "Avengers: Doomsday | Final Trailer | In Theaters December 18", uploader: "Marvel Entertainment", best: "4K", dur: "3:15", sub: "Marvel Entertainment · up to 4K available", vids: VIDS, auds: AUDS, thumb_url: "x" });
      emit("thumb", { rid: id, data: thumb });
    },
    async estimate_size(id, spec) { return spec.audio_only ? "4.6 MB · 0.2 Mbps" : ({ "360p": "18 MB · 0.8 Mbps", "720p": "52 MB · 2.2 Mbps", "1080p": "96 MB · 4.1 Mbps" }[spec.quality] || "410 MB · 17.6 Mbps"); },
    async load_playlist(url, id) {
      await sleep(500);
      emit("playlist", { rid: id, state: "ready", title: "Demo playlist", entries: Array.from({ length: 8 }, (_, i) => ({ i: i + 1, title: "Demo video " + (i + 1), dur: "2:4" + i, url: "https://example.com/v" + i })) });
    },
    async start(id, spec) { emit("job", { id, state: "running", pct: 0, text: "Starting…" }); if (spec.kind === "thumb") { setTimeout(() => emit("job", { id, state: "done", pct: 100, path: "" }), 500); return true; } tick(id); return true; },
    async pause(id) { clearInterval(timers[id]); emit("job", { id, state: "paused", pct: 40, text: "Paused" }); return true; },
    async resume(id) { tick(id, 40); return true; },
    async cancel(id) { clearInterval(timers[id]); emit("job", { id, state: "cancelled" }); return true; },
    async convert(spec) { let p = 0; emit("conv", { state: "running", pct: 0, text: "0%" }); timers.cv = setInterval(() => { p += 9; if (p >= 100) { clearInterval(timers.cv); emit("conv", { state: "done", pct: 100, path: "", text: "Saved demo (converted)." + spec.fmt.toLowerCase() }); } else emit("conv", { state: "running", pct: p, text: p + "%" }); }, 250); },
    async conv_cancel() { clearInterval(timers.cv); emit("conv", { state: "cancelled", text: "Cancelled" }); return true; },
    async uninstall_app() { return { ok: false, text: "Preview mode: this opens the uninstaller in the real app." }; }, async speed_test() { emit("speed", { state: "done", ping: 18, down: 94.2, up: 21.5 }); return true; }, async speed_cancel() { return true; },
    async update_ytdlp() { emit("update", { state: "running" }); setTimeout(() => emit("update", { state: "done", text: "Preview mode: nothing was changed." }), 900); },
  };
}

let booted = false;
function go(api, demo) { if (booted) return; booted = true; boot(api, demo); }
function httpApi() {
  const T = window.__FLOW__;
  const es = new EventSource("/events?t=" + encodeURIComponent(T));
  es.onmessage = e => { const m = JSON.parse(e.data); window.flowEvent(m.n, m.p); };
  return new Proxy({}, { get: (_, name) => (...a) => fetch("/api/" + name, { method: "POST", headers: { "X-Token": T, "Content-Type": "application/json" }, body: JSON.stringify(a) })
    .then(async r => { if (!r.ok) throw new Error(await r.text()); return r.json(); }) });
}
if (window.__FLOW__) go(httpApi(), false);
else setTimeout(() => go(demoApi(), true), 150);
})();
