"use strict";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtBytes = n => n == null ? "" : n < 1e9 ? (n / 1e6).toFixed(0) + " MB" : (n / 1e9).toFixed(2) + " GB";
const fmtDate = d => d ? d : "";
let timer = null;
let trLang = "";                                   // "" (all configured languages) or one language code: what the Translate buttons make
try { trLang = localStorage.getItem("trLang") || ""; } catch (e) { }
function langSelect(langs) {                       // langs = [{code, name}] as the server sends them
  if (langs.length < 2) return "";
  return `<select class="trlang" title="Which translation to make"><option value="">All languages</option>${langs.map(l =>
    `<option value="${esc(l.code)}">${esc(l.name)} only</option>`).join("")}</select>`;
}
function bindLangSelect(root) {                    // keep every language dropdown in sync and remember the choice
  root.querySelectorAll(".trlang").forEach(sel => {
    sel.value = trLang;
    if (sel.value !== trLang) { trLang = ""; sel.value = ""; }   // that language was removed in Settings
    sel.onchange = () => { trLang = sel.value; try { localStorage.setItem("trLang", trLang); } catch (e) { } };
  });
}

function toast(msg, bad) {
  const d = document.createElement("div");
  if (bad) d.className = "bad";
  d.textContent = msg;
  $("#toast").append(d);
  setTimeout(() => d.remove(), bad ? 7000 : 3500);
}

async function api(path, method = "GET", body) {
  const r = await fetch("/api" + path, {
    method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await r.json(); } catch (e) { }
  if (!r.ok) {
    const m = (data && (data.detail || data.error)) || r.statusText;
    throw new Error(typeof m === "string" ? m : JSON.stringify(m));
  }
  return data;
}
const safe = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); } };

function setActive(name) {
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("active", a.dataset.nav === name));
}
function every(ms, fn) { clearInterval(timer); timer = setInterval(fn, ms); }

