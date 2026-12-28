"""From logs to an answer: a table per interface, comparisons with intervals, and the decision
rule from the design, which was fixed before any run."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from random import Random

from .experiment import Plan, cost, log_path, open_plan
from .run import REPEATED, read_log
from .task import TYPES

# the decision rule (design, section 8)
DECIDING_TYPES = (3, 4, 5, 6)
MIN_TASKS = 20  # of the deciding types; a pilot must not lead to a conclusion
MIN_SAVING = 0.20
MAX_SUCCESS_LOSS = 0.05
SAMPLES = 4000
# Measured on Python's own parser and compiler, written in C: 131,000 lines in 0.55 s
NATIVE_SECONDS_PER_LINE = 0.55 / 131_000


@dataclass
class Run:
    task: str
    type: int
    size: str
    interface: str
    solved: bool
    ended: str
    cost: float
    usage: dict
    turns: int
    edits: int
    rejected: int      # edits refused, or leaving errors in the program
    read_chars: int    # tool results of reading tools
    write_chars: int   # arguments of writing tools
    seconds: dict
    lines_parsed: int
    repeated: int = 0  # calls made again although nothing had changed


def summarize(events: list[dict], plan: Plan) -> Run:
    start, end = events[0], events[-1]
    tools = [e for e in events if e["event"] == "tool"]
    wrote = {e["id"] for e in tools if e["writes"]}
    calls = [c for e in events if e["event"] == "reply" for c in e["calls"]]
    bad = lambda out: out.startswith("error") or not any(x.startswith("0 errors") for x in out.splitlines()[-1:])
    return Run(start["task"], start["type"], start["size"], start["interface"], end["solved"], end["ended"], cost(end, plan),
               end["usage"], end["turns"], len(wrote), sum(e["writes"] and bad(e["output"]) for e in tools),
               sum(len(e["output"]) for e in tools if not e["writes"]),
               sum(len(json.dumps(c["args"], ensure_ascii=False)) for c in calls if c["id"] in wrote),
               end["seconds"], end["lines_parsed"], sum(e["output"].endswith(REPEATED) for e in tools))


def load_runs(folder: Path) -> tuple[Plan, list[Run], int]:
    """The plan, the finished runs, and how many are missing."""
    plan, _ = open_plan(folder)
    paths = [log_path(folder, *r) for r in plan.runs()]
    runs = [summarize(read_log(f), plan) for f in paths if f.exists()]
    return plan, runs, len(paths) - len(runs)


# ---- comparing -------------------------------------------------------------

def per_solved(spent: float, solved: int) -> float:
    return spent / solved if solved else math.inf


def saving(a: float, b: float) -> float:
    """How much less a costs than b, as a share of b."""
    if math.isinf(a) and math.isinf(b):
        return 0.0
    if math.isinf(a):
        return -math.inf
    return 1.0 if math.isinf(b) else 1 - a / b if b else 0.0


@dataclass
class Comparison:
    a: str
    b: str
    saving: float                  # of a over b, in cost per solved task
    low: float
    high: float
    success: float                 # difference in success rate, a minus b
    success_low: float
    success_high: float

    @property
    def clear(self) -> bool:
        """a clearly beats b, in the sense of the decision rule."""
        return self.saving >= MIN_SAVING and self.low > 0 and self.success >= -MAX_SUCCESS_LOSS

    def __str__(self) -> str:
        return (f"{self.a} against {self.b}: {self.saving:+.0%} cost saved per solved task"
                f" (95% interval {self.low:+.0%} to {self.high:+.0%}), success {100 * self.success:+.0f} points"
                f" ({100 * self.success_low:+.0f} to {100 * self.success_high:+.0f})")


def compare(runs: list[Run], a: str, b: str, seed: int = 1, samples: int = SAMPLES) -> Comparison:
    """Resamples whole tasks, because repeats of one task are not independent evidence."""
    cells: dict[str, dict[str, list[float]]] = defaultdict(lambda: {a: [0, 0, 0], b: [0, 0, 0]})
    for r in runs:
        if r.interface in (a, b):
            c = cells[r.task][r.interface]
            c[0] += r.cost
            c[1] += r.solved
            c[2] += 1
    rows = [(*c[a], *c[b]) for _, c in sorted(cells.items()) if c[a][2] and c[b][2]]
    if not rows:
        raise ValueError(f"no task was done with both {a} and {b}")

    def measure(rows: list) -> tuple[float, float]:
        spent_a, solved_a, runs_a, spent_b, solved_b, runs_b = map(sum, zip(*rows))
        return saving(per_solved(spent_a, solved_a), per_solved(spent_b, solved_b)), solved_a / runs_a - solved_b / runs_b
    r = Random(seed)
    boot = [measure(r.choices(rows, k=len(rows))) for _ in range(samples)]

    def interval(i: int) -> tuple[float, float]:
        xs = sorted(x[i] for x in boot)
        return xs[int(0.025 * len(xs))], xs[min(len(xs) - 1, int(0.975 * len(xs)))]
    return Comparison(a, b, *_pair(measure(rows)[0], interval(0)), *_pair(measure(rows)[1], interval(1)))


def _pair(x: float, ends: tuple[float, float]) -> tuple[float, float, float]:
    return (x, *ends)


def decide(runs: list[Run], missing: int = 0) -> tuple[str, list[Comparison]]:
    """The conclusion of the design's decision rule."""
    some = [r for r in runs if r.type in DECIDING_TYPES]
    done = [{r.task for r in some if r.interface == i} for i in ("T", "T+", "G")]
    if missing and not (done[0] & done[1] and done[0] & done[2] and done[1] & done[2]):
        return f"Not yet: {missing} planned runs are missing.", []
    if not {"T", "T+", "G"} <= {r.interface for r in some}:
        return "Not possible: this needs T, T+ and G on task types 3 to 6.", []
    g_plus, g_text, plus_text = found = [compare(some, *x) for x in (("G", "T+"), ("G", "T"), ("T+", "T"))]
    if missing:
        return f"Not yet: {missing} planned runs are missing.", found
    tasks = len(done[0] & done[1] & done[2])
    if tasks < MIN_TASKS:
        return f"None: {tasks} tasks of types 3 to 6 are too few; the rule needs {MIN_TASKS}.", found
    if g_plus.clear:
        return "Build the graph language: G clearly beats T+.", found
    if abs(g_plus.saving) < MIN_SAVING and g_text.clear and plus_text.clear:
        return "Build semantic tools for an existing language: G is close to T+, and both clearly beat T.", found
    if not g_text.clear and not plus_text.clear:
        return "Stop, or rethink the idea: neither G nor T+ clearly beats T.", found
    return "Inconclusive: add tasks before deciding.", found


