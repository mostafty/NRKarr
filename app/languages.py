"""Languages subtitles can be translated into, and how translated subtitle files are named.

Two styles (Settings → Subtitle style):
    dual    <base>.no-<code>.srt   every cue: the Norwegian line(s) with the translation underneath
    single  <base>.<code>.srt      every cue: the translation only
"""
from __future__ import annotations

from . import config

# ISO 639-1 code -> English name (what the AI is asked to translate into)
LANGUAGES: dict[str, str] = {
    "ar": "Arabic", "bg": "Bulgarian", "bn": "Bengali", "bs": "Bosnian", "ca": "Catalan", "cs": "Czech",
    "da": "Danish", "de": "German", "el": "Greek", "en": "English", "es": "Spanish", "et": "Estonian",
    "fa": "Persian (Farsi)", "fi": "Finnish", "fr": "French", "he": "Hebrew", "hi": "Hindi", "hr": "Croatian",
    "hu": "Hungarian", "id": "Indonesian", "is": "Icelandic", "it": "Italian", "ja": "Japanese", "ko": "Korean",
    "ku": "Kurdish (Kurmanji)", "lt": "Lithuanian", "lv": "Latvian", "ms": "Malay", "nl": "Dutch", "pl": "Polish",
    "ps": "Pashto", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "sk": "Slovak", "sl": "Slovenian",
    "so": "Somali", "sq": "Albanian", "sr": "Serbian", "sv": "Swedish", "sw": "Swahili", "ta": "Tamil",
    "th": "Thai", "ti": "Tigrinya", "tl": "Tagalog (Filipino)", "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu",
    "vi": "Vietnamese", "zh": "Chinese (Simplified)",
}
# extra guidance for the translator where plain names are not enough
HINTS: dict[str, str] = {"ar": "Modern Standard Arabic, natural spoken-subtitle style"}
STYLES = ("dual", "single")


def name(code: str) -> str:
    return LANGUAGES.get(code, code)


def prompt_name(code: str) -> str:
    n = name(code)
    return f"{n} ({HINTS[code]})" if code in HINTS else n


def configured() -> list[str]:
    return [l for l in config.get("translate_languages") if l in LANGUAGES]


def style() -> str:
    s = config.get("subtitle_style")
    return s if s in STYLES else "dual"


def suffix(code: str, style_: str | None = None) -> str:
    return f".no-{code}.srt" if (style_ or style()) == "dual" else f".{code}.srt"


def describe() -> list[dict]:
    """The configured languages for the UI."""
    return [{"code": l, "name": name(l)} for l in configured()]
