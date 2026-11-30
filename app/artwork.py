"""Artwork + Jellyfin .nfo files generated from NRK's own data.

Why: Jellyfin looks a series up online by its folder name; "Dørå" gets matched to "Dora the Explorer".
Local .nfo files marked <lockdata>true</lockdata> stop that, and local poster/backdrop files mean Jellyfin never
has to guess. NRK does not always supply every image (many series only have one landscape picture), so missing
sizes are derived from what exists - a cropped or blurred-fill poster beats no poster and beats a wrong match.

Modes:  fill   - only create files that are missing (automatic, safe)
        repair - also rewrite episode .nfo files (old ones are backed up first); for a series whose metadata
                 Jellyfin got wrong."""
from __future__ import annotations

import datetime as dt
import io
import re
from pathlib import Path
from xml.sax.saxutils import escape

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from . import config, db, jellyfin, library, nrk

POSTER, BACKDROP, BANNER = (1000, 1500), (1920, 1080), (1000, 185)
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")
GENRES = {"humor": "Comedy", "drama": "Drama", "dokumentar": "Documentary", "krim": "Crime", "barn": "Children",
          "underholdning": "Entertainment", "nyheter": "News", "sport": "Sport", "musikk": "Music",
          "reality": "Reality", "serier": "Drama", "film": "Film"}
_session = requests.Session()


# ---------------------------------------------------------------- images
def _download(url: str) -> Image.Image:
    r = _session.get(url, timeout=20)
    r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGB")


