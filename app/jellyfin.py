"""Talks to Jellyfin's API to undo a wrong online match: removes the foreign IDs (TVDB/IMDb/TMDb ...) from a series,
its season(s) and episodes, and deletes the pictures that came from the web match. Needs the URL + API key in Settings.

Why: Jellyfin stores the IDs of whatever it matched and its .nfo saver writes them back into the info files, so
fixing the files alone does not last. Jellyfin 12 only accepts 'Authorization: MediaBrowser Token="..."'."""
from __future__ import annotations

import copy
import json
import time
import unicodedata

import requests

from . import config, library

FOREIGN = {"tvdb", "imdb", "tmdb", "tmdbcollection", "tvrage", "tvmaze", "zap2it", "trakt", "anidb", "omdb"}
_nfc = lambda s: unicodedata.normalize("NFC", s or "")


def configured() -> bool:
    return bool(config.get("jellyfin_url") and config.get("jellyfin_api_key"))


def _req(method: str, path: str, **kw):
    url = config.get("jellyfin_url").rstrip("/") + path
    headers = {"Authorization": f'MediaBrowser Token="{config.get("jellyfin_api_key")}"', "Content-Type": "application/json"}
    r = requests.request(method, url, headers=headers, timeout=30, **kw)
    r.raise_for_status()
    return r


_cache: dict = {"t": 0.0, "uid": None, "items": []}


def _items(uid: str) -> list[dict]:
    """All series/movies Jellyfin knows (cached for 5 minutes - the artwork check asks once per series)."""
    if time.time() - _cache["t"] > 300 or _cache["uid"] != uid:
        _cache.update(t=time.time(), uid=uid, items=_req("GET", "/Items", params={
            "Recursive": "true", "IncludeItemTypes": "Series,Movie", "Fields": "Path", "userId": uid, "Limit": 5000}).json()["Items"])
    return _cache["items"]


def _find(series: dict, uid: str) -> dict | None:
    """The Jellyfin item for this folder. Same path first; otherwise (Docker, network shares: Jellyfin sees the
    library under another path) the one item whose path ends in the same Shows/<name> or Movies/<name>."""
    items = _items(uid)
    want = _nfc(str(library.root() / series["folder"]))
    hit = next((i for i in items if _nfc((i.get("Path") or "").rstrip("/")) == want), None)
    if hit:
        return hit
    kind = "Movie" if series["kind"] == "movie" else "Series"
    tail = _nfc("/" + library.leaf(series["folder"]))
    same = [i for i in items if i.get("Type") == kind and _nfc((i.get("Path") or "").replace("\\", "/").rstrip("/")).endswith(tail)]
    return same[0] if len(same) == 1 else None


def existing_image_types(series: dict):
    """Image types Jellyfin already has for this series (from any source).
    None = Jellyfin not connected; False = connected but it does not know the folder yet."""
    if not configured():
        return None
    try:
        users = _req("GET", "/Users").json()
        uid = next((u["Id"] for u in users if u["Policy"]["IsAdministrator"]), users[0]["Id"])
        top = _find(series, uid)
        if not top:
            return False
        return {im["ImageType"] for im in _req("GET", f"/Items/{top['Id']}/Images").json()}
    except Exception:
        return None          # cannot tell -> behave as if Jellyfin were not connected


def _is_web_image(path: str | None) -> bool:
    """Pictures Jellyfin downloaded live in its own metadata cache, not next to the media."""
    return bool(path) and "/jellyfin/metadata/" in path


def clean_series(series: dict, dry: bool = False) -> dict:
    out = {"configured": configured(), "found": False, "items": [], "images": [], "error": None}
    if not out["configured"]:
        return out
    try:
        users = _req("GET", "/Users").json()
        uid = next((u["Id"] for u in users if u["Policy"]["IsAdministrator"]), users[0]["Id"])
        top = _find(series, uid)
        if not top:
            return out
        out["found"] = True
        kids = _req("GET", "/Items", params={"ParentId": top["Id"], "Recursive": "true", "userId": uid}).json()["Items"] \
            if top["Type"] == "Series" else []
        for item_id in [top["Id"]] + [k["Id"] for k in kids]:
            dto = _req("GET", f"/Users/{uid}/Items/{item_id}").json()
            before = dict(dto.get("ProviderIds") or {})
            keep = {k: v for k, v in before.items() if k.lower() not in FOREIGN}
            removed = {k: v for k, v in before.items() if k.lower() in FOREIGN}
            if not removed and dto.get("LockData"):
                continue
            out["items"].append({"name": dto["Name"], "type": dto["Type"], "removed": removed})
            if not dry:
                new = copy.deepcopy(dto)
                new["ProviderIds"] = keep
                new["LockData"] = True
                _req("POST", f"/Items/{item_id}", data=json.dumps(new))
        # pictures that came from the web match (delete higher backdrop indexes first so indexes stay valid)
        imgs = _req("GET", f"/Items/{top['Id']}/Images").json()
        web = [im for im in imgs if _is_web_image(im.get("Path"))]
        for im in sorted(web, key=lambda x: -(x.get("ImageIndex") or 0)):
            out["images"].append(f"{im['ImageType']}{'' if im.get('ImageIndex') is None else ' #' + str(im['ImageIndex'])}")
            if not dry:
                suffix = "" if im.get("ImageIndex") is None else f"/{im['ImageIndex']}"
                _req("DELETE", f"/Items/{top['Id']}/Images/{im['ImageType']}{suffix}")
        if not dry:
            _req("POST", f"/Items/{top['Id']}/Refresh", params={"Recursive": "true", "MetadataRefreshMode": "Default",
                                                                "ImageRefreshMode": "Default", "ReplaceAllMetadata": "false",
                                                                "ReplaceAllImages": "false"})
    except Exception as e:
        out["error"] = str(e)[:200]
    return out
