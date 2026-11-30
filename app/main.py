"""FastAPI app: JSON API + static single-page UI (served on the LAN)."""
from __future__ import annotations

import os
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, artwork, config, db, engine, jellyfin, languages, library, nrk, translate

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine.start()
    missing()                       # warm the cache in the background so the first page load never waits on the disk
    yield
    engine.stop()


app = FastAPI(title="NRKarr", version=__version__, lifespan=lifespan)


def _series(sid: int) -> dict:
    s = db.one("SELECT * FROM series WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "series not found")
    return s


# ------------------------------------------------------------------ library
@app.get("/api/library")
def get_library():
    rows = db.query("""
        SELECT s.*, (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id) AS total,
                    (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.downloaded=1) AS have,
                    (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.availability='coming') AS coming
        FROM series s ORDER BY s.title COLLATE NOCASE""")
    for r in rows:
        if not r["total"]:                                # not in NRK's archive (or not linked): count what is on disk
            files = library.cached_episode_files(r, wait=False)     # None while the first scan is still running
            r["on_disk"] = len(files) if files is not None else None
    return rows


@app.post("/api/library/rescan")
def rescan():
    res = library.scan_library()

    def link():
        for s in db.query("SELECT * FROM series WHERE nrk_id IS NULL AND link_tried=0"):
            library.auto_link(s)
    threading.Thread(target=link, daemon=True).start()
    return res


POSTERS = config.DATA / "posters"
_no_poster: dict[int, float] = {}       # series without any artwork: do not look again for 10 minutes


def _local_poster(sid: int) -> Path | None:
    return next(iter(sorted(POSTERS.glob(f"{sid}.*"))), None) if POSTERS.is_dir() else None


@app.get("/api/poster/{sid}")
def poster(sid: int):
    """Posters are copied once into data/posters (local disk), so the library page never waits for the media volume."""
    p = _local_poster(sid)
    if not p and time.time() - _no_poster.get(sid, 0) > 600:
        s = _series(sid)
        POSTERS.mkdir(exist_ok=True)
        src = library.poster_path(s)
        if src:
            tmp = POSTERS / f"{sid}.tmp"
            shutil.copyfile(src, tmp)
            p = tmp.replace(POSTERS / f"{sid}{src.suffix.lower()}")
        elif s["nrk_id"]:                           # fall back to NRK's artwork
            try:
                import requests
                info = nrk.program_info(s["nrk_id"]) if s["kind"] == "movie" else nrk.series_info(s["nrk_id"])
                url = info.get("poster") or info.get("image")
                if url:
                    p = POSTERS / f"{sid}.jpg"
                    p.write_bytes(requests.get(url, timeout=15).content)
            except Exception:
                p = None
        if not p:
            _no_poster[sid] = time.time()
    if not p:
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "max-age=3600"})


class SeriesPatch(BaseModel):
    monitored: bool | None = None
    auto_translate: bool | None = None
    nrk_url: str | None = None
    monitor_mode: str | None = None
    season_scheme: str | None = None        # nrk | halfyear
    season_anchor: str | None = None        # 'YYYY-MM-DD:N'  (the season containing that date is number N)
    auto_organize: bool | None = None


