"""What the four interfaces share: tool definitions, message format, and running tests.

An interface holds one program and offers named tools. The harness passes `tools()` to the
model, sends each tool call to `call()`, and returns the resulting text.
"""
from __future__ import annotations

import time
from collections import defaultdict
from contextlib import contextmanager

from heartwood import Diag, Program, run_tests
from heartwood.query import EditError

MAX_DIAGS = 20
MAX_LINES = 400
STR = {"type": "string"}
BOOL = {"type": "boolean"}


def names_of(what: str) -> dict:
    return {"type": "array", "items": STR, "description": what}


def tool(desc: str, **params: dict):
    """Mark a method as a tool. A parameter whose schema has "optional" may be left out."""
    def mark(f):
        f.tool = (desc, params)
        return f
    return mark


def _fits(v, schema: dict) -> bool:
    kinds = {"string": str, "boolean": bool, "array": list, "object": dict}
    kind = schema.get("type")
    if kind and not isinstance(v, kinds[kind]):
        return False
    if kind == "array" and "items" in schema:
        return all(_fits(x, schema["items"]) for x in v)
    if kind == "object":
        props = schema.get("properties", {})
        return all(k in v for k in schema.get("required", ())) and all(k in props and _fits(x, props[k]) for k, x in v.items())
    return True


class Interface:
    name = ""
    by = "text"       # how messages point at code: file and line, or definition and handle
    guide = ""        # how to use the tools
    writes: frozenset[str] = frozenset()  # tools that change the program; all others only read
    examples: list = []  # [(what it shows, [(tool, arguments), ...])], run by the manual builder

    def __init__(self):
        self.times: dict[str, float] = defaultdict(float)  # seconds spent, by kind of work
        self.lines_parsed = 0  # to estimate what a fast parser would have needed

    @contextmanager
    def timed(self, kind: str):
        t = time.perf_counter()
        try:
            yield
        finally:
            self.times[kind] += time.perf_counter() - t

    # -- to be provided
    program: Program | None  # the last program that could be read

    def diags(self) -> list[Diag]:
        """Current messages. Always empty of errors where invalid edits are refused."""
        raise NotImplementedError

    def files(self) -> dict[str, str]:
        """The program as text, for scoring."""
        raise NotImplementedError

    # -- tools
    @classmethod
    def _methods(cls) -> dict:
        found = {n: getattr(cls, n) for n in dir(cls) if hasattr(getattr(cls, n), "tool")}
        return {n.removeprefix("t_"): f for n, f in found.items()}

    @classmethod
    def tools(cls) -> list[dict]:
        """Name, description and JSON schema of every tool."""
        out = []
        for name, f in sorted(cls._methods().items()):
            desc, params = f.tool
            props = {k: {a: b for a, b in v.items() if a != "optional"} for k, v in params.items()}
            out.append({"name": name, "description": desc, "input_schema": {
                "type": "object", "properties": props,
                "required": [k for k, v in params.items() if not v.get("optional")], "additionalProperties": False}})
        return out

    def call(self, name: str, args: dict) -> str:
        """Run a tool. Mistakes by the agent come back as text starting with `error:`."""
        f = self._methods().get(name)
        if not f:
            return f"error: there is no tool `{name}`; the tools are {', '.join(sorted(self._methods()))}"
        if not isinstance(args, dict):
            return "error: the arguments are not a valid JSON object"
        params = f.tool[1]
        for k, schema in params.items():
            if k not in args and not schema.get("optional"):
                return f"error: {name} needs `{k}`"
        for k, v in args.items():
            if k not in params:
                return f"error: {name} has no parameter `{k}`; it takes {', '.join(params) or 'none'}"
            if not _fits(v, params[k]):
                return f"error: `{k}` does not have the expected form: {params[k]}"
        try:
            return f(self, **args)
        except EditError as e:
            return f"error: {e}"

    # -- messages
    def place(self, d: Diag, p: Program | None) -> str:
        return d.render(p, self.by)

    def report(self, diags: list[Diag], p: Program | None) -> str:
        """The messages and their number, in the same form for every interface."""
        errors = [d for d in diags if d.is_error]
        shown = (errors + [d for d in diags if not d.is_error])[:MAX_DIAGS]
        lines = [self.place(d, p) for d in shown]
        if len(diags) > len(shown):
            lines.append(f"... {len(diags) - len(shown)} more")
        holes = len(diags) - len(errors)
        lines.append(f"{len(errors)} errors" + (f", {holes} holes" if holes else ""))
        return "\n".join(lines)

    @staticmethod
    def clip(lines: list[str], hint: str) -> str:
        if len(lines) <= MAX_LINES:
            return "\n".join(lines)
        return "\n".join(lines[:MAX_LINES] + [f"... {len(lines) - MAX_LINES} more lines; {hint}"])

    @tool("Run the program's tests. Shows failures and the number passed.",
          match={**STR, "optional": True, "description": "only tests whose name contains this"})
    def t_test(self, match: str = "") -> str:
        diags = self.diags()
        if any(d.is_error for d in diags):
            return "error: fix the errors before running tests\n" + self.report(diags, self.program)
        with self.timed("tests"):
            results = run_tests(self.program, match)
        if not results:
            return "error: no test matches"
        out = [f"FAIL {r.name}\n  {r.code}: {r.msg}\n  at {' < '.join(r.trace)}" for r in results if not r.ok]
        shown = out[:MAX_DIAGS] + ([f"... {len(out) - MAX_DIAGS} more"] if len(out) > MAX_DIAGS else [])
        return "\n".join(shown + [f"{len(results) - len(out)} passed, {len(out)} failed"])
