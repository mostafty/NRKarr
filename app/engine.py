"""Sync (what exists at NRK vs. on disk), downloads, translation jobs and the scheduler."""
from __future__ import annotations

import datetime as dt
import os
import shutil
import threading
import time
from pathlib import Path

import requests

from . import artwork, config, db, library, media, nrk, translate

_stop = threading.Event()
paused = threading.Event()      # set while files are being reorganised
_sync_lock = threading.Lock()
status = {"syncing": None, "scheduler": "starting", "download": None, "translate": None}


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


NEVER = "9999-12-31T00:00:00"


def _ended_next() -> str:
    """When to look at a finished series again; 0 days in Settings = never."""
    d = config.get("ended_interval_days")
    return NEVER if not d else _later(days=d)


def _later(hours: float = 0, days: float = 0) -> str:
    return (dt.datetime.now() + dt.timedelta(hours=hours, days=days)).isoformat(timespec="seconds")


# ------------------------------------------------------------------ jobs
def enqueue(jtype: str, series_id: int | None, ref: str, label: str, payload: dict | None = None) -> int | None:
    dup = db.one("SELECT id FROM jobs WHERE type=? AND ref=? AND status IN ('queued','running')", (jtype, ref))
    if dup:
        return None
    return db.execute("INSERT INTO jobs(type,series_id,ref,label,payload) VALUES (?,?,?,?,?)",
                      (jtype, series_id, ref, label, __import__("json").dumps(payload) if payload else None))


def _job_update(jid: int, **kw) -> None:
    cols = ", ".join(f"{k}=?" for k in kw)
    db.execute(f"UPDATE jobs SET {cols}, updated_at=CURRENT_TIMESTAMP WHERE id=?", (*kw.values(), jid))
    if kw.get("status") in ("done", "failed"):         # files changed: the series page must show them next time
        row = db.one("SELECT s.folder FROM jobs j JOIN series s ON s.id=j.series_id WHERE j.id=?", (jid,))
        library.invalidate(row["folder"] if row else None)


def enqueue_download(prf_id: str) -> int | None:
    ep = db.one("SELECT e.*, s.title AS stitle FROM episodes e JOIN series s ON s.id=e.series_id WHERE prf_id=?", (prf_id,))
    if not ep or ep["downloaded"]:
        return None
    return enqueue("download", ep["series_id"], prf_id, f"{ep['stitle']} – {ep['file_title'] or ep['nrk_title']}")


# ------------------------------------------------------------------ sync
def _unique_base(base: str, prf_id: str) -> str:
    clash = db.one("SELECT prf_id FROM episodes WHERE base_path=? AND prf_id<>?", (base, prf_id))
    return f"{base} [{prf_id}]" if clash else base


def sync_series(series_id: int, full: bool = False) -> dict:
    s = db.one("SELECT * FROM series WHERE id=?", (series_id,))
    if not s or not s["nrk_id"]:
        return {"error": "not linked to NRK"}
    with _sync_lock:
        status["syncing"] = s["title"]
        try:
            if s["kind"] == "movie":
                res = _sync_movie(s)
            elif s["season_scheme"] == "halfyear" and s["season_anchor"]:
                res = _sync_numbered(s, full)
            else:
                res = _sync_tv(s, full)
                res["fixed_names"] = _auto_fix_volatile(db.one("SELECT * FROM series WHERE id=?", (series_id,)))
            library.write_index(s)
            try:                                   # posters + .nfo for Jellyfin (only creates what is missing)
                res["jellyfin_files"] = artwork.ensure_all(db.one("SELECT * FROM series WHERE id=?", (series_id,)))
            except Exception as ex:
                db.log("warn", f"artwork/nfo for {s['title']}: {ex}")
            db.execute("UPDATE series SET last_error=NULL WHERE id=?", (series_id,))
            return res
        except Exception as e:
            db.log("error", f"sync {s['title']}: {e}")
            db.execute("UPDATE series SET last_error=?, next_sync=? WHERE id=?", (str(e)[:300], _later(hours=1), series_id))
            return {"error": str(e)}
        finally:
            status["syncing"] = None