@app.patch("/api/series/{sid}")
def patch_series(sid: int, body: SeriesPatch):
    s = _series(sid)
    if body.nrk_url:
        try:
            p = nrk.parse_url(body.nrk_url)
            if p["kind"] == "program":
                info = nrk.program_info(p["program_id"])
                if info["series_slug"]:
                    p = {"kind": "series", "series_id": info["series_slug"]}
            if p["kind"] == "series":
                info = nrk.series_info(p["series_id"])
                db.execute("UPDATE series SET nrk_id=?, nrk_type=?, kind='series', link_tried=1 WHERE id=?",
                           (p["series_id"], info["type"], sid))
            else:
                db.execute("UPDATE series SET nrk_id=?, nrk_type='program', kind='movie', link_tried=1 WHERE id=?",
                           (p["program_id"], sid))
        except Exception as e:
            raise HTTPException(400, str(e))
    if body.monitored is not None:
        if body.monitored and not _series(sid)["nrk_id"]:
            raise HTTPException(400, "Link this folder to an NRK URL first")
        db.execute("UPDATE series SET monitored=? WHERE id=?", (int(body.monitored), sid))
        if body.monitored:
            mf = None
            if body.monitor_mode in (None, "new"):
                import datetime as dt
                mf = dt.date.today().isoformat()
            if not s["monitored"]:
                db.execute("UPDATE series SET monitor_from=?, next_sync=NULL WHERE id=?", (mf, sid))
    if body.auto_translate is not None:
        db.execute("UPDATE series SET auto_translate=? WHERE id=?", (int(body.auto_translate), sid))
    if body.season_scheme is not None:
        if body.season_scheme not in ("nrk", "halfyear"):
            raise HTTPException(400, "unknown season scheme")
        if body.season_scheme == "halfyear":
            anchor = body.season_anchor or s["season_anchor"]
            try:
                import datetime as _dt
                d, n = (anchor or "").split(":")
                _dt.date.fromisoformat(d); int(n)
            except Exception:
                raise HTTPException(400, "Anchor must look like 2025-09-05:53")
            db.execute("UPDATE series SET season_scheme='halfyear', season_anchor=? WHERE id=?", (anchor, sid))
        else:
            db.execute("UPDATE series SET season_scheme='nrk', auto_organize=0 WHERE id=?", (sid,))
        threading.Thread(target=engine.sync_series, args=(sid, True), daemon=True).start()
    if body.auto_organize is not None:
        db.execute("UPDATE series SET auto_organize=? WHERE id=?", (int(body.auto_organize), sid))
    if body.nrk_url:
        threading.Thread(target=engine.sync_series, args=(sid, True), daemon=True).start()
    return _series(sid)


@app.get("/api/series/{sid}")
def series_detail(sid: int):
    s = _series(sid)
    listing = library.cached_episode_files(s)
    files = {f["base"]: f for f in listing}
    eps = db.query("SELECT * FROM episodes WHERE series_id=? ORDER BY air_date DESC, seq DESC", (sid,))
    used = set()
    out = []
    for e in eps:
        f = files.get(e["base_path"]) if e["base_path"] else None
        if f:
            used.add(e["base_path"])
        out.append({
            "prf_id": e["prf_id"], "season": e["season_num"] if e["season_num"] is not None else e["season_id"], "seq": e["seq"],
            "title": e["file_title"] or e["nrk_title"], "nrk_title": e["nrk_title"], "air_date": e["air_date"],
            "availability": e["availability"], "provisional": bool(e["provisional"]),
            "downloaded": bool(f), "base": e["base_path"], "subs": f["subs"] if f else None,
            "size": f["size"] if f else None,
        })
    extra = [{"prf_id": None, "season": f["season_dir"].replace("Season ", ""), "seq": "", "title": f["name"],
              "air_date": None, "availability": "local", "downloaded": True, "base": f["base"],
              "subs": f["subs"], "size": f["size"], "provisional": False}
             for b, f in files.items() if b not in used]
    jobs = db.query("SELECT ref,type,status,progress FROM jobs WHERE series_id=? AND status IN ('queued','running')", (sid,))
    return {"series": s, "episodes": out, "local_only": extra, "jobs": jobs, "langs": languages.describe(),
            "proposals": library.volatile_proposals(s, listing)}


@app.post("/api/series/{sid}/reorganize")
def reorganize_series(sid: int, apply: bool = False):
    s = _series(sid)
    if s["season_scheme"] != "halfyear":
        raise HTTPException(400, "This series uses NRK's own seasons - nothing to reorganize")
    plan = engine.reorganize(sid, apply=apply)
    if apply:
        db.execute("UPDATE series SET auto_organize=1 WHERE id=?", (sid,))
    return plan


@app.post("/api/series/{sid}/jellyfin-files")
def jellyfin_files(sid: int, mode: str = "fill", dry: bool = False):
    """mode=fill: create missing posters/.nfo. mode=repair: also rewrite episode .nfo files (old ones backed up)."""
    s = _series(sid)
    if not s["nrk_id"]:
        raise HTTPException(400, "Link this folder to NRK first")
    if mode not in ("fill", "repair"):
        raise HTTPException(400, "mode must be fill or repair")
    res = artwork.ensure_all(s, mode=mode, dry=dry)
    if mode == "repair":      # also undo the wrong match inside Jellyfin (IDs + web pictures), if its API is set up
        res["jellyfin"] = jellyfin.clean_series(s, dry=dry)
    elif not dry:
        engine.jellyfin_refresh()
    return res


