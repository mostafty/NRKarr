"""NRK PS API client + the naming rules that keep episode filenames stable."""
from __future__ import annotations

import datetime as dt
import re
import time
import unicodedata

import requests

from nrkdownload.nrk_tv import valid_filename  # same sanitising nrkdownload uses

PS = "https://psapi.nrk.no"
_session = requests.Session()
_session.headers["User-Agent"] = "Mozilla/5.0 (NRKarr)"

PRF_RE = re.compile(r"^[A-Za-z]{4}\d{8}$")


class NotFound(Exception):
    pass


def _get(path: str, params: dict | None = None, tries: int = 3):
    last: Exception | None = None
    for i in range(tries):
        try:
            r = _session.get(PS + path, params=params, timeout=25)
            if r.status_code == 404:
                raise NotFound(path)
            r.raise_for_status()
            return r.json()
        except NotFound:
            raise
        except Exception as e:  # network hiccup / 5xx
            last = e
            time.sleep(1.5 * (i + 1))
    raise last  # type: ignore[misc]


# ----------------------------------------------------------------- URLs
def parse_url(url: str) -> dict:
    """Accepts tv.nrk.no series / season / episode / program URLs (or a bare series slug)."""
    url = url.strip()
    m = re.match(r"https?://(?:tv\.)?nrk\.no/program/(\w+)", url)
    if m:
        return {"kind": "program", "program_id": m.group(1)}
    m = re.match(r"https?://(?:tv\.)?nrk\.no/serie/([\w-]+)((?:/[\w-]+)*)", url)
    if m:
        slug, rest = m.group(1), [p for p in m.group(2).split("/") if p]
        season = episode = None
        if "sesong" in rest and rest.index("sesong") + 1 < len(rest):
            season = rest[rest.index("sesong") + 1]
        if "episode" in rest and rest.index("episode") + 1 < len(rest):
            episode = rest[rest.index("episode") + 1]
        for seg in rest:  # legacy forms: /serie/x/<season>/<episode> or /serie/x/<episode>
            if seg in ("sesong", "episode") or seg in (season, episode):
                continue
            if PRF_RE.match(seg) and not episode:
                episode = seg
            elif seg.isdigit() and not season:
                season = seg
        return {"kind": "series", "series_id": slug, "season_id": season, "program_id": episode}
    if re.fullmatch(r"[a-z0-9-]+", url):
        return {"kind": "series", "series_id": url, "season_id": None, "program_id": None}
    raise ValueError("Not a recognised NRK TV URL (expected https://tv.nrk.no/serie/... or /program/...)")


# ----------------------------------------------------------------- naming
MONTHS = ["januar", "februar", "mars", "april", "mai", "juni", "juli", "august",
          "september", "oktober", "november", "desember"]
WEEKDAYS = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
_RELATIVE = {"i dag", "idag", "i går", "igår", "i morgen", "imorgen", "i kveld", "ikveld",
             "i natt", "inatt", "denne uka", "forrige uke", "forrige uka", "neste uke", "neste uka",
             "dagens", "siste nytt", "ny episode"}


def is_volatile(title: str | None) -> bool:
    """True for titles NRK later replaces ('Fredag', 'I dag', 'I går' ...)."""
    if not title:
        return True
    t = re.sub(r"[\s.!]+", " ", title.strip().lower()).strip()
    return t in _RELATIVE or t in WEEKDAYS


def date_title(d: dt.date) -> str:
    return f"{d.day}. {MONTHS[d.month - 1]}"


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("æ", "ae").replace("ø", "o").replace("å", "a")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def stable_title(raw_title: str, air_date: dt.date | None) -> tuple[str, bool]:
    """Return (title to put in the filename, provisional?).

    A temporary NRK title is replaced by the (never changing) air date, so the file keeps
    its name when NRK later renames the episode."""
    clean = valid_filename(raw_title or "").strip()
    if is_volatile(raw_title) and air_date:
        return valid_filename(date_title(air_date)), True
    return (clean or (date_title(air_date) if air_date else "Ukjent")), False


def season_dirname(nrk_type: str, season_id: str) -> str:
    if nrk_type == "sequential":
        return f"Season {int(season_id):02d}"
    return f"Season {season_id}"


def seq_string(nrk_type: str, season_id: str, n: int) -> str:
    if nrk_type == "sequential":
        return f"s{int(season_id):02d}e{n:02d}"
    return season_id


# ----------------------------------------------------------------- API
def _img(d: dict, key: str) -> str | None:
    v = d.get(key)
    if v:
        try:
            return v[-1]["url"]
        except Exception:
            return None
    return None


def parse_date(s: str | None) -> dt.date | None:
    if not s:
        return None
    try:
        if re.match(r"^\d{2}\.\d{2}\.\d{4}$", s):
            return dt.datetime.strptime(s, "%d.%m.%Y").date()
        return dt.datetime.fromisoformat(s).date()
    except Exception:
        return None


