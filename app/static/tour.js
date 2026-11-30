"use strict";
// Welcome tour: shown once, on the first visit, until the user finishes it (setting `setup_done`).
// Every step saves its answers right away, so closing the page halfway loses nothing.

// One example line for the subtitle-style pictures, in a few languages (English for the rest).
const TOUR_SAMPLE_NO = "Jeg har aldri sett noe lignende!";
const TOUR_SAMPLE = {
  en: "I've never seen anything like it!", de: "So etwas habe ich noch nie gesehen!", fr: "Je n'ai jamais rien vu de pareil !",
  es: "¡Nunca he visto nada parecido!", it: "Non ho mai visto niente del genere!", pl: "Nigdy nie widziałem czegoś takiego!",
  uk: "Я ніколи не бачив нічого подібного!", ar: "لم أرَ شيئًا كهذا من قبل!", sv: "Jag har aldrig sett något liknande!",
  nl: "Ik heb nog nooit zoiets gezien!", tr: "Hiç böyle bir şey görmemiştim!", fa: "تا حالا چنین چیزی ندیده بودم!",
  so: "Weligay ma arag wax la mid ah!", ti: "ከምዚ ዝበለ ነገር ርእየ ኣይፈልጥን!",
};

function tourFrame(lines) {
  return `<div class="tframe">
    <svg viewBox="0 0 320 180" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      <defs><linearGradient id="tsky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#25466b"/><stop offset="1" stop-color="#e0a46a"/></linearGradient></defs>
      <rect width="320" height="180" fill="url(#tsky)"/>
      <circle cx="232" cy="92" r="16" fill="#ffd9a0" opacity=".9"/>
      <path d="M0 120 L48 70 L86 104 L132 52 L182 112 L222 84 L266 118 L320 76 V180 H0Z" fill="#1d3049"/>
      <path d="M0 136 L70 110 L130 132 L200 104 L270 130 L320 114 V180 H0Z" fill="#132235"/>
      <rect y="142" width="320" height="38" fill="#0d1826"/>
    </svg>
    <div class="tsubs">${lines.map(l => `<span dir="auto">${esc(l)}</span>`).join("")}</div></div>`;
}

