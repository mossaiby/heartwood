"""Models that need no provider, for testing the harness and the tasks.

`reference` applies a task's reference solution through whichever interface it is given. If that
works, the task can be solved through every interface. Token counts are characters / 4: they
exercise the bookkeeping and say nothing about real models.
"""
from __future__ import annotations

import json
import os
from random import Random

from heartwood import canon, check, load_text, print_def
from interfaces.json_tree import Writer

from .model import ModelError, Reply, ToolCall, Usage
from .task import Task


class Scripted:
    """Makes a fixed list of replies. A step is a list of (tool, arguments), or a Reply."""

    def __init__(self, steps: list, name: str = "scripted"):
        self.name, self.steps, self.n = name, list(steps), 0

    def complete(self, system: str, tools: list, messages: list) -> Reply:
        self.n += 1
        step = self.steps.pop(0) if self.steps else Reply("Done.")
        if not isinstance(step, Reply):
            step = Reply("", [ToolCall(f"c{self.n}.{i}", t, a) for i, (t, a) in enumerate(step)], stop="tools")
        size = lambda x: len(json.dumps(x, ensure_ascii=False)) // 4
        before = size([system, tools, messages[:-2]]) if len(messages) > 2 else 0
        total = size([system, tools, messages])
        step.usage = Usage(0, before, total - before, size([step.text, [[c.name, c.args] for c in step.calls]]))
        return step


def solve(task: Task, interface: str) -> list:
    """The tool calls that turn the task's program into the reference solution."""
    if interface in ("T", "T+"):
        calls = [("write", {"file": f"{m}.hw", "content": t}) for m, t in task.solution.items() if task.files.get(m) != t]
        return calls + [("delete", {"file": f"{m}.hw"}) for m in task.files if m not in task.solution]
    old, new = load_text(task.files)[0], load_text(task.solution)[0]
    check(old), check(new)
    was, now = old.index(), new.index()
    gone = [d for k, d in was.items() if k not in now]
    added = [d for k, d in now.items() if k not in was]
    changed = [(was[k], d) for k, d in now.items() if k in was and canon(old, was[k]) != canon(new, d)]
    if interface == "J":
        put = [{"module": d.module, "def": Writer(new, d.module).definition(d)} for d in added]
        put += [{"module": d.module, "base": f"r{a.rev}", "def": Writer(new, d.module).definition(d)} for a, d in changed]
        return [("put", {"definitions": put, "drop": [f"d{d.id}" for d in gone]})]
    script = [f"drop d{d.id}" for d in gone]
    script += [f"add {d.module}:\n{print_def(new, d)}" for d in added]
    script += [f"edit d{a.id}@r{a.rev}\ndefine:\n{print_def(new, d)}" for a, d in changed]
    return [("edit", {"script": "\n".join(script)})]


def reference(task: Task, interface: str, seed: int) -> Scripted:
    return Scripted([solve(task, interface), [("test", {})]], "fake-reference")


def flaky(task: Task, interface: str, seed: int, solves: dict | float = 0.5, extra: dict | None = None,
          outage: str = "") -> Scripted:
    """Solves only some runs, and may waste turns, to give the analysis something to find.
    `solves` is the chance of success, for all interfaces or for each; `extra` the wasted turns.
    While a file named `outage` exists, every run breaks down."""
    r = Random(f"{seed} {task.id} {interface}")
    if outage and os.path.exists(outage):
        class Broken(Scripted):
            def complete(self, *_):
                raise ModelError("simulated outage")
        return Broken([], "fake-flaky")
    chance = solves[interface] if isinstance(solves, dict) else solves
    steps: list = [[("test", {})] for _ in range((extra or {}).get(interface, 0))]
    if r.random() < chance:
        steps.append(solve(task, interface))
    return Scripted(steps, "fake-flaky")