def cover(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Scale to fill `size`, cropping the overflow (centre, slightly upwards so faces survive)."""
    return ImageOps.fit(img, size, Image.LANCZOS, centering=(0.5, 0.4))


def blur_fill(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Whole picture, scaled to fit the width, over a blurred and darkened copy of itself."""
    bg = ImageEnhance.Brightness(cover(img, size).filter(ImageFilter.GaussianBlur(28))).enhance(0.55)
    fg = ImageOps.contain(img, size, Image.LANCZOS)
    bg.paste(fg, ((size[0] - fg.width) // 2, (size[1] - fg.height) // 2))
    return bg


def text_poster(title: str, size: tuple[int, int] = POSTER) -> Image.Image:
    """Last resort when there is no picture at all: a dark gradient with the title."""
    w, h = size
    img = Image.new("RGB", size, (14, 22, 48))
    px = ImageDraw.Draw(img)
    for y in range(h):
        k = y / h
        px.line([(0, y), (w, y)], fill=(int(14 + 30 * (1 - k)), int(22 + 20 * (1 - k)), int(48 + 40 * (1 - k))))
    px.rectangle([0, int(h * 0.62), w, int(h * 0.62) + 10], fill=(186, 12, 47))       # thin red line, Norwegian flag colours
    font = None
    for path in ("/System/Library/Fonts/Helvetica.ttc",                       # macOS
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",      # Debian / Docker image
                 "C:/Windows/Fonts/arialbd.ttf"):                             # Windows
        try:
            font = ImageFont.truetype(path, 110)
            break
        except OSError:
            continue
    font = font or ImageFont.load_default(size=110)
    lines, cur = [], ""
    for word in title.split():
        test = (cur + " " + word).strip()
        if px.textlength(test, font=font) > w - 120 and cur:
            lines.append(cur); cur = word
        else:
            cur = test
    lines.append(cur)
    y = int(h * 0.62) - 60 - 125 * len(lines)
    for ln in lines:
        px.text(((w - px.textlength(ln, font=font)) / 2, y), ln, font=font, fill=(255, 255, 255))
        y += 125
    return img


def _save(img: Image.Image, path: Path) -> None:
    img.save(path, "JPEG", quality=90, optimize=True)


def _has(folder: Path, *stems: str) -> Path | None:
    for st in stems:
        for ext in IMG_EXT:
            if (folder / f"{st}{ext}").exists():
                return folder / f"{st}{ext}"
    return None


def ensure_artwork(series: dict, dry: bool = False, force: bool = False) -> list[str]:
    """Create whichever of poster / backdrop / landscape / banner is missing. Returns the files made."""
    d = library.root() / series["folder"]
    if not d.is_dir():
        return []
    made: list[str] = []
    need_poster = not _has(d, "poster", "folder", "cover")
    need_backdrop = not _has(d, "backdrop", "fanart", "background")
    need_land = not _has(d, "landscape", "thumb")
    need_banner = not _has(d, "banner")
    if not (need_poster or need_backdrop or need_land or need_banner):
        return []
    # Jellyfin looks for pictures online itself, and a file in the folder would always win over a better one it finds.
    # So (unless forced by the Fix button) only fill what Jellyfin does not have - and wait until it knows the folder.
    if not force:
        have = jellyfin.existing_image_types(series)
        if have is False:
            return []
        if have:
            need_poster &= "Primary" not in have
            need_backdrop &= "Backdrop" not in have
            need_land &= "Thumb" not in have
            need_banner &= "Banner" not in have
            if not (need_poster or need_backdrop or need_land or need_banner):
                return []
    if dry:
        return [n for n, f in (("poster.jpg", need_poster), ("backdrop.jpg", need_backdrop),
                               ("landscape.jpg", need_land), ("banner.jpg", need_banner)) if f]

    urls = {}
    if series["nrk_id"]:
        try:
            urls = nrk.artwork_urls("movie" if series["kind"] == "movie" else "series", series["nrk_id"])
        except Exception as e:
            db.log("warn", f"artwork lookup {series['title']}: {e}")
    imgs: dict[str, Image.Image] = {}
    for key in ("posterImage", "backdropImage", "image"):
        if urls.get(key):
            try:
                imgs[key] = _download(urls[key])
            except Exception as e:
                db.log("warn", f"artwork download {key} {series['title']}: {e}")
    # local pictures count as sources too (e.g. a banner.jpg that is really the landscape picture)
    if "image" not in imgs:
        local = _has(d, "landscape", "banner", "thumb", "backdrop", "fanart")
        if local:
            try:
                imgs["image"] = Image.open(local).convert("RGB")
            except Exception:
                pass
    landscape = imgs.get("image") or imgs.get("backdropImage")
    portrait = imgs.get("posterImage")

    if need_poster:
        if portrait:
            _save(cover(portrait, POSTER), d / "poster.jpg")
        elif landscape:
            _save(blur_fill(landscape, POSTER), d / "poster.jpg")
        else:
            _save(text_poster(series["title"]), d / "poster.jpg")
        made.append("poster.jpg")
    if need_backdrop:
        src = imgs.get("backdropImage") or landscape
        if src:
            _save(cover(src, BACKDROP), d / "backdrop.jpg")
            made.append("backdrop.jpg")
    if need_land and landscape:
        _save(cover(landscape, BACKDROP), d / "landscape.jpg")
        made.append("landscape.jpg")
    if need_banner and landscape:
        _save(cover(landscape, BANNER), d / "banner.jpg")
        made.append("banner.jpg")
    if made:
        db.log("info", f"artwork for '{series['title']}': {', '.join(made)}")
    return made


# ---------------------------------------------------------------- nfo
def _lock() -> str:
    """Info files written by this app are always locked: they exist to stop Jellyfin guessing."""
    return "true"


def _x(s) -> str:
    return escape(str(s)) if s is not None else ""


def _write(path: Path, xml: str) -> None:
    path.write_text('<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n' + xml, encoding="utf-8")


def ensure_series_nfo(series: dict, force: bool = False) -> bool:
    """tvshow.nfo / movie.nfo carrying NRK's title, plot and a lock so Jellyfin does not look it up online."""
    d = library.root() / series["folder"]
    name = "movie.nfo" if series["kind"] == "movie" else "tvshow.nfo"
    p = d / name
    if not d.is_dir() or (p.exists() and not force) or not series["nrk_id"]:
        return False
    try:
        if series["kind"] == "movie":
            info = nrk.program_info(series["nrk_id"])
            cat = None
        else:
            info = nrk.series_info(series["nrk_id"])
            cat = info.get("category")
    except Exception as e:
        db.log("warn", f"nfo lookup {series['title']}: {e}")
        return False
    if p.exists():
        _backup(p)
    eps = db.query("SELECT air_date FROM episodes WHERE series_id=? AND air_date IS NOT NULL ORDER BY air_date", (series["id"],))
    first = eps[0]["air_date"] if eps else None
    genre = GENRES.get((cat or "").lower(), cat) if cat else None
    plot = info.get("description") or ""
    title = info["title"]
    tag = "movie" if series["kind"] == "movie" else "tvshow"
    year = info.get("year") if series["kind"] == "movie" else (first or "")[:4]
    xml = f"""<{tag}>
  <title>{_x(title)}</title>
  <originaltitle>{_x(title)}</originaltitle>
  <plot>{_x(plot)}</plot>
  <outline>{_x(plot)}</outline>
  <lockdata>{_lock()}</lockdata>
  <dateadded>{dt.datetime.now():%Y-%m-%d %H:%M:%S}</dateadded>
{f'  <year>{_x(year)}</year>' if year else ''}
{f'  <premiered>{_x(first)}</premiered>' if first and tag == 'tvshow' else ''}
{f'  <genre>{_x(genre)}</genre>' if genre else ''}
  <studio>NRK</studio>
  <country>Norway</country>
{'  <status>Continuing</status>' if series['ongoing'] else ('  <status>Ended</status>' if tag == 'tvshow' else '')}
  <uniqueid type="nrk" default="true">{_x(series['nrk_id'])}</uniqueid>
</{tag}>
"""
    _write(p, "\n".join(l for l in xml.splitlines() if l.strip()) + "\n")
    db.log("info", f"wrote {name} for '{series['title']}'")
    return True


def _backup(p: Path) -> None:
    dest = library.NFO_BACKUP / dt.date.today().isoformat() / library.root().relative_to(p)
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(p.read_bytes())


def _clean_title(t: str) -> str:
    return re.sub(r"^\s*\d+\.\s+", "", t or "").strip() or (t or "")


def episode_nfo_xml(series: dict, e: dict) -> str:
    seq = re.search(r"s(\d+)e(\d+)", e["seq"] or "", re.I)
    season = e["season_num"] if e.get("season_num") is not None else (int(seq.group(1)) if seq else None)
    episode = e["ep_num"] if e.get("ep_num") is not None else (int(seq.group(2)) if seq else None)
    title = e["file_title"] if (e.get("season_num") is not None) else _clean_title(e["nrk_title"])
    runtime = f"  <runtime>{round(e['duration'] / 60)}</runtime>\n" if e.get("duration") else ""
    return f"""<episodedetails>
  <title>{_x(title)}</title>
  <showtitle>{_x(series['title'])}</showtitle>
{f'  <season>{season}</season>' if season is not None else ''}
{f'  <episode>{episode}</episode>' if episode is not None else ''}
{f'  <aired>{_x(e["air_date"])}</aired>' if e.get('air_date') else ''}
  <plot>{_x(e['description'] or '')}</plot>
{runtime}  <studio>NRK</studio>
  <lockdata>{_lock()}</lockdata>
  <uniqueid type="nrk" default="true">{_x(e['prf_id'])}</uniqueid>
</episodedetails>
"""


def ensure_episode_nfo(series: dict, e: dict, repair: bool = False) -> bool:
    if series["kind"] == "movie" or not e.get("base_path"):
        return False
    base = library.root() / e["base_path"]
    if not base.with_suffix(".m4v").exists() and not Path(str(base) + ".m4v").exists():
        return False
    p = Path(str(base) + ".nfo")
    if p.exists() and not repair:
        return False
    if p.exists():
        _backup(p)
    xml = episode_nfo_xml(series, e)
    _write(p, "\n".join(l for l in xml.splitlines() if l.strip()) + "\n")
    return True


def repair_season_nfos(series: dict, dry: bool = False) -> int:
    """season.nfo files that carry another show's IDs (Jellyfin's wrong match) are replaced by a plain one."""
    n = 0
    base = library.root() / series["folder"]
    for sd in sorted(base.glob("Season*")):
        p = sd / "season.nfo"
        if not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        if not re.search(r"<(tvdbid|tmdbid|imdbid)>", txt):
            continue
        n += 1
        if dry:
            continue
        _backup(p)
        m = re.search(r"Season\s+(\d+)", sd.name)
        num = int(m.group(1)) if m else None
        _write(p, f"<season>\n  <title>{_x(sd.name)}</title>\n" + (f"  <seasonnumber>{num}</seasonnumber>\n" if num is not None else "")
                  + f"  <lockdata>{_lock()}</lockdata>\n</season>\n")
    return n


def ensure_all(series: dict, mode: str = "fill", dry: bool = False) -> dict:
    """Everything Jellyfin needs for one series. mode='repair' also rewrites existing episode .nfo files."""
    out = {"artwork": [], "series_nfo": False, "episode_nfos": 0, "season_nfos": 0}
    out["artwork"] = ensure_artwork(series, dry=dry, force=(mode == "repair"))
    # Info files: only on request (repair) - or automatically if the setting asks for it. By default Jellyfin is
    # left to do its own lookup, and the 'Fix' button is the cure when it got a series wrong.
    if mode != "repair" and not config.get("jellyfin_lock_metadata"):
        return out
    d = library.root() / series["folder"]
    name = "movie.nfo" if series["kind"] == "movie" else "tvshow.nfo"
    if dry:
        out["series_nfo"] = bool(series["nrk_id"]) and d.is_dir() and not (d / name).exists()
    else:
        out["series_nfo"] = ensure_series_nfo(series, force=(mode == "repair"))
    if series["kind"] != "movie":
        if mode == "repair":
            out["season_nfos"] = repair_season_nfos(series, dry=dry)
        for e in db.query("SELECT * FROM episodes WHERE series_id=? AND downloaded=1", (series["id"],)):
            base = library.root() / (e["base_path"] or "x")
            if not Path(str(base) + ".m4v").exists():
                continue
            exists = Path(str(base) + ".nfo").exists()
            if dry:
                out["episode_nfos"] += int(not exists)
            elif ensure_episode_nfo(series, e, repair=(mode == "repair")):
                out["episode_nfos"] += 1
    return out