def _sync_movie(s: dict) -> dict:
    info = nrk.program_info(s["nrk_id"])
    title = nrk.valid_filename(info["title"])
    base = f"{s['folder']}/{title} ({info['year']})"
    exists = any(library.media_files(library.root() / s["folder"]))
    found = next(iter(library.media_files(library.root() / s["folder"])), None)
    if found:
        base = library.rel(found.with_suffix(""))
    db.execute(
        """INSERT INTO episodes(prf_id,series_id,season_id,seq,nrk_title,file_title,description,availability,base_path,downloaded)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(prf_id) DO UPDATE SET nrk_title=excluded.nrk_title, description=excluded.description,
             base_path=excluded.base_path, downloaded=excluded.downloaded, updated_at=CURRENT_TIMESTAMP""",
        (s["nrk_id"], s["id"], "", "", info["title"], title, info["description"], "available", base, int(exists)),
    )
    db.execute("UPDATE series SET last_sync=?, next_sync=?, ongoing=0 WHERE id=?", (now_iso(), _ended_next(), s["id"]))
    queued = 0
    if not exists and s["monitored"]:
        queued = int(bool(enqueue_download(s["nrk_id"])))
    return {"queued": queued}


def _sync_tv(s: dict, full: bool) -> dict:
    info = nrk.series_info(s["nrk_id"])
    nrk_type = info["type"]
    prefix = s["file_prefix"] or nrk.valid_filename(info["title"])
    db.execute("UPDATE series SET nrk_type=?, file_prefix=? WHERE id=?", (nrk_type, prefix, s["id"]))
    first = db.one("SELECT COUNT(*) AS n FROM episodes WHERE series_id=?", (s["id"],))["n"] == 0
    seasons = info["seasons"] if (full or first) else info["seasons"][-2:]
    queued = renamed = 0
    coming = False
    newest: dt.date | None = None
    today = dt.date.today()
    for season in seasons:
        sid = season["id"]
        eps = nrk.season_episodes(s["nrk_id"], sid, nrk_type)
        sdir = nrk.season_dirname(nrk_type, sid)
        index = library.season_index(s["folder"], sdir)
        for ep in eps:
            row = db.one("SELECT * FROM episodes WHERE prf_id=?", (ep["prf_id"],))
            seq = row["seq"] if (row and row["seq"]) else nrk.seq_string(nrk_type, sid, ep["n"])
            title, provisional = nrk.stable_title(ep["title"], ep["air_date"])
            titles = [title] if provisional else [title, nrk.valid_filename(ep["title"])]
            base = None
            downloaded = 0
            # 1) what we recorded earlier
            if row and row["base_path"] and (library.root() / f"{row['base_path']}.m4v").exists():
                base, downloaded = row["base_path"], 1
                # NRK replaced a temporary title -> give the file its final name
                if row["provisional"] and not provisional and title != row["file_title"]:
                    new_base = f"{s['folder']}/{sdir}/{prefix} - {seq} - {title}"
                    if new_base != base and not (library.root() / f"{new_base}.m4v").exists():
                        try:
                            library.rename_base(base, new_base)
                            db.log("info", f"renamed '{base}' -> '{new_base}'")
                            base, renamed = new_base, renamed + 1
                        except Exception as e:
                            db.log("warn", f"rename failed: {e}")
                    row["provisional"] = 0
                    row["file_title"] = title if base == new_base else row["file_title"]
            # 2) a file that was already in the library (downloaded before this tool existed)
            if not downloaded:
                found = library.find_existing(index, nrk_type, prefix, seq, titles)
                if found:
                    base, downloaded = library.rel(found.with_suffix("")), 1
            if not base:
                base = _unique_base(f"{s['folder']}/{sdir}/{prefix} - {seq} - {title}", ep["prf_id"])
            file_title = (row["file_title"] if (row and downloaded and not provisional) else title)
            prov_flag = 1 if (provisional and (not row or row["provisional"] or not downloaded)) else 0
            if row and downloaded and row["provisional"] and provisional:
                prov_flag = 1
            db.execute(
                """INSERT INTO episodes(prf_id,series_id,season_id,seq,nrk_title,file_title,provisional,description,
                                        air_date,availability,duration,base_path,downloaded)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(prf_id) DO UPDATE SET nrk_title=excluded.nrk_title, file_title=excluded.file_title,
                     provisional=excluded.provisional, description=excluded.description, air_date=excluded.air_date,
                     availability=excluded.availability, duration=excluded.duration, base_path=excluded.base_path,
                     downloaded=excluded.downloaded, updated_at=CURRENT_TIMESTAMP""",
                (ep["prf_id"], s["id"], sid, seq, ep["title"], file_title, prov_flag, ep["description"],
                 ep["air_date"].isoformat() if ep["air_date"] else None, ep["availability"], ep["duration"], base, downloaded),
            )
            if ep["availability"] == "coming":
                coming = True
            if ep["air_date"] and ep["availability"] == "available" and (newest is None or ep["air_date"] > newest):
                newest = ep["air_date"]
            wanted = (
                s["monitored"] and not downloaded and ep["availability"] == "available"
                and (not s["monitor_from"] or (ep["air_date"] and ep["air_date"].isoformat() >= s["monitor_from"]))
            )
            if wanted:
                already = db.one("SELECT id FROM jobs WHERE type='download' AND ref=? AND status IN ('queued','running','done','failed')",
                                 (ep["prf_id"],))
                if not already and enqueue_download(ep["prf_id"]):
                    queued += 1
    ongoing = coming or (newest is not None and (today - newest).days <= 120)
    db.execute("UPDATE series SET last_sync=?, next_sync=?, ongoing=? WHERE id=?",
               (now_iso(), _later(hours=config.get("sync_interval_hours")) if ongoing
                else _ended_next(), int(ongoing), s["id"]))
    return {"queued": queued, "renamed": renamed, "ongoing": ongoing}



