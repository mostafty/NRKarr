"""Filesystem side: scan the library, detect what is already on disk, fix volatile names."""
from __future__ import annotations

import datetime as dt
import json as _json
import os
import re as _re
import threading
import time
import unicodedata as _ud
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, db, languages, nrk

MEDIA_EXT = {".m4v", ".mp4", ".mkv", ".avi", ".mov"}


def sub_suffixes() -> dict[str, str]:
    """Norwegian original + every configured translation, in the current subtitle style."""
    return {"no": ".no.srt", **{l: languages.suffix(l) for l in languages.configured()}}


def root() -> Path:
    return config.library_root()


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# ------------------------------------------------------------ scanning
def _visible_dirs(p: Path) -> list[Path]:
    try:
        return sorted(x for x in p.iterdir() if x.is_dir() and not x.name.startswith("."))
    except FileNotFoundError:
        return []


def media_files(folder: Path) -> list[Path]:
    out = []
    for dp, dn, fn in os.walk(folder):
        dn[:] = [d for d in dn if not d.startswith(".")]
        for f in fn:
            if not f.startswith(".") and Path(f).suffix.lower() in MEDIA_EXT:
                out.append(Path(dp) / f)
    return sorted(out)


def infer_prefix(folder: Path) -> str | None:
    for f in media_files(folder):
        parts = f.stem.split(" - ")
        if len(parts) >= 2:
            return parts[0]
    return None


SHOWS_DIR, MOVIES_DIR = "Shows", "Movies"


def folder_for(kind: str, name: str) -> str:
    """Library-relative folder of a series/movie: Shows/<name> or Movies/<name>."""
    return f"{MOVIES_DIR if kind == 'movie' else SHOWS_DIR}/{name}"


def leaf(folder: str) -> str:
    return folder.rsplit("/", 1)[-1]


def scan_library() -> dict:
    """Create/refresh a DB row for every folder in Shows/ and Movies/ of the library root."""
    added = total = 0
    for sub, kind in ((SHOWS_DIR, "series"), (MOVIES_DIR, "movie")):
        for d in _visible_dirs(root() / sub):
            total += 1
            folder = f"{sub}/{d.name}"
            if db.one("SELECT id FROM series WHERE folder=?", (folder,)):
                continue
            db.execute(
                "INSERT INTO series(folder,title,kind,file_prefix) VALUES (?,?,?,?)",
                (folder, d.name, kind, infer_prefix(d) if kind == "series" else None),
            )
            added += 1
    return {"added": added, "total": total}


def auto_link(series: dict) -> bool:
    """Try to find the NRK id of a library folder by title search (exact normalised match only)."""
    want = nrk.norm(series["title"])
    try:
        hits = nrk.search(series["title"])
    except Exception as e:
        db.log("warn", f"search failed for {series['title']}: {e}")
        return False  # try again later
    wanted_type = "serie" if series["kind"] == "series" else "program"
    for h in hits:
        if h["type"] == wanted_type and nrk.norm(h["title"] or "") == want:
            nrk_type = "program"
            if wanted_type == "serie":
                try:
                    nrk_type = nrk.series_info(h["id"])["type"]
                except Exception:
                    return False
            db.execute("UPDATE series SET nrk_id=?, nrk_type=?, link_tried=1 WHERE id=?",
                       (h["id"], nrk_type, series["id"]))
            db.log("info", f"linked '{series['title']}' -> NRK {h['id']}")
            return True
    db.execute("UPDATE series SET link_tried=1 WHERE id=?", (series["id"],))
    return False


# ------------------------------------------------------------ existing files
def sub_flags(base: Path) -> dict:
    return {k: Path(str(base) + s).exists() for k, s in sub_suffixes().items()}


def season_index(series_folder: str, season_dir: str) -> dict[str, Path]:
    """{file stem: path} for media files of one season folder."""
    d = root() / series_folder / season_dir
    if not d.is_dir():
        return {}
    return {f.stem: f for f in d.iterdir() if f.suffix.lower() in MEDIA_EXT and not f.name.startswith(".")}


