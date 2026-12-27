"""Many runs: every task through every interface, several times, in random order.

An experiment is a folder with plan.json and one log per run. The plan is fixed when the folder
is created. Starting again continues where it stopped, and repeats runs that failed.
"""
from __future__ import annotations

import json
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path
from random import Random

from interfaces import INTERFACES

from .model import Usage, make_model
from .run import Limits, code_digest, read_log, save_run
from .task import ROOT, load_task, load_tasks


class PlanError(Exception):
    pass


@dataclass(frozen=True)
class Plan:
    tasks: str                       # folder, relative to the repository
    model: str                       # "module:function"
    settings: dict = field(default_factory=dict)
    prices: dict = field(default_factory=dict)  # per million tokens: input, cache_read, cache_write, output
    interfaces: tuple[str, ...] = tuple(INTERFACES)
    repeats: int = 5
    seed: int = 1
    limits: dict = field(default_factory=lambda: asdict(Limits()))

    def runs(self) -> list[tuple[str, str, int]]:
        """(task, interface, repeat), in the random order they are started in."""
        ids = [t.id for t in load_tasks(ROOT / self.tasks)]
        out = [(t, i, n) for t in ids for i in self.interfaces for n in range(1, self.repeats + 1)]
        Random(self.seed).shuffle(out)
        return out


def log_path(folder: Path, task: str, interface: str, repeat: int) -> Path:
    return folder / f"{task}.{interface.replace('+', 'plus')}.{repeat}.jsonl"


def open_plan(folder: Path) -> tuple[Plan, dict]:
    """The plan, and the versions of code and tasks it was made with."""
    j = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    versions = j.pop("versions")
    return Plan(**{**j, "interfaces": tuple(j["interfaces"])}), versions


def create(folder: Path, plan: Plan) -> None:
    if set(plan.prices) != set(asdict(Usage())) or any(v < 0 for v in plan.prices.values()):
        raise PlanError(f"prices must be given for {', '.join(asdict(Usage()))}")
    if not plan.interfaces or not set(plan.interfaces) <= set(INTERFACES) or plan.repeats < 1:
        raise PlanError(f"use interfaces out of {', '.join(INTERFACES)}, and at least one repeat")
    folder.mkdir(parents=True, exist_ok=True)
    versions = _versions(plan)
    text = json.dumps({**asdict(plan), "versions": versions}, indent=2)
    if (folder / "plan.json").exists():
        old, was = open_plan(folder)
        if json.loads(json.dumps(asdict(old))) != json.loads(json.dumps(asdict(plan))):
            raise PlanError(f"{folder} already holds an experiment with another plan")
        if was != versions:
            raise PlanError(f"the code or the tasks changed since {folder} was started; mixing versions would"
                            " spoil the comparison, so use a new folder")
        return
    (folder / "plan.json").write_text(text, encoding="utf-8")


def _versions(plan: Plan) -> dict:
    return {"code": code_digest(), "tasks": {t.id: t.digest for t in load_tasks(ROOT / plan.tasks)}}


def _one(folder: Path, plan: Plan, task_id: str, interface: str, repeat: int) -> dict:
    task = load_task(ROOT / plan.tasks / task_id)
    model = make_model(plan.model, plan.settings, task, interface, plan.seed * 1000 + repeat)
    end = save_run(log_path(folder, task_id, interface, repeat), task, interface, model, Limits(**plan.limits),
                   info={"repeat": repeat})
    return {k: end.get(k) for k in ("status", "why", "solved", "usage")}


def execute(folder: Path, plan: Plan, jobs: int = 4, budget: float | None = None, report=print) -> dict:
    """Do the runs that are missing. With a budget, start no run once it is spent; runs already
    going are finished, so the total can exceed it by up to `jobs` runs."""
    create(folder, plan)
    every = plan.runs()
    todo = [r for r in every if not log_path(folder, *r).exists()]
    spent = sum(cost(e, plan) for r in every if (f := log_path(folder, *r)).exists() for e in [read_log(f)[-1]])
    count = {"planned": len(every), "done": len(every) - len(todo), "failed": 0}
    in_a_row = 0
    with ProcessPoolExecutor(max(1, jobs)) as pool:
        going: dict = {}
        while todo or going:
            stop = budget is not None and spent >= budget or in_a_row >= 5
            while todo and len(going) < jobs and not stop:
                r = todo.pop(0)
                going[pool.submit(_one, folder, plan, *r)] = r
            if not going:
                break
            for f in wait(going, return_when=FIRST_COMPLETED).done:
                r, end = going.pop(f), f.result()
                name = f"{r[0]} {r[1]} #{r[2]}"
                if end["status"] == "scored":
                    in_a_row = 0
                    count["done"] += 1
                    spent += cost(end, plan)
                    report(f"[{count['done']}/{len(every)}] {name}: {'solved' if end['solved'] else 'not solved'}")
                else:
                    in_a_row += 1
                    count["failed"] += 1
                    report(f"{name}: does not count, {end['why'].strip().splitlines()[-1]}")
    if in_a_row >= 5:
        report("stopped: five runs in a row broke down")
    elif todo:
        report(f"stopped: the budget is spent ({spent:.2f} of {budget:.2f})")
    return {**count, "spent": spent}


def cost(end: dict, plan: Plan) -> float:
    return Usage(**end["usage"]).cost(plan.prices)