# ------------------------------------------------------------------ renaming without asking
def _auto_fix_volatile(s: dict) -> int:
    """Files saved under a temporary NRK title ('Fredag') get their stable name automatically."""
    n = 0
    for p in library.volatile_proposals(s):
        try:
            library.rename_base(p["from"], p["to"])
            db.execute("UPDATE episodes SET base_path=?, downloaded=1 WHERE prf_id=?", (p["to"], p["prf_id"]))
            db.log("info", f"renamed (temporary title) {Path(p['from']).name} -> {Path(p['to']).name}")
            n += 1
        except Exception as e:
            db.log("warn", f"auto-rename failed {p['from']}: {e}")
    if n:
        jellyfin_refresh()
    return n


# ------------------------------------------------------------------ numbered seasons (TVDB-style)
def target_base(s: dict, e: dict) -> str:
    return (f"{s['folder']}/Season {e['season_num']}/"
            f"{s['file_prefix']} - s{e['season_num']:02d}e{e['ep_num']:02d} - {e['file_title']}")


def _sync_numbered(s: dict, full: bool) -> dict:
    info = nrk.series_info(s["nrk_id"])
    prefix = s["file_prefix"] or nrk.valid_filename(info["title"])
    s["file_prefix"] = prefix
    db.execute("UPDATE series SET nrk_type=?, file_prefix=? WHERE id=?", (info["type"], prefix, s["id"]))
    rows = {r["prf_id"]: r for r in db.query("SELECT * FROM episodes WHERE series_id=?", (s["id"],))}
    need_all = full or not rows or any(r["ep_num"] is None for r in rows.values())
    seasons = info["seasons"] if need_all else info["seasons"][-2:]
    fetched = []
    for season in seasons:
        for ep in nrk.season_episodes(s["nrk_id"], season["id"], info["type"]):
            fetched.append((ep, season["id"]))

    # numbers are assigned once and never change, so a new episode can never renumber old files
    numbering = {k: (r["season_num"], r["ep_num"]) for k, r in rows.items() if r["ep_num"] is not None}
    max_ep: dict[int, int] = {}
    for sn, en in numbering.values():
        max_ep[sn] = max(max_ep.get(sn, 0), en)
    for ep, nsid in sorted(fetched, key=lambda x: (x[0]["air_date"] or dt.date.max, x[0]["prf_id"])):
        if ep["prf_id"] in numbering or not ep["air_date"]:
            continue
        sn = nrk.halfyear_number(ep["air_date"], nsid, s["season_anchor"])
        max_ep[sn] = max_ep.get(sn, 0) + 1
        numbering[ep["prf_id"]] = (sn, max_ep[sn])

    root = library.root()
    queued = 0
    coming, newest = False, None
    for ep, nsid in fetched:
        if ep["prf_id"] not in numbering:
            continue
        sn, en = numbering[ep["prf_id"]]
        row = rows.get(ep["prf_id"])
        title = nrk.valid_filename(nrk.date_title(ep["air_date"]))      # the air date never changes
        seq = f"s{sn:02d}e{en:02d}"
        target = f"{s['folder']}/Season {sn}/{prefix} - {seq} - {title}"
        base, downloaded = target, 0
        if row and row["base_path"] and (root / f"{row['base_path']}.m4v").exists():
            base, downloaded = row["base_path"], 1
        else:
            idx = library.season_index(s["folder"], f"Season {sn}")
            found = library.find_existing(idx, "sequential", prefix, seq, [])
            if found:
                base, downloaded = library.rel(found.with_suffix("")), 1
        db.execute(
            """INSERT INTO episodes(prf_id,series_id,season_id,season_num,ep_num,seq,nrk_title,file_title,provisional,
                                    description,air_date,availability,duration,base_path,downloaded)
               VALUES (?,?,?,?,?,?,?,?,0,?,?,?,?,?,?)
               ON CONFLICT(prf_id) DO UPDATE SET season_id=excluded.season_id, season_num=excluded.season_num,
                 ep_num=excluded.ep_num, seq=excluded.seq, nrk_title=excluded.nrk_title, file_title=excluded.file_title,
                 provisional=0, description=excluded.description, air_date=excluded.air_date,
                 availability=excluded.availability, duration=excluded.duration, base_path=excluded.base_path,
                 downloaded=excluded.downloaded, updated_at=CURRENT_TIMESTAMP""",
            (ep["prf_id"], s["id"], str(sn), sn, en, seq, ep["title"], title, ep["description"],
             ep["air_date"].isoformat(), ep["availability"], ep["duration"], base, downloaded))
        if ep["availability"] == "coming":
            coming = True
        if ep["availability"] == "available" and (newest is None or ep["air_date"] > newest):
            newest = ep["air_date"]

    # files we already own under the old date-based names count as "have" - never download them again
    eps = db.query("SELECT * FROM episodes WHERE series_id=?", (s["id"],))
    legacy = library.identify_legacy(s, eps)
    by_prf = {e["prf_id"]: e for e in eps}
    for base, (prf, how) in legacy.items():
        e = by_prf.get(prf)
        if e and not e["downloaded"]:
            db.execute("UPDATE episodes SET base_path=?, downloaded=1 WHERE prf_id=?", (base, prf))
            e["downloaded"], e["base_path"] = 1, base

    organized = {}
    if s["auto_organize"]:
        organized = reorganize(s["id"], apply=True)

    for e in db.query("SELECT * FROM episodes WHERE series_id=? AND downloaded=0 AND availability='available'", (s["id"],)):
        ok_date = not s["monitor_from"] or (e["air_date"] and e["air_date"] >= s["monitor_from"])
        if s["monitored"] and ok_date:
            already = db.one("SELECT id FROM jobs WHERE type='download' AND ref=? AND status IN ('queued','running','done','failed')",
                             (e["prf_id"],))
            if not already and enqueue_download(e["prf_id"]):
                queued += 1
    ongoing = coming or (newest is not None and (dt.date.today() - newest).days <= 120)
    db.execute("UPDATE series SET last_sync=?, next_sync=?, ongoing=? WHERE id=?",
               (now_iso(), _later(hours=config.get("sync_interval_hours")) if ongoing
                else _ended_next(), int(ongoing), s["id"]))
    return {"queued": queued, "ongoing": ongoing, "organized": organized.get("summary")}