def find_existing(index: dict[str, Path], nrk_type: str, prefix: str, seq: str, titles: list[str]) -> Path | None:
    if nrk_type == "sequential":
        head = f"{prefix} - {seq}"
        for stem, p in index.items():
            if stem == head or stem.startswith(head + " - "):
                return p
        return None
    for t in titles:
        p = index.get(f"{prefix} - {seq} - {t}")
        if p:
            return p
    return None


def rel(p: Path) -> str:
    return str(root().relative_to(p))


def _walk_media(folder: Path):
    """Yield (path, DirEntry, names-in-that-directory) for every media file. One directory listing per folder."""
    stack = [folder]
    while stack:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        names = {e.name.lower() for e in entries}       # subtitle names are matched ignoring case (".NO.srt" counts)
        for e in entries:
            if e.name.startswith("."):
                continue
            if e.is_dir(follow_symlinks=False):
                stack.append(Path(e.path))
            elif Path(e.name).suffix.lower() in MEDIA_EXT:
                yield Path(e.path), e, names


def episode_files(series: dict) -> list[dict]:
    """Every media file of a series with subtitle flags, read fresh from disk.
    Subtitle flags come from the directory listing (no extra disk calls per file)."""
    folder = root() / series["folder"]
    out = []
    suffixes = sub_suffixes()
    for f, entry, names in _walk_media(folder):
        base = f.with_suffix("")
        flags = {k: (f.stem + s).lower() in names for k, s in suffixes.items()}
        parts = f.relative_to(folder).parts
        try:
            st = entry.stat()
        except OSError:
            continue
        out.append({"base": rel(base), "name": base.name, "season_dir": parts[0] if len(parts) > 1 else "",
                    "size": st.st_size, "mtime": st.st_mtime, "subs": flags})
    out.sort(key=lambda x: x["base"])
    return out


# The volume is often busy (backups, downloads), so pages are served from a cache that is refreshed in the background.
FILES_TTL = 20.0
_files_cache: dict[str, tuple[float, list[dict]]] = {}
_refreshing: set[str] = set()
_cache_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="files")


def _refresh(series: dict) -> list[dict]:
    key = series["folder"]
    try:
        files = episode_files(series)
        _files_cache[key] = (time.time(), files)
        return files
    finally:
        with _cache_lock:
            _refreshing.discard(key)


def _schedule(series: dict) -> None:
    with _cache_lock:
        if series["folder"] in _refreshing:
            return
        _refreshing.add(series["folder"])
    _pool.submit(_refresh, series)


def cached_episode_files(series: dict, wait: bool = True) -> list[dict] | None:
    """Last known file list. Stale data is returned at once while a refresh runs in the background.
    wait=False returns None instead of blocking when nothing is known yet."""
    hit = _files_cache.get(series["folder"])
    if hit is None or (hit[0] == 0.0 and wait):         # unknown, or a change was just made here: read it now
        if not wait:
            _schedule(series)
            return None
        return _refresh(series)
    if time.time() - hit[0] > FILES_TTL:
        _schedule(series)
    return hit[1]


def invalidate(folder: str | None = None) -> None:
    """Something on disk changed: the next read of that folder re-reads it."""
    for k in ([folder] if folder else list(_files_cache)):
        if k in _files_cache:
            _files_cache[k] = (0.0, _files_cache[k][1])


def missing_translations(series_rows: list[dict] | None = None) -> list[dict]:
    """Episodes that have a Norwegian .srt but lack a configured translation."""
    langs = languages.configured()
    rows = series_rows if series_rows is not None else db.query("SELECT * FROM series")
    out = []
    for s in rows:
        for e in cached_episode_files(s):
            if e["subs"]["no"] and any(not e["subs"].get(l) for l in langs):
                out.append({"series_id": s["id"], "series": s["title"], "base": e["base"], "name": e["name"],
                            "missing": [l for l in langs if not e["subs"].get(l)]})
    return out