// ---------------------------------------------------------------- status sidebar
async function refreshStatus() {
  try {
    const s = await api("/status");
    const d = Object.entries(s.disks || {}).map(([n, x]) => `${n} ${x ? (x.free / 1e12).toFixed(2) + " TB free" : "–"}`).join(" · ");
    const t = s.translate;
    let tr = !t.enabled ? "off" : !t.key_set ? `<span class="err">no API key</span>` : t.model ? esc(t.model.split("/").pop()) : (t.provider === "anthropic" ? "Claude" : "ready");
    if (t.blocked_until * 1000 > Date.now()) tr = `paused until ${new Date(t.blocked_until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    const e = s.engine;
    $("#statusbox").innerHTML = `
      Library: <b>${s.library_ok ? "online" : '<span class="err">missing!</span>'}</b><br>
      Disk: <b>${d}</b><br>
      Download: <b>${esc(e.download || "idle")}</b><br>
      Translate: <b>${esc(e.translate || "idle")}</b><br>
      AI: <b>${tr}</b>${e.syncing ? `<br>Syncing: <b>${esc(e.syncing)}</b>` : ""}
      ${s.version ? `<div class="ver">NRKarr ${esc(s.version)}</div>` : ""}`;
    const q = (s.jobs.queued || 0) + (s.jobs.running || 0);
    const p = $("#qcount"); p.textContent = q; p.classList.toggle("hidden", !q);
  } catch (e) { $("#statusbox").innerHTML = '<span class="err">server unreachable</span>'; }
}
setInterval(refreshStatus, 5000); refreshStatus();

// ---------------------------------------------------------------- library
let libFilter = "all", libSearch = "";
async function pageLibrary() {
  setActive("library");
  view.innerHTML = `<h1>Library</h1>
    <div class="bar">
      <input id="q" type="text" placeholder="Filter…" value="${esc(libSearch)}" style="width:220px">
      <select id="f"><option value="all">All</option><option value="monitored">Monitored</option>
        <option value="ongoing">Ongoing</option><option value="unlinked">Not linked to NRK</option></select>
      <button id="rescan">Rescan folder</button>
      <span class="mute" id="count"></span>
    </div><div id="missing" class="hidden warn"></div><div class="grid" id="grid"></div>`;
  $("#f").value = libFilter;
  const rows = await api("/library");
  if (location.hash !== "" && location.hash !== "#/") return;
  let sig = JSON.stringify(rows);
  const draw = () => {
    libSearch = $("#q").value; libFilter = $("#f").value;
    const q = libSearch.toLowerCase();
    const list = rows.filter(r => r.title.toLowerCase().includes(q) && (
      libFilter === "all" || (libFilter === "monitored" && r.monitored && r.kind !== "movie") || (libFilter === "ongoing" && r.ongoing) ||
      (libFilter === "unlinked" && !r.nrk_id)));
    $("#count").textContent = `${list.length} of ${rows.length}`;
    $("#grid").innerHTML = list.map(r => {
      const pct = r.total ? Math.round(100 * r.have / r.total) : 0;
      const badges = [
        r.ongoing ? '<span class="b g">ongoing</span>' : "",
        r.monitored && r.kind !== "movie" ? '<span class="b bl">monitored</span>' : "",
        !r.nrk_id ? '<span class="b a">not linked</span>' : "",
        r.kind === "movie" ? '<span class="b m">film</span>' : "",
      ].join("");
      const sub = r.kind === "movie" ? (r.have || r.on_disk ? "downloaded" : "—") : r.total ? `${r.have} / ${r.total} episodes` : r.on_disk ? `${r.on_disk} on disk` : "not synced";
      return `<a class="card" href="#/series/${r.id}">
        <div class="img"><span class="ph">${esc(r.title[0])}</span><img src="/api/poster/${r.id}" loading="lazy" alt="" onerror="this.remove()"></div>
        <div class="badges">${badges}</div>
        <div class="meta"><div class="t" title="${esc(r.title)}">${esc(r.title)}</div>
        <div class="s">${sub}</div>${r.total && r.kind !== "movie" ? `<div class="prog"><i style="width:${pct}%"></i></div>` : ""}
        ${r.last_error ? `<div class="s err" title="${esc(r.last_error)}">sync error</div>` : ""}</div></a>`;
    }).join("") || '<p class="mute">Nothing here.</p>';
  };
  $("#q").oninput = draw; $("#f").onchange = draw; draw();
  $("#rescan").onclick = safe(async () => { const r = await api("/library/rescan", "POST"); toast(`Scanned: ${r.added} new folder(s). Auto-linking runs in the background.`); pageLibrary(); });
  Promise.all([api("/missing-translations"), api("/jobs?limit=500").catch(() => [])]).then(([m, jobs]) => {
    if (!m.total) return;
    const busy = new Set(jobs.filter(j => j.type === "translate" && (j.status === "queued" || j.status === "running")).map(j => j.ref));
    const box = $("#missing"); if (!box) return;
    box.classList.remove("hidden");
    const groups = {};
    m.items.forEach(x => (groups[x.series_id] ||= { name: x.series, eps: [] }).eps.push(x));
    const ids = Object.keys(groups).sort((a, b) => groups[a].name.localeCompare(groups[b].name));
    box.innerHTML = `<b>${m.total}</b> episode(s) in <b>${ids.length}</b> series have Norwegian subtitles but no full translation.
      <a href="#" id="showmiss">Show which</a> &nbsp; ${langSelect(m.langs)}
      <div id="misslist" class="hidden" style="margin-top:12px">${ids.map(id => `
        <div style="margin-bottom:12px"><div class="bar" style="margin:0 0 4px">
          <a href="#/series/${id}?missing"><b>${esc(groups[id].name)}</b></a>
          <span class="mute">${groups[id].eps.length} episode(s)</span>
          ${groups[id].eps.every(x => busy.has(x.base)) ? `<button class="sm" disabled>queued</button>`
            : `<button class="sm" data-trser="${id}">Translate ${groups[id].eps.filter(x => !busy.has(x.base)).length}</button>`}</div>
          ${groups[id].eps.map(x => `<div style="padding:2px 0 2px 12px"><span class="mute">${esc(x.name.replace(groups[id].name + " - ", ""))}</span>
            ${m.langs.map(l => `<span class="chip ${x.missing.includes(l.code) ? "" : "on"}" title="${esc(l.name)}">${esc(l.code.toUpperCase())}</span>`).join("")}
            ${busy.has(x.base) ? `<button class="sm" disabled>queued</button>` : `<button class="sm" data-trep="${esc(x.base)}">Translate</button>`}</div>`).join("")}</div>`).join("")}</div>`;
    bindLangSelect(box);
    $("#showmiss").onclick = e => { e.preventDefault(); const l = $("#misslist"); l.classList.toggle("hidden"); $("#showmiss").textContent = l.classList.contains("hidden") ? "Show which" : "Hide"; };
    box.querySelectorAll("[data-trser]").forEach(b => b.onclick = safe(async () => { const r = await api(`/series/${b.dataset.trser}/translate-missing?langs=${trLang}`, "POST"); toast(`${r.queued} translation(s) queued`); b.disabled = true; }));
    box.querySelectorAll("[data-trep]").forEach(b => b.onclick = safe(async () => { b.disabled = true; const r = await api("/translate", "POST", { base: b.dataset.trep, langs: trLang ? [trLang] : null }); toast(r.queued ? "Translation queued" : "Already in the queue"); }));
  }).catch(() => { });
  every(15000, async () => {
    if (location.hash !== "" && location.hash !== "#/") return;
    const fresh = await api("/library").catch(() => null);
    if (!fresh || JSON.stringify(fresh) === sig) return;       // nothing changed: do not rebuild the grid (images would flash)
    sig = JSON.stringify(fresh); rows.splice(0, rows.length, ...fresh); draw();
  });
}

// ---------------------------------------------------------------- series
const seasonOpen = {};
let lastSeriesSig = "";
async function pageSeries(id, auto = false) {
  setActive("library");
  const d = await api("/series/" + id);
  if (!location.hash.startsWith("#/series/" + id)) return;          // the user has gone elsewhere meanwhile
  const sig = JSON.stringify(d);
  if (auto && (sig === lastSeriesSig || view.contains(document.activeElement) && document.activeElement.matches("select,input,textarea"))) return;
  lastSeriesSig = sig;
  const s = d.series;
  const allEps = d.episodes.concat(d.local_only);
  const isMiss = e => e.downloaded && e.subs && e.subs.no && d.langs.some(l => !e.subs[l.code]);
  const onlyMissing = location.hash.includes("missing");
  const eps = onlyMissing ? allEps.filter(isMiss) : allEps;
  const queued = new Set(d.jobs.filter(j => j.type === "download").map(j => j.ref));
  const trJobs = Object.fromEntries(d.jobs.filter(j => j.type === "translate").map(j => [j.ref, j]));
  const bySeason = {};
  eps.forEach(e => (bySeason[e.season || "?"] ||= []).push(e));
  const seasons = Object.keys(bySeason).sort((a, b) => (parseInt(b) || 0) - (parseInt(a) || 0));
  const have = allEps.filter(e => e.downloaded).length;
  const missingTr = allEps.filter(isMiss).length;
  const toQueue = allEps.filter(e => isMiss(e) && !trJobs[e.base]).length;      // missing and not already waiting/running
  const trBtn = cls => !missingTr ? "" : toQueue
    ? `${langSelect(d.langs)}<button id="trmiss" ${cls}>Translate ${toQueue} missing</button>`
    : `<button disabled title="Already queued – see Activity">${missingTr} queued / translating</button>`;
  const missingDl = d.episodes.filter(e => !e.downloaded && e.availability === "available").length;
  const nrkUrl = s.nrk_id ? (s.kind === "movie" ? `https://tv.nrk.no/program/${s.nrk_id}` : `https://tv.nrk.no/serie/${s.nrk_id}`) : null;

  view.innerHTML = `
  <p><a href="#/">← Library</a></p>
  <div class="hero">
    <div class="poster" style="background-image:url(/api/poster/${s.id})"></div>
    <div style="flex:1;min-width:0">
      <h1>${esc(s.title)}</h1>
      <div class="mute">${s.kind === "movie" ? "Film" : esc(s.nrk_type || "series")} · ${have} on disk${allEps.length - have > 0 ? ` · ${allEps.length - have} not downloaded` : ""}
        ${s.ongoing ? ' · <span style="color:var(--green)">ongoing</span>' : ""}
        ${s.last_sync ? ` · last checked ${esc(s.last_sync.replace("T", " "))}` : ""}
        ${nrkUrl ? ` · <a href="${nrkUrl}" target="_blank">open at NRK</a>` : ""}</div>
      ${s.last_error ? `<div class="err" style="margin-top:6px">Last sync failed: ${esc(s.last_error)}</div>` : ""}
      ${s.nrk_id ? `
      <div class="bar" style="margin-top:14px">
        ${s.kind === "movie" ? "" : `<label><input type="checkbox" id="mon" ${s.monitored ? "checked" : ""}> Monitored <span class="mute">(auto-download new episodes)</span></label>`}
        <label><input type="checkbox" id="atr" ${s.auto_translate ? "checked" : ""}> Auto-translate</label>
      </div>
      <div class="bar">
        <button id="sync">Check NRK now</button>
        <button id="jfiles" title="Rewrites this series' Jellyfin info files from NRK's data and adds missing posters. Old .nfo files are backed up.">Fix Jellyfin info &amp; artwork</button>
        ${missingDl ? `<button id="dlmiss">Download ${missingDl} missing</button>` : ""}
        ${trBtn("")}
        <button id="forget" class="danger" title="Removes it from this tool only; files stay">Forget</button>
      </div>` : `
      ${missingTr ? `<div class="bar" style="margin-top:14px">${trBtn('class="primary"')}
        <span class="mute">uses the NRK <code>.no.srt</code> next to each video</span></div>` : ""}
      <div class="warn" style="margin-top:14px">This folder isn't linked to NRK, so it can't be monitored.<br>
        Paste its NRK URL:
        <div class="bar" style="margin:8px 0 0"><input id="link" type="text" placeholder="https://tv.nrk.no/serie/…" style="flex:1;min-width:260px">
        <button id="dolink" class="primary">Link</button><button id="forget" class="danger">Forget</button></div></div>`}
    </div>
  </div>
  ${s.nrk_id && ["standard", "news"].includes(s.nrk_type) ? `<div class="panel">
    <b>Season &amp; episode numbering</b>
    <div class="bar" style="margin:10px 0 0">
      <select id="scheme"><option value="nrk">NRK calendar years (Season ${new Date().getFullYear()})</option>
        <option value="halfyear">Spring / autumn seasons like TVDB (Season 53, 54 …) with numbered episodes</option></select>
      <span id="anchorbox" class="${s.season_scheme === "halfyear" ? "" : "hidden"}">the season containing
        <input id="adate" type="date" value="${esc((s.season_anchor || "2025-09-05:53").split(":")[0])}"> is season
        <input id="anum" type="number" min="1" style="width:70px" value="${esc((s.season_anchor || "2025-09-05:53").split(":")[1])}"></span>
      <button id="savescheme">Save</button>
      ${s.season_scheme === "halfyear" ? `<button id="preorg">Preview file changes</button>` : ""}
    </div>
    <div class="help">Files become <code>Season 53/Name - s53e07 - 17. oktober</code>, so Jellyfin sorts them correctly. Numbers are assigned once and never change when new episodes appear.
      ${s.season_scheme === "halfyear" ? (s.auto_organize ? "New and existing files are kept in this layout automatically." : "Preview, then apply, to move existing files.") : ""}</div>
    <div id="planbox"></div></div>` : ""}
  ${d.proposals.length ? `<div class="warn"><b>${d.proposals.length} file(s) have a temporary NRK name</b> (like “Fredag”) that NRK has since changed.
     Renaming gives them the stable name so they are not downloaded twice:
     <ul>${d.proposals.map(p => `<li><code>${esc(p.from.split("/").pop())}</code> → <code>${esc(p.to.split("/").pop())}</code></li>`).join("")}</ul>
     <button id="fix" class="primary">Rename ${d.proposals.length}</button></div>` : ""}
  ${missingTr || onlyMissing ? `<div class="bar"><label><input type="checkbox" id="onlymiss" ${onlyMissing ? "checked" : ""}>
     Show only episodes missing a translation <span class="mute">(${missingTr})</span></label></div>` : ""}
  ${seasons.map((k, i) => {
    const list = bySeason[k];
    const open = onlyMissing || (seasonOpen[s.id + ":" + k] ?? i === 0);
    const h = list.filter(e => e.downloaded).length;
    return `<div class="seasonhead" data-k="${esc(k)}"><span>Season ${esc(k)}</span><span class="mute">${h} / ${list.length}</span></div>
    <div class="seasonbody ${open ? "" : "closed"}" data-k="${esc(k)}"><table><tr><th>#</th><th>Title</th><th>Aired</th><th>Status</th><th>Subtitles</th><th></th></tr>
    ${list.map(e => {
      const q = e.prf_id && queued.has(e.prf_id);
      const st = e.downloaded ? `<span class="st have">on disk ${e.size ? "· " + fmtBytes(e.size) : ""}</span>`
        : q ? '<span class="st q">queued</span>'
          : e.availability === "coming" ? '<span class="st coming">upcoming</span>'
            : e.availability === "available" ? '<span class="st miss">missing</span>' : `<span class="st local">${esc(e.availability)}</span>`;
      const sub = e.subs ? [{ code: "no", name: "Norwegian (from NRK)" }, ...d.langs].map(l => `<span class="chip ${e.subs[l.code] ? "on" : ""}" title="${esc(l.name)}">${esc(l.code.toUpperCase())}</span>`).join("") : "";
      const act = [];
      if (!e.downloaded && e.availability === "available" && !q) act.push(`<button class="sm" data-dl="${e.prf_id}">Download</button>`);
      const tj = trJobs[e.base];
      if (tj) act.push(`<button class="sm" disabled title="${esc(tj.progress || "")}">${tj.status === "running" ? "Translating…" : "Queued"}</button>`);
      else if (isMiss(e)) act.push(`<button class="sm" data-tr="${esc(e.base)}">Translate</button>`);
      return `<tr><td class="mute">${esc(e.seq)}</td><td>${esc(e.title)}${e.provisional ? ' <span class="mute" title="NRK titles this episode temporarily; the filename uses the air date">·date</span>' : ""}</td>
        <td class="mute">${fmtDate(e.air_date)}</td><td>${st}</td><td>${sub}</td><td style="text-align:right">${act.join(" ")}</td></tr>`;
    }).join("")}</table></div>`;
  }).join("") || '<p class="mute">No episodes known yet – press “Check NRK now”.</p>'}`;

  bindLangSelect(view);
  view.querySelectorAll(".seasonhead").forEach(h => h.onclick = () => {
    const b = view.querySelector(`.seasonbody[data-k="${h.dataset.k}"]`);
    b.classList.toggle("closed"); seasonOpen[s.id + ":" + h.dataset.k] = !b.classList.contains("closed");
  });
  if ($("#onlymiss")) $("#onlymiss").onchange = e => { location.hash = `#/series/${id}` + (e.target.checked ? "?missing" : ""); };
  const on = (sel, fn) => { const el = $(sel); if (el) el.onclick = safe(fn); };
  const patch = async b => { await api("/series/" + id, "PATCH", b); };
  if ($("#mon")) $("#mon").onchange = safe(async e => { await patch({ monitored: e.target.checked, monitor_mode: "new" }); toast(e.target.checked ? "Monitoring – new episodes will download automatically" : "Monitoring off"); });
  if ($("#atr")) $("#atr").onchange = safe(async e => { await patch({ auto_translate: e.target.checked }); });
  on("#sync", async () => { await api(`/series/${id}/sync`, "POST"); toast("Checking NRK…"); setTimeout(() => pageSeries(id), 4000); });
  on("#jfiles", async () => {
    const dry = await api(`/series/${id}/jellyfin-files?mode=repair&dry=true`, "POST");
    if (!confirm(`Rewrite the Jellyfin info files for “${s.title}” from NRK's data?\n\nEpisode info files to rewrite: ${eps.filter(e => e.downloaded).length}\nMissing artwork to create: ${dry.artwork.join(", ") || "none"}\nSeries info file: ${dry.series_nfo ? "will be created" : "will be replaced"}\n\n${!dry.jellyfin || !dry.jellyfin.configured ? "Jellyfin is not connected (Settings → Jellyfin), so afterwards: open the series in Jellyfin → ⋮ → Refresh metadata → Replace all metadata." : dry.jellyfin.error ? "Jellyfin: " + dry.jellyfin.error : !dry.jellyfin.found ? "Jellyfin does not know this folder yet." : `In Jellyfin: remove wrong IDs from ${dry.jellyfin.items.length} item(s) and delete ${dry.jellyfin.images.length} picture(s) from the wrong match.`}\n\nThe old .nfo files are backed up first.`)) return;
    const r = await api(`/series/${id}/jellyfin-files?mode=repair`, "POST");
    const j = r.jellyfin;
    toast(`Done: ${r.episode_nfos} episode file(s), artwork: ${r.artwork.join(", ") || "already there"}` + (j && j.configured && j.found ? ` · Jellyfin: ${j.items.length} item(s) cleaned, ${j.images.length} picture(s) removed` : ""), j && j.error);
    pageSeries(id);
  });
  on("#dlmiss", async () => { const r = await api(`/series/${id}/download-missing`, "POST"); toast(`${r.queued} download(s) queued`); pageSeries(id); });
  on("#trmiss", async () => { const r = await api(`/series/${id}/translate-missing?langs=${trLang}`, "POST"); toast(`${r.queued} translation(s) queued`); pageSeries(id); });
  on("#forget", async () => { if (confirm("Remove from the manager? Files on disk are NOT deleted.")) { await api("/series/" + id, "DELETE"); location.hash = "#/"; } });
  on("#dolink", async () => { await patch({ nrk_url: $("#link").value }); toast("Linked – reading episodes from NRK…"); setTimeout(() => pageSeries(id), 5000); });
  if ($("#scheme")) {
    $("#scheme").value = s.season_scheme || "nrk";
    $("#scheme").onchange = () => $("#anchorbox").classList.toggle("hidden", $("#scheme").value !== "halfyear");
    on("#savescheme", async () => {
      await patch({ season_scheme: $("#scheme").value, season_anchor: `${$("#adate").value}:${$("#anum").value}` });
      toast("Saved – re-reading episodes from NRK…"); setTimeout(() => pageSeries(id), 6000);
    });
    on("#preorg", async () => {
      const p = await api(`/series/${id}/reorganize`, "POST");
      const sm = p.summary, short = x => esc(x.split("/").slice(1).join("/").replace(/^.*? - /, ""));
      $("#planbox").innerHTML = `<div class="warn" style="margin-top:12px"><b>${sm.to_rename}</b> file set(s) will be renamed/moved, <b>${sm.duplicates}</b> duplicate copy(ies) go to <code>.duplicates</code> (never deleted),
        <b>${sm.orphans}</b> leftover metadata to <code>.orphans</code>, <b>${sm.unresolved}</b> could not be identified (left alone).
        <details><summary>Show details</summary><ul>${p.moves.slice(0, 60).map(m => `<li><code>${short(m.from)}</code> → <code>${short(m.to)}</code></li>`).join("")}</ul>
        ${p.duplicates.map(d => `<div>duplicate: <code>${short(d.quarantine)}</code> (keeping <code>${short(d.keep)}</code>)</div>`).join("")}
        ${p.unresolved.map(u => `<div class="err">${esc(u.file)} – ${esc(u.why)}</div>`).join("")}</details>
        <div class="bar" style="margin:10px 0 0"><button id="applyorg" class="primary">Apply</button></div></div>`;
      on("#applyorg", async () => { $("#applyorg").disabled = true; const r = await api(`/series/${id}/reorganize?apply=true`, "POST"); toast(`Done – ${r.summary.to_rename} renamed`); pageSeries(id); });
    });
  }
  on("#fix", async () => { const r = await api(`/series/${id}/fix-names`, "POST", { fixes: d.proposals }); toast(`${r.renamed} file(s) renamed`); pageSeries(id); });
  view.querySelectorAll("[data-dl]").forEach(b => b.onclick = safe(async () => { await api(`/episode/${b.dataset.dl}/download`, "POST"); toast("Queued"); b.disabled = true; }));
  view.querySelectorAll("[data-tr]").forEach(b => b.onclick = safe(async () => { b.disabled = true; const r = await api("/translate", "POST", { base: b.dataset.tr, langs: trLang ? [trLang] : null }); toast(r.queued ? "Translation queued" : "Already in the queue"); pageSeries(id); }));
  every(8000, () => { if (location.hash.startsWith("#/series/" + id)) pageSeries(id, true).catch(() => { }); });
}

// ---------------------------------------------------------------- add
async function pageAdd() {
  setActive("add");
  view.innerHTML = `<h1>Add from NRK</h1>
  <div class="panel">
    <div class="bar" style="margin:0"><input id="url" type="text" placeholder="Paste an NRK TV URL, e.g. https://tv.nrk.no/serie/nytt-paa-nytt" style="flex:1;min-width:280px">
      <button id="go" class="primary">Look up</button></div>
    <div class="help">Series, season, episode and film URLs all work. Or search by name:</div>
    <div class="bar" style="margin:8px 0 0"><input id="sq" type="text" placeholder="Search NRK…" style="width:260px"><button id="sgo">Search</button></div>
    <div class="results" id="results"></div>
  </div>
  <div id="preview"></div>`;
  const look = safe(async () => {
    const url = $("#url").value.trim(); if (!url) return;
    $("#preview").innerHTML = '<p class="mute">Looking up…</p>';
    const p = await api("/lookup", "POST", { url });
    $("#preview").innerHTML = `<div class="panel hero" style="margin:0">
      <div class="poster" style="background-image:url(${esc(p.image || "")});width:130px"></div>
      <div style="flex:1"><h1 style="font-size:20px">${esc(p.title)}</h1>
      <div class="mute">${p.kind === "movie" ? "Film " + esc(p.year || "") : "Series · " + esc(p.type) + " · " + p.seasons.length + " season(s)"}</div>
      <p>${esc(p.description || "")}</p>
      ${p.in_library ? `<p class="st have">Already in your library – <a href="#/series/${p.in_library}">open</a>. Adding links it to NRK and turns on monitoring.</p>` : ""}
      ${p.kind === "series" ? `<div class="help">Which episodes should be downloaded?</div><div class="radio">
        <label><input type="radio" name="mm" value="new" checked> Only new episodes from now on</label>
        <label><input type="radio" name="mm" value="latest"> Latest season</label>
        <label><input type="radio" name="mm" value="all"> Everything NRK has</label></div>` : ""}
      <label><input type="checkbox" id="atr" checked> Translate subtitles automatically (languages from Settings)</label>
      <div class="bar" style="margin-top:14px"><button id="add" class="primary">${p.kind === "movie" ? "Add &amp; download" : "Add series"}</button></div>
      </div></div>`;
    $("#add").onclick = safe(async () => {
      const mm = document.querySelector("input[name=mm]:checked")?.value || "new";
      const r = await api("/add", "POST", { url, monitor_mode: mm, auto_translate: $("#atr").checked });
      toast("Added – reading episodes from NRK…");
      location.hash = "#/series/" + r.id;
    });
  });
  $("#go").onclick = look; $("#url").onkeydown = e => { if (e.key === "Enter") look(); };
  const search = safe(async () => {
    const q = $("#sq").value.trim(); if (!q) return;
    const r = await api("/search?q=" + encodeURIComponent(q));
    $("#results").innerHTML = r.map(h => `<div data-u="https://tv.nrk.no/${h.type === "serie" ? "serie" : "program"}/${h.id}">
      <span><b>${esc(h.title)}</b> <span class="mute">${h.type === "serie" ? "series" : "film/program"}</span><br><span class="mute">${esc((h.description || "").slice(0, 110))}</span></span><button class="sm">Select</button></div>`).join("") || '<p class="mute">No results</p>';
    $("#results").querySelectorAll("[data-u]").forEach(d => d.onclick = () => { $("#url").value = d.dataset.u; look(); window.scrollTo(0, 0); });
  });
  $("#sgo").onclick = search; $("#sq").onkeydown = e => { if (e.key === "Enter") search(); };
  clearInterval(timer);
}

// ---------------------------------------------------------------- activity
async function pageActivity() {
  setActive("activity");
  view.innerHTML = `<h1>Activity</h1><div class="bar"><button id="clr">Clear finished</button></div>
   <div class="panel" style="padding:0"><table id="jt"></table></div><h2>Log</h2><div class="panel" style="padding:8px 12px;font:12px ui-monospace,Menlo,monospace;max-height:340px;overflow:auto" id="lg"></div>`;
  $("#clr").onclick = safe(async () => { await api("/jobs-clear", "POST"); draw(); });
  const draw = async () => {
    const [jobs, log] = await Promise.all([api("/jobs"), api("/log")]);
    $("#jt").innerHTML = `<tr><th>Type</th><th>Item</th><th>Status</th><th>Progress / error</th><th>Updated</th><th></th></tr>` + (jobs.map(j => `
      <tr><td>${j.type === "download" ? "⬇ download" : "🌐 translate"}</td><td>${esc(j.label)}</td>
      <td><span class="st ${j.status === "done" ? "have" : j.status === "failed" ? "miss" : j.status === "running" ? "coming" : "q"}">${j.status}</span></td>
      <td class="${j.error ? "err" : "mute"}">${esc(j.error || j.progress || "")}</td><td class="mute">${esc((j.updated_at || "").slice(5, 16))}</td>
      <td style="text-align:right;white-space:nowrap">${["failed", "cancelled"].includes(j.status) ? `<button class="sm" data-a="retry" data-id="${j.id}">Retry</button>` : ""}
      ${j.status === "queued" ? `<button class="sm" data-a="cancel" data-id="${j.id}">Cancel</button>` : ""}
      ${j.status !== "running" && j.status !== "queued" ? `<button class="sm" data-a="clear" data-id="${j.id}">✕</button>` : ""}</td></tr>`).join("") || '<tr><td colspan="6" class="mute">Queue is empty.</td></tr>');
    $("#jt").querySelectorAll("[data-a]").forEach(b => b.onclick = safe(async () => { await api(`/jobs/${b.dataset.id}/${b.dataset.a}`, "POST"); draw(); }));
    $("#lg").innerHTML = log.map(l => `<div class="${l.level === "error" ? "err" : l.level === "warn" ? "" : "mute"}">${esc(l.ts.slice(5, 19))} ${esc(l.msg)}</div>`).join("") || '<span class="mute">Nothing logged yet.</span>';
  };
  draw(); every(3000, () => { if (location.hash === "#/activity") draw(); });
}

// ---------------------------------------------------------------- settings
async function pageSettings() {
  setActive("settings"); clearInterval(timer);
  const s = await api("/settings");
  view.innerHTML = `<h1>Settings</h1>
  <div class="panel"><h2 style="margin-top:0">Library</h2>
    <div class="row2"><label>TV shows folder</label><input id="shows_dir" type="text" value="${esc(s.shows_dir)}"></div>
    <div class="row2"><label>Movies folder</label><input id="movies_dir" type="text" value="${esc(s.movies_dir)}"></div>
    <div class="row2"><label>Download staging folder</label><div><input id="staging_dir" type="text" value="${esc(s.staging_dir)}" style="width:100%"><div class="help">Partial downloads live here and are moved into the library when finished (keep it on the same disk).</div></div></div>
    <div class="row2"><label>Check ongoing series every</label><div><input id="sync_interval_hours" type="number" min="1" max="168" value="${s.sync_interval_hours}" style="width:80px"> hours</div></div>
    <div class="row2"><label>Check finished series every</label><div><input id="ended_interval_days" type="number" min="0" max="365" value="${s.ended_interval_days}" style="width:80px"> days <span class="mute">(0 = never)</span></div></div>
  </div>
  <div class="panel"><h2 style="margin-top:0">Subtitle translation</h2>
    <div class="row2"><label>Translate with</label><div><select id="translation_provider" style="width:100%">
      <option value="anthropic">Claude (Anthropic API) – fast and reliable, about 1–2 cents per episode</option>
      <option value="openrouter">Free models via OpenRouter – no cost, slower, limited requests per day</option></select></div></div>
    <div id="anBlock">
      <div class="row2"><label>Anthropic API key</label><div><input id="anthropic_api_key" type="password" placeholder="${s.anthropic_api_key_set ? "•••••• saved – leave blank to keep" : "sk-ant-…"}" style="width:100%">
        <div class="help">Create one at <a href="https://platform.claude.com/settings/keys" target="_blank">platform.claude.com</a> (billing needs a small credit balance). Stored only on this server.</div></div></div>
      <div class="row2"><label>Claude model</label><div><input id="anthropic_model" type="text" list="claude_models" spellcheck="false" style="width:100%">
        <datalist id="claude_models">
          <option value="claude-haiku-5-5">Claude Haiku 5.5 – cheapest, roughly $0.015 per episode</option>
          <option value="claude-sonnet-5-5">Claude Sonnet 5.5 – best phrasing, roughly $0.30 per episode</option>
          <option value="claude-haiku-4-5">Claude Haiku 4.5 – older, roughly $0.15 per episode</option></datalist>
        <div class="help">Any Claude model name works – pick a suggestion or type a newer one from <a href="https://platform.claude.com/docs/en/about-claude/models/overview" target="_blank" rel="noopener">Anthropic's model list</a>. Prices are rough estimates and change over time.</div></div></div>
      <div class="row2"><label>Spent this month <span class="mute">(estimate)</span></label><div id="usageline" class="mute">…</div></div>
    </div>
    <div id="orBlock">
    <div class="row2"><label>OpenRouter key</label><div><input id="openrouter_api_key" type="password" placeholder="${s.openrouter_api_key_set ? "•••••• saved – leave blank to keep" : "sk-or-v1-…"}" style="width:100%">
      <div class="help">Free key from <a href="https://openrouter.ai/keys" target="_blank">openrouter.ai/keys</a>. Only free (“:free”) models are used.</div></div></div>
    <div class="row2"><label>Free model</label><div><select id="openrouter_model" style="width:100%"><option value="auto">Automatic – best free model right now</option></select>
      <div class="bar" style="margin:8px 0 0"><button id="refm">Refresh free models</button></div></div></div>
    </div>
    <div class="row2"><label>Check</label><div class="bar" style="margin:0"><button id="testm">Test translation</button><span id="mres" class="mute"></span></div></div>
    <div class="row2"><label>Languages</label><div>
      <div id="langlist" class="chips"></div>
      <div class="bar" style="margin:8px 0 0"><select id="langadd"></select><button id="langaddbtn">Add language</button></div>
      <div class="help">Each language gets its own subtitle file. All languages are translated in the same request, so more languages make each request longer, not more frequent.</div></div></div>
    <div class="row2"><label>Subtitle style</label><div class="radio">
      <label><input type="radio" name="sstyle" value="dual"> Norwegian + translation together <span class="mute">– the Norwegian line with the translation underneath, e.g. <code>&lt;name&gt;.no-en.srt</code></span></label>
      <label><input type="radio" name="sstyle" value="single"> Translation only <span class="mute">– e.g. <code>&lt;name&gt;.en.srt</code></span></label>
      <div class="help">Switching style later is free for episodes already translated: their file is rewritten in the new style without asking the AI again (press Translate on them).</div></div></div>
    <div class="row2"><label>New downloads</label><label><input type="checkbox" id="auto_translate_new" ${s.auto_translate_new ? "checked" : ""}> Translate automatically after download</label></div>
    <div class="row2"><label>Cues per request</label><div><input id="chunk_cues" type="number" min="10" max="120" value="${s.chunk_cues}" style="width:80px"><div class="help">Free models allow only a limited number of requests per day, so larger chunks = more episodes translated per day.</div></div></div>
  </div>
  <div class="panel"><h2 style="margin-top:0">Jellyfin (optional)</h2>
    <div class="row2"><label>Server URL</label><input id="jellyfin_url" type="text" placeholder="http://localhost:8096" value="${esc(s.jellyfin_url)}"></div>
    <div class="row2"><label>API key</label><input id="jellyfin_api_key" type="password" placeholder="${s.jellyfin_api_key_set ? "•••••• saved" : "Dashboard → API keys"}"></div>
    <div class="help">If set, Jellyfin is told to rescan after every download or translation.</div>
    <div class="row2" style="margin-top:12px"><label>Info files</label><div><label><input type="checkbox" id="jellyfin_lock_metadata" ${s.jellyfin_lock_metadata ? "checked" : ""}>
      Write locked info files for every new series automatically</label>
      <div class="help">Off (default): Jellyfin looks new series up itself, and this app only adds missing posters. If Jellyfin gets one wrong (“Dørå” → “Dora the Explorer”), use <b>Fix Jellyfin info &amp; artwork</b> on that series: it writes NRK's data and locks it so Jellyfin stops guessing. On: do that for every new series from the start.</div></div></div></div>
  </div>
  <div class="bar"><button id="save" class="primary">Save settings</button><button id="retour">Run the welcome tour again</button></div>`;
  $("#retour").onclick = () => openTour();
  let langs = s.translate_languages.slice();
  const avail = s.available_languages;
  const drawLangs = () => {
    $("#langlist").innerHTML = langs.map(c => `<span class="chip on lang">${esc(avail[c] || c)} <code>${esc(c)}</code>
      <a href="#" data-rm="${esc(c)}" title="Remove">✕</a></span>`).join("") || '<span class="mute">No languages – nothing will be translated.</span>';
    $("#langadd").innerHTML = Object.entries(avail).filter(([c]) => !langs.includes(c)).sort((a, b) => a[1].localeCompare(b[1]))
      .map(([c, n]) => `<option value="${esc(c)}">${esc(n)} (${esc(c)})</option>`).join("");
    $("#langlist").querySelectorAll("[data-rm]").forEach(a => a.onclick = e => { e.preventDefault(); langs = langs.filter(x => x !== a.dataset.rm); drawLangs(); });
  };
  drawLangs();
  $("#langaddbtn").onclick = () => { const c = $("#langadd").value; if (c && !langs.includes(c)) { langs.push(c); drawLangs(); } };
  (document.querySelector(`input[name=sstyle][value=${s.subtitle_style === "single" ? "single" : "dual"}]`)).checked = true;
  const fillModels = async refresh => {
    const r = await api("/models" + (refresh ? "?refresh=true" : ""));
    const sel = $("#openrouter_model");
    sel.innerHTML = `<option value="auto">Automatic – best free model right now${r.chosen ? " (" + esc(r.chosen) + ")" : ""}</option>` +
      r.models.map(m => `<option value="${esc(m.id)}">${esc(m.id)} · ${Math.round(m.context_length / 1000)}k ctx</option>`).join("");
    sel.value = s.openrouter_model;
    if (sel.value !== s.openrouter_model) sel.value = "auto";
  };
  $("#translation_provider").value = s.translation_provider || "openrouter";
  $("#anthropic_model").value = s.anthropic_model || "claude-haiku-5-5";
  const syncProvider = () => {
    const an = $("#translation_provider").value === "anthropic";
    $("#anBlock").classList.toggle("hidden", !an); $("#orBlock").classList.toggle("hidden", an);
  };
  $("#translation_provider").onchange = syncProvider; syncProvider();
  api("/usage").then(u => { $("#usageline").textContent = u.requests ? `about $${u.cost.toFixed(2)} (today about $${u.today_cost.toFixed(2)}) · ${u.requests} requests · ${(u.in_tok / 1e6).toFixed(2)}M tokens in, ${(u.out_tok / 1e6).toFixed(2)}M out`
    + (u.unpriced.length ? ` · not counted: ${u.unpriced.join(", ")} (no price known)` : "") + " · exact figures in the Anthropic Console" : "nothing yet"; }).catch(() => { });
  safe(fillModels)(false);
  $("#refm").onclick = safe(async () => { await fillModels(true); toast("Free model list refreshed"); });
  $("#testm").onclick = safe(async () => {
    $("#mres").textContent = "testing…";
    try { const r = await api("/models/test", "POST"); $("#mres").innerHTML = `<span class="st have">works – ${esc(r.model)}</span>`; }
    catch (e) { $("#mres").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  });
  $("#save").onclick = safe(async () => {
    const body = {
      shows_dir: $("#shows_dir").value, movies_dir: $("#movies_dir").value, staging_dir: $("#staging_dir").value,
      sync_interval_hours: +$("#sync_interval_hours").value, ended_interval_days: +$("#ended_interval_days").value,
      translation_provider: $("#translation_provider").value, anthropic_api_key: $("#anthropic_api_key").value,
      anthropic_model: $("#anthropic_model").value,
      openrouter_api_key: $("#openrouter_api_key").value, openrouter_model: $("#openrouter_model").value,
      translate_languages: langs, subtitle_style: document.querySelector("input[name=sstyle]:checked").value, auto_translate_new: $("#auto_translate_new").checked, chunk_cues: +$("#chunk_cues").value,
      jellyfin_lock_metadata: $("#jellyfin_lock_metadata").checked, jellyfin_url: $("#jellyfin_url").value, jellyfin_api_key: $("#jellyfin_api_key").value,
    };
    await api("/settings", "PUT", body); toast("Saved"); pageSettings(); refreshStatus();
  });
}


// ---------------------------------------------------------------- router
async function route() {
  const h = location.hash || "#/";
  clearInterval(timer);
  document.onkeydown = null;
  view.innerHTML = '<p class="mute">Loading…</p>';
  try {
    let m;
    if ((m = h.match(/^#\/series\/(\d+)/))) await pageSeries(+m[1]);
    else if (h.startsWith("#/add")) await pageAdd();
    else if (h.startsWith("#/activity")) await pageActivity();
    else if (h.startsWith("#/settings")) await pageSettings();
    else await pageLibrary();
  } catch (e) { view.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
window.addEventListener("hashchange", route);
route();