def _same_prf_files(files: dict[str, dict], bases: list[str]) -> tuple[str, list[str]]:
    """Of several files for the same episode keep the one with the most subtitles, then the biggest."""
    def score(b):
        f = files[b]
        return (sum(f["subs"].values()), f["size"], f["mtime"])
    ordered = sorted(bases, key=score, reverse=True)
    return ordered[0], ordered[1:]


def reorganize(sid: int, apply: bool = False) -> dict:
    """Public entry: when applying, hold the download/translate workers and let running jobs finish first."""
    if not apply:
        return _reorganize(sid, False)
    paused.set()
    try:
        deadline = time.time() + 900
        while db.one("SELECT id FROM jobs WHERE status='running' AND series_id=?", (sid,)) and time.time() < deadline:
            time.sleep(3)
        return _reorganize(sid, True)
    finally:
        paused.clear()


def _reorganize(sid: int, apply: bool = False) -> dict:
    """Bring a numbered series into one consistent layout:  Season N/Name - sNNeMM - <date>.*
    - identifies every file by NRK episode (never guesses when ambiguous)
    - merges duplicates (the copy with more subtitles wins; the other goes to .duplicates, never deleted)
    - rewrites the season/episode numbers inside Jellyfin's .nfo files
    Nothing is touched unless apply=True."""
    s = db.one("SELECT * FROM series WHERE id=?", (sid,))
    eps = db.query("SELECT * FROM episodes WHERE series_id=? AND ep_num IS NOT NULL", (sid,))
    by_prf = {e["prf_id"]: e for e in eps}
    files = {f["base"]: f for f in library.episode_files(s)}
    known = {library.nfc(e["base_path"]): e["prf_id"] for e in eps if e["downloaded"] and e["base_path"]}
    legacy = library.identify_legacy(s, eps)

    groups: dict[str, list[str]] = {}
    how: dict[str, str] = {}
    unresolved = []
    for base in files:
        prf = known.get(library.nfc(base))
        if prf:
            how[base] = "recorded"
        elif base in legacy:
            prf, how[base] = legacy[base]
        if prf and prf in by_prf:
            groups.setdefault(prf, []).append(base)
        else:
            unresolved.append(base)

    if unresolved:      # same subtitle text as an identified copy -> it is another copy of that episode
        fps = {}
        for prf, bases in groups.items():
            for b in bases:
                fp = library.fingerprint(b)
                if fp:
                    fps.setdefault(fp, prf)
        still = []
        for b in unresolved:
            fp = library.fingerprint(b)
            if fp and fp in fps:
                groups[fps[fp]].append(b)
                how[b] = "same subtitle text as another copy"
            else:
                still.append(b)
        unresolved = still

    plan = {"moves": [], "duplicates": [], "unresolved": [], "orphans": [], "nfo_fixes": 0}
    taken_targets = {}
    for prf, bases in groups.items():
        e = by_prf[prf]
        tgt = target_base(s, e)
        primary, dups = _same_prf_files(files, bases)
        if library.nfc(tgt) in {library.nfc(b) for b in bases}:
            primary = next(b for b in bases if library.nfc(b) == library.nfc(tgt))
            dups = [b for b in bases if b != primary]
        for d in dups:
            plan["duplicates"].append({"keep": primary, "quarantine": d, "same_size": files[d]["size"] == files[primary]["size"],
                                       "size": files[d]["size"]})
        if library.nfc(primary) != library.nfc(tgt):
            if tgt in files and tgt not in bases:
                plan["unresolved"].append({"file": primary, "why": f"target already used by another episode: {Path(tgt).name}"})
                continue
            plan["moves"].append({"from": primary, "to": tgt, "prf": prf, "how": how.get(primary, "")})
        taken_targets[prf] = (primary, tgt)
    for b in unresolved:
        plan["unresolved"].append({"file": b, "why": "could not match it to a single NRK episode"})
    plan["orphans"] = library.orphan_bases(s)
    plan["summary"] = {"episodes_known": len(groups), "to_rename": len(plan["moves"]),
                       "duplicates": len(plan["duplicates"]), "unresolved": len(plan["unresolved"]),
                       "orphans": len(plan["orphans"])}
    if not apply:
        return plan

    root = library.root()
    for d in plan["duplicates"]:
        library.quarantine(d["quarantine"], s["folder"], "duplicates")
        keep = next((m for m in plan["moves"] if m["from"] == d["keep"]), None)
        db.execute("UPDATE jobs SET ref=? WHERE type='translate' AND status='queued' AND ref=?",
                   ((keep["to"] if keep else d["keep"]), d["quarantine"]))
    for m in plan["moves"]:
        try:
            library.rename_base(m["from"], m["to"])
            db.execute("UPDATE episodes SET base_path=?, downloaded=1 WHERE prf_id=?", (m["to"], m["prf"]))
            db.execute("UPDATE jobs SET ref=? WHERE type='translate' AND status='queued' AND ref=?", (m["to"], m["from"]))
            library.normalize_subtitle_name(m["to"])
        except Exception as ex:
            db.log("error", f"reorganize {m['from']}: {ex}")
            plan["unresolved"].append({"file": m["from"], "why": str(ex)})
    for prf, e in by_prf.items():
        row = db.one("SELECT base_path, downloaded FROM episodes WHERE prf_id=?", (prf,))
        if row and row["downloaded"] and (root / f"{row['base_path']}.nfo").exists():
            if library.fix_nfo(row["base_path"], e["season_num"], e["ep_num"], e["file_title"], e["air_date"]):
                plan["nfo_fixes"] += 1
    for o in plan["orphans"]:
        library.quarantine(o, s["folder"], "orphans")
    for d in sorted((root / s["folder"]).glob("Season*")):          # tidy: remove season folders that are now empty
        if d.is_dir() and all(f.name == ".DS_Store" for f in d.iterdir()):
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
    library.write_index(s)
    db.log("info", f"reorganized '{s['title']}': {plan['summary']} nfo fixed: {plan['nfo_fixes']}")
    jellyfin_refresh()
    return plan