# ------------------------------------------------------------ renaming
def rename_base(old_rel: str, new_rel: str) -> int:
    """Rename a media file and every sibling sharing its base name (srt/jpg/nfo/-thumb...)."""
    old, new = root() / old_rel, root() / new_rel
    if old == new:
        return 0
    n = 0
    for f in sorted(old.parent.iterdir()):
        if f.name.startswith(old.name) and f.name[len(old.name):len(old.name) + 1] in (".", "-"):
            target = new.parent / (new.name + f.name[len(old.name):])
            if target.exists():
                raise FileExistsError(str(target))
            new.parent.mkdir(parents=True, exist_ok=True)
            f.rename(target)
            journal("rename", str(root().relative_to(f)), str(root().relative_to(target)))
            n += 1
            if target.suffix == ".nfo":
                try:
                    txt = target.read_text(encoding="utf-8")
                    txt = txt.replace(str(old), str(new)).replace(old.name, new.name)
                    target.write_text(txt, encoding="utf-8")
                except Exception:
                    pass
    return n


def volatile_proposals(series: dict, files: list[dict] | None = None) -> list[dict]:
    """Library files that carry a temporary NRK title ('Fredag', 'I dag'...) -> proposed stable name.

    The file's own creation date tells us when we downloaded it; the episode is the newest one
    (with a matching weekday if the title is a weekday) aired on/before that moment."""
    if series["kind"] != "series" or not series["file_prefix"]:
        return []
    eps = db.query("SELECT * FROM episodes WHERE series_id=? AND air_date IS NOT NULL", (series["id"],))
    taken = {e["base_path"] for e in eps if e["downloaded"] and e["base_path"]}
    props = []
    for f in files if files is not None else cached_episode_files(series):
        parts = f["name"].split(" - ")
        if len(parts) < 3 or not nrk.is_volatile(" - ".join(parts[2:])):
            continue
        title = " - ".join(parts[2:]).strip().lower()
        try:
            downloaded = dt.date.fromtimestamp((root() / (f["base"] + ".m4v")).stat().st_birthtime)
        except Exception:
            downloaded = dt.date.fromtimestamp(f["mtime"])
        cands = []
        for e in eps:
            if e["base_path"] == f["base"] or e["season_id"] != parts[1] and series["nrk_type"] != "sequential":
                continue
            d = dt.date.fromisoformat(e["air_date"])
            if d > downloaded or (downloaded - d).days > 10:
                continue
            if title in nrk.WEEKDAYS and nrk.WEEKDAYS[d.weekday()] != title:
                continue
            cands.append((d, e))
        if not cands:
            continue
        d, e = max(cands, key=lambda x: x[0])
        new_title, _ = nrk.stable_title(e["nrk_title"], d)
        new_base = f"{Path(f['base']).parent}/{parts[0]} - {parts[1]} - {new_title}"
        if new_base == f["base"] or new_base in taken or (root() / (new_base + ".m4v")).exists():
            continue
        props.append({"from": f["base"], "to": new_base, "prf_id": e["prf_id"], "air_date": e["air_date"]})
    return props


def poster_path(series: dict) -> Path | None:
    """Best local artwork: poster > folder > latest season poster > banner/backdrop > any image."""
    d = root() / series["folder"]
    if not d.is_dir():
        return None
    exts = (".jpg", ".jpeg", ".png", ".webp")
    for name in ("poster", "folder", "cover", "thumb"):
        for e in exts:
            if (d / (name + e)).exists():
                return d / (name + e)
    seasons = sorted(d.glob("season*-poster.*"), reverse=True)
    if seasons:
        return seasons[0]
    for name in ("banner", "landscape", "backdrop", "fanart"):
        for e in exts:
            if (d / (name + e)).exists():
                return d / (name + e)
    if series["kind"] == "movie":
        for f in sorted(d.iterdir()):
            if f.suffix.lower() in exts and not f.stem.endswith("-backdrop"):
                return f
    return None


# ================================================================= identity of files / reorganising

JOURNAL = config.DATA / "moves.jsonl"
NFO_BACKUP = config.DATA / "nfo-backup"
# .nfo, -thumb.jpg, .jpg and any subtitle: .srt, .no.srt, .en.srt, .no-en.srt ...
SIDECAR_RE = _re.compile(r"(\.nfo|-thumb\.jpg|\.jpg|(\.[a-z]{2,3}(-[a-z]{2,3})?)?\.srt)$")


