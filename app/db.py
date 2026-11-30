"""Small SQLite helper (WAL, one connection per call, global write lock)."""
from __future__ import annotations

import sqlite3
import threading

from .config import DATA

DB_FILE = DATA / "manager.db"
_wlock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder TEXT UNIQUE NOT NULL,          -- directory name inside the library root
  title TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'series',  -- series | movie
  nrk_id TEXT,                          -- NRK series slug (series) or program id (movie)
  nrk_type TEXT,                        -- sequential | standard | news | program
  file_prefix TEXT,                     -- name used in front of episode filenames
  monitored INTEGER NOT NULL DEFAULT 0,
  auto_translate INTEGER NOT NULL DEFAULT 1,
  monitor_from TEXT,                    -- only auto-download episodes aired on/after this date (NULL = all)
  ongoing INTEGER NOT NULL DEFAULT 0,
  link_tried INTEGER NOT NULL DEFAULT 0,
  last_sync TEXT,
  next_sync TEXT,
  last_error TEXT,
  added_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS episodes (
  prf_id TEXT PRIMARY KEY,              -- NRK program id: the only stable identity of an episode
  series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
  season_id TEXT,
  seq TEXT,                             -- s04e01 (sequential) or season/year (date based)
  nrk_title TEXT,                       -- title as NRK shows it right now (may change!)
  file_title TEXT,                      -- title used in the filename
  provisional INTEGER NOT NULL DEFAULT 0, -- 1 = file_title was derived because NRK title is temporary
  description TEXT,
  air_date TEXT,
  availability TEXT,
  duration INTEGER,
  base_path TEXT,                       -- library-relative path without extension
  downloaded INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_ep_series ON episodes(series_id);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL,                   -- download | translate
  series_id INTEGER,
  ref TEXT,                             -- prf_id (download) / base path (translate)
  label TEXT,
  status TEXT NOT NULL DEFAULT 'queued',-- queued | running | done | failed | cancelled
  progress TEXT,
  error TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  payload TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status, type);
CREATE TABLE IF NOT EXISTS tr_cache (     -- finished AI chunks, so interrupted translations resume
  key TEXT NOT NULL,
  chunk INTEGER NOT NULL,
  data TEXT NOT NULL,
  PRIMARY KEY (key, chunk)
);
CREATE TABLE IF NOT EXISTS usage (        -- paid-model token usage, for the cost display
  day TEXT NOT NULL, model TEXT NOT NULL,
  requests INTEGER NOT NULL DEFAULT 0, in_tok INTEGER NOT NULL DEFAULT 0, out_tok INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, model)
);
CREATE TABLE IF NOT EXISTS log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT DEFAULT CURRENT_TIMESTAMP,
  level TEXT, msg TEXT
);
"""


def _connect() -> sqlite3.Connection:
    c = sqlite3.connect(DB_FILE, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


MIGRATIONS = [
    "ALTER TABLE series ADD COLUMN season_scheme TEXT NOT NULL DEFAULT 'nrk'",   # nrk | halfyear
    "ALTER TABLE series ADD COLUMN season_anchor TEXT",
    "ALTER TABLE series ADD COLUMN auto_organize INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE episodes ADD COLUMN season_num INTEGER",
    "ALTER TABLE episodes ADD COLUMN ep_num INTEGER",
]


def init() -> None:
    with _wlock:
        c = _connect()
        c.execute("PRAGMA journal_mode=WAL")           # persistent: set once, not on every connection
        c.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                c.execute(m)
            except sqlite3.OperationalError:
                pass  # column already there
        c.commit()
        c.close()


def query(sql: str, args: tuple = ()) -> list[dict]:
    c = _connect()
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def one(sql: str, args: tuple = ()) -> dict | None:
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql: str, args: tuple = ()) -> int:
    with _wlock:
        c = _connect()
        try:
            cur = c.execute(sql, args)
            c.commit()
            return cur.lastrowid
        finally:
            c.close()


def executemany(sql: str, rows: list[tuple]) -> None:
    with _wlock:
        c = _connect()
        try:
            c.executemany(sql, rows)
            c.commit()
        finally:
            c.close()


def log(level: str, msg: str) -> None:
    print(f"[{level}] {msg}", flush=True)
    try:
        execute("INSERT INTO log(level,msg) VALUES (?,?)", (level, msg[:2000]))
        execute("DELETE FROM log WHERE id < (SELECT MAX(id)-2000 FROM log)")
    except Exception:
        pass