# ------------------------------------------------------------------ download job
def _folder_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


def _fmt(n: float) -> str:
    return f"{n / 1e6:.0f} MB" if n < 1e9 else f"{n / 1e9:.2f} GB"


def run_download(job: dict) -> None:
    from nrkdownload.nrk_tv import NotPlayableError, TVProgram, TVSeries, download_image_url, download_video

    ep = db.one("SELECT * FROM episodes WHERE prf_id=?", (job["ref"],))
    s = db.one("SELECT * FROM series WHERE id=?", (ep["series_id"],))
    root = library.root()
    stage = Path(config.get("staging_dir")) / ep["prf_id"]
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    try:
        try:
            program = TVProgram.from_program_id(ep["prf_id"])
        except NotPlayableError as e:
            raise RuntimeError(f"not playable right now ({e}) - maybe geo-blocked or not published yet")
        stop = threading.Event()

        def watch():  # live size in the Activity page
            while not stop.wait(3):
                _job_update(job["id"], progress=f"downloading… {_fmt(_folder_size(stage))}")
        threading.Thread(target=watch, daemon=True).start()
        try:
            if s["kind"] == "movie":
                program.download_as_program(stage / library.leaf(s["folder"]))
                dest_dir = root / s["folder"]
                src_dir = stage / library.leaf(s["folder"])
                base = f"{s['folder']}/{program.title} ({program.prod_year})"
            else:
                name = Path(ep["base_path"]).name
                download_image_url(program.image_url, stage / f"{name}.jpg")
                download_video(program, stage / name)
                src_dir = stage
                dest_dir = (root / ep["base_path"]).parent
                base = ep["base_path"]
        finally:
            stop.set()
        if not any(f.suffix == ".m4v" for f in src_dir.iterdir()):
            raise RuntimeError("download finished without a video file")
        dest_dir.mkdir(parents=True, exist_ok=True)
        for f in src_dir.iterdir():
            target = dest_dir / f.name
            if f.name in ("poster.jpg",) and target.exists():
                continue
            shutil.move(str(f), str(target))
        # series artwork once
        if s["kind"] == "series" and not (root / s["folder"] / "poster.jpg").exists() and s["nrk_id"]:
            try:
                ts = TVSeries.from_series_id(s["nrk_id"])
                d = root / s["folder"]
                download_image_url(ts.poster_url, d / "poster.jpg")
                download_image_url(ts.backdrop_url, d / "backdrop.jpg")
                download_image_url(ts.image_url, d / "banner.jpg")
            except Exception as e:
                db.log("warn", f"artwork: {e}")
        db.execute("UPDATE episodes SET downloaded=1, base_path=? WHERE prf_id=?", (base, ep["prf_id"]))
        library.write_index(s)
        try:        # series info + posters + this episode's info, before Jellyfin gets a chance to scan the new folder
            artwork.ensure_all(db.one("SELECT * FROM series WHERE id=?", (s["id"],)))
        except Exception as ex:
            db.log("warn", f"jellyfin files: {ex}")
        _job_update(job["id"], status="done", progress=_fmt(sum(f.stat().st_size for f in dest_dir.glob(Path(base).name + '*'))), error=None)
        db.log("info", f"downloaded {base}")
        if (root / f"{base}.no.srt").exists() and s["auto_translate"] and config.get("auto_translate_new") \
                and translate.have_key():
            enqueue("translate", s["id"], base, f"{s['title']} – {Path(base).name}")
        jellyfin_refresh()
    finally:
        shutil.rmtree(stage, ignore_errors=True)