async function openTour(settings) {
  const s = settings || await api("/settings");
  if ($("#tour")) return;
  const T = {
    step: 0,
    shows: s.shows_dir, movies: s.movies_dir, staging: s.staging_dir,
    translate: s.translate_languages.length ? true : null,      // null = not answered yet
    provider: s.translation_provider === "openrouter" && !s.anthropic_api_key_set && s.openrouter_api_key_set ? "openrouter" : "anthropic",
    keySet: { anthropic: s.anthropic_api_key_set, openrouter: s.openrouter_api_key_set },
    langs: s.translate_languages.length ? s.translate_languages.slice() : ["en"],
    style: s.subtitle_style === "single" ? "single" : "dual",
    jfUrl: s.jellyfin_url, jfKeySet: s.jellyfin_api_key_set,
  };
  const avail = s.available_languages;
  const box = document.createElement("div");
  box.id = "tour";
  box.innerHTML = `<div class="tcard" role="dialog" aria-modal="true" aria-labelledby="ttitle"><div class="tdots"></div><div class="tbody"></div><div class="tfoot"></div></div>`;
  document.body.append(box);
  const save = body => api("/settings", "PUT", body);

  // ---- the steps. Each has draw() -> html, bind() for its controls, and next() -> false to stay
  const steps = [
    { // 0 welcome
      title: "Welcome to NRKarr",
      draw: () => `<p>NRKarr follows the NRK TV series and films you choose, downloads new episodes as soon as NRK publishes them, and keeps your library neatly named.</p>
        <p>Every NRK programme comes with Norwegian subtitles. If you like, NRKarr can also translate those subtitles into the languages you speak.</p>
        <p class="tnote"><b>For people who live in Norway.</b> NRK licenses most of its programmes for viewing in Norway only.
          Use NRKarr only if you live in Norway, and only for your own personal viewing – not from abroad (for example through a VPN),
          and do not share the downloads with others.</p>
        <p class="mute">This short setup takes about two minutes. You can change every answer later in <b>Settings</b>.</p>`,
    },
    { // 1 folders
      title: "Where should your library live?",
      draw: () => `<p>Pick three folders. If they do not exist yet, NRKarr can create them.
        Already have NRK shows on disk? Point to that folder and they will be found and matched to NRK automatically.</p>
        ${s.in_docker ? `<p class="tnote">NRKarr runs in Docker, so these are paths <b>inside the container</b>.
          <code>/media</code> is the folder you set as <code>MEDIA_DIR</code> in the <code>.env</code> file – the suggested folders are already right.
          To use another folder, change <code>MEDIA_DIR</code> and run <code>docker compose up -d</code> again.</p>` : ""}
        ${[["shows", "TV series", "Each series gets its own folder in here, with season folders inside."],
           ["movies", "Films", "Each film gets its own folder in here."],
           ["staging", "Unfinished downloads", "Downloads are saved here while they run, then moved into the library. Use a folder on the <b>same disk</b> as the library so the move is instant."]]
          .map(([k, label, help]) => `<div class="tfield"><label for="tf_${k}">${label}</label>
            <input id="tf_${k}" type="text" value="${esc(T[k])}" spellcheck="false" autocomplete="off">
            <div class="help">${help}</div><div class="tcheck" id="tc_${k}"></div></div>`).join("")}`,
      bind: () => ["shows", "movies", "staging"].forEach(k => $("#tf_" + k).oninput = e => { T[k] = e.target.value; $("#tc_" + k).innerHTML = ""; }),
      next: async () => {
        let ok = true;
        for (const k of ["shows", "movies", "staging"]) {
          const r = await api("/setup/folder", "POST", { path: T[k] });
          T[k] = r.path;
          $("#tf_" + k).value = r.path;
          const el = $("#tc_" + k);
          if (r.ok) {
            el.innerHTML = `<span class="st have">✓ ready${r.free != null ? ` · ${fmtBytes(r.free)} free` : ""}${k !== "staging" && r.items ? ` · ${r.items} folder(s) found` : ""}</span>`;
          } else {
            ok = false;
            el.innerHTML = `<span class="err">${esc(r.error)}</span>${r.exists === false ? ` <button class="sm" data-mk="${k}">Create this folder</button>` : ""}`;
            const b = el.querySelector("[data-mk]");
            if (b) b.onclick = safe(async () => {
              const c = await api("/setup/folder", "POST", { path: T[k], create: true });
              el.innerHTML = c.ok ? '<span class="st have">✓ created</span>' : `<span class="err">${esc(c.error)}</span>`;
            });
          }
        }
        if (!ok) return false;
        await save({ shows_dir: T.shows, movies_dir: T.movies, staging_dir: T.staging });
        api("/library/rescan", "POST").catch(() => { });            // pick up shows that are already there
        return true;
      },
    },
    { // 2 translation yes / no
      title: "Translate the subtitles?",
      draw: () => `<p>NRK's subtitles are in Norwegian. NRKarr can send them to an AI that translates them into English, Arabic, Ukrainian or
        about 50 other languages. The translation is saved as an extra subtitle file next to the episode, so any player (Jellyfin, VLC, Infuse …) can show it.</p>
        <p>The video itself is never uploaded – only the subtitle text.</p>
        <p>This needs a key for an AI service. You can choose a paid service with the best results or a free one.</p>
        <div class="tchoices">
          <button class="tchoice ${T.translate === true ? "on" : ""}" data-tr="1"><b>Yes, translate</b><span>Set up an AI service and pick languages</span></button>
          <button class="tchoice ${T.translate === false ? "on" : ""}" data-tr="0"><b>No thanks</b><span>Norwegian subtitles only. You can turn this on later in Settings.</span></button>
        </div>`,
      bind: () => box.querySelectorAll("[data-tr]").forEach(b => b.onclick = safe(async () => {
        T.translate = b.dataset.tr === "1";
        if (await steps[2].next() !== false) go(+1);
      })),
      next: async () => {
        if (T.translate === null) { toast("Choose yes or no", true); return false; }
        if (!T.translate) await save({ translate_languages: [], auto_translate_new: false });
        return true;
      },
    },
    { // 3 AI service
      title: "Choose the AI service",
      skip: () => !T.translate,
      draw: () => `<div class="tchoices">
          <button class="tchoice ${T.provider === "anthropic" ? "on" : ""}" data-pv="anthropic"><b>Claude <span class="tbadge">recommended</span></b>
            <span>Best translations: Claude Haiku understands humour, slang and dialect, and is fast.
            Costs about <b>1–2 US cents per episode</b>, paid to Anthropic. You add credit in advance – $5 covers roughly 300 episodes.</span></button>
          <button class="tchoice ${T.provider === "openrouter" ? "on" : ""}" data-pv="openrouter"><b>Free models (OpenRouter)</b>
            <span>No cost, but only a limited number of requests per day, slower, and the quality depends on which free model is available.
            Claude Haiku gives noticeably better results.</span></button>
        </div>
        <div class="tfield"><label for="tf_key">${T.provider === "anthropic" ? "Anthropic API key" : "OpenRouter API key"}</label>
          <input id="tf_key" type="password" autocomplete="off" placeholder="${T.keySet[T.provider] ? "•••••• saved – leave blank to keep" : T.provider === "anthropic" ? "sk-ant-…" : "sk-or-v1-…"}">
          <div class="help">${T.provider === "anthropic"
            ? 'Create a key at <a href="https://platform.claude.com/settings/keys" target="_blank" rel="noopener">platform.claude.com</a> and add a little credit under Billing.'
            : 'Create a free key at <a href="https://openrouter.ai/keys" target="_blank" rel="noopener">openrouter.ai/keys</a>.'}
            The key is stored only on this server.</div>
          <div class="bar" style="margin:10px 0 0"><button id="tf_test">Test the key</button><span id="tf_res" class="mute"></span></div></div>`,
      bind: () => {
        box.querySelectorAll("[data-pv]").forEach(b => b.onclick = () => { T.provider = b.dataset.pv; render(); });
        $("#tf_test").onclick = safe(async () => {
          if (!await saveKey()) return;
          $("#tf_res").textContent = "testing… (this can take up to a minute with free models)";
          try { const r = await api("/models/test", "POST"); $("#tf_res").innerHTML = `<span class="st have">✓ works – ${esc(r.model)}</span>`; }
          catch (e) { $("#tf_res").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
        });
      },
      next: async () => saveKey(),
    },
    { // 4 languages + style
      title: "Languages and subtitle style",
      skip: () => !T.translate,
      draw: () => {
        const ex = T.langs[0] || "en", tr = TOUR_SAMPLE[ex] || TOUR_SAMPLE.en;
        const exName = TOUR_SAMPLE[ex] ? avail[ex] : "English";
        return `<p>Which languages should the subtitles be translated into? Each language gets its own subtitle file.</p>
        <div id="tlangs" class="chips"></div>
        <div class="bar" style="margin:8px 0 18px"><select id="tlangadd"></select><button id="tlangaddbtn">Add language</button></div>
        <p>How should a translated subtitle look on screen?</p>
        <div class="tstyles">
          <button class="tstyle ${T.style === "dual" ? "on" : ""}" data-st="dual">${tourFrame([TOUR_SAMPLE_NO, tr])}
            <b>Norwegian + translation</b><span><b>Best for learning Norwegian</b>: you read the original and the meaning together.
            Takes twice as much room on the screen.</span></button>
          <button class="tstyle ${T.style === "single" ? "on" : ""}" data-st="single">${tourFrame([tr])}
            <b>Translation only</b><span>Like normal subtitles. Less text over the picture, but you do not see the Norwegian line.</span></button>
        </div>
        <p class="mute" style="margin-top:8px">Example in ${esc(exName)}. You can switch style later – episodes already translated are converted for free.</p>`;
      },
      bind: () => {
        const draw = () => {
          $("#tlangs").innerHTML = T.langs.map(c => `<span class="chip on lang">${esc(avail[c] || c)} <a href="#" data-rm="${esc(c)}" title="Remove">✕</a></span>`).join("")
            || '<span class="err">Pick at least one language.</span>';
          $("#tlangadd").innerHTML = Object.entries(avail).filter(([c]) => !T.langs.includes(c)).sort((a, b) => a[1].localeCompare(b[1]))
            .map(([c, n]) => `<option value="${esc(c)}">${esc(n)}</option>`).join("");
          $("#tlangs").querySelectorAll("[data-rm]").forEach(a => a.onclick = e => { e.preventDefault(); T.langs = T.langs.filter(x => x !== a.dataset.rm); render(); });
        };
        draw();
        $("#tlangaddbtn").onclick = () => { const c = $("#tlangadd").value; if (c && !T.langs.includes(c)) { T.langs.push(c); render(); } };
        box.querySelectorAll("[data-st]").forEach(b => b.onclick = () => { T.style = b.dataset.st; render(); });
      },
      next: async () => {
        if (!T.langs.length) { toast("Pick at least one language", true); return false; }
        await save({ translate_languages: T.langs, subtitle_style: T.style, auto_translate_new: true });
        return true;
      },
    },
    { // 5 Jellyfin
      title: "Do you use Jellyfin?",
      draw: () => `<p><a href="https://jellyfin.org" target="_blank" rel="noopener">Jellyfin</a> is a free media server for watching your library on a TV, phone or browser.
        If you use it, NRKarr can tell it to update right after each download or translation, and can fix shows that Jellyfin matched to the wrong programme
        (it happens with Norwegian titles: “Dørå” becomes “Dora the Explorer”).</p>
        <div class="tfield"><label for="tf_jfurl">Jellyfin address</label>
          <input id="tf_jfurl" type="text" placeholder="${s.in_docker ? "http://host.docker.internal:8096" : "http://localhost:8096"}" value="${esc(T.jfUrl)}" spellcheck="false">
          ${s.in_docker ? '<div class="help">Jellyfin on this same computer: use <code>http://host.docker.internal:8096</code> (<code>localhost</code> would mean the container itself).</div>' : ""}</div>
        <div class="tfield"><label for="tf_jfkey">API key</label>
          <input id="tf_jfkey" type="password" autocomplete="off" placeholder="${T.jfKeySet ? "•••••• saved – leave blank to keep" : "32 letters and digits"}">
          <div class="help">In Jellyfin: <b>Dashboard → API Keys → +</b>, name it “NRKarr” and paste the key here.</div>
          <div class="bar" style="margin:10px 0 0"><button id="tf_jftest">Test connection</button><span id="tf_jfres" class="mute"></span></div></div>
        <p class="mute">Not using Jellyfin? Just press <b>Skip</b>.</p>`,
      bind: () => {
        $("#tf_jfurl").oninput = e => T.jfUrl = e.target.value;
        $("#tf_jftest").onclick = safe(async () => {
          $("#tf_jfres").textContent = "connecting…";
          const r = await api("/setup/jellyfin", "POST", { url: $("#tf_jfurl").value, key: $("#tf_jfkey").value });
          $("#tf_jfres").innerHTML = r.ok ? `<span class="st have">✓ connected to ${esc(r.name || "Jellyfin")} ${esc(r.version || "")}</span>` : `<span class="err">${esc(r.error)}</span>`;
        });
      },
      skippable: true,
      next: async () => {
        const url = $("#tf_jfurl").value.trim(), key = $("#tf_jfkey").value.trim();
        if (!url && !key) return true;
        const r = await api("/setup/jellyfin", "POST", { url, key });
        if (!r.ok) { $("#tf_jfres").innerHTML = `<span class="err">${esc(r.error)}</span>`; return false; }
        await save({ jellyfin_url: url, jellyfin_api_key: key });
        T.jfUrl = url; T.jfKeySet = true;
        return true;
      },
    },
    { // 6 done
      title: "All set!",
      draw: () => `<ul class="tsum">
          <li>Series go to <code>${esc(T.shows)}</code>, films to <code>${esc(T.movies)}</code></li>
          <li>${T.translate ? `Subtitles are translated into <b>${T.langs.map(c => esc(avail[c] || c)).join(", ")}</b> with
            <b>${T.provider === "anthropic" ? "Claude" : "free OpenRouter models"}</b>, shown as <b>${T.style === "dual" ? "Norwegian + translation" : "translation only"}</b>`
          : "Subtitles stay in Norwegian (translation is off)"}</li>
          <li>${T.jfUrl ? `Jellyfin at <code>${esc(T.jfUrl)}</code> is kept up to date` : "Jellyfin is not connected"}</li></ul>
        <p>Next, add your first show: paste an NRK TV link or search by name.</p>`,
      finish: true,
    },
  ];

  async function saveKey() {
    const key = $("#tf_key").value.trim();
    if (!key && !T.keySet[T.provider]) { $("#tf_res").innerHTML = '<span class="err">Paste your API key first.</span>'; return false; }
    await save({ translation_provider: T.provider, [T.provider === "anthropic" ? "anthropic_api_key" : "openrouter_api_key"]: key });
    if (key) { T.keySet[T.provider] = true; $("#tf_key").value = ""; $("#tf_key").placeholder = "•••••• saved – leave blank to keep"; }
    return true;
  }

  const visible = () => steps.filter(st => !(st.skip && st.skip()));
  function go(dir) {
    let i = T.step + dir;
    while (steps[i] && steps[i].skip && steps[i].skip()) i += dir;
    if (steps[i]) { T.step = i; render(); }
  }
  function render() {
    const st = steps[T.step], vis = visible(), pos = vis.indexOf(st);
    box.querySelector(".tdots").innerHTML = vis.map((_, i) => `<i class="${i === pos ? "on" : i < pos ? "done" : ""}"></i>`).join("")
      + `<span class="mute">Step ${pos + 1} of ${vis.length}</span>`;
    box.querySelector(".tbody").innerHTML = `<h1 id="ttitle">${esc(st.title)}</h1>${st.draw()}`;
    box.querySelector(".tfoot").innerHTML = `
      ${T.step > 0 ? '<button id="tback">Back</button>' : '<button id="tlater" class="tlink">Set up later</button>'}
      <span style="flex:1"></span>
      ${st.skippable ? '<button id="tskip">Skip</button>' : ""}
      ${st.finish ? '<button id="tlib">Go to library</button><button id="tadd" class="primary">Add my first show</button>'
        : st === steps[2] ? "" : `<button id="tnext" class="primary">${T.step === 0 ? "Get started" : "Next"}</button>`}`;
    if (st.bind) st.bind();
    const busy = fn => safe(async e => { e.target.disabled = true; try { await fn(); } finally { if (e.target.isConnected) e.target.disabled = false; } });
    if ($("#tback")) $("#tback").onclick = () => go(-1);
    if ($("#tlater")) $("#tlater").onclick = () => box.remove();
    if ($("#tskip")) $("#tskip").onclick = () => go(+1);
    if ($("#tnext")) $("#tnext").onclick = busy(async () => { if (!st.next || await st.next() !== false) go(+1); });
    const finish = hash => busy(async () => {
      await save({ setup_done: true });
      box.remove(); refreshStatus();
      if (location.hash === hash) route(); else location.hash = hash;
    });
    if ($("#tlib")) $("#tlib").onclick = finish("#/");
    if ($("#tadd")) $("#tadd").onclick = finish("#/add");
    const first = box.querySelector(".tbody input, .tfoot .primary");
    if (first) first.focus();
  }
  render();
}

api("/settings").then(s => { if (!s.setup_done) openTour(s); }).catch(() => { });
