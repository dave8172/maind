"""Load and check a brain manifest; map files to sections."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import roles
from .models import Agent, Manifest, Section

OUTSIDE_TOOLS = {"Read", "Glob", "Grep", "WebSearch", "WebFetch"}
NEVER_OWNED_BY_OUTSIDE = {"core", "company", "rules"}
HUMAN = "human"


@lru_cache(maxsize=256)
def _glob_re(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += r"(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += r".*"
            i += 2
        elif pattern[i] == "*":
            out += r"[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += r"[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def _literal_len(pattern: str) -> int:
    m = re.search(r"[*?]", pattern)
    return len(pattern) if m is None else m.start()


def match_score(sec: Section, path: str) -> int | None:
    """Specificity of `sec` for absolute `path`, or None if it doesn't contain it."""
    root = sec.root
    if path != root and not path.startswith(root + "/"):
        return None
    rel = path[len(root) + 1:] if path != root else ""
    if any(_glob_re(p).match(rel) for p in sec.exclude):
        return None
    best = None
    for p in sec.include:
        if _glob_re(p).match(rel):
            s = len(root) * 1000 + _literal_len(p)
            best = s if best is None else max(best, s)
    return best


@dataclass
class Brain:
    m: Manifest
    path: Path  # manifest file

    @property
    def state(self) -> Path:
        return Path(self.m.brain.state)

    def agent(self, name: str) -> Agent:
        for a in self.m.agent:
            if a.name == name:
                return a
        raise KeyError(f"no agent named {name!r}")

    def section(self, name: str) -> Section:
        for s in self.m.section:
            if s.name == name:
                return s
        raise KeyError(f"no section named {name!r}")

    def charter_path(self, a: Agent) -> Path:
        p = Path(a.charter)
        return p if p.is_absolute() else (self.path.parent / p).resolve()

    def section_of(self, path: str | os.PathLike) -> Section | None:
        path = os.path.abspath(str(path))
        scored = [(s, match_score(s, path)) for s in self.m.section]
        scored = [(s, sc) for s, sc in scored if sc is not None]
        if not scored:
            return None
        scored.sort(key=lambda x: -x[1])
        if len(scored) > 1 and scored[0][1] == scored[1][1]:
            raise ValueError(f"{path} is claimed equally by sections {scored[0][0].name} and {scored[1][0].name}")
        return scored[0][0]

    def readable(self, agent: str) -> list[Section]:
        """Sections an agent may read. Rules sections only when it is named as a reader (never via "*")."""
        out = []
        for s in self.m.section:
            if s.kind == "rules":
                if agent in s.readers:
                    out.append(s)
            elif s.owner == agent or agent in s.readers or "*" in s.readers:
                out.append(s)
        return out

    def writable(self, agent: str) -> list[Section]:
        return [s for s in self.m.section if s.owner == agent and s.kind != "rules"]

    def files(self, sec: Section, max_kb: int | None = None) -> list[Path]:
        """Files that belong to `sec` (longest-match), skipping .git and symlinks."""
        root = Path(sec.root)
        if root.is_file():
            cands = [root]
        elif root.is_dir():
            cands = []
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__pycache__", ".venv")]
                for f in filenames:
                    cands.append(Path(dirpath) / f)
        else:
            return []
        out = []
        for p in cands:
            if p.is_symlink() or not p.is_file():
                continue
            if max_kb is not None and p.suffix != ".sqlite" and p.stat().st_size > max_kb * 1024:  # a database is exported, not copied
                continue
            owner = self.section_of(p)
            if owner is not None and owner.name == sec.name:
                out.append(p)
        return sorted(out)


def find_manifest(start: Path | None = None) -> Path:
    env = os.environ.get("MAIND_BRAIN")
    if env:
        return Path(env).resolve()
    cur = (start or Path.cwd()).resolve()
    for d in [cur, *cur.parents]:
        cand = d / "maind" / "brain.toml"
        if cand.is_file():
            return cand
    raise FileNotFoundError("no maind/brain.toml found upward from here; set MAIND_BRAIN")