@app.get("/api/jellyfin-files")
def jellyfin_files_overview():
    """What a 'fill' would create across the whole library (nothing is written)."""
    out = []
    for s in db.query("SELECT * FROM series WHERE nrk_id IS NOT NULL ORDER BY title"):
        r = artwork.ensure_all(s, dry=True)
        if r["artwork"] or r["series_nfo"] or r["episode_nfos"]:
            out.append({"id": s["id"], "title": s["title"], **r})
    return out


@app.post("/api/series/{sid}/sync")
def sync_now(sid: int):
    _series(sid)
    threading.Thread(target=engine.sync_series, args=(sid, True), daemon=True).start()
    return {"ok": True}


@app.post("/api/series/{sid}/translate-missing")
def translate_missing(sid: int, langs: str = ""):
    """langs = one language code, a comma-separated list, or "" (all configured languages)."""
    s = _series(sid)
    only = [l for l in langs.split(",") if l in languages.LANGUAGES] or None
    n = 0
    for m in library.missing_translations([s]):
        if only and not any(l in m["missing"] for l in only):
            continue          # that language is already there
        if engine.enqueue("translate", sid, m["base"], f"{s['title']} – {m['name']}", {"langs": only} if only else None):
            n += 1
    return {"queued": n}


@app.post("/api/series/{sid}/download-missing")
def download_missing(sid: int):
    _series(sid)
    n = 0
    for e in db.query("SELECT prf_id FROM episodes WHERE series_id=? AND downloaded=0 AND availability='available'", (sid,)):
        if engine.enqueue_download(e["prf_id"]):
            n += 1
    return {"queued": n}


@app.delete("/api/series/{sid}")
def forget_series(sid: int):
    """Remove from the manager only - never touches files."""
    _series(sid)
    db.execute("DELETE FROM series WHERE id=?", (sid,))
    return {"ok": True}


class Base(BaseModel):
    base: str
    force: bool = False
    langs: list[str] | None = None


@app.post("/api/episode/{prf_id}/download")
def dl_episode(prf_id: str):
    jid = engine.enqueue_download(prf_id)
    return {"queued": bool(jid)}


@app.post("/api/translate")
def translate_one(body: Base):
    if ".." in body.base:
        raise HTTPException(400)
    s = db.one("SELECT id,title FROM series WHERE ? LIKE folder || '/%'", (body.base,))
    only = [l for l in (body.langs or []) if l in languages.LANGUAGES] or None
    jid = engine.enqueue("translate", s["id"] if s else None, body.base,
                         f"{s['title'] if s else ''} – {Path(body.base).name}", {"langs": only} if only else None)
    return {"queued": bool(jid)}


class Fix(BaseModel):
    fixes: list[dict]


@app.post("/api/series/{sid}/fix-names")
def fix_names(sid: int, body: Fix):
    s = _series(sid)
    allowed = {p["from"]: p for p in library.volatile_proposals(s)}
    done = 0
    for f in body.fixes:
        p = allowed.get(f.get("from"))
        if not p:
            continue
        library.rename_base(p["from"], p["to"])
        db.execute("UPDATE episodes SET base_path=?, downloaded=1 WHERE prf_id=?", (p["to"], p["prf_id"]))
        done += 1
    engine.sync_series(sid, True) if done else None
    return {"renamed": done}


# ------------------------------------------------------------------ add
class Url(BaseModel):
    url: str


class AddBody(BaseModel):
    url: str
    monitor_mode: str = "new"      # new | latest | all
    auto_translate: bool = True


