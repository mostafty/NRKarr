# NRKarr: code walkthrough

This document explains every file in the app: what each part does, why it is there and how the parts work together. It goes function by function. Inside each function, every step that matters is explained. Imports, closing brackets and similar lines are mentioned only when they matter. Line numbers refer to the code as it is now, so they will drift a little as the code changes.

Contents

1. [The big picture](#1-the-big-picture)
2. [What happens, step by step](#2-what-happens-step-by-step)
3. [`app/config.py`: settings](#3-appconfigpy-settings)
4. [`app/db.py`: the database](#4-appdbpy-the-database)
5. [`app/languages.py`: languages and subtitle file names](#5-applanguagespy-languages-and-subtitle-file-names)
6. [`app/srt.py`: reading and writing subtitle files](#6-appsrtpy-reading-and-writing-subtitle-files)
7. [`app/nrk.py`: talking to NRK](#7-appnrkpy-talking-to-nrk)
8. [`app/media.py`: download safety net](#8-appmediapy-download-safety-net)
9. [`app/library.py`: the files on disk](#9-applibrarypy-the-files-on-disk)
10. [`app/translate.py`: AI translation](#10-apptranslatepy-ai-translation)
11. [`app/engine.py`: sync, downloads, jobs, scheduler](#11-appenginepy-sync-downloads-jobs-scheduler)
12. [`app/artwork.py`: posters and Jellyfin info files](#12-appartworkpy-posters-and-jellyfin-info-files)
13. [`app/jellyfin.py`: talking to Jellyfin](#13-appjellyfinpy-talking-to-jellyfin)
14. [`app/main.py`: the web server and API](#14-appmainpy-the-web-server-and-api)
15. [`app/static/index.html`: the page shell](#15-appstaticindexhtml-the-page-shell)
16. [`app/static/app.js`: the user interface](#16-appstaticappjs-the-user-interface)
    - [`app/static/tour.js`: the welcome tour](#appstatictourjs-the-welcome-tour)
17. [`app/static/style.css`: the look](#17-appstaticstylecss-the-look)
- [Docker and install files](#docker-and-install-files)
18. [Things worth knowing before release](#18-things-worth-knowing-before-release)

---

## 1. The big picture

NRKarr is a small web app that does for NRK TV roughly what Sonarr does for other TV:

* You **add** an NRK series or film by URL or search.
* It **checks NRK** regularly for new episodes ("sync") and **downloads** them using the `nrkdownload` library. Every NRK download comes with a Norwegian subtitle `<name>.no.srt`.
* It **translates** that subtitle with an AI (Claude through the Anthropic API, or free models through OpenRouter) into any languages you pick. Each translation is written either as a combined file (Norwegian with the translation underneath) or as a translation-only file.
* It keeps **file names stable**, even when NRK renames an episode, and it can create **posters and info files for Jellyfin**.

It is written in **Python** with **FastAPI** (the web server) and **SQLite** (the database). The browser side is one HTML page with plain **JavaScript**; there is no framework and no build step.

How the files depend on each other (an arrow means "uses"):

```
main.py ──► engine.py ──► nrk.py, library.py, translate.py, artwork.py, media.py
   │            │
   │            └──► db.py, config.py
   ├──► library.py ──► config.py, db.py, languages.py, nrk.py
   ├──► translate.py ──► config.py, db.py, languages.py, srt.py
   ├──► artwork.py ──► jellyfin.py, library.py, nrk.py
   └──► static/ (index.html, app.js, style.css) ── served to the browser
```

Three kinds of work run at the same time, each in its own **background thread** (started by `engine.start()`):

| Thread | What it does |
|---|---|
| `scheduler` | Once a minute: syncs series that are due and retries failed downloads. Once an hour: fills in missing artwork. |
| `download` | Takes queued download jobs from the database, one at a time. |
| `translate` | Takes queued translation jobs from the database, one at a time. |

The web server answers the browser in its own threads. The threads never call each other. They share work through the **`jobs` table** in the database: the web server or scheduler adds a row with status `queued`, and a worker thread picks it up.

Everything the app owns lives in `data/` next to the code: `manager.db` (database), `config.json` (settings and API keys), `posters/` (cached posters), `models.json` (OpenRouter model list), `moves.jsonl` (log of every file rename) and `nfo-backup/`.

---

## 2. What happens, step by step

**Adding a series**
1. In the browser, *Add* → paste a URL → `POST /api/lookup` (`main.lookup` → `engine.preview`) shows a preview.
2. *Add series* → `POST /api/add` → `engine.add` creates a row in `series`, marks it monitored and starts `sync_series` in the background.
3. `sync_series` → `_sync_tv` asks NRK for all seasons and episodes, writes one row per episode into `episodes`, notices files that already exist and queues `download` jobs for the episodes you want.

**Downloading**
4. The `download` worker claims the job → `run_download` downloads into a **staging folder**, then moves the video, `.no.srt` and thumbnail into the library, writes Jellyfin files and, if auto-translate is on, queues a `translate` job.

**Translating**
5. The `translate` worker → `run_translate` → `translate.translate_file` reads `<name>.no.srt`, splits it into chunks of about 40 cues, sends each chunk to the AI (all languages in one request), checks the answer, and writes one file per language.

**Showing it**
6. The browser polls `/api/library`, `/api/series/{id}`, `/api/status` and `/api/jobs` every few seconds. File lists come from a **cache** (`library.cached_episode_files`), so a slow disk never makes a page hang.

---

## 3. `app/config.py`: settings

Holds every setting and saves it to `data/config.json`.

* **Lines 9–12:** `BASE` is the project folder (two levels above this file). `DATA` is `BASE/data`. It is created at import time (`DATA.mkdir(exist_ok=True)`), so every other module can rely on it existing. `CONFIG_FILE` is `data/config.json`.
* **`DEFAULTS` (line 14):** every known setting with its default value. Only keys listed here can be saved, so the browser cannot invent new settings.
  * `setup_done`: false until the welcome tour is finished (the tour opens on every visit until then).
  * `shows_dir`, `movies_dir`: where TV shows and films live (default `~/NRK/Shows` and `~/NRK/Movies`).
  * `staging_dir`: where downloads go before they are finished.
  * `sync_interval_hours`: how often a running series is checked. `ended_interval_days`: how often a finished series is re-checked (0 = never).
  * `translation_provider`: `openrouter` (free) or `anthropic` (paid Claude). The two API keys and the two model choices belong to these. `openrouter_model: "auto"` means "pick the best free model".
  * `translate_languages`: the language codes to translate into (default `["en"]`). `subtitle_style`: `dual` or `single` (see section 5).
  * `auto_translate_new`: translate new downloads automatically. `chunk_cues`: how many subtitle lines go into one AI request.
  * `jellyfin_lock_metadata`, `jellyfin_url`, `jellyfin_api_key`: the optional Jellyfin connection.
* **`_lock`, `_cache` (lines 34–35):** settings are read from disk once and then kept in memory (`_cache`). The lock makes sure two threads never read or write them at the same moment.
* **`_load()` (line 38):** on first use, starts from `DEFAULTS` and overlays whatever is in `config.json`.
  * It also migrates an old one-folder setting (`library_root`) into the two-folder layout.
  * If the environment variable `OPENROUTER_API_KEY` is set and no key is saved, it uses that.
* **`get(key)` (line 56):** read one setting. **`all_settings()` (line 61):** a copy of all settings.
* **`update(changes)` (line 66):** writes the changed keys (only known ones) into the cache.
  * It then saves the whole thing safely: first to a temporary file, then `chmod 600` (only your user can read it, because it holds API keys), then an atomic rename over the real file. A crash halfway can never leave a broken `config.json`.
* **`class LibRoot` (line 79):** makes the two library folders behave like one root.
  * The database stores paths like `Shows/Dagsrevyen/Season 2025/…` or `Movies/Kon-Tiki/…`.
  * `dirs()` returns the real folder for `Shows` and `Movies`.
  * `root / "Shows/X/…"` (`__truediv__`) looks at the first part (`Shows` or `Movies`) and joins the rest onto the matching real folder.
  * `relative_to(p)` does the reverse: it turns a real path back into `Shows/…` or `Movies/…`. Note the unusual direction: `root.relative_to(real_path)`.
* **`library_root()` (line 103):** returns a `LibRoot`. Other modules call it `library.root()`.

---

## 4. `app/db.py`: the database

A thin layer over SQLite.

* **`DB_FILE`** = `data/manager.db`. **`_wlock`** is a lock held during every *write*, so only one thread writes at a time. SQLite allows many readers but only one writer.
* **`SCHEMA` (line 12):** the tables, created if they do not exist.
  * **`series`**: one row per show or film folder.
    * `folder` is the library-relative path and is unique. `kind` is `series` or `movie`.
    * `nrk_id` is NRK's series slug (`nytt-paa-nytt`) or programme ID. `nrk_type` is NRK's kind of series: `sequential` = numbered episodes, `standard`/`news` = dated episodes per year.
    * `file_prefix` is the name at the start of every file name.
    * `monitored` = download new episodes. `monitor_from` = only episodes aired on or after this date.
    * `ongoing`, `last_sync`, `next_sync` and `last_error` hold the sync state. `link_tried` means "we already tried to find this folder at NRK".
  * **`episodes`**: one row per NRK episode. The key is **`prf_id`**, NRK's programme ID (e.g. `MUHU12000125`). That ID never changes, unlike titles.
    * `seq` is `s04e01`, or the year for dated shows. `nrk_title` is NRK's current title. `file_title` is the title used in the file name. `provisional` = 1 if the file name used the air date because NRK's title was temporary.
    * `availability` is `available`, `coming` or similar.
    * `base_path` is the library path *without* extension. Every file of an episode shares it: `.m4v`, `.no.srt`, `.no-en.srt`, `.nfo`, `.jpg`.
  * **`jobs`**: the work queue. `type` is `download` or `translate`. `ref` is the `prf_id` (download) or the `base_path` (translate). `status` is `queued`, `running`, `done`, `failed` or `cancelled`. `attempts` counts tries. `payload` holds extra options as JSON (e.g. which languages).
  * **`tr_cache`**: finished translation chunks. If the app restarts in the middle of an episode, chunks already paid for are reused.
  * **`usage`**: tokens used per day and model, to show what Claude has cost.
  * **`log`**: the messages shown on the *Activity* page.
* **`_connect()` (line 82):** opens a new connection with a 30-second wait if the database is busy. It returns rows that behave like dicts and switches on foreign keys, so deleting a series also deletes its episodes (`ON DELETE CASCADE`).
* **`MIGRATIONS` (line 89):** columns added after the first version (half-year seasons, season and episode numbers). Each `ALTER TABLE` is attempted, and "column already exists" is ignored. Old databases get upgraded and new ones are unaffected.
* **`init()` (line 98):** switches on WAL mode (readers do not block the writer), creates the tables and runs the migrations. It is called once at startup by `engine.start()`.
* **`query(sql, args)`:** runs a SELECT and returns a list of dicts. **`one(...)`:** the first row or `None`.
* **`execute(sql, args)`:** runs a write under the lock, commits, and returns the new row's ID (used when inserting jobs and series).
* **`executemany`:** the same for many rows. Nothing calls it at the moment.
* **`log(level, msg)`:** prints the message (it ends up in the server log) and stores it in the `log` table. The table is trimmed to the newest 2000 messages. Errors while logging are ignored, so logging can never crash the app.

---

## 5. `app/languages.py`: languages and subtitle file names

The single place that knows which languages exist and what translated subtitle files are called.

* **`LANGUAGES` (line 12):** about 50 languages, as ISO 639-1 code → English name (`"de": "German"`). The name is what the AI is told to translate into. To add a language, add a line here.
* **`HINTS` (line 24):** extra instructions for some languages. Arabic gets "Modern Standard Arabic, natural spoken-subtitle style", so the AI does not use a dialect or stiff written Arabic.
* **`STYLES`:** the two subtitle styles:
  * `dual`: `<name>.no-en.srt`. Each subtitle shows the Norwegian line with the translation underneath (useful for learning Norwegian).
  * `single`: `<name>.en.srt`. Translation only. Jellyfin recognises `.en.srt` as an English track.
* **`name(code)`:** the display name. **`prompt_name(code)`:** the name plus the hint, for the AI prompt.
* **`configured()`:** the chosen languages from the settings. Unknown codes are silently dropped.
* **`style()`:** the chosen style, falling back to `dual` if the setting is invalid.
* **`suffix(code, style)`:** the file ending for a language: `.no-en.srt` or `.en.srt`.
* **`describe()`:** the chosen languages as `[{code, name}]`. The API sends this list to the browser so the UI can draw the right subtitle labels and dropdowns.

---

## 6. `app/srt.py`: reading and writing subtitle files

An `.srt` file is a list of blocks: a number, a time line `00:00:01,000 --> 00:00:02,000`, then one or more text lines, then a blank line.

* **`_TIME` (line 7):** a pattern that recognises the time line. It also accepts `.` instead of `,` before the milliseconds.
* **`Cue` (line 11):** one subtitle with `index`, `start`, `end` and `lines` (a list of text lines). The `text` property joins the lines with line breaks.
* **`parse(raw)` (line 22):**
  * Removes an invisible byte-order mark and normalises Windows/old-Mac line endings.
  * Splits the file at blank lines.
  * In each block, finds the time line within the first three lines. This tolerates a missing or extra number line.
  * Keeps the non-empty lines after it as the text.
  * Cues are **renumbered 1, 2, 3 …** in order, whatever numbers the file had.
  * Malformed blocks are skipped instead of crashing.
* **`dump(cues)` (line 37):** writes cues back as a correct `.srt`, numbered from 1.

---

## 7. `app/nrk.py`: talking to NRK

Calls NRK's public catalogue API (`psapi.nrk.no`) and holds the rules for naming files.

* **Lines 13–17:** the API address and one shared HTTP session, so connections are reused. The session sends a browser-like User-Agent with `NRKarr` in it.
  * `PRF_RE` recognises a programme ID: four letters and eight digits.
* **`NotFound`:** raised when NRK answers 404 (wrong URL).
* **`_get(path, params, tries=3)` (line 24):** GET with retry.
  * A 404 raises `NotFound` at once.
  * Other errors (network trouble, NRK 5xx) are retried after 1.5 s and then 3 s. After three failures the last error is raised.
* **`parse_url(url)` (line 42):** turns whatever the user pasted into a small dict.
  * `tv.nrk.no/program/<id>` → a programme (film or single episode).
  * `tv.nrk.no/serie/<slug>/…` → a series. It also pulls out the season (after `sesong`) and the episode (after `episode`). It understands NRK's older URL forms too, where the season and episode come without labels.
  * A bare slug like `nytt-paa-nytt` also counts as a series. Anything else raises `ValueError` with a helpful message.
* **Naming (lines 70–117).** NRK sometimes gives an episode a temporary title like "Fredag" (Friday) or "I dag" (today), and renames it days later. If that title were used in the file name, the next sync would think the episode is missing and download it again. So:
  * `MONTHS`, `WEEKDAYS`, `_RELATIVE`: Norwegian month names, weekdays and relative words such as "i dag", "i går" and "denne uka".
  * **`is_volatile(title)`:** true if the title is one of those temporary words, or empty.
  * **`date_title(d)`:** a date as a Norwegian title, e.g. `17. oktober`.
  * **`norm(s)`:** lowercase, accents removed, æ/ø/å → ae/o/a, punctuation removed. Used to compare a folder name with NRK's title.
  * **`stable_title(raw, air_date)`:** the title to use in the file name.
    * A temporary title is replaced by the air date (which never changes), and the second value `True` marks it as provisional.
    * Otherwise it is NRK's title made safe for file names (`valid_filename`, the same cleaning `nrkdownload` uses).
  * **`season_dirname`, `seq_string`:** `Season 04` and `s04e07` for numbered shows. For dated shows, the season is NRK's season name (usually a year).
* **API readers (lines 121–214):**
  * `_img(d, key)`: the URL of the largest version of a picture. NRK lists sizes from small to large.
  * `parse_date(s)`: reads `31.12.2025` or ISO dates. Returns `None` if the date cannot be read.
  * **`series_info(id)`:** type, title, description, pictures, category, and the season list sorted oldest → newest.
  * **`season_episodes(series, season, type)`:** every episode in a season with `prf_id`, position `n`, title, description, air date, availability and duration.
    * Numbered series call them "episodes"; dated ones call them "instalments".
    * The air date is the first broadcast date, falling back to the date it went online.
  * **`program_info(id)`:** a single programme's title, year and pictures. If the programme belongs to a series, it also returns the series slug, so pasting an episode URL adds the whole series.
  * **`search(q)`:** NRK's search, reduced to series (`serie`) and programmes.
* **Half-year seasons (lines 220–235).** TVDB and Jellyfin count *two* seasons per year for some shows (e.g. *Nytt på nytt*: spring and autumn), while NRK only knows years.
  * **`halfyear_key(date, nrk_season)`:** returns (year, 0 = spring, 1 = autumn). August onwards is autumn. January episodes that NRK files under the previous year stay in that autumn run, so a run is not split in two.
  * **`halfyear_number(date, nrk_season, anchor)`:** the user tells the app one fixed point, e.g. `2025-09-05:53` ("the season containing 5 Sep 2025 is season 53"). Every other season number is counted from there in half-year steps.
* **`parse_date_title(title)` (line 242):** reads `16. januar` or `1. desember 2023` out of an old file name. Used to recognise files downloaded before this tool existed.
* **`artwork_urls(kind, id)` (line 250):** the largest poster, backdrop and landscape picture NRK has.

---

## 8. `app/media.py`: download safety net

`nrkdownload` has a function `download_video(program, filename)` that downloads the video and the subtitle. This file wraps it:

* **Line 10:** keeps a reference to the original function as `_upstream`.
* **`download_video` (line 13):** calls the original. If it fails *and* the programme has subtitles, the subtitle was probably the problem (NRK sometimes serves a broken subtitle link). In that case it deletes the half-written `.no.srt` and downloads again **without** subtitles, so you still get the episode.
* **Line 24:** replaces `nrkdownload`'s function with this one. `nrkdownload`'s own `download_as_episode`/`download_as_program` look the function up by name when they run, so they use the wrapper automatically. `engine.py` imports `media` only to make this replacement happen.

---

## 9. `app/library.py`: the files on disk

Everything about reading, naming and moving files in your library.

**Basics**
* **`MEDIA_EXT`:** file endings that count as video.
* **`sub_suffixes()` (line 19):** `{"no": ".no.srt", "en": ".no-en.srt", …}`: the Norwegian original plus every chosen language in the current style. All "which subtitles does this episode have" checks use it.
* **`root()`:** the library root (section 3). **`now()`:** the current time as text.
* **`_visible_dirs(p)`:** sub-folders, skipping hidden ones (starting with `.`).
* **`media_files(folder)`:** every video file under a folder, including sub-folders, skipping hidden ones.
* **`infer_prefix(folder)`:** guesses the name used at the start of file names from an existing file (`Dagsrevyen - s01e01 - …` → `Dagsrevyen`).
* **`folder_for(kind, name)`:** `Shows/<name>` or `Movies/<name>`. **`leaf(folder)`:** the last part of the path.

**Finding series**
* **`scan_library()` (line 70):** looks at every folder in `Shows/` and `Movies/` and adds a `series` row for any it has not seen. This is how an existing collection is picked up.
* **`auto_link(series)` (line 87):** searches NRK for the folder's name. It links the folder only when the normalised names match *exactly* and the type matches (series or film), so it never guesses wrong. On a network error it returns `False` without marking the folder, so it will be tried again later.

**Matching files to episodes**
* **`sub_flags(base)`:** which subtitle files exist for one file. Nothing calls it at the moment.
* **`season_index(series_folder, season_dir)`:** `{file name without extension: path}` for one season folder.
* **`find_existing(index, type, prefix, seq, titles)` (line 125):** finds a file that is already on disk for an episode.
  * For numbered series, a file starting with `<prefix> - s04e07` matches, whatever title follows.
  * For dated ones, it must be `<prefix> - <seq> - <title>` with one of the possible titles.
* **`rel(p)`:** a real path → `Shows/…` or `Movies/…`.
* **`_walk_media(folder)` (line 143):** walks the folder tree reading each directory **once**. For every video it yields the path, the directory entry (which already carries size and date) and the set of all names in that directory, lowercased. Checking "is there a `.no-en.srt`?" is then a set lookup instead of another disk access, which matters on a slow or busy network disk.
* **`episode_files(series)` (line 162):** the list the series page shows. For every video it gives its base path, name, season folder, size, modified time and `subs`: a flag per language saying whether that subtitle file exists.

**The file-list cache (lines 183–228).** Reading a big series from a network disk can take seconds, so pages are served from memory:
* `_files_cache` holds `{folder: (time read, list)}`. `_refreshing` is the set of folders currently being re-read. A pool of 2 threads does the re-reading.
* **`cached_episode_files(series, wait=True)` (line 209):**
  * If nothing is known yet, it reads now. With `wait=False` it returns `None` and reads in the background instead.
  * If the data is older than 20 seconds (`FILES_TTL`), it returns the old data at once and refreshes in the background ("stale-while-revalidate").
  * Time `0.0` means "just changed, read again now".
* **`invalidate(folder=None)` (line 223):** marks one folder (or all) as changed. Called after every rename, download, translation and settings change.

**What still needs translating**
* **`missing_translations(series_rows=None)` (line 230):** every episode that has a `.no.srt` but lacks at least one chosen language, with the list of missing languages.

**Renaming**
* **`rename_base(old, new)` (line 244):** renames a video together with every file sharing its name (`.no.srt`, `.no-en.srt`, `.nfo`, `.jpg`, `-thumb.jpg` …).
  * It refuses to overwrite an existing file.
  * It records each rename in `moves.jsonl` (`journal`).
  * It also fixes the path inside `.nfo` files.
* **`volatile_proposals(series, files)` (line 269):** finds files still named with a temporary NRK title like "Fredag" and suggests the stable name.
  * It uses the date the file was created (when it was downloaded): the right episode is the newest one aired on or before that date, within 10 days, and on the same weekday if the title is a weekday.
  * The series page shows these suggestions, and `engine._auto_fix_volatile` applies them automatically during sync.
* **`poster_path(series)` (line 309):** the best picture in the folder for the library grid: `poster`/`folder`/`cover`/`thumb`, then the newest season poster, then banner/backdrop, then for films any picture.

**Reorganising and safety (lines 335–509).** Mostly used by the half-year season feature.
* `JOURNAL` (`data/moves.jsonl`): a record of every rename and move. `NFO_BACKUP`: copies of `.nfo` files from before they were edited.
* `SIDECAR_RE` (line 338): recognises files that belong to a video: `.nfo`, `-thumb.jpg`, `.jpg` and any subtitle (`.srt`, `.no.srt`, `.en.srt`, `.no-en.srt` …). Cutting the match off the file name leaves the video's base name.
* **`nfc(s)`:** normalises Unicode. On macOS "å" can be stored as two characters, so names are compared in one form.
* **`journal(action, src, dst)`:** appends one line to `moves.jsonl` and invalidates the file cache.
* **`index_path`, `write_index(series)`:** writes `.nrk-index.json` into each series folder, mapping `prf_id` → file. The link between files and NRK episodes then survives renames, and even a lost database.
* **`birth_date(path)`:** when a file was created (download date). **`nfo_aired(base)`:** the air date from an `.nfo` file. Nothing calls `nfo_aired` at the moment.
* **`identify_legacy(series, eps)` (line 380):** matches old files that are not named `sNNeMM` to NRK episodes. It only returns matches that are certain (exactly one candidate). It uses:
  * a date in the name (`17. oktober` or `17. oktober 2025`, with the year taken from the season folder if missing), or
  * a temporary title plus the date the file was downloaded.
* **`fix_nfo(base, season, episode, title, aired)` (line 428):** rewrites the season, episode, title and air date inside an episode's `.nfo`, keeping a backup first. The inner `setv` replaces or adds one XML tag.
* **`quarantine(base, folder, kind)` (line 456):** moves a file and everything belonging to it into `<series>/.duplicates/` or `.orphans/`. Nothing is ever deleted.
* **`orphan_bases(series)` (line 473):** finds leftover `.nfo`/`.jpg`/`.srt` files whose video is gone.
* **`fingerprint(base)` (line 490):** a short text made from subtitle lines 2–8 (line 1 is often the same jingle in every episode). Two copies of the same episode have the same fingerprint, so a duplicate with a different name can be recognised.
* **`normalize_subtitle_name(base)`:** renames a plain `<name>.srt` to `<name>.no.srt` after a move.

---

## 10. `app/translate.py`: AI translation

**Errors (lines 32–46)**
* `TranslationError`: something went wrong with this episode. The job fails and can be retried.
* `FatalConfig`: a missing or rejected API key, or no credit. Retrying will not help.
* `Blocked(until)`: the free daily quota is used up. The job is paused, not failed, and resumes after `until`.

**State (lines 48–52)**
* `state`: the model in use, when the app may continue after a block, the last error, and the time of the last request. Shown in the sidebar.
* `_cooldown`: per model, "do not use before this time". `_strikes`: how many times in a row a model was rate-limited. `_latency`: average seconds per request, per model.

**Choosing a free model (OpenRouter)**
* **`_penalize(model, base)`:** puts a model on cooldown for 10 min, then 20, 40 … up to 1 hour if it keeps failing.
* **`_score(model)` (line 62):** guesses how good a free model is for translation.
  * Bigger models score higher (the size is read from the name, e.g. `70b`).
  * Known good multilingual families (Gemma, Qwen, Llama 3, DeepSeek …) get a bonus.
  * "Thinking", vision and coding models get a penalty, because they are slow or wasteful here.
  * Huge models get a small penalty (slow), and a long context gets a small bonus.
* **`fetch_free_models(force)` (line 81):** downloads OpenRouter's model list. It keeps the free text models with at least 8k context, scores and sorts them, and saves the list to `data/models.json` for 6 hours.
* **`candidate_models()` (line 111):** the order in which models are tried.
  * With Anthropic, just the chosen Claude model.
  * With a pinned free model, that one first and then four fallbacks.
  * With "auto", the top 10 by score, adjusted by how slow each has been lately (a 60-second model loses 20 points).

**Calling the AI**
* **`_wait_rate()`:** keeps at least 3.5 s between free-model requests (OpenRouter allows about 20 per minute).
* **`_chat_openrouter(model, messages, key)` (line 135):** sends the request with low temperature (0.2, consistent output) and reasoning switched off. It then sorts out the answer:
  * 401 → bad key (`FatalConfig`). 402 → needs credit (`FatalConfig`).
  * 429 → if it is the *daily* limit, `Blocked` until the reset time OpenRouter gives. Otherwise the model goes on cooldown.
  * Other errors → cooldown and `TranslationError`.
  * On success, it records how long the call took and resets the model's strikes.
* **`PRICES`:** approximate Claude prices per million tokens, only for the cost estimate. Models without a price are listed as "not counted".
* **`provider()`, `api_key()`, `have_key()`:** which service is chosen and its key.
* **`_record_usage(model, in, out)`:** adds tokens to today's row in the `usage` table.
* **`_chat_anthropic(...)` (line 205):** the same job through the official `anthropic` SDK (one client is reused). It turns each kind of error into the app's own error types:
  * Bad key or unknown model → `FatalConfig`. No credit → `FatalConfig`.
  * Rate limit → waits as long as Anthropic asks (at most 90 s) and raises `TranslationError`, so the chunk is retried.
  * A reply cut off by `max_tokens` → asks you to lower "cues per request".
* **`_chat(...)`:** picks one of the two above. **`usage_summary()`:** this month's and today's cost.

**Building and reading requests**
* **`_extract_json(text)` (line 268):** AI replies are not always clean JSON, so it:
  * removes `<think>` blocks and Markdown code fences, and cuts from the first `{` to the last `}`;
  * if that still is not valid JSON, rescues every complete `{"i": …}` item it can find instead of throwing the whole reply away.
* **`_prompt(cues, langs, ctx)` (line 290):** the instructions. The system message says: the source is colloquial Norwegian TV; translate every cue into the listed languages. It then sets the rules:
  * keep meaning, tone and humour, and keep it short;
  * at most 2 lines; keep `-` speaker dashes and `<i>` tags;
  * keep names as they are, transliterating only into non-Latin scripts;
  * never merge or split cues;
  * reply with only `{"items":[{"i":1,"en":"…","de":"…"}, …]}`.

  The user message is the programme name plus the cues as JSON.
* **`_wrap(text)`:** if a translation came back as one long line (over ~50 characters), splits it into two balanced lines at the space nearest the middle.
* **`_translate_chunk(cues, langs, ctx, key)` (line 319):** translates one chunk robustly. It makes up to 8 attempts:
  * picks the first model not on cooldown, sends the cues still missing, and keeps every item that has a non-empty text for *every* language;
  * if a model returns nothing usable, it goes on cooldown for 2 minutes and the next model is tried;
  * if a big chunk keeps failing, it is **split in half** and each half is translated on its own (smaller requests succeed more often);
  * `Blocked` and `FatalConfig` are passed straight up.

  At the end, up to 5 % of cues (at least 2) may stay untranslated; those simply keep their Norwegian text. More gaps than that make the chunk fail.

**The public functions**
* **`test_connection()` (line 363):** translates two sample lines into the chosen languages (the *Test translation* button).
* **`translate_file(base_rel, force, progress, only)` (line 373):** translates one episode.
  1. Requires `<name>.no.srt`. NRK always provides one; without it the job fails with a clear message.
  2. Works out which languages to make: the chosen ones, or `only` if the button asked for one language. Then the target file name for each, in the current style. Languages whose file already exists are skipped, unless `force`.
  3. Reads and parses the Norwegian subtitle.
  4. **Free style switch:** for each language whose file in the *other* style already exists, `_translations_from` takes the translated lines out of it and `_write` rewrites them in the new style. No AI call is needed.
  5. Only now does it require an API key, for the languages still left.
  6. Splits the cues into chunks of `chunk_cues`. The cache key is a hash of the subtitle text, languages, chunk size and provider, so a cached chunk is only reused for exactly the same request.
  7. `work(n)` translates chunk `n`: from `tr_cache` if it is there, otherwise via `_translate_chunk`, then saves it to `tr_cache`, and reports progress (`3/12 chunks (model)`) to the Activity page.
  8. **Three chunks run at once** (`ThreadPoolExecutor(max_workers=3)`). The 3.5 s pacing still keeps the request rate legal.
  9. Writes one file per language with `_write`, deletes the cached chunks and returns the names of the files written.
* **`_write(target, cues, tr, style)` (line 440):** builds the output with the same timing as the Norwegian file.
  * `dual`: Norwegian lines, then the translated lines.
  * `single`: only the translated lines (the Norwegian text if a cue has none).

  It writes to a `.tmp` file and then renames it, so a half-written subtitle never appears.
* **`_translations_from(path, cues, from_single)` (line 450):** reads an existing file in the other style.
  * It uses the file only if it has the same number of cues with the same timings.
  * single → dual: the whole cue is the translation.
  * dual → single: the Norwegian lines must be at the top, and what follows them is the translation.

  If anything does not fit, it returns `None` and the AI is used instead.

---

## 11. `app/engine.py`: sync, downloads, jobs, scheduler

The heart of the app.

**Shared state (lines 15–35)**
* `_stop`: set at shutdown so every thread ends. `paused`: set while files are being reorganised, so workers wait. `_sync_lock`: only one sync at a time.
* `status`: what each thread is doing right now (the sidebar shows it).
* `now_iso()`; `NEVER` = a date in the year 9999, meaning "do not check again"; `_ended_next()` = when to look at a finished series again; `_later(hours, days)` = a time in the future.

**Jobs**
* **`enqueue(type, series_id, ref, label, payload)` (line 39):** adds a job unless the same job is already queued or running. Returns the new ID, or `None` for a duplicate.
* **`_job_update(id, **fields)`:** updates a job. When it finishes or fails, it invalidates that series' file cache so the page shows the new files.
* **`enqueue_download(prf_id)`:** queues a download for an episode that is not yet downloaded, with a readable label.

**Sync: comparing NRK with your disk**
* **`_unique_base(base, prf_id)`:** if two NRK episodes would get the same file name, adds `[prf_id]` to one of them.
* **`sync_series(id, full)` (line 68):** the entry point. Under the sync lock it:
  * chooses film, half-year-numbered or normal sync;
  * fixes temporary names, writes `.nrk-index.json` and creates missing Jellyfin files;
  * on error, logs it, stores it in `last_error` and tries again in an hour.
* **`_sync_movie(s)` (line 97):** one episode row for the film. It notices an existing video file and queues the download if the film is monitored and missing. A film never needs re-checking often.
* **`_sync_tv(s, full)` (line 119):** the normal series sync.
  1. Reads the series from NRK and remembers its type and file prefix.
  2. On the first sync, or with `full`, reads **all** seasons; otherwise only the last two (new episodes appear there, and it is much faster).
  3. For each episode:
     * works out the stable title;
     * looks for the file: first where the database says it is (if NRK has meanwhile replaced a temporary title, the file gets its final name now), then among files already on disk under the expected name;
     * if it is still not found, decides the file name it *will* get.
  4. Saves the episode row (insert or update).
  5. Queues a download if the series is monitored, the episode is available, it is new enough (`monitor_from`) and was never downloaded or tried before.
  6. A series counts as **ongoing** if NRK announces upcoming episodes or the newest one is under 120 days old. Ongoing series are checked every `sync_interval_hours`, finished ones every `ended_interval_days`.
* **`_auto_fix_volatile(s)` (line 201):** applies `library.volatile_proposals` automatically and asks Jellyfin to rescan.

**Half-year numbered seasons**
* **`target_base(s, e)`:** `Shows/X/Season 53/X - s53e07 - 17. oktober`.
* **`_sync_numbered(s, full)` (line 223):** like `_sync_tv`, but it gives every episode a permanent season and episode number.
  * Numbers are **given out once and never change**: new episodes get the next free number in their season, in air-date order. A new episode can therefore never renumber old files.
  * The title is always the air date.
  * Old files with date names are recognised (`identify_legacy`) and counted as downloaded, so they are not downloaded again.
  * With `auto_organize` on, `reorganize` runs right after.
* **`_same_prf_files(files, bases)`:** of several copies of one episode, keeps the one with the most subtitles, then the biggest, then the newest.
* **`reorganize(id, apply)` (line 320):** when applying, pauses the workers, waits up to 15 min for this series' running jobs to finish, then runs `_reorganize`.
* **`_reorganize(id, apply)` (line 334):** brings a numbered series into one layout.
  * It builds a plan: identify each file (recorded in the database, or recognised from its name, or by subtitle fingerprint), decide the target name, list duplicates, unresolved files and orphans.
  * With `apply=False` it only returns the plan (the *Preview* button).
  * With `apply=True` it moves duplicates and orphans aside, renames files, points queued translation jobs at the new names, fixes `.nfo` numbers, removes empty season folders, writes the index and asks Jellyfin to rescan.

**Downloading**
* **`_folder_size`, `_fmt`:** for the live "downloading… 512 MB" progress.
* **`run_download(job)` (line 447):**
  1. Makes an empty staging folder for this episode.
  2. Asks `nrkdownload` for the programme. "Not playable" (geo-blocked or not yet published) becomes a clear error.
  3. Starts a small thread that reports the downloaded size every 3 s.
  4. Downloads. A film uses `nrkdownload`'s film method into its folder name. An episode downloads the thumbnail and the video (with the `.no.srt`) under its planned name.
  5. Checks that a `.m4v` exists, then moves everything into the library. An existing `poster.jpg` is kept.
  6. For a series without a poster, downloads its poster, backdrop and banner once.
  7. Marks the episode downloaded, writes the index and Jellyfin files, marks the job done with the final size, and queues a translation if auto-translate is on and a key is set. Then it asks Jellyfin to rescan.
  8. Always deletes the staging folder at the end, even after an error.
* **`_jellyfin_scan()`, `jellyfin_refresh()` (lines 521–546):** asking Jellyfin to rescan after every single download would mean hundreds of scans for a long queue. So the scan waits until 2 minutes after the *last* change (each new change restarts the timer), but never longer than 15 minutes after the first.

**Translating**
* **`run_translate(job)` (line 550):** calls `translate_file` and reports progress.
  * Done → marks it done and lists the files written.
  * `Blocked` → puts it back in the queue with "paused – free quota used, resumes Mon 10:00".
  * `FatalConfig` → fails and pauses translation for 2 minutes.
  * Other errors → fails.

**Workers and scheduler**
* **`_claim(type)`:** takes the oldest queued job of that type and marks it running.
* **`_worker(type, handler)` (line 579):** endless loop. It waits while translation is blocked or the app is paused, claims a job (or sleeps 3 s), runs it, and marks it failed if it crashes.
* **`_scheduler()` (line 601):**
  * At startup: scans the library folders and tries to link unlinked ones to NRK (1 s apart).
  * Then every minute:
    * once an hour, fills in artwork;
    * does a read-only first sync of linked but unmonitored series, so the library shows real episode counts;
    * syncs every monitored series that is due;
    * re-queues failed downloads (at most 3 attempts, 1 hour apart).
* **`start()` (line 632):**
  * Adds the usual Homebrew folders to `PATH` so `ffmpeg` (needed by `nrkdownload`) is found.
  * Sets up the database and puts jobs left "running" by a crash back to "queued".
  * Empties the staging folder and starts the three threads.
* **`stop()`:** signals the threads to end.

**Adding**
* **`preview(url)` (line 649):** what the *Add* page shows before you confirm. An episode URL is turned into its series. It also says whether the title is already in your library.
* **`add(url, monitor_mode, auto_translate)` (line 667):** creates or updates the `series` row, then syncs in the background.
  * A film becomes a `Movies/` entry and is downloaded.
  * For a series, `monitor_mode` decides what gets downloaded: `new` = from today; `latest` = from the first episode of the newest season; `all` = everything.
  * If you pasted a specific episode URL, that episode is queued too.

---

## 12. `app/artwork.py`: posters and Jellyfin info files

**Why:** Jellyfin looks a show up online by its folder name, and NRK shows are often matched wrongly ("Dørå" becomes "Dora the Explorer"). Local pictures, and info files (`.nfo`) marked as *locked*, stop Jellyfin from guessing.

* **Lines 24–29:** target picture sizes (poster 1000×1500, backdrop 1920×1080, banner 1000×185), picture file endings, NRK categories mapped to Jellyfin genre names, and a shared HTTP session.
* **`_download(url)`:** downloads a picture and opens it with Pillow (the image library).
* **`cover(img, size)`:** scales a picture to fill a size, cropping the overflow. The crop is centred slightly high so faces survive.
* **`blur_fill(img, size)`:** the whole picture over a blurred, darkened copy of itself. This makes a portrait poster out of a wide picture without cutting it.
* **`text_poster(title)` (line 52):** a last resort when no picture exists at all: a dark blue gradient, a red line and the title in large white letters, wrapped to fit.
* **`_save`, `_has`:** save as JPEG; check whether a picture with one of several names exists.
* **`ensure_artwork(series, dry, force)` (line 92):**
  1. Works out which of poster, backdrop, landscape and banner are missing.
  2. Unless forced, asks Jellyfin which pictures *it* already has and only makes the ones it lacks. A file in the folder always beats Jellyfin's own, possibly better, picture. If Jellyfin does not know the folder yet, it waits.
  3. Downloads NRK's pictures. A local landscape picture can serve as a source too.
  4. Creates what is missing: poster (NRK's portrait cropped, else the wide picture blur-filled, else a text poster), backdrop, landscape and banner.
  5. With `dry`, it only lists what it would make.
* **`.nfo` writers:**
  * `_lock()` always returns `true`. `_x` escapes text for XML. `_write` adds the XML header.
  * **`ensure_series_nfo` (line 183)** writes `tvshow.nfo` or `movie.nfo` from NRK's data: title, plot, year, first air date, genre, NRK as studio, Norway, running or ended, and the NRK ID. An existing file is backed up first.
  * `_backup` copies a file into `data/nfo-backup/<date>/`.
  * `_clean_title` removes a leading "3. " from episode titles.
  * **`episode_nfo_xml` and `ensure_episode_nfo`** write `<episode>.nfo` with season, episode, title, air date, plot, runtime and NRK ID.
* **`repair_season_nfos` (line 277):** replaces `season.nfo` files that carry another show's IDs (from Jellyfin's wrong match) with a plain one.
* **`ensure_all(series, mode, dry)` (line 299):** runs everything for one series.
  * `fill` (automatic) only adds missing pictures, plus info files if *Write locked info files* is on in Settings.
  * `repair` (the *Fix Jellyfin info & artwork* button) also rewrites existing info files.

---

## 13. `app/jellyfin.py`: talking to Jellyfin

Optional; only used when Jellyfin's URL and API key are set.

* **`FOREIGN`:** names of outside databases (TVDB, IMDb, TMDb …) whose IDs come from a wrong online match.
* **`configured()`:** whether both the URL and the key are set.
* **`_req(method, path)`:** calls Jellyfin's API with the token header Jellyfin requires (`MediaBrowser Token="…"`) and raises on errors.
* **`_items(uid)`:** every series and film Jellyfin knows, cached for 5 minutes.
* **`_find(series, uid)`:** the Jellyfin item whose folder path matches this series' folder.
* **`existing_image_types(series)` (line 49):** which picture types Jellyfin already has.
  * `None` = Jellyfin is not connected or did not answer.
  * `False` = it does not know this folder yet.
* **`_is_web_image(path)`:** pictures Jellyfin downloaded itself live in its metadata folder, not next to the video.
* **`clean_series(series, dry)` (line 70):** undoes a wrong match inside Jellyfin.
  * For the series and every season and episode, it removes the foreign IDs and locks the item.
  * It deletes the pictures that came from the web match (highest index first, so the remaining indexes stay valid).
  * It then asks Jellyfin to refresh. With `dry`, it only reports what it would do.

---

## 14. `app/main.py`: the web server and API

Defines every web address the browser calls. FastAPI turns each function into an HTTP endpoint and converts the return value to JSON.

* **`lifespan` (line 21):** runs at startup (`engine.start()`, and `missing()` to warm the translations cache) and at shutdown (`engine.stop()`).
* **`_series(id)`:** loads a series or answers 404.

**Library**
* `GET /api/library`: all series, with counts of total, downloaded and upcoming episodes. Unlinked folders get an `on_disk` count from the file cache instead.
* `POST /api/library/rescan`: scans the folders, then tries to link new ones to NRK in the background.
* `GET /api/poster/{id}`: the library grid's picture.
  * Served from `data/posters/` (local disk, fast).
  * The first time, it copies the folder's best picture there, or downloads NRK's.
  * If a series has no picture at all, it does not look again for 10 minutes.

**Series**
* `PATCH /api/series/{id}` (`SeriesPatch`): change a series.
  * Link it to an NRK URL (an episode URL is turned into its series).
  * Switch monitoring on or off (on = from today, by default).
  * Switch auto-translate.
  * Set the season scheme (`nrk` or `halfyear`, with the anchor validated as `YYYY-MM-DD:N`).
  * Switch auto-organise.

  Relevant changes trigger a re-sync.
* `GET /api/series/{id}`: everything the series page needs.
  * Each NRK episode with its file and subtitle flags.
  * `local_only`: files in the folder that match no NRK episode.
  * Running jobs, temporary-name suggestions, and `langs` (the chosen languages).
* `POST …/reorganize`: preview, or with `apply=true` apply, the numbered layout.
* `POST …/jellyfin-files`: `fill` or `repair` the Jellyfin files (`repair` also cleans Jellyfin itself).
* `GET /api/jellyfin-files`: what a fill would create across the whole library. The UI does not use it at the moment.
* `POST …/sync`: check NRK now.
* `POST …/translate-missing?langs=`: queue a translation for every episode missing one of the requested languages (all chosen languages if empty).
* `POST …/download-missing`: queue every available episode that is not downloaded.
* `DELETE /api/series/{id}`: forget a series. **Files are never touched.**
* `POST /api/episode/{prf}/download`: download one episode.
* `POST /api/translate`: translate one file. It refuses paths containing `..`, so nobody can reach outside the library.
* `POST …/fix-names`: apply temporary-name renames, but only ones the server itself proposed.

**Adding**
* `POST /api/lookup` → `engine.preview`, with readable errors (bad URL 400, unknown at NRK 404, NRK down 502). `POST /api/add` → `engine.add`.
* `GET /api/search?q=`: NRK search, series and films only.

**Activity**
* `GET /api/jobs`: running first, then queued, then the rest, newest first.
* `POST /api/jobs/{id}/{retry|cancel|clear}`, `POST /api/jobs-clear`: manage the queue.
* `GET /api/log`: the newest log lines.

**Welcome tour helpers**
* `POST /api/setup/folder`: checks one folder (full path, exists, is a folder, writable) and returns its free space and how many show folders it holds. With `create: true` it makes the folder first.
* `POST /api/setup/jellyfin`: tries a Jellyfin address and key (blank key = the saved one) and returns the server name and version, or a clear error.

**Status**
* `_disks()`: free space per library folder, re-read at most every 30 s (a busy disk answers slowly).
* `GET /api/status`: the sidebar data. Library online or not, free space, what each thread is doing, translation state (model, last error, paused until, key set, provider) and job counts.
* `GET /api/missing-translations`: the box on the library page. It is answered from a cache refreshed in the background at most every 30 s, and also returns `langs`.

**Settings**
* `GET /api/settings`: all settings, but **API keys are never sent to the browser**. Only `…_set: true/false` is sent. It also includes `available_languages` for the language picker.
* `PUT /api/settings`:
  * A blank key field means "keep the saved key".
  * Languages are cleaned (unknown codes and duplicates removed), and the style must be `dual` or `single`.
  * Changing the finished-series interval reschedules those series at once.
  * Changing languages or style invalidates the file and translation caches, so the subtitle labels update.

**Translation helpers**
* `GET /api/usage`: Claude cost.
* `GET /api/models`: the free model list and which one "auto" would pick.
* `POST /api/models/test`: the *Test translation* button.

**The page itself**
* `GET /` serves `index.html` (never cached, so updates show at once). `/static/…` serves the JavaScript and CSS.

---

## 15. `app/static/index.html`: the page shell

The only HTML page. It has:
* a sidebar with the app name, the menu (*Library*, *Add*, *Activity* with a count of queued jobs, *Settings*) and a status box;
* an empty `<main id="view">` that the JavaScript fills;
* a `#toast` area for short pop-up messages.

The tab icon is a small Norwegian flag drawn in SVG.

---

## 16. `app/static/app.js`: the user interface

A "single-page app": the address after `#` decides which page the script draws into `#view`. There is no page reload.

**Helpers (lines 1–49)**
* `$`: find one element. `esc`: makes text safe to put into HTML (stops broken pages and script injection).
* `fmtBytes`, `fmtDate`: formatting. `timer`: the current page's auto-refresh.
* `trLang`: which translation the *Translate* buttons make: `""` = all chosen languages, or one code. It is remembered in the browser.
* **`langSelect(langs)`:** builds the "All languages / German only / …" dropdown. With one language there is no dropdown.
* **`bindLangSelect(root)`:** keeps all such dropdowns in sync. If the remembered language has since been removed in Settings, it falls back to "All".
* **`toast(msg, bad)`:** a message in the corner for 3.5 s (7 s for errors, in red).
* **`api(path, method, body)`:** calls the server and returns the JSON. On an error it throws with the server's message.
* **`safe(fn)`:** wraps a click handler so any error is shown as a toast instead of being lost.
* **`setActive(name)`:** highlights the menu item. **`every(ms, fn)`:** replaces the page's auto-refresh.

**Status sidebar (lines 52–70):** `refreshStatus` runs every 5 s. It shows the app version at the bottom and whether the library is online, free space, the current download and translation, the AI model (or "no API key" / "paused until …"), what is syncing, and the number of queued jobs on the *Activity* menu item.

**Library page `pageLibrary` (line 74)**
* A filter box, a dropdown (All, Monitored, Ongoing, Not linked to NRK) and *Rescan folder*.
* `draw()` builds the grid of cards: poster (with the first letter as a placeholder until it loads), badges, "12 / 40 episodes" and a progress bar, and "sync error" if the last sync failed.
* The *missing translations* box lists series and episodes lacking a translation, with a label per language (green = done), a language dropdown and *Translate* buttons. Episodes already queued show "queued".
* Every 15 s it re-reads the library and redraws **only if something changed**, so posters do not flicker.

**Series page `pageSeries` (line 149)**
* `isMiss(e)`: the episode is on disk, has a Norwegian subtitle, and lacks at least one chosen language.
* The header shows the poster, title, type, counts, last check and a link to NRK.
* For a linked series, the controls are:
  * *Monitored* and *Auto-translate* checkboxes;
  * *Check NRK now*;
  * *Fix Jellyfin info & artwork* (shows a dry-run summary and asks first);
  * *Download N missing*, *Translate N missing* (with the language dropdown);
  * *Forget*.
* For an unlinked folder: a field to paste the NRK URL.
* For dated shows (`standard`/`news`): the season numbering panel (NRK years or spring/autumn seasons with an anchor), *Preview file changes* and *Apply*.
* A yellow box offers renames for files with temporary names.
* *Show only episodes missing a translation*.
* One collapsible table per season. Each row shows: number, title (`·date` if named by air date), air date, status (on disk with size / queued / upcoming / missing), subtitle labels (`NO` plus each chosen language), and *Download* / *Translate* buttons.
* Auto-refresh every 8 s. It skips the redraw if nothing changed or if you are typing in a field.

**Add page `pageAdd` (line 298)**
* Paste a URL → *Look up* shows the preview with the poster, description and "already in your library". Then choose what to download (new only / latest season / everything) and *Translate subtitles automatically*, and press *Add*.
* The search box lists NRK results. Clicking one fills in its URL and looks it up.

**Activity page `pageActivity` (line 346):** the job table (type, item, status, progress or error, time, and *Retry* / *Cancel* / ✕ buttons), *Clear finished*, and the log. It refreshes every 3 s.

**Settings page `pageSettings` (line 367)**
* *Library*: the folders and the check intervals.
* *Subtitle translation*:
  * Provider: Claude or free OpenRouter models. The matching key and model fields are shown; keys show "saved – leave blank to keep".
  * Claude: model name (free text with suggestions, so newer models work without an update), and this month's estimated spending.
  * OpenRouter: the model list with *Refresh*.
  * *Test translation*.
  * **Languages:** the chosen ones as chips with ✕ (`drawLangs`), plus a dropdown of every other language and *Add language*.
  * **Subtitle style:** combined or translation only.
  * Auto-translate new downloads, and cues per request.
* *Jellyfin*: URL, key, and *Write locked info files*.
* *Save settings* sends everything in one `PUT` and redraws the page.

**Router (line 469):** `route()` reads the address (`#/series/12`, `#/add`, `#/activity`, `#/settings`, otherwise the library), stops the old page's refresh, and draws the new page. Any error is shown in red. It runs on every address change and once at load.

---

### `app/static/tour.js`: the welcome tour

Shown on the first visit until it is finished. It is controlled by the setting `setup_done`; *Settings → Run the welcome tour again* reopens it. Each step saves its answers immediately (`PUT /api/settings`), so closing the page halfway loses nothing, and the tour comes back pre-filled next time.

* `TOUR_SAMPLE`: one example line in about 14 languages, used in the style pictures (English for the rest). `tourFrame(lines)`: draws the example picture (an SVG mountain sunset with subtitles on top).
* `openTour(settings)`: builds the overlay. `T` holds the answers; `steps` is the list of screens. Each step has `draw()` (its HTML), `bind()` (its buttons), `next()` (check and save; returning `false` stays on the step) and optionally `skip()`.
  1. **Welcome:** what the app does.
  2. **Folders:** series, films and unfinished downloads. *Next* checks each one with `POST /api/setup/folder` (must be a full path, exist, be writable). It shows free space and how many shows were found, and offers *Create this folder* for missing ones. It then saves the folders and rescans the library.
  3. **Translate?** Explains what translation does (only subtitle text is sent, never the video). *No* clears the languages and switches auto-translate off. The next two steps are then skipped.
  4. **AI service:** Claude (recommended: better results, about 1–2 cents per episode) or free OpenRouter models (slower, daily limits, varying quality). Asks for the matching key; *Test the key* saves it and runs a sample translation.
  5. **Languages and style:** language chips with ✕ and *Add language*. The two styles are shown as pictures: Norwegian + translation (best for learning, takes twice the room) or translation only.
  6. **Jellyfin:** address and API key, checked with `POST /api/setup/jellyfin` (calls Jellyfin's `/System/Info`). It can be skipped.
  7. **Done:** a summary. *Add my first show* or *Go to library* saves `setup_done: true`.
* `saveKey()`: saves the chosen provider and key (blank keeps a saved key). `go(dir)` moves between steps, jumping over skipped ones. `render()` draws the progress dots, the step and the footer buttons.
* The last line opens the tour when `setup_done` is false.

## 17. `app/static/style.css`: the look

A dark theme defined with colour variables (`--bg`, `--panel`, `--accent` …):
* the sidebar layout and the grid of poster cards with badges and progress bars;
* tables, the status labels (`.st.have` green, `.st.miss` red …) and the subtitle chips (`.chip`, `.chip.on` green, `.chip.lang` for the Settings language list);
* yellow `.warn` boxes, buttons, form rows (`.row2`) and toasts.

The `@media(max-width:760px)` block at the end rearranges everything for phones: the menu becomes a scrollable bar at the top, tables scroll sideways, and buttons get larger.

---

## Docker and install files

* **`Dockerfile`**: starts from Python 3.12 slim (Debian) and adds `ffmpeg` (needed by `nrkdownload`), the DejaVu font (for generated text posters) and `tzdata` (so "today" uses your time zone). It installs `requirements.txt` and copies `app/`. Environment variables point the app at `/data` for its settings and database, and at `/media/Shows`, `/media/Movies` and `/media/.staging` for the library (`config.py` reads `NRKARR_DATA_DIR`, `NRKARR_SHOWS_DIR`, `NRKARR_MOVIES_DIR`, `NRKARR_STAGING_DIR`; `NRKARR_DOCKER=1` makes the welcome tour explain container paths). A health check calls `/api/status` every minute.
* **`docker/entrypoint.sh`**: starts as root only to create `/data` and the three library folders and give them to `PUID:PGID`. It then switches to that user with `setpriv`, so files in your library belong to you, not root.
* **`docker-compose.yml`**: builds the image and publishes port 8899. It mounts `./data` and `MEDIA_DIR` (from `.env`), passes `PUID`, `PGID` and `TZ`, and maps `host.docker.internal` to the host (also on Linux), so Jellyfin on the same machine can be reached.
* **`.env.example`**: the settings a user edits: `MEDIA_DIR`, `PORT`, `TZ`, `PUID`, `PGID`.
* **`.dockerignore`**: keeps data, media, the venv and git history out of the image.
* **`requirements.txt`**: the exact versions the app is tested with.
* **`.github/workflows/docker-publish.yml`**: on every push to `main` and every `v*` tag, builds the image for `linux/amd64` and `linux/arm64` and publishes it to GitHub Container Registry.
* **`jellyfin._find`**: in Docker, Jellyfin usually sees the library under a different path than the app does. If the full path does not match, it falls back to the single Jellyfin item of the same type whose path ends in the same folder name.

## 18. Things worth knowing before release

Found while writing this walkthrough. None of them breaks anything today.

* **macOS-only bits:**
  * `engine.start()` adds `/usr/local/bin` and `/opt/homebrew/bin` to `PATH` (Homebrew).
  * `artwork.text_poster` uses `/System/Library/Fonts/Helvetica.ttc`; it already falls back to Pillow's built-in font elsewhere.
  * `library.volatile_proposals` and `birth_date` use the file creation time, which Linux often does not have; it falls back to the modified time.

  On Linux or Docker this works but is worth a note in the README.
* **Unused code:** `library.sub_flags`, `library.nfo_aired`, `db.executemany`, and the `GET /api/jellyfin-files` endpoint (nothing in the UI calls it). These can be removed.
* **No login:** anyone who can reach the port can use the app and change its settings. The README says to keep it on the home network.
* **Name:** NRK is mentioned only to say what the app works with. The User-Agent sent to NRK says `NRKarr`, and OpenRouter receives the project's GitHub address.
