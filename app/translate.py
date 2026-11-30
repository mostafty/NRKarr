"""Translated subtitles via OpenRouter free models or Anthropic.

Each configured language gets its own file, same cue timing as NRK's Norwegian subtitle. The file
layout depends on Settings → Subtitle style (see languages.py):
    dual    <base>.no-en.srt   Norwegian line(s) with the translation underneath
    single  <base>.en.srt      translation only
All languages are requested in ONE call per chunk (free tiers are request-limited)."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import re
import threading
import time
from pathlib import Path
from typing import Callable

import requests

from . import config, db, languages, srt

API = "https://openrouter.ai/api/v1"
MODELS_CACHE = config.DATA / "models.json"

# bigger / better multilingual families first; reasoning models are slow & wasteful for this job
_FAMILY_BONUS = [("gemma", 30), ("qwen", 28), ("llama-3", 26), ("deepseek", 26), ("gpt-oss", 24),
                 ("mistral", 18), ("glm", 18), ("kimi", 18), ("nemotron", 12), ("hermes", 10)]
_PENALTY = ["r1", "thinking", "reason", "qwq", "-vl", "vision", "coder", "guard", "embed", "lyria", "safeguard"]


class TranslationError(Exception):
    pass


class FatalConfig(TranslationError):
    """Missing / invalid API key etc. - retrying will not help."""


class Blocked(TranslationError):
    """Daily free quota used up; try again after `until` (epoch seconds)."""

    def __init__(self, until: float, msg: str):
        super().__init__(msg)
        self.until = until


state = {"model": None, "blocked_until": 0.0, "last_error": "", "last_request": 0.0, "models_checked": 0}
_cooldown: dict[str, float] = {}
_strikes: dict[str, int] = {}          # consecutive 429s per model -> longer cooldowns
_latency: dict[str, float] = {}        # moving average seconds per request
_lock = threading.Lock()


def _penalize(model: str, base: float) -> None:
    n = _strikes.get(model, 0) + 1
    _strikes[model] = n
    _cooldown[model] = time.time() + min(base * 2 ** (n - 1), 3600)


# ------------------------------------------------------------------ models
def _score(m: dict) -> float:
    mid = m["id"].lower()
    nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)b", mid)]
    size = max(nums) if nums else 20.0
    if "mini" in mid or "nano" in mid or "lite" in mid or "tiny" in mid:
        size = min(size, 8)
    score = min(size, 120) / 10.0
    for key, bonus in _FAMILY_BONUS:
        if key in mid:
            score += bonus
            break
    if size > 200:
        score -= 12
    if any(p in mid for p in _PENALTY):
        score -= 40
    score += min((m.get("context_length") or 0) / 32000.0, 4)
    return score


def fetch_free_models(force: bool = False) -> list[dict]:
    if not force and MODELS_CACHE.exists() and time.time() - MODELS_CACHE.stat().st_mtime < 6 * 3600:
        try:
            return json.loads(MODELS_CACHE.read_text())
        except Exception:
            pass
    r = requests.get(f"{API}/models", timeout=30)
    r.raise_for_status()
    out = []
    for m in r.json().get("data", []):
        p = m.get("pricing") or {}
        try:
            free = float(p.get("prompt", 1)) == 0 and float(p.get("completion", 1)) == 0
        except (TypeError, ValueError):
            free = False
        arch = m.get("architecture") or {}
        if not free or "text" not in (arch.get("output_modalities") or ["text"]):
            continue
        if (m.get("context_length") or 0) < 8000:
            continue
        out.append({"id": m["id"], "name": m.get("name"), "context_length": m.get("context_length"),
                    "score": 0.0})
    for m in out:
        m["score"] = round(_score(m), 1)
    out.sort(key=lambda x: -x["score"])
    MODELS_CACHE.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    state["models_checked"] = int(time.time())
    return out


def candidate_models() -> list[str]:
    if provider() == "anthropic":
        return [config.get("anthropic_model")]
    pinned = config.get("openrouter_model")
    ranked = [m["id"] for m in fetch_free_models()]
    if pinned and pinned != "auto":
        return [pinned] + [m for m in ranked if m != pinned][:4]
    score = {m["id"]: m["score"] for m in fetch_free_models()}
    def key(mid: str) -> float:
        lat = _latency.get(mid)
        return score[mid] - (0 if lat is None else min(lat / 3.0, 45))   # 60 s call = -20 points
    return sorted(ranked[:10], key=lambda m: -key(m)) or ["openrouter/free"]


# ------------------------------------------------------------------ calling the API
def _wait_rate():
    """Free tier = 20 requests/minute -> keep >= 3.5 s between calls."""
    with _lock:
        gap = 3.5 - (time.time() - state["last_request"])
        if gap > 0:
            time.sleep(gap)
        state["last_request"] = time.time()


def _chat_openrouter(model: str, messages: list[dict], key: str) -> str:
    _wait_rate()
    t0 = time.time()
    r = requests.post(
        f"{API}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "HTTP-Referer": "https://github.com/mostafty/NRKarr",
                 "X-Title": "NRKarr"},
        json={"model": model, "messages": messages, "temperature": 0.2, "max_tokens": 9000,
              "reasoning": {"enabled": False}},   # thinking tokens just slow subtitles down
        timeout=150,
    )
    try:
        data = r.json()
    except Exception:
        data = {}
    err = data.get("error") if isinstance(data, dict) else None
    if r.status_code == 401 or (err and err.get("code") == 401):
        raise FatalConfig("OpenRouter rejected the API key (401).")
    if r.status_code == 402 or (err and err.get("code") == 402):
        raise FatalConfig("OpenRouter says payment/credits required for this model (402).")
    if r.status_code == 429 or (err and err.get("code") == 429):
        msg = json.dumps(err or {})[:500]
        hdr = ((err or {}).get("metadata") or {}).get("headers") or {}
        reset = hdr.get("X-RateLimit-Reset")
        if "per-day" in msg or "daily" in msg.lower():
            until = float(reset) / 1000 if reset else time.time() + 3600
            raise Blocked(until, "Daily free-model request limit reached")
        _penalize(model, 600)                         # 10 min, then 20, 40 ... up to 1 h
        raise TranslationError(f"rate limited on {model}")
    if r.status_code >= 400 or err:
        _penalize(model, 600)
        raise TranslationError(f"{model}: HTTP {r.status_code} {json.dumps(err or {})[:200]}")
    try:
        content = data["choices"][0]["message"]["content"] or ""
    except Exception:
        _cooldown[model] = time.time() + 300
        raise TranslationError(f"{model}: empty/odd response")
    took = time.time() - t0
    _latency[model] = took if model not in _latency else 0.6 * _latency[model] + 0.4 * took
    _strikes[model] = 0
    return content


# ------------------------------------------------------------------ Anthropic (Claude) provider
PRICES = {   # approximate USD per million tokens (input, output) at the time of writing - only used for the cost estimate
    "claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-4-5": (1.00, 5.00),
}
_anthropic_client = None


def provider() -> str:
    return config.get("translation_provider")


def api_key() -> str:
    return config.get("anthropic_api_key") if provider() == "anthropic" else config.get("openrouter_api_key")


def have_key() -> bool:
    return bool(api_key())


def _record_usage(model: str, in_tok: int, out_tok: int) -> None:
    import datetime as _dt
    day = _dt.date.today().isoformat()
    db.execute("""INSERT INTO usage(day,model,requests,in_tok,out_tok) VALUES (?,?,1,?,?)
                  ON CONFLICT(day,model) DO UPDATE SET requests=requests+1, in_tok=in_tok+excluded.in_tok,
                  out_tok=out_tok+excluded.out_tok""", (day, model, in_tok, out_tok))


def _chat_anthropic(model: str, messages: list[dict], key: str) -> str:
    import anthropic
    global _anthropic_client
    if _anthropic_client is None or getattr(_anthropic_client, "_nrkarr_key", None) != key:
        _anthropic_client = anthropic.Anthropic(api_key=key, max_retries=3, timeout=180.0)
        _anthropic_client._nrkarr_key = key
    t0 = time.time()
    try:
        resp = _anthropic_client.messages.create(
            model=model,
            max_tokens=12000,
            system=messages[0]["content"],
            messages=[{"role": "user", "content": messages[1]["content"]}],
            thinking={"type": "disabled"},        # plain translation: no reasoning tokens to pay for
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        raise FatalConfig(f"Anthropic rejected the API key: {getattr(e, 'message', e)}")
    except anthropic.NotFoundError as e:
        raise FatalConfig(f"Anthropic model '{model}' not found: {getattr(e, 'message', e)}")
    except anthropic.BadRequestError as e:
        msg = str(getattr(e, "message", e))
        if "credit balance" in msg.lower():
            raise FatalConfig("Anthropic account has no credit left - add credit in the Console (Billing).")
        raise TranslationError(f"{model}: {msg[:200]}")
    except anthropic.RateLimitError as e:
        wait = min(int(e.response.headers.get("retry-after", "20")), 90)
        time.sleep(wait)
        raise TranslationError(f"rate limited, waited {wait}s")
    except anthropic.APIStatusError as e:
        raise TranslationError(f"{model}: HTTP {e.status_code}")
    except anthropic.APIConnectionError as e:
        raise TranslationError(f"{model}: connection problem ({e})")
    if resp.stop_reason == "refusal":
        raise TranslationError(f"{model} declined this passage")
    text = "".join(b.text for b in resp.content if b.type == "text")
    _record_usage(model, resp.usage.input_tokens, resp.usage.output_tokens)
    took = time.time() - t0
    _latency[model] = took if model not in _latency else 0.6 * _latency[model] + 0.4 * took
    if resp.stop_reason == "max_tokens":
        raise TranslationError(f"{model}: reply cut off - lower 'cues per request' in Settings")
    return text


def _chat(model: str, messages: list[dict], key: str) -> str:
    return (_chat_anthropic if provider() == "anthropic" else _chat_openrouter)(model, messages, key)


def usage_summary() -> dict:
    rows = db.query("SELECT * FROM usage ORDER BY day DESC")
    month = __import__("datetime").date.today().strftime("%Y-%m")
    tot = {"requests": 0, "in_tok": 0, "out_tok": 0, "cost": 0.0, "today_cost": 0.0, "unpriced": []}
    today = __import__("datetime").date.today().isoformat()
    for r in rows:
        pi, po = PRICES.get(r["model"], (0, 0))
        if r["model"] not in PRICES and r["model"] not in tot["unpriced"]:
            tot["unpriced"].append(r["model"])            # a model this version has no price for: cost not counted
        c = r["in_tok"] * pi / 1e6 + r["out_tok"] * po / 1e6
        if r["day"].startswith(month):
            tot["requests"] += r["requests"]; tot["in_tok"] += r["in_tok"]; tot["out_tok"] += r["out_tok"]; tot["cost"] += c
        if r["day"] == today:
            tot["today_cost"] += c
    tot["cost"] = round(tot["cost"], 4); tot["today_cost"] = round(tot["today_cost"], 4)
    return tot


def _extract_json(text: str):
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("no JSON object found")
    blob = text[a:b + 1]
    try:
        return json.loads(blob, strict=False)          # tolerate raw line breaks inside strings
    except json.JSONDecodeError:
        # salvage whatever complete {"i":..} items exist instead of discarding the whole reply
        items = []
        for m in re.finditer(r'\{[^{}]*"i"\s*:\s*\d+[^{}]*\}', blob, flags=re.S):
            try:
                items.append(json.loads(m.group(0), strict=False))
            except json.JSONDecodeError:
                pass
        if not items:
            raise
        return {"items": items}


def _prompt(cues: list[srt.Cue], langs: list[str], ctx: str) -> list[dict]:
    names = ", ".join(f"{l} = {languages.prompt_name(l)}" for l in langs)
    system = (
        "You are a professional subtitle translator. The source is Norwegian (Bokmål/Nynorsk, often "
        "colloquial, with humour and slang) from a TV programme. Translate each subtitle cue into: "
        f"{names}.\n"
        "Rules: keep the meaning, tone and humour; keep it short enough to read as a subtitle; keep "
        "line breaks as \\n (max 2 lines); keep a leading '-' on lines that start a speaker's turn; keep "
        "HTML tags such as <i>..</i> in place; keep names unchanged (transliterate names only into "
        "languages that do not use the Latin alphabet); do not merge or split cues; translate sound descriptions in brackets too. "
        "Reply with ONLY a JSON object: {\"items\":[{\"i\":<id>" + "".join(f",\"{l}\":\"...\"" for l in langs) +
        "}, ...]} containing every id exactly once. No commentary."
    )
    user = f"Programme: {ctx}\nCues:\n" + json.dumps(
        [{"i": c.index, "t": c.text} for c in cues], ensure_ascii=False)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _wrap(text: str, width: int = 42) -> str:
    """Re-flow an over-long single-line translation into two balanced lines."""
    if "\n" in text or len(text) <= width + 8:
        return text
    mid = len(text) // 2
    left = text.rfind(" ", 0, mid + 1)
    right = text.find(" ", mid)
    cut = min([c for c in (left, right) if c > 0], key=lambda c: abs(c - mid), default=-1)
    return text if cut < 0 else text[:cut] + "\n" + text[cut + 1:]


def _translate_chunk(cues: list[srt.Cue], langs: list[str], ctx: str, key: str) -> dict[int, dict]:
    """Returns {cue index: {lang: text}}. Rotates models on failure, retries missing ids."""
    result: dict[int, dict] = {}
    pending = list(cues)
    attempts = 0
    tried_fail = 0
    while pending and attempts < 8:
        attempts += 1
        models = [m for m in candidate_models() if _cooldown.get(m, 0) < time.time()] or candidate_models()
        model = models[0]
        state["model"] = model
        try:
            content = _chat(model, _prompt(pending, langs, ctx), key)
            data = _extract_json(content)
            items = data.get("items", data) if isinstance(data, dict) else data
            got = 0
            for it in items:
                i = int(it["i"])
                if all(isinstance(it.get(l), str) and it[l].strip() for l in langs):
                    result[i] = {l: _wrap(it[l].strip()) for l in langs}
                    got += 1
            pending = [c for c in pending if c.index not in result]
            if got == 0:
                raise TranslationError(f"{model}: nothing usable returned")
            state["last_error"] = ""
        except (Blocked, FatalConfig):
            raise
        except Exception as e:
            tried_fail += 1
            state["last_error"] = str(e)[:300]
            _cooldown[model] = max(_cooldown.get(model, 0), time.time() + 120)
            db.log("warn", f"translate: {str(e)[:200]}")
            if len(pending) > 12 and tried_fail >= 2:      # model chokes on size -> halve the chunk
                half = len(pending) // 2
                result.update(_translate_chunk(pending[:half], langs, ctx, key))
                result.update(_translate_chunk(pending[half:], langs, ctx, key))
                return result
    # tolerate a handful of gaps (cue then just keeps its Norwegian text), never a broken chunk
    if len(pending) > max(2, len(cues) // 20):
        raise TranslationError(f"{len(pending)}/{len(cues)} cues could not be translated")
    return result


# ------------------------------------------------------------------ public API
def test_connection() -> dict:
    key = api_key()
    if not key:
        raise FatalConfig("No API key configured for the selected translation provider.")
    cues = [srt.Cue(1, "00:00:01,000", "00:00:02,000", ["God morgen!"]),
            srt.Cue(2, "00:00:02,000", "00:00:04,000", ["-Hvordan går det?", "-Bare bra, takk."])]
    out = _translate_chunk(cues, languages.configured() or ["en"], "connection test", key)
    return {"model": state["model"], "sample": out}


def translate_file(base_rel: str, force: bool = False, progress: Callable[[str], None] | None = None,
                   only: list[str] | None = None) -> list[str]:
    root = config.library_root()
    src = root / f"{base_rel}.no.srt"              # NRK downloads always come with <name>.no.srt
    if not src.exists():
        raise TranslationError("no Norwegian subtitle (.no.srt) next to this file")
    style = languages.style()
    langs_all = [l for l in (only or languages.configured()) if l in languages.LANGUAGES]   # `only` = per-request override
    targets = {l: root / f"{base_rel}{languages.suffix(l, style)}" for l in langs_all}
    langs = [l for l in langs_all if force or not targets[l].exists()]
    if not langs:
        return []
    raw = src.read_text(encoding="utf-8", errors="replace")
    cues = srt.parse(raw)
    if not cues:
        raise TranslationError("subtitle file has no cues")
    written = []
    if not force:           # already translated in the other style: rewrite that file instead of asking the AI again
        for l in list(langs):
            other = root / f"{base_rel}{languages.suffix(l, 'single' if style == 'dual' else 'dual')}"
            tr = _translations_from(other, cues, style == "dual")
            if tr is not None:
                _write(targets[l], cues, tr, style)
                written.append(targets[l].name)
                langs.remove(l)
        if not langs:
            return written
    key = api_key()
    if not key:
        raise FatalConfig("No API key configured for the selected translation provider (Settings).")
    size = int(config.get("chunk_cues"))
    chunks = [cues[i:i + size] for i in range(0, len(cues), size)]
    cache_key = hashlib.sha1((raw + "|" + ",".join(langs) + f"|{size}|{provider()}").encode()).hexdigest()
    ctx = Path(base_rel).name
    merged: dict[int, dict] = {}
    done = [0]

    def work(n: int) -> dict:
        row = db.one("SELECT data FROM tr_cache WHERE key=? AND chunk=?", (cache_key, n))
        if row:
            part = {int(k): v for k, v in json.loads(row["data"]).items()}
        else:
            if state["blocked_until"] > time.time():
                raise Blocked(state["blocked_until"], "waiting for daily quota")
            try:
                part = _translate_chunk(chunks[n], langs, ctx, key)
            except Blocked as b:
                state["blocked_until"] = b.until
                raise
            db.execute("INSERT OR REPLACE INTO tr_cache(key,chunk,data) VALUES (?,?,?)",
                       (cache_key, n, json.dumps(part, ensure_ascii=False)))
        done[0] += 1
        if progress:
            progress(f"{done[0]}/{len(chunks)} chunks  ({(state['model'] or '…').split('/')[-1]})")
        return part

    # 3 chunks in flight at once: the 3.5 s request pacing still keeps us under 20 req/min
    with ThreadPoolExecutor(max_workers=3) as ex:
        for part in ex.map(work, range(len(chunks))):
            merged.update(part)
    for l in langs:
        _write(targets[l], cues, {i: v[l].split("\n") for i, v in merged.items() if v.get(l)}, style)
        written.append(targets[l].name)
    db.execute("DELETE FROM tr_cache WHERE key=?", (cache_key,))
    return written


def _write(target: Path, cues: list[srt.Cue], tr: dict[int, list[str]], style: str) -> None:
    """tr = {cue index: translated lines}. A cue without a translation keeps its Norwegian text."""
    out = [srt.Cue(c.index, c.start, c.end,
                   (c.lines + tr.get(c.index, [])) if style == "dual" else (tr.get(c.index) or c.lines))
           for c in cues]
    tmp = target.with_suffix(".tmp")
    tmp.write_text(srt.dump(out), encoding="utf-8")
    tmp.replace(target)


def _translations_from(path: Path, cues: list[srt.Cue], from_single: bool) -> dict[int, list[str]] | None:
    """Translated lines per cue, read from an existing file in the other style. None if it does not fit the source."""
    if not path.exists():
        return None
    other = srt.parse(path.read_text(encoding="utf-8", errors="replace"))
    if len(other) != len(cues):
        return None
    tr = {}
    for c, o in zip(cues, other):
        if (c.start, c.end) != (o.start, o.end):
            return None
        if from_single:                                   # single -> dual: the whole cue is the translation
            lines = o.lines if o.lines != c.lines else []
        else:                                             # dual -> single: drop the Norwegian lines on top
            if o.lines[:len(c.lines)] != c.lines:
                return None
            lines = o.lines[len(c.lines):]
        if lines:
            tr[c.index] = lines
    return tr