_jf_lock = threading.Lock()
_jf_timer: threading.Timer | None = None
_jf_first = 0.0


def _jellyfin_scan() -> None:
    global _jf_timer, _jf_first
    with _jf_lock:
        _jf_timer, _jf_first = None, 0.0
    url, key = config.get("jellyfin_url"), config.get("jellyfin_api_key")
    try:
        requests.post(url.rstrip("/") + "/Library/Refresh", headers={"Authorization": f'MediaBrowser Token="{key}"'}, timeout=15)
    except Exception as e:
        db.log("warn", f"jellyfin refresh failed: {e}")


def jellyfin_refresh() -> None:
    """Ask Jellyfin to rescan - but batched: one scan 2 minutes after the last change (at most 15 minutes after the
    first), so a long download queue does not trigger hundreds of library scans."""
    global _jf_timer, _jf_first
    if not (config.get("jellyfin_url") and config.get("jellyfin_api_key")):
        return
    with _jf_lock:
        now = time.time()
        _jf_first = _jf_first or now
        if _jf_timer:
            _jf_timer.cancel()
        delay = 0.5 if now - _jf_first > 900 else 120
        _jf_timer = threading.Timer(delay, _jellyfin_scan)
        _jf_timer.daemon = True
        _jf_timer.start()


# ------------------------------------------------------------------ translate job
def run_translate(job: dict) -> None:
    def cb(msg: str):
        _job_update(job["id"], progress=msg)
    try:
        only = __import__("json").loads(job.get("payload") or "{}").get("langs")
        written = translate.translate_file(job["ref"], progress=cb, only=only)
        _job_update(job["id"], status="done", progress=("wrote " + ", ".join(written)) if written else "already translated", error=None)
        if written:
            db.log("info", f"translated {job['ref']} -> {written}")
            jellyfin_refresh()
    except translate.Blocked as b:
        until = dt.datetime.fromtimestamp(b.until).strftime("%a %H:%M")
        _job_update(job["id"], status="queued", progress=f"paused – free quota used, resumes {until}")
        db.log("warn", f"translation paused until {until}: {b}")
    except translate.FatalConfig as e:
        _job_update(job["id"], status="failed", error=str(e))
        translate.state["blocked_until"] = time.time() + 120   # avoid hammering with identical failures
    except translate.TranslationError as e:
        _job_update(job["id"], status="failed", error=str(e))


