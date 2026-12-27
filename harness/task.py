"""Tasks: what the agent is asked, what it starts from, and how the result is judged.

A task is a folder with
  task.json   type (1-6), size, program (a folder of .hw files), checks, and two lists of text
              edits: `start` turns the program into the starting point, and `solution` turns the
              starting point into a reference solution
  prompt.md   what the agent is told
  hidden.hw   tests the agent never sees
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from heartwood import check, load_text, run_tests
from heartwood.printer import Printer
from heartwood.query import EditError, locate

ROOT = Path(__file__).parent.parent
HIDDEN = "hidden_tests"  # module name of the hidden tests while scoring
TYPES = {1: "new function", 2: "new feature", 3: "local fix", 4: "rename or move", 5: "signature change", 6: "spreading change"}


class TaskError(Exception):
    pass


@dataclass(frozen=True)
class Task:
    id: str
    type: int
    size: str
    prompt: str
    files: dict[str, str]     # the starting program: module -> text
    solution: dict[str, str]
    hidden: str
    checks: list[dict]

    @property
    def digest(self) -> str:
        """Changes when anything about the task changes."""
        parts = [self.id, self.type, self.size, self.prompt, self.files, self.solution, self.hidden, self.checks]
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def _edited(files: dict[str, str], edits: list[dict], where: str) -> dict[str, str]:
    out = dict(files)
    for i, e in enumerate(edits, 1):
        m = e["file"].removesuffix(".hw")
        n = out.get(m, "").count(e["old"])
        if n != 1:
            raise TaskError(f"{where} edit {i}: the old text occurs {n} times in {e['file']}")
        out[m] = out[m].replace(e["old"], e["new"])
    return out


def load_task(path: Path) -> Task:
    j = json.loads((path / "task.json").read_text(encoding="utf-8"))
    unknown = set(j) - {"type", "size", "program", "checks", "start", "solution"}
    if unknown or j.get("type") not in TYPES:
        raise TaskError(f"{path.name}: unknown keys {sorted(unknown)} or type {j.get('type')}")
    folder = ROOT / j["program"]
    program = {f.stem: f.read_text(encoding="utf-8") for f in sorted(folder.glob("*.hw"))}
    if not program:
        raise TaskError(f"{path.name}: no program in {j['program']}")
    start = _edited(program, j.get("start", []), f"{path.name}: start")
    return Task(path.name, j["type"], j["size"], (path / "prompt.md").read_text(encoding="utf-8").strip(), start,
                _edited(start, j["solution"], f"{path.name}: solution"),
                (path / "hidden.hw").read_text(encoding="utf-8"), j.get("checks", []))


def load_tasks(folder: Path) -> list[Task]:
    tasks = [load_task(f.parent) for f in sorted(folder.glob("*/task.json"))]
    if not tasks:
        raise TaskError(f"no tasks in {folder}")
    return tasks


# ---- scoring ---------------------------------------------------------------

@dataclass
class Score:
    solved: bool
    problems: list[str] = field(default_factory=list)


def _check(p, c: dict) -> str | None:
    """The problem found by one structural check, or None."""
    kind = next(iter(c))
    if kind not in ("exists", "absent", "signature"):
        raise TaskError(f"unknown check {c}")
    name = c[kind]
    try:
        # by full name only, so that a definition in another module does not count
        d, member, _ = locate(p, name)
        found = name == (f"{d.qname}.{member.name}" if member else d.qname)
    except EditError:
        found = False
    if kind == "absent":
        return f"{name} still exists" if found else None
    if not found:
        return f"{name} does not exist"
    if kind == "signature":
        shown = Printer(p, d.module).signature(d)
        return None if shown == c["is"] else f"{name} is `{shown}`, not `{c['is']}`"
    return None


def score(task: Task, files: dict[str, str]) -> Score:
    """Judge a finished program. Everything must hold: no errors, no holes, checks, hidden tests."""
    if HIDDEN in files:
        return Score(False, [f"the program has its own module {HIDDEN}"])
    p, diags = load_text(files)
    diags = diags or check(p)
    if diags:
        return Score(False, [d.render(p) for d in diags[:10]])
    problems = [x for c in task.checks if (x := _check(p, c))]
    p, diags = load_text({**files, HIDDEN: task.hidden})
    diags = diags or check(p)
    if diags:  # for example, a function that should exist has other parameters
        return Score(False, problems + [d.render(p) for d in diags[:10]])
    results = run_tests(p, HIDDEN + ".")
    problems += [f"{r.name}: {r.msg}" for r in results if not r.ok]
    return Score(not problems, problems)


def validate(task: Task) -> list[str]:
    """What is wrong with a task. The reference must pass; the untouched program must not."""
    out = []
    p, diags = load_text(task.files)
    diags = diags or check(p)
    if diags:
        out.append("the starting program is not valid: " + diags[0].render(p))
    if "test " not in task.hidden:
        out.append("there are no hidden tests")
    s = score(task, task.solution)
    if not s.solved:
        out.append(f"the reference solution fails: {'; '.join(s.problems)}")
    else:
        # an agent that keeps the program's own tests passing should not be misled by them
        q, _ = load_text(task.solution)
        check(q)
        out += [f"with the reference solution, a visible test fails: {r.name}" for r in run_tests(q) if not r.ok]
    if score(task, task.files).solved:
        out.append("the untouched program already passes")
    return out