# ---- report ----------------------------------------------------------------

def _table(rows: list[list[str]]) -> list[str]:
    wide = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    line = lambda r: "| " + " | ".join(x.ljust(w) for x, w in zip(r, wide)) + " |"
    return [line(rows[0]), "|" + "|".join("-" * (w + 2) for w in wide) + "|", *map(line, rows[1:])]


def report(folder: Path) -> str:
    """The whole analysis as Markdown."""
    plan, runs, missing = load_runs(folder)
    if not runs:
        return "No finished runs yet."
    names = [i for i in plan.interfaces if any(r.interface == i for r in runs)]
    by = {i: [r for r in runs if r.interface == i] for i in names}
    mean = lambda rs, f: sum(f(r) for r in rs) / len(rs)
    money = lambda x: "none solved" if math.isinf(x) else f"{x:.4f}"

    def group_cost(rs: list[Run]) -> str:
        return money(per_solved(sum(r.cost for r in rs), sum(r.solved for r in rs))) if rs else "-"
    out = [f"# Results of {folder.name}", "",
           f"Model `{plan.model}` with {json.dumps(plan.settings)}. {len(runs)} runs finished, {missing} missing.", ""]
    if plan.model.startswith("harness.fake:"):
        out += ["**These runs used a fake model. The numbers test the harness and mean nothing else.**", ""]
    rows = [["", *names]]
    for label, f in [
        ("Runs", lambda rs: str(len(rs))),
        ("Solved", lambda rs: f"{mean(rs, lambda r: r.solved):.0%}"),
        ("Cost per solved task", group_cost),
        ("Cost per run", lambda rs: money(mean(rs, lambda r: r.cost))),
        ("Input tokens, new", lambda rs: f"{mean(rs, lambda r: r.usage['input'] + r.usage['cache_write']):,.0f}"),
        ("Input tokens, cached", lambda rs: f"{mean(rs, lambda r: r.usage['cache_read']):,.0f}"),
        ("Output tokens", lambda rs: f"{mean(rs, lambda r: r.usage['output']):,.0f}"),
        ("Replies", lambda rs: f"{mean(rs, lambda r: r.turns):.1f}"),
        ("Repeated calls", lambda rs: f"{mean(rs, lambda r: r.repeated):.1f}"),
        ("Edits", lambda rs: f"{mean(rs, lambda r: r.edits):.1f}"),
        ("Edits with errors", lambda rs: f"{mean(rs, lambda r: r.rejected):.1f}"),
        ("Characters read", lambda rs: f"{mean(rs, lambda r: r.read_chars):,.0f}"),
        ("Characters written", lambda rs: f"{mean(rs, lambda r: r.write_chars):,.0f}"),
        ("Stopped by a limit", lambda rs: str(sum("limit" in r.ended for r in rs))),
    ]:
        rows.append([label, *[f(by[i]) for i in names]])
    out += ["Per run, on average:", "", *_table(rows), "", "## By task type", ""]
    rows = [["Cost per solved task (share solved)", *names]]
    for t in sorted({r.type for r in runs}):
        cells = [[r for r in by[i] if r.type == t] for i in names]
        rows.append([f"{t}. {TYPES[t]}", *[f"{group_cost(c)} ({mean(c, lambda r: r.solved):.0%})" if c else "-" for c in cells]])
    out += [*_table(rows), ""]

    answer, found = decide(runs, missing)
    if plan.model.startswith("harness.fake:"):
        answer = "None: these runs used a fake model."
    out += ["## Decision", "", f"**{answer}**", ""]
    if found:
        out += [f"On task types 3 to 6, {len({r.task for r in runs if r.type in DECIDING_TYPES})} tasks:", ""]
        out += [f"- {c}" for c in found] + [""]

    # H4: parsing as a share of the time to a result
    rows = [["Share of all time", *names]]

    def total(rs: list[Run]) -> float:
        return sum(r.seconds["model"] + r.seconds["tools"] for r in rs) or 1.0
    for label, f in [
        ("Model", lambda rs: sum(r.seconds["model"] for r in rs)),
        ("Parsing, as measured", lambda rs: sum(r.seconds.get("parse", 0) for r in rs)),
        ("Parsing, with a fast parser", lambda rs: sum(r.lines_parsed for r in rs) * NATIVE_SECONDS_PER_LINE),
        ("Checking", lambda rs: sum(r.seconds.get("check", 0) for r in rs)),
        ("Tests", lambda rs: sum(r.seconds.get("tests", 0) for r in rs)),
    ]:
        rows.append([label, *[f"{f(by[i]) / total(by[i]):.3%}" for i in names]])
    out += ["## Where the time goes (H4)", "", *_table(rows), "",
            "The fast parser is an estimate: lines read, at the speed of Python's own parser and compiler.", ""]
    return "\n".join(out)
