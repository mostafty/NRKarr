"""Thin safety wrapper around nrkdownload's own download_video.

A subtitle that cannot be fetched must not lose the episode: retry once without subtitles."""
from __future__ import annotations

from pathlib import Path

import nrkdownload.nrk_tv as _nrk_tv

_upstream = _nrk_tv.download_video


def download_video(program, filename: Path) -> None:
    try:
        _upstream(program, filename)
    except Exception:
        if not program.subtitle_urls:
            raise
        Path(f"{filename}.no.srt").unlink(missing_ok=True)
        _upstream(program.model_copy(update={"subtitle_urls": []}), filename)


# nrkdownload's own download_as_episode / download_as_program look this name up at call time
_nrk_tv.download_video = download_video