def series_info(series_id: str) -> dict:
    d = _get(f"/tv/catalog/series/{series_id}")
    st = d["seriesType"]
    meta = d[st]
    seasons = [{"id": s["name"], "title": s["title"]} for s in d["_links"].get("seasons", [])]

    def key(s):
        return int(s["id"]) if str(s["id"]).isdigit() else -1

    seasons.sort(key=key)  # oldest -> newest
    return {
        "id": series_id,
        "type": st,
        "title": meta["titles"]["title"],
        "description": meta["titles"].get("subtitle"),
        "image": _img(meta, "image"),
        "poster": _img(meta, "posterImage"),
        "category": (meta.get("category") or {}).get("name"),
        "seasons": seasons,
    }


def season_episodes(series_id: str, season_id: str, nrk_type: str) -> list[dict]:
    d = _get(f"/tv/catalog/series/{series_id}/seasons/{season_id}")
    name = "episodes" if d["seriesType"] == "sequential" else "instalments"
    out = []
    for n, e in enumerate(d["_embedded"][name], start=1):
        usage = (e.get("usageRights") or {}).get("from") or {}
        released = parse_date(e.get("releaseDateOnDemand") or usage.get("date"))
        aired = parse_date(e.get("firstTransmissionDateDisplayValue")) or released
        out.append({
            "prf_id": e["prfId"],
            "n": n,
            "title": e["titles"]["title"],
            "description": e["titles"].get("subtitle"),
            "air_date": aired,
            "availability": (e.get("availability") or {}).get("status", "unknown"),
            "duration": e.get("durationInSeconds"),
        })
    return out


def program_info(program_id: str) -> dict:
    d = _get(f"/tv/catalog/programs/{program_id}")
    pi = d["programInformation"]
    series_slug = None
    sp = (d.get("_links") or {}).get("seriesPage")
    if sp and sp.get("href"):
        m = re.search(r"/series/([\w-]+)", sp["href"]) or re.search(r"/serie/([\w-]+)", sp["href"])
        series_slug = m.group(1) if m else None
    return {
        "id": program_id,
        "title": pi["titles"]["title"],
        "description": pi["titles"].get("subtitle"),
        "year": (d.get("moreInformation") or {}).get("productionYear"),
        "image": _img(pi, "image"),
        "poster": _img(d, "posterImage"),
        "series_slug": series_slug,
    }


def search(q: str, limit: int = 20) -> list[dict]:
    d = _get("/search", {"q": q})
    out = []
    for h in d.get("hits", [])[:limit]:
        hit = h["hit"]
        url = hit.get("url", "")
        m = re.match(r"(serie|program)/([\w-]+)", url)
        if not m:
            continue
        out.append({"type": m.group(1), "id": m.group(2), "title": hit.get("title"),
                    "description": hit.get("description")})
    return out


# ----------------------------------------------------------------- "half-year" season numbering
# TVDB / Jellyfin count TWO seasons per year for Nytt på nytt (spring = Jan-Jul, autumn = Aug-Dec),
# e.g. autumn 2025 = season 53, spring 2026 = 54. NRK itself only knows calendar years.
def halfyear_key(air: dt.date, nrk_season: str | None = None) -> tuple[int, int]:
    """(year, 0=spring | 1=autumn). NRK files the January tail of an autumn run under the previous
    year ('2025' contains 2 Jan 2026) - follow NRK there so a run is not split in two."""
    if air.month >= 8:
        return (air.year, 1)
    if nrk_season and str(nrk_season).isdigit() and air.year == int(nrk_season) + 1:
        return (int(nrk_season), 1)
    return (air.year, 0)


def halfyear_number(air: dt.date, nrk_season: str | None, anchor: str) -> int:
    """anchor = 'YYYY-MM-DD:N' meaning the season containing that date is number N."""
    a_date, a_num = anchor.split(":")
    ak = halfyear_key(dt.date.fromisoformat(a_date))
    k = halfyear_key(air, nrk_season)
    return (k[0] * 2 + k[1]) - (ak[0] * 2 + ak[1]) + int(a_num)


# ----------------------------------------------------------------- reading dates out of old filenames
_DATE_RE = re.compile(r"(\d{1,2})\.\s*([a-zæøå]+)(?:\s+(\d{4}))?", re.I)


def parse_date_title(title: str) -> tuple[int, int, int | None] | None:
    """'16. januar' / '1. desember 2023' -> (day, month, year|None)"""
    m = _DATE_RE.search(title or "")
    if not m or m.group(2).lower() not in MONTHS:
        return None
    return int(m.group(1)), MONTHS.index(m.group(2).lower()) + 1, int(m.group(3)) if m.group(3) else None


def artwork_urls(kind: str, ident: str) -> dict:
    """Largest available NRK pictures: posterImage (portrait), backdropImage (wide), image (landscape)."""
    if kind == "movie":
        d = _get(f"/tv/catalog/programs/{ident}")
        return {"posterImage": _img(d, "posterImage"), "backdropImage": _img(d, "backdropImage"),
                "image": _img(d["programInformation"], "image")}
    d = _get(f"/tv/catalog/series/{ident}")
    m = d[d["seriesType"]]
    return {k: _img(m, k) for k in ("posterImage", "backdropImage", "image")}