def nfc(s: str) -> str:
    return _ud.normalize("NFC", s)


def journal(action: str, src: str, dst: str) -> None:
    invalidate()                                  # every journalled change touches files: lists must be re-read
    with JOURNAL.open("a", encoding="utf-8") as f:
        f.write(_json.dumps({"ts": now(), "action": action, "from": src, "to": dst}, ensure_ascii=False) + "\n")


def index_path(series: dict) -> Path:
    return root() / series["folder"] / ".nrk-index.json"


def write_index(series: dict) -> None:
    """prfId -> file base, kept next to the media so identity survives renames and a lost database."""
    rows = db.query("SELECT prf_id, base_path FROM episodes WHERE series_id=? AND downloaded=1 AND base_path IS NOT NULL",
                    (series["id"],))
    p = index_path(series)
    try:
        if p.parent.is_dir():
            p.write_text(_json.dumps({r["prf_id"]: r["base_path"] for r in rows}, ensure_ascii=False, indent=0))
    except Exception as e:
        db.log("warn", f"index write: {e}")


def birth_date(path: Path) -> dt.date:
    st = path.stat()
    return dt.date.fromtimestamp(getattr(st, "st_birthtime", st.st_mtime))


def nfo_aired(base: Path) -> dt.date | None:
    try:
        m = _re.search(r"<aired>(\d{4}-\d{2}-\d{2})", Path(str(base) + ".nfo").read_text(encoding="utf-8", errors="ignore"))
        return dt.date.fromisoformat(m.group(1)) if m else None
    except Exception:
        return None


def identify_legacy(series: dict, eps: list[dict]) -> dict[str, tuple[str, str]]:
    """Map not-yet-organised files (named by date/weekday/'e07') to NRK episodes.
    Returns {base_rel: (prf_id, how)}; files that cannot be identified safely are left out."""
    by_date = {}
    for e in eps:
        if e["air_date"]:
            by_date.setdefault(e["air_date"], []).append(e)
    out: dict[str, tuple[str, str]] = {}
    for f in episode_files(series):
        name = f["name"]
        if _re.search(r"\bs\d+e\d+\b", name, _re.I):
            continue                                       # already numbered
        parts = name.split(" - ")
        title = " - ".join(parts[2:]) if len(parts) >= 3 else name
        folder_year = _re.search(r"Season (\d{4})$", f["season_dir"])
        mp = next((p for p in (root() / f["base"]).parent.glob(Path(f["base"]).name + ".*")
                   if p.suffix.lower() in MEDIA_EXT), None)
        born = birth_date(mp) if mp else dt.date.today()
        found = None
        dm = nrk.parse_date_title(title)
        if dm:
            day, month, year = dm
            year = year or (int(folder_year.group(1)) if folder_year else None)
            if year:
                try:
                    found = (by_date.get(dt.date(year, month, day).isoformat()), "date in name")
                except ValueError:
                    pass
            else:     # no year anywhere: the newest such date on/before the day we downloaded it
                cands = sorted(d for d in by_date if d[5:] == f"{month:02d}-{day:02d}" and d <= born.isoformat()
                               and (born - dt.date.fromisoformat(d)).days < 400)
                if cands:
                    found = (by_date[cands[-1]], "date in name + download time")
        elif nrk.is_volatile(title):
            t = title.strip().lower()
            if t in nrk.WEEKDAYS:
                cands = sorted(d for d in by_date if dt.date.fromisoformat(d).weekday() == nrk.WEEKDAYS.index(t)
                               and 0 <= (born - dt.date.fromisoformat(d)).days <= 10)
            else:
                shift = {"i går": 1, "igår": 1}.get(t, 0)
                cands = [d for d in by_date if dt.date.fromisoformat(d) == born - dt.timedelta(days=shift)]
            if cands:
                found = (by_date[sorted(cands)[-1]], "temporary title + download time")
        if found and found[0] and len(found[0]) == 1:
            out[f["base"]] = (found[0][0]["prf_id"], found[1])
    return out


