"""python -m harness tasks|run|replay|report"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from interfaces import INTERFACES

from .analysis import report
from .experiment import Plan, PlanError, execute, open_plan
from .fake import reference
from .run import Limits, read_log, replay, run
from .task import ROOT, TYPES, TaskError, load_task, load_tasks, validate


def check_tasks(folder: Path) -> int:
    bad = 0
    for t in load_tasks(folder):
        problems = validate(t)
        for i in INTERFACES if not problems else ():
            end = run(t, i, reference(t, i, 0))
            if not end.get("solved"):
                problems.append(f"the reference solution does not work through {i}: {end.get('problems') or end.get('why')}")
        bad += bool(problems)
        print(f"{'BAD ' if problems else 'ok  '} {t.id} (type {t.type}, {TYPES[t.type]}, {t.size})")
        for x in problems:
            print(f"     {x}")
    return bad


def replay_all(path: Path) -> int:
    folder = path if path.is_dir() else path.parent
    plan, _ = open_plan(folder)
    bad = n = 0
    for f in sorted(folder.glob("*.jsonl")) if path.is_dir() else [path]:
        events = read_log(f)
        found = replay(events, load_task(ROOT / plan.tasks / events[0]["task"]))
        differs = [x for x in found if not x.startswith("note:")]
        n, bad = n + 1, bad + bool(differs)
        for x in found:
            print(f"{f.name}: {x}")
    print(f"{n - bad} of {n} logs replay exactly")
    return bad or not n


def main() -> int:
    ap = argparse.ArgumentParser(prog="harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("tasks", help="check that tasks are sound and solvable through every interface")
    s.add_argument("folder", type=Path)
    s = sub.add_parser("run", help="start or continue an experiment")
    s.add_argument("out", type=Path, help="folder for the plan and the logs")
    s.add_argument("--tasks", required=True, help="folder of tasks, relative to the repository")
    s.add_argument("--model", required=True, help="module:function that creates the model")
    s.add_argument("--settings", type=json.loads, default={}, help="JSON passed to that function")
    s.add_argument("--prices", type=json.loads, required=True,
                   help='JSON, per million tokens: {"input": ..., "cache_read": ..., "cache_write": ..., "output": ...}')
    s.add_argument("--interfaces", default=",".join(INTERFACES))
    s.add_argument("--repeats", type=int, default=5)
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--turns", type=int, default=Limits.turns)
    s.add_argument("--jobs", type=int, default=4)
    s.add_argument("--budget", type=float, help="start no more runs once this much is spent")
    s = sub.add_parser("replay", help="repeat logged runs without the model and compare")
    s.add_argument("path", type=Path, help="a log, or the folder of an experiment")
    s = sub.add_parser("report", help="print the analysis")
    s.add_argument("folder", type=Path)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if a.cmd == "tasks":
            return 1 if check_tasks(a.folder) else 0
        if a.cmd == "replay":
            return 1 if replay_all(a.path) else 0
        if a.cmd == "report":
            print(report(a.folder))
            return 0
        plan = Plan(a.tasks, a.model, a.settings, a.prices, tuple(a.interfaces.split(",")), a.repeats, a.seed,
                    asdict(Limits(turns=a.turns)))
        got = execute(a.out, plan, a.jobs, a.budget)
        print(f"{got['done']} of {got['planned']} runs done, {got['failed']} broke down, {got['spent']:.2f} spent")
        return 0 if got["done"] == got["planned"] else 1
    except (TaskError, PlanError, OSError) as e:
        print(f"error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