def load(path: Path | None = None) -> Brain:
    path = path or find_manifest()
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return Brain(Manifest.model_validate(raw), Path(path).resolve())


def check(b: Brain) -> list[str]:
    """Invariants the brain must hold. Returns a list of problems (empty = fine)."""
    errs: list[str] = []
    agents = {a.name: a for a in b.m.agent}
    secs = {s.name: s for s in b.m.section}
    if len(agents) != len(b.m.agent):
        errs.append("agent names must be unique")
    if len(secs) != len(b.m.section):
        errs.append("section names must be unique")
    if HUMAN in agents:
        errs.append("no agent may be called 'human'")
    orch = agents.get(b.m.brain.orchestrator)
    if orch is None or roles.role(orch) != "orchestrator":
        errs.append("the orchestrator must be a trusted agent (v2: role orchestrator)")
    for s in b.m.section:
        if s.owner != HUMAN and s.owner not in agents:
            errs.append(f"section {s.name}: owner {s.owner!r} is not an agent or 'human'")
        for r in s.readers:
            if r != "*" and r not in agents:
                errs.append(f"section {s.name}: reader {r!r} is not an agent")
        if s.kind == "rules" and s.owner != HUMAN:
            errs.append(f"section {s.name}: rules sections are owned by the human")
        if s.kind == "core" and s.owner != HUMAN:
            errs.append(f"section {s.name}: core is owned by the human")
        a = agents.get(s.owner)
        if a and a.zone == "outside" and s.kind in NEVER_OWNED_BY_OUTSIDE:
            errs.append(f"section {s.name}: outside agent {a.name} may not own a {s.kind} section")
        if not Path(s.root).exists():
            errs.append(f"section {s.name}: root {s.root} does not exist")
        if s.outside and s.load:
            errs.append(f"section {s.name}: outside text is never loaded into a prompt")
        if s.outside and a and a.zone == "outside":
            errs.append(f"section {s.name}: outside text is written by a trusted tool, not by an outside agent")
    for a in b.m.agent:
        cp = b.charter_path(a)
        if not cp.is_file():
            errs.append(f"agent {a.name}: charter {cp} not found")
        else:
            try:
                sec = b.section_of(cp)
            except ValueError as e:
                errs.append(str(e))
                sec = None
            if sec is None or sec.kind != "rules":
                errs.append(f"agent {a.name}: its charter must sit in a rules section (owned by the human)")
        if roles.role(a) != "orchestrator":
            bad = [t for t in a.tools if t not in OUTSIDE_TOOLS and not t.startswith("mcp__")]
            if bad:
                errs.append(f"agent {a.name}: agents maind runs get read tools only, not {bad}")
        if a.findings_section:
            fs = secs.get(a.findings_section)
            if fs is None or fs.owner != a.name:
                errs.append(f"agent {a.name}: findings_section must be a section it owns")
    # every file of every section resolves to exactly one owner
    for s in b.m.section:
        try:
            for f in b.files(s):
                if f.suffix == ".sqlite":  # its text dump is the same data: same section, same readers
                    d = f.with_suffix(".sql")
                    ds = b.section_of(d) if d.is_file() else None
                    if ds is not None and ds.name != s.name:  # a wider section would show the same rows to more readers
                        errs.append(f"section {s.name}: the dump {d} sits in section {ds.name}; keep it with its database")
        except ValueError as e:
            errs.append(str(e))
    try:
        b.section_of(b.path)
        if (sec := b.section_of(b.path)) is None or sec.kind != "rules":
            errs.append("the manifest itself must sit in a rules section")
    except ValueError as e:
        errs.append(str(e))
    from .access import problems as access_problems
    errs += access_problems(b)
    errs += roles.problems(b)
    st = os.path.abspath(b.m.brain.state)
    for s in b.m.section:
        if st == s.root or st.startswith(s.root + "/"):
            if match_score(s, st + "/x") is not None:
                errs.append(f"the state folder must not sit inside section {s.name}")
    return errs
