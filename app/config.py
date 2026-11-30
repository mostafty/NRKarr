"""Settings persisted in data/config.json (chmod 600 because it holds the API key).

Environment variables (used by the Docker image) can move the data folder and change the default folders:
NRKARR_DATA_DIR, NRKARR_SHOWS_DIR, NRKARR_MOVIES_DIR, NRKARR_STAGING_DIR. NRKARR_DOCKER=1 tells the UI it runs in a container."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("NRKARR_DATA_DIR") or BASE / "data")
DATA.mkdir(parents=True, exist_ok=True)
IN_DOCKER = bool(os.environ.get("NRKARR_DOCKER"))
CONFIG_FILE = DATA / "config.json"

DEFAULTS: dict = {
    "setup_done": False,             # False = show the welcome tour in the web UI
    "shows_dir": os.environ.get("NRKARR_SHOWS_DIR") or str(Path.home() / "NRK" / "Shows"),
    "movies_dir": os.environ.get("NRKARR_MOVIES_DIR") or str(Path.home() / "NRK" / "Movies"),
    "staging_dir": os.environ.get("NRKARR_STAGING_DIR") or str(Path.home() / "NRK" / ".staging"),
    "sync_interval_hours": 6,        # how often ongoing series are checked
    "ended_interval_days": 7,        # how often finished series are re-checked
    "translation_provider": "openrouter",   # openrouter (free models) | anthropic (Claude, paid, fast)
    "anthropic_api_key": "",
    "anthropic_model": "claude-haiku-5-5",
    "openrouter_api_key": "",
    "openrouter_model": "auto",      # "auto" = pick best free model, or a pinned model id
    "translate_languages": ["en"],   # ISO 639-1 codes, see languages.LANGUAGES
    "subtitle_style": "dual",        # dual = Norwegian + translation in one file (.no-en.srt), single = translation only (.en.srt)
    "auto_translate_new": True,      # translate newly downloaded episodes automatically
    "chunk_cues": 40,                # subtitle cues per AI request
    "jellyfin_lock_metadata": False,  # True = write locked info files for every new series automatically
    "jellyfin_url": "",
    "jellyfin_api_key": "",
}

_lock = threading.Lock()
_cache: dict | None = None


def _load() -> dict:
    global _cache
    if _cache is None:
        cfg = dict(DEFAULTS)
        if CONFIG_FILE.exists():
            try:
                cfg.update(json.loads(CONFIG_FILE.read_text()))
            except Exception:
                pass
            old = cfg.pop("library_root", None)        # pre-split config: derive the two folders from the old single root
            if old and "shows_dir" not in json.loads(CONFIG_FILE.read_text()):
                cfg["shows_dir"], cfg["movies_dir"] = f"{old}/Shows", f"{old}/Movies"
        if os.environ.get("OPENROUTER_API_KEY") and not cfg["openrouter_api_key"]:
            cfg["openrouter_api_key"] = os.environ["OPENROUTER_API_KEY"]
        _cache = cfg
    return _cache


def get(key: str):
    with _lock:
        return _load()[key]


def all_settings() -> dict:
    with _lock:
        return dict(_load())


def update(changes: dict) -> dict:
    with _lock:
        cfg = _load()
        for k, v in changes.items():
            if k in DEFAULTS:
                cfg[k] = v
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
        os.chmod(tmp, 0o600)
        tmp.replace(CONFIG_FILE)
        return dict(cfg)


class LibRoot:
    """Resolves library-relative paths ("Shows/<x>/..." or "Movies/<x>/...") to the configured folders."""

    @staticmethod
    def dirs() -> dict[str, Path]:
        return {"Shows": Path(get("shows_dir")), "Movies": Path(get("movies_dir"))}

    def __truediv__(self, rel) -> Path:
        head, _, rest = str(rel).partition("/")
        d = self.dirs().get(head)
        if d is None:
            raise ValueError(f"path is not under Shows/ or Movies/: {rel}")
        return d / rest if rest else d

    def relative_to(self, p) -> Path:
        p = Path(p)
        for name, d in self.dirs().items():
            try:
                return Path(name) / p.relative_to(d)
            except ValueError:
                continue
        raise ValueError(f"{p} is outside the Shows/Movies folders")


def library_root() -> LibRoot:
    return LibRoot()
