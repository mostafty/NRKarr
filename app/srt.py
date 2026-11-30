"""Tiny, tolerant SRT reader/writer."""
from __future__ import annotations

import re
from dataclasses import dataclass

_TIME = re.compile(r"^\s*(\d+:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d+:\d{2}:\d{2}[,.]\d{3})(.*)$")


@dataclass
class Cue:
    index: int
    start: str
    end: str
    lines: list[str]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def parse(raw: str) -> list[Cue]:
    raw = raw.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = block.split("\n")
        # find the timing line (first or second line of the block)
        for i, ln in enumerate(lines[:3]):
            m = _TIME.match(ln)
            if m:
                text = [l for l in lines[i + 1:] if l.strip() != ""]
                cues.append(Cue(len(cues) + 1, m.group(1).replace(".", ","), m.group(2).replace(".", ","), text))
                break
    return cues


def dump(cues: list[Cue]) -> str:
    out = []
    for n, c in enumerate(cues, 1):
        out.append(f"{n}\n{c.start} --> {c.end}\n" + "\n".join(c.lines) + "\n")
    return "\n".join(out)
