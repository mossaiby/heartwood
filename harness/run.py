"""One run: an agent works on one task through one interface. Every step is logged, and a log
can be replayed to prove that it is complete and that the results are repeatable."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import time
import traceback
from dataclasses import asdict, dataclass
from pathlib import Path

from interfaces import INTERFACES, language_guide, manual

from .model import Model, ModelError, Reply, Usage
from .task import ROOT, Task, score

MAX_OUTPUT_CHARS = 40_000  # of one tool result, the same for every interface
REPEATED = "note: you already made exactly this call, and nothing has changed since. Do something else."

SYSTEM = """You are a programmer. Change a program written in Heartwood, a language described below, as
the user asks. You can only see and change the program through the tools.

When the change is complete, reply with one short sentence and no tool call; this ends your work.
Nobody can answer questions, so decide unclear points yourself. The result must have no errors and
no holes. It is judged by tests you cannot see. You can make at most {turns} replies.

{language}
# Tools

{manual}"""


@dataclass(frozen=True)
class Limits:
    turns: int = 80
    output_tokens: int = 200_000  # over the whole run


def digest(x) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode("utf-8", "surrogatepass")).hexdigest()[:16]


@functools.lru_cache
def code_digest() -> str:
    """Changes when code that can influence a run changes. Analysis only reads finished logs."""
    h = hashlib.sha256()
    for folder in ("heartwood", "interfaces", "harness"):
        for f in sorted((ROOT / folder).rglob("*")):
            if f.suffix in (".py", ".md") and f.name not in ("analysis.py", "__main__.py"):
                h.update(f"{f.relative_to(ROOT).as_posix()}\0".encode() + f.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


@functools.lru_cache
def system_prompt(interface: str, turns: int) -> str:
    return SYSTEM.format(turns=turns, language=language_guide(), manual=manual(INTERFACES[interface]))


def clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n... {len(text) - MAX_OUTPUT_CHARS} more characters; ask for less at once"


class Log:
    """Events as lines of JSON, written at once so that a crash loses nothing."""

    def __init__(self, path: Path | None):
        self.events: list[dict] = []
        self.file = open(path, "w", encoding="utf-8", newline="\n") if path else None

    def add(self, event: str, **data) -> None:
        e = {"event": event, **data}
        self.events.append(e)
        if self.file:
            self.file.write(json.dumps(e, ensure_ascii=False) + "\n")
            self.file.flush()

    def close(self) -> None:
        if self.file:
            self.file.close()


def run(task: Task, interface: str, model: Model, limits: Limits = Limits(), log: Log | None = None,
        info: dict | None = None) -> dict:
    """Returns the final event. Its status is `scored`, or `failed` if the run does not count
    because the provider or the harness itself broke down."""
    log = log or Log(None)
    cls = INTERFACES[interface]
    system, tools = system_prompt(interface, limits.turns), cls.tools()
    log.add("start", task=task.id, task_digest=task.digest, type=task.type, size=task.size, interface=interface,
            model=model.name, limits=asdict(limits), code=code_digest(), system=digest(system), tools=digest(tools),
            info=info or {})
    try:
        end = _loop(task, cls, model, limits, log, system, tools)
    except ModelError as e:
        end = {"status": "failed", "why": f"model: {e}"}
    except Exception:  # a bug in the harness or an interface must never look like a failed agent
        end = {"status": "failed", "why": "harness: " + traceback.format_exc()}
    log.add("end", **end)
    return log.events[-1]


def _loop(task: Task, cls, model: Model, limits: Limits, log: Log, system: str, tools: list) -> dict:
    session = cls(task.files)
    # reading in the starting program is not the agent's doing
    session.times.clear()
    session.lines_parsed = 0
    messages: list[dict] = [{"role": "user", "text": task.prompt}]
    usage, model_time, tool_time = Usage(), 0.0, 0.0
    ended = "turn limit"
    turns = 0
    made: set[str] = set()  # calls since the program last changed
    while turns < limits.turns:
        turns += 1
        asked = digest(messages)
        t = time.perf_counter()
        reply = model.complete(system, tools, messages)
        spent = time.perf_counter() - t
        model_time += spent
        usage.add(reply.usage)
        # copy through JSON, so that the run goes on with exactly what the log holds
        reply = Reply.from_json(json.loads(json.dumps(reply.to_json())))
        log.add("reply", turn=turns, asked=asked, seconds=round(spent, 4), **reply.to_json())
        messages.append({"role": "assistant", **reply.to_json()})
        if reply.calls:
            results = []
            for c in reply.calls:
                t = time.perf_counter()
                output = clip(session.call(c.name, c.args))
                spent = time.perf_counter() - t
                this = digest([c.name, c.args])
                if c.name in cls.writes and not output.startswith("error:"):
                    made.clear()  # refused edits change nothing, so they do not get here
                elif this in made:
                    output += "\n" + REPEATED
                else:
                    made.add(this)
                tool_time += spent
                log.add("tool", turn=turns, id=c.id, name=c.name, output=output, seconds=round(spent, 4),
                        writes=c.name in cls.writes)
                results.append({"id": c.id, "name": c.name, "output": output})
            messages.append({"role": "tools", "results": results})
        elif reply.stop == "length":
            messages.append({"role": "user", "text": "Your reply was cut off. Please go on."})
        elif reply.stop == "end" and not reply.text.strip():
            messages.append({"role": "user", "text": "Your reply was empty. Go on with a tool call, or say in one sentence that you are done."})
        else:
            ended = "refused" if reply.stop == "refused" else "done"
            break
        if usage.output >= limits.output_tokens:
            ended = "token limit"
            break
    files = session.files()
    s = score(task, files)
    return {"status": "scored", "solved": s.solved, "problems": s.problems, "ended": ended, "turns": turns,
            "usage": asdict(usage), "files": files, "seconds": {
                "model": round(model_time, 4), "tools": round(tool_time, 4),
                **{k: round(v, 6) for k, v in sorted(session.times.items())}},
            "lines_parsed": session.lines_parsed}


# ---- replay ----------------------------------------------------------------

class Recorded:
    """Gives the replies of a log again, after checking that it is asked the same."""

    def __init__(self, events: list[dict]):
        self.name = events[0]["model"]
        self.replies = [e for e in events if e["event"] == "reply"]

    def complete(self, system: str, tools: list, messages: list) -> Reply:
        if not self.replies:
            raise ModelError("the log has no more replies")
        e = self.replies.pop(0)
        if e["asked"] != digest(messages):
            raise ModelError(f"the conversation differs before reply {e['turn']}")
        return Reply.from_json(e)


def read_log(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _comparable(e: dict) -> dict:
    return {k: v for k, v in e.items() if k != "seconds"}


def replay(events: list[dict], task: Task) -> list[str]:
    """Run a log again without the model. Returns the differences; none means it is exact."""
    start = events[0]
    if events[-1]["event"] != "end" or events[-1]["status"] != "scored":
        return ["the run did not finish, so there is nothing to compare"]
    if start["task_digest"] != task.digest:
        return ["the task has changed since this run"]
    log = Log(None)
    run(task, start["interface"], Recorded(events), Limits(**start["limits"]), log, start["info"])
    out = []
    if start["code"] != code_digest():
        out.append("note: the code has changed since this run")
    for i, (a, b) in enumerate(zip(events, log.events)):
        a, b = _comparable(a), _comparable(b)
        if i == 0:  # changed code is reported above; it only matters if results differ
            a.pop("code"), b.pop("code")
        if a != b:
            keys = [k for k in {**a, **b} if a.get(k) != b.get(k)]
            out.append(f"event {i} ({a['event']}) differs in {', '.join(keys)}")
            break
    if len(events) != len(log.events):
        out.append(f"{len(events)} events were logged, but the replay has {len(log.events)}")
    return out


def save_run(path: Path, *args, **kw) -> dict:
    """Run and write the log to `path`. A log under its final name is always complete;
    one that failed is kept next to it, with the reason."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    log = Log(part)
    try:
        end = run(*args, log=log, **kw)
    finally:
        log.close()
    if end["status"] == "scored":
        os.replace(part, path)
    else:
        n = len(list(path.parent.glob(path.stem + ".failed*")))
        os.replace(part, path.with_suffix(f".failed{n + 1}"))
    return end
