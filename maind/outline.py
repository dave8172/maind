"""Read big markdown files by section: outline first, then only the part you need."""
from __future__ import annotations

import re
from pathlib import Path

HEAD = re.compile(r"^(#{1,6})\s+(.*)")


def outline(text: str) -> list[tuple[int, int, str, int]]:
    """(line number, level, heading, chars in its own section up to the next heading)."""
    out: list[list] = []
    fence = False
    for i, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fence = not fence
        m = None if fence else HEAD.match(line)
        if m:
            out.append([i, len(m.group(1)), m.group(2).strip(), 0])
        elif out:
            out[-1][3] += len(line) + 1
    return [tuple(x) for x in out]


def section(text: str, query: str) -> str | None:
    """The first section whose heading contains `query` (case-insensitive), with its subsections."""
    lines = text.splitlines()
    heads = outline(text)
    q = query.lower()
    for idx, (ln, lvl, h, _) in enumerate(heads):
        if q in h.lower():
            end = len(lines)
            for ln2, lvl2, _, _ in heads[idx + 1:]:
                if lvl2 <= lvl:
                    end = ln2 - 1
                    break
            return "\n".join(lines[ln - 1:end]).rstrip()
    return None


def big_sections(path: Path, limit: int) -> list[tuple[int, str, int]]:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return []
    heads = outline(text)
    if not heads:
        return [(1, "(no headings)", len(text))] if len(text) > limit else []
    pre = text.find("\n#") if not text.startswith("#") else 0
    out = [(ln, h, n) for ln, _, h, n in heads if n > limit]
    if pre > limit:
        out.insert(0, (1, "(before the first heading)", pre))
    return out
