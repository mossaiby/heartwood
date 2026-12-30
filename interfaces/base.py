"""What the four interfaces share: tool definitions, message format, and running tests.

An interface holds one program and offers named tools. The harness passes `tools()` to the
model, sends each tool call to `call()`, and returns the resulting text.
"""
from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from contextlib import contextmanager

from heartwood import Diag, Program, run_tests
from heartwood.query import EditError

MAX_DIAGS = 20
MAX_LINES = 400
STR = {"type": "string"}
BOOL = {"type": "boolean"}
# other names that agents use for a parameter, accepted wherever a tool has that parameter
ALIASES = {"file": ("file_path", "filePath", "filepath", "file_name", "fileName", "filename", "path")}


def names_of(what: str) -> dict:
    return {"type": "array", "items": STR, "description": what}


def tool(desc: str, **params: dict):
    """Mark a method as a tool. A parameter whose schema has "optional" may be left out."""
    def mark(f):
        f.tool = (desc, params)
        return f
    return mark


KINDS = {"string": (str, "a text"), "boolean": (bool, "true or false"), "array": (list, "a list"), "object": (dict, "an object")}


def _misfit(v, schema: dict, what: str) -> str:
    """What is wrong with a value, or nothing if it has the form that the schema asks for."""
    kind = schema.get("type")
    if kind and not isinstance(v, KINDS[kind][0]):
        return f"{what} must be {KINDS[kind][1]}"
    if kind == "array" and "items" in schema:
        return next((w for i, x in enumerate(v, 1) if (w := _misfit(x, schema["items"], f"item {i} of {what}"))), "")
    if kind == "object":
        props = schema.get("properties", {})
        for k in schema.get("required", ()):
            if k not in v:
                return f"{what} needs `{k}`"
        for k, x in v.items():
            if k not in props:
                return f"{what} has no `{k}`; it takes {', '.join(f'`{p}`' for p in props)}"
            if w := _misfit(x, props[k], f"`{k}` in {what}"):
                return w
    return ""


def _bad_json(text: str) -> str:
    """Why a text is not JSON. Agents often lose count of brackets, so say where one is missing."""
    opened: list[str] = []
    comma = 0  # where the last comma was
    for m in re.finditer(r'"(?:[^"\\]|\\.)*"|[][{}:,]', text):
        c, at = m[0], m.start()
        if c in ("[", "{"):
            opened.append(c)
        elif c == ",":
            comma = at
        elif c == ":" and opened and opened[-1] == "[":
            return f"a `]` is missing before {_near(text, comma)}"
        elif c in ("]", "}"):
            if not opened:
                return f"there is one `{c}` too many at the end of {_near(text, max(0, at - 40), 41)}"
            if (opened[-1] == "[") != (c == "]"):
                return f"a `{']' if c == '}' else '}'}` is missing before {_near(text, at)}"
            opened.pop()
    if opened:
        return "the end is missing: " + "".join("]" if x == "[" else "}" for x in reversed(opened))
    try:
        json.loads(text)
    except ValueError as e:
        return f"{e.msg} at {_near(text, e.pos)}" if isinstance(e, json.JSONDecodeError) else str(e)
    return ""


def _near(text: str, at: int, size: int = 40) -> str:
    return "`" + text[at:at + size].replace("\n", " ") + "`" + (f", after `{text[max(0, at - 40):at]}`" if size == 40 and at else "")


def _own_names(args: dict, params) -> dict:
    """The arguments with other names for a parameter replaced by its own name."""
    own = {other: k for k, others in ALIASES.items() if k in params and k not in args for other in others if other not in params}
    out = {}
    for k, v in args.items():
        k = own.get(k, k)
        if k in out:
            return args  # two names for one parameter: do not guess
        out[k] = v
    return out


def _accept(args: dict, params: dict) -> dict:
    """The same for the arguments of a tool, and for objects in its lists. What such objects need
    may also be given once, next to the list: `replace(file=..., edits=[...])`."""
    args = _own_names(args, params)
    for k, schema in params.items():
        inner = schema.get("items", {}).get("properties")
        if inner and isinstance(args.get(k), list):
            args = _own_names(args, {**inner, **params})
            shared = {x: v for x, v in args.items() if x in ALIASES and x in inner and x not in params}
            args = {x: v for x, v in args.items() if x not in shared}
            args[k] = [{**shared, **_own_names(x, inner)} if isinstance(x, dict) else x for x in args[k]]
    return args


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
        """Current messages. The program is a draft while they include errors."""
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
        args = _accept(args, params)
        takes = f"it takes {', '.join(f'`{k}`' + (' (optional)' if v.get('optional') else '') for k, v in params.items()) or 'none'}"
        unknown = ", ".join(f"`{k}`" for k in args if k not in params)
        for k, schema in params.items():
            if k not in args and not schema.get("optional"):
                return f"error: {name} needs `{k}`" + (f" and has no parameter {unknown}" if unknown else "") + f"; {takes}"
        if unknown:
            return f"error: {name} has no parameter {unknown}; {takes}"
        for k, v in args.items():
            if isinstance(v, str) and params[k].get("type") in ("array", "object"):
                if why := _bad_json(v):
                    return f"error: `{k}` is not valid JSON: {why}"
                args = {**args, k: json.loads(v)}  # a list sent as text
            if why := _misfit(args[k], params[k], f"`{k}`"):
                return f"error: {why}"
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