def fix_nfo(base_rel: str, season: int, episode: int, title: str, aired: str | None) -> bool:
    """Make Jellyfin's episode .nfo agree with the filename (it had e.g. season 20 / episode 26)."""
    p = root() / f"{base_rel}.nfo"
    if not p.exists():
        return False
    txt = p.read_text(encoding="utf-8", errors="ignore")
    backup = NFO_BACKUP / dt.date.today().isoformat() / f"{base_rel}.nfo"
    if not backup.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text(txt, encoding="utf-8")

    def setv(tag: str, val, t: str, after: str | None = None) -> str:
        if _re.search(rf"<{tag}>[^<]*</{tag}>", t):
            return _re.sub(rf"<{tag}>[^<]*</{tag}>", lambda m: f"<{tag}>{val}</{tag}>", t, count=1)
        if _re.search(rf"<{tag}\s*/>", t):
            return _re.sub(rf"<{tag}\s*/>", f"<{tag}>{val}</{tag}>", t, count=1)
        if after and f"</{after}>" in t:
            return t.replace(f"</{after}>", f"</{after}>\n  <{tag}>{val}</{tag}>", 1)
        return t
    txt = setv("season", season, txt)
    txt = setv("episode", episode, txt)
    txt = setv("title", title.replace("&", "&amp;"), txt)
    if aired:
        txt = setv("aired", aired, txt, after="episode")
    p.write_text(txt, encoding="utf-8")
    return True


def quarantine(base_rel: str, series_folder: str, kind: str) -> int:
    """Move a media file with all its sidecars into <series>/.duplicates or .orphans (never deletes)."""
    old = root() / base_rel
    dest_dir = root() / series_folder / f".{kind}" / Path(base_rel).parent.name
    dest_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in sorted(old.parent.iterdir()):
        if f.name.startswith(old.name) and f.name[len(old.name):len(old.name) + 1] in (".", "-"):
            target = dest_dir / f.name
            if target.exists():
                target = dest_dir / f"{f.stem}.{int(dt.datetime.now().timestamp())}{f.suffix}"
            f.rename(target)
            journal("quarantine", str(root().relative_to(f)), str(root().relative_to(target)))
            n += 1
    return n


def orphan_bases(series: dict) -> list[str]:
    """Sidecar files (nfo/jpg/srt) of episodes whose video no longer exists."""
    prefix = series["file_prefix"] or series["title"]
    media_bases = {nfc(f["base"]) for f in cached_episode_files(series)}
    found: dict[str, int] = {}
    base_dir = root() / series["folder"]
    for sd in _visible_dirs(base_dir):
        for f in sd.iterdir():
            if f.is_file() and f.name.startswith(prefix + " - "):
                m = SIDECAR_RE.search(f.name)
                if m:
                    b = rel(f.with_name(f.name[: m.start()]))
                    if nfc(b) not in media_bases:
                        found[b] = 1
    return sorted(found)


def fingerprint(base_rel: str) -> str | None:
    """Normalised text of subtitle cues 2-8 (cue 1 is the same jingle in every episode)."""
    from . import srt as _srt
    for suf in (".no.srt", ".srt"):
        p = root() / f"{base_rel}{suf}"
        if p.exists():
            cues = _srt.parse(p.read_text(encoding="utf-8", errors="ignore"))
            text = _re.sub(r"[^a-zæøå0-9]", "", " ".join(c.text for c in cues[1:8]).lower())
            return text[:160] if len(text) >= 60 else None
    return None


def normalize_subtitle_name(base_rel: str) -> bool:
    """'<name>.srt' -> '<name>.no.srt' (what this tool and Jellyfin's language detection expect)."""
    a, b = root() / f"{base_rel}.srt", root() / f"{base_rel}.no.srt"
    if a.exists() and not b.exists():
        a.rename(b)
        journal("rename", str(root().relative_to(a)), str(root().relative_to(b)))
        return True
    return False