# ------------------------------------------------------------------ workers / scheduler
def _claim(jtype: str) -> dict | None:
    job = db.one("SELECT * FROM jobs WHERE type=? AND status='queued' ORDER BY id LIMIT 1", (jtype,))
    if job:
        db.execute("UPDATE jobs SET status='running', attempts=attempts+1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (job["id"],))
    return job


def _worker(jtype: str, handler) -> None:
    while not _stop.is_set():
        if jtype == "translate" and translate.state["blocked_until"] > time.time():
            _stop.wait(30)
            continue
        if paused.is_set():
            _stop.wait(2)
            continue
        job = _claim(jtype)
        if not job:
            _stop.wait(3)
            continue
        status[jtype] = job["label"]
        try:
            handler(job)
        except Exception as e:
            db.log("error", f"{jtype} job {job['id']} ({job['label']}): {e}")
            _job_update(job["id"], status="failed", error=str(e)[:500])
        finally:
            status[jtype] = None


def _scheduler() -> None:
    try:
        library.scan_library()
        for s in db.query("SELECT * FROM series WHERE nrk_id IS NULL AND link_tried=0"):
            library.auto_link(s)
            _stop.wait(1)
    except Exception as e:
        db.log("error", f"startup scan: {e}")
    status["scheduler"] = "running"
    last_art = 0.0
    while not _stop.is_set():
        try:
            if time.time() - last_art > 3600:     # artwork catch-up: only fills what Jellyfin still lacks
                last_art = time.time()
                for srow in db.query("SELECT * FROM series WHERE nrk_id IS NOT NULL"):
                    artwork.ensure_artwork(srow)
            # first read-only sync for linked folders so the library shows real episode counts
            for r in db.query("SELECT id FROM series WHERE nrk_id IS NOT NULL AND last_sync IS NULL AND monitored=0"):
                sync_series(r["id"], full=True)
            due = db.query("SELECT id FROM series WHERE monitored=1 AND nrk_id IS NOT NULL AND (next_sync IS NULL OR next_sync<=?)",
                           (now_iso(),))
            for r in due:
                sync_series(r["id"])
            # retry failed downloads (max 3 attempts, 1 h apart)
            db.execute("""UPDATE jobs SET status='queued' WHERE type='download' AND status='failed' AND attempts<3
                          AND updated_at < datetime('now','-1 hour')""")
        except Exception as e:
            db.log("error", f"scheduler: {e}")
        _stop.wait(60)


def start() -> None:
    os.environ["PATH"] = "/usr/local/bin:/opt/homebrew/bin:" + os.environ.get("PATH", "")   # Homebrew's ffmpeg on macOS
    db.init()
    db.execute("UPDATE jobs SET status='queued' WHERE status='running'")        # crash recovery
    shutil.rmtree(config.get("staging_dir"), ignore_errors=True)
    Path(config.get("staging_dir")).mkdir(parents=True, exist_ok=True)
    for name, fn in (("download", lambda: _worker("download", run_download)),
                     ("translate", lambda: _worker("translate", run_translate)),
                     ("scheduler", _scheduler)):
        threading.Thread(target=fn, name=name, daemon=True).start()


def stop() -> None:
    _stop.set()


# ------------------------------------------------------------------ adding
def preview(url: str) -> dict:
    p = nrk.parse_url(url)
    if p["kind"] == "program":
        info = nrk.program_info(p["program_id"])
        if info["series_slug"]:
            p = {"kind": "series", "series_id": info["series_slug"], "season_id": None, "program_id": p["program_id"]}
        else:
            ex = db.one("SELECT id FROM series WHERE nrk_id=?", (p["program_id"],))
            return {"kind": "movie", "title": info["title"], "year": info["year"], "description": info["description"],
                    "image": info["image"], "in_library": ex["id"] if ex else None, "parsed": p}
    info = nrk.series_info(p["series_id"])
    ex = db.one("SELECT id FROM series WHERE nrk_id=?", (p["series_id"],)) or \
        db.one("SELECT id FROM series WHERE folder=?", (library.folder_for("series", nrk.valid_filename(info["title"])),))
    return {"kind": "series", "title": info["title"], "type": info["type"], "description": info["description"],
            "image": info["poster"] or info["image"], "seasons": [s["title"] for s in info["seasons"]],
            "in_library": ex["id"] if ex else None, "parsed": p}


def add(url: str, monitor_mode: str = "new", auto_translate: bool = True) -> dict:
    p = nrk.parse_url(url)
    ep_hint = p.get("program_id")
    if p["kind"] == "program":
        info = nrk.program_info(p["program_id"])
        if info["series_slug"]:
            p = {"kind": "series", "series_id": info["series_slug"], "season_id": None, "program_id": p["program_id"]}
            ep_hint = p["program_id"]
        else:
            folder = library.folder_for("movie", nrk.valid_filename(info["title"]))
            row = db.one("SELECT * FROM series WHERE folder=? OR nrk_id=?", (folder, p["program_id"]))
            if row:
                db.execute("UPDATE series SET nrk_id=?, nrk_type='program', kind='movie', monitored=1, auto_translate=? WHERE id=?",
                           (p["program_id"], int(auto_translate), row["id"]))
                sid = row["id"]
            else:
                sid = db.execute("INSERT INTO series(folder,title,kind,nrk_id,nrk_type,monitored,auto_translate) VALUES (?,?,?,?,?,1,?)",
                                 (folder, info["title"], "movie", p["program_id"], "program", int(auto_translate)))
            threading.Thread(target=sync_series, args=(sid, True), daemon=True).start()
            return {"id": sid, "kind": "movie"}
    info = nrk.series_info(p["series_id"])
    name = nrk.valid_filename(info["title"])
    folder = library.folder_for("series", name)
    row = db.one("SELECT * FROM series WHERE nrk_id=? OR folder=?", (p["series_id"], folder))
    monitor_from = None
    if monitor_mode == "new":
        monitor_from = dt.date.today().isoformat()
    elif monitor_mode == "latest" and info["seasons"]:
        eps = nrk.season_episodes(p["series_id"], info["seasons"][-1]["id"], info["type"])
        dates = [e["air_date"] for e in eps if e["air_date"]]
        monitor_from = min(dates).isoformat() if dates else dt.date.today().isoformat()
    if row:
        sid = row["id"]
        db.execute("UPDATE series SET nrk_id=?, nrk_type=?, monitored=1, auto_translate=?, monitor_from=?, kind='series' WHERE id=?",
                   (p["series_id"], info["type"], int(auto_translate), monitor_from, sid))
    else:
        sid = db.execute("INSERT INTO series(folder,title,kind,nrk_id,nrk_type,file_prefix,monitored,auto_translate,monitor_from) VALUES (?,?,?,?,?,?,1,?,?)",
                         (folder, info["title"], "series", p["series_id"], info["type"], name, int(auto_translate), monitor_from))

    def work():
        sync_series(sid, full=True)
        if ep_hint:
            enqueue_download(ep_hint)
    threading.Thread(target=work, daemon=True).start()
    return {"id": sid, "kind": "series"}