@app.post("/api/lookup")
def lookup(body: Url):
    try:
        return engine.preview(body.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except nrk.NotFound:
        raise HTTPException(404, "NRK does not know that URL")
    except Exception as e:
        raise HTTPException(502, f"NRK lookup failed: {e}")


@app.post("/api/add")
def add(body: AddBody):
    try:
        return engine.add(body.url, body.monitor_mode, body.auto_translate)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Could not add: {e}")


# ------------------------------------------------------------------ activity
@app.get("/api/jobs")
def jobs(limit: int = 100):
    return db.query("SELECT * FROM jobs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, id DESC LIMIT ?", (limit,))


@app.post("/api/jobs/{jid}/{action}")
def job_action(jid: int, action: str):
    if action == "retry":
        db.execute("UPDATE jobs SET status='queued', error=NULL, attempts=0 WHERE id=? AND status IN ('failed','cancelled')", (jid,))
    elif action == "cancel":
        db.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND status='queued'", (jid,))
    elif action == "clear":
        db.execute("DELETE FROM jobs WHERE id=? AND status<>'running'", (jid,))
    else:
        raise HTTPException(400)
    return {"ok": True}


@app.post("/api/jobs-clear")
def clear_finished():
    db.execute("DELETE FROM jobs WHERE status IN ('done','cancelled')")
    return {"ok": True}


@app.get("/api/log")
def get_log(limit: int = 150):
    return db.query("SELECT ts,level,msg FROM log ORDER BY id DESC LIMIT ?", (limit,))


_disk: dict = {"t": 0.0, "ok": True, "disks": {}}


def _disks() -> tuple[bool, dict]:
    """Free space per library folder, re-read at most every 30 s (a busy volume answers slowly)."""
    if time.time() - _disk["t"] > 30:
        disks, ok = {}, True
        for name, d in config.LibRoot.dirs().items():
            ok = ok and d.is_dir()
            try:
                du = shutil.disk_usage(d)
                disks[name] = {"free": du.free, "total": du.total}
            except Exception:
                disks[name] = None
        _disk.update(t=time.time(), ok=ok, disks=disks)
    return _disk["ok"], _disk["disks"]


@app.get("/api/status")
def get_status():
    ok, disks = _disks()
    return {
        "version": __version__, "library_ok": ok, "disks": disks, "engine": engine.status,
        "translate": {"model": translate.state["model"], "last_error": translate.state["last_error"],
                      "blocked_until": translate.state["blocked_until"], "key_set": translate.have_key(), "provider": translate.provider(),
                      "enabled": bool(languages.configured())},
        "jobs": {r["status"]: r["n"] for r in db.query("SELECT status, COUNT(*) n FROM jobs GROUP BY status")},
        "now": time.time(),
    }


_missing_cache: dict = {"t": 0.0, "data": None, "busy": False}


@app.get("/api/missing-translations")
def missing():
    """Answered from a cache that is refreshed in the background (cheap: it reads the cached file lists)."""
    c = _missing_cache
    if (c["data"] is None or time.time() - c["t"] > 30) and not c["busy"]:
        def refresh():
            try:
                m = library.missing_translations()
                c["data"], c["t"] = {"total": len(m), "items": m, "langs": languages.describe()}, time.time()
            finally:
                c["busy"] = False
        c["busy"] = True
        threading.Thread(target=refresh, daemon=True).start()
    return c["data"] or {"total": 0, "items": [], "langs": languages.describe()}


# ------------------------------------------------------------------ settings
@app.get("/api/settings")
def get_settings():
    s = config.all_settings()
    for k in ("openrouter_api_key", "anthropic_api_key", "jellyfin_api_key"):
        s[k + "_set"] = bool(s[k])
        s[k] = ""
    s["available_languages"] = languages.LANGUAGES
    s["in_docker"] = config.IN_DOCKER
    return s


@app.put("/api/settings")
def put_settings(body: dict):
    for k in ("openrouter_api_key", "anthropic_api_key", "jellyfin_api_key"):
        if not body.get(k):
            body.pop(k, None)       # blank = keep existing
    if "translate_languages" in body:
        body["translate_languages"] = [l for l in dict.fromkeys(body["translate_languages"] or []) if l in languages.LANGUAGES]
    if body.get("subtitle_style") not in (None, *languages.STYLES):
        raise HTTPException(400, "subtitle_style must be dual or single")
    if "anthropic_model" in body:
        body["anthropic_model"] = (body["anthropic_model"] or "").strip() or config.DEFAULTS["anthropic_model"]
        if not body["anthropic_model"].startswith("claude-"):
            raise HTTPException(400, "Claude model names start with claude- (for example claude-haiku-5-5)")
    old = config.get("ended_interval_days")
    old_tr = (config.get("translate_languages"), config.get("subtitle_style"))
    cfg = config.update(body)
    if cfg["ended_interval_days"] != old:      # apply the new interval to finished series right away
        if cfg["ended_interval_days"]:
            db.execute("UPDATE series SET next_sync=NULL WHERE ongoing=0 AND monitored=1")
        else:
            db.execute("UPDATE series SET next_sync=? WHERE ongoing=0", (engine.NEVER,))
    if (cfg["translate_languages"], cfg["subtitle_style"]) != old_tr:
        library.invalidate()                     # subtitle flags depend on both: re-read the file lists
        _missing_cache["t"] = 0.0
    return {k: v for k, v in cfg.items() if "key" not in k}


# ------------------------------------------------------------------ welcome tour helpers
class FolderCheck(BaseModel):
    path: str
    create: bool = False


@app.post("/api/setup/folder")
def check_folder(body: FolderCheck):
    """Does this folder exist and can the app write to it? With create=true it is made first."""
    p = Path(body.path.strip()).expanduser()
    if not body.path.strip() or not p.is_absolute():
        return {"ok": False, "path": str(p), "error": "Use a full path, e.g. /Users/you/NRK/Shows"}
    if body.create and not p.exists():
        try:
            p.mkdir(parents=True)
        except OSError as e:
            return {"ok": False, "path": str(p), "exists": False, "error": f"Could not create it: {e.strerror}"}
    if not p.exists():
        return {"ok": False, "path": str(p), "exists": False, "error": "This folder does not exist yet"}
    if not p.is_dir():
        return {"ok": False, "path": str(p), "exists": True, "error": "That is a file, not a folder"}
    if not os.access(p, os.W_OK):
        return {"ok": False, "path": str(p), "exists": True, "error": "The app is not allowed to write here"}
    try:
        free = shutil.disk_usage(p).free
    except OSError:
        free = None
    return {"ok": True, "path": str(p), "exists": True, "free": free,
            "items": sum(1 for x in p.iterdir() if x.is_dir() and not x.name.startswith("."))}


class JellyfinCheck(BaseModel):
    url: str
    key: str = ""          # blank = use the saved key


@app.post("/api/setup/jellyfin")
def check_jellyfin(body: JellyfinCheck):
    import requests
    url = body.url.strip().rstrip("/")
    key = body.key.strip() or config.get("jellyfin_api_key")
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "The address must start with http:// or https://"}
    try:
        r = requests.get(url + "/System/Info", headers={"Authorization": f'MediaBrowser Token="{key}"'}, timeout=8)
    except requests.RequestException:
        return {"ok": False, "error": "Could not reach Jellyfin at that address"}
    if r.status_code in (401, 403):
        return {"ok": False, "error": "Jellyfin rejected the API key"}
    if not r.ok:
        return {"ok": False, "error": f"Jellyfin answered with HTTP {r.status_code}"}
    info = r.json()
    return {"ok": True, "name": info.get("ServerName"), "version": info.get("Version")}


@app.get("/api/usage")
def usage():
    return translate.usage_summary()


@app.get("/api/models")
def models(refresh: bool = False):
    try:
        ms = translate.fetch_free_models(force=refresh)
    except Exception as e:
        raise HTTPException(502, f"Could not reach OpenRouter: {e}")
    return {"models": ms, "chosen": translate.candidate_models()[0] if ms else None}


@app.post("/api/models/test")
def test_model():
    try:
        return translate.test_connection()
    except translate.TranslationError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, str(e))


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})




@app.get("/api/search")
def nrk_search(q: str):
    try:
        return [h for h in nrk.search(q) if h["type"] in ("serie", "program")]
    except Exception as e:
        raise HTTPException(502, f"NRK search failed: {e}")

app.mount("/static", StaticFiles(directory=STATIC), name="static")
