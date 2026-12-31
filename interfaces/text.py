"""T: files, read by line and changed by replacing strings.
T+: the same, plus semantic queries and refactoring tools."""
from __future__ import annotations

import re

from heartwood import CheckCache, Diag, Program, canon, check, load_text, print_def
from heartwood.change import Change
from heartwood.printer import Printer
from heartwood.query import EditError, callers, locate, uses

from .base import BOOL, STR, Interface, names_of, tool

FILE = {**STR, "description": "for example orders.hw"}
NAME = {**STR, "description": "module.name, or module.Type.member"}


def _loosely(text: str, old: str, new: str) -> tuple[tuple[int, int], str] | None:
    """The only place that differs from the old text just in white space, or in line numbers copied
    from `read`, and what to put there. The white space around it stays."""
    def place(old: str) -> tuple[int, int] | None:
        parts = re.findall(r"\w+|[^\w\s]", old)
        if not parts:
            return None
        rule = re.escape(parts[0])
        for a, b in zip(parts, parts[1:]):  # two words need something between them
            rule += (r"\s+" if re.match(r"\w", a) and re.match(r"\w", b) else r"\s*") + re.escape(b)
        found = [m.span() for m in re.finditer(rule, text)]
        if len(found) != 1:
            return None
        a, b = found[0]
        cut = re.match(r"\w\w", text[max(0, a - 1):a + 1]) if a else None
        return None if cut or re.match(r"\w\w", text[b - 1:b + 1]) else (a, b)  # not a part of a word

    if at := place(old):
        return at, new.strip()
    number = re.compile(r"(?m)^[ \t]*(\d+)(?: |$)")
    lines = [x for x in old.split("\n") if x.strip()]
    if lines and all(number.match(x) for x in lines) and (at := place(number.sub("", old))):
        if text.count("\n", 0, at[0]) + 1 == next(int(number.match(x)[1]) for x in lines if number.sub("", x).strip()):
            return at, number.sub("", new).strip()
    return None


class Text(Interface):
    name = "T"
    writes = frozenset({"replace", "write", "delete"})
    guide = """The program is a set of files, one per module: `orders.hw` holds module `orders`.
Every change is checked at once, and the reply lists all current errors. Files may contain errors
while you work, but the finished program must have none.
`replace` takes a list of edits. Each `old` text must occur exactly once in its file, unless you
set `all`. The list is applied in order, and only if every edit fits."""
    examples = [
        ("Fix a bug", [
            ("search", {"text": "page_count"}),
            ("read", {"file": "paging.hw", "first": "1", "last": "8"}),
            ("replace", {"edits": [{"file": "paging.hw", "old": "  return full\n",
                                    "new": "  return if rows % size == 0 { full } else { full + 1 }\n"}]}),
            ("test", {}),
        ]),
        ("Add a function that is used elsewhere", [
            ("replace", {"edits": [
                {"file": "paging.hw", "old": "test \"pages\"", "new":
                    "fn is_last(page: Int, pages: Int) -> Bool {\n  return page == pages\n}\n\ntest \"pages\""},
                {"file": "view.hw", "old": "return str(page)", "new":
                    "return str(page) + (if paging.is_last(page, pages) { \" (last)\" } else { \"\" })"}]}),
        ]),
    ]

    def __init__(self, files: dict[str, str]):
        super().__init__()
        self.text = dict(files)
        self.program: Program | None = None
        self.read_from: dict[str, str] = {}  # the text self.program was read from
        self.cache = CheckCache()
        self.messages: list[Diag] = []
        self.sync()

    def files(self) -> dict[str, str]:
        return dict(self.text)

    def diags(self) -> list[Diag]:
        return self.messages

    def sync(self) -> None:
        """Read changed files and check."""
        self.lines_parsed += sum(t.count("\n") for m, t in self.text.items() if self.read_from.get(m) != t)
        with self.timed("parse"):
            p, diags = load_text(self.text, self.program, self.read_from)
        if p:
            self.program, self.read_from = p, dict(self.text)
            with self.timed("check"):
                diags = check(p, self.cache)
        self.messages = diags

    def done(self) -> str:
        self.sync()
        return self.report(self.messages, self.program)

    def module(self, file: str) -> str:
        m = file.removesuffix(".hw")
        if m not in self.text:
            raise EditError(f"there is no file {file}; the files are {', '.join(f'{x}.hw' for x in sorted(self.text))}")
        return m

    @tool("List the files with their number of lines.")
    def t_files(self) -> str:
        return "\n".join(f"{m}.hw {t.count(chr(10))}" for m, t in sorted(self.text.items()))

    @tool("Read a file, or some of its lines. Line numbers are shown but are not part of the file.", file=FILE,
          first={**STR, "optional": True, "description": "first line number"},
          last={**STR, "optional": True, "description": "last line number"})
    def t_read(self, file: str, first: str = "1", last: str = "") -> str:
        lines = self.text[self.module(file)].splitlines()
        if not first.isdigit() or last and not last.isdigit():
            raise EditError("`first` and `last` must be line numbers")
        a, b = max(int(first), 1), min(int(last or len(lines)), len(lines))
        return self.clip([f"{i} {lines[i - 1]}" for i in range(a, b + 1)], "read a smaller range") or "(no lines)"

    @tool("Find lines that contain a text, in all files or one. The text is taken literally, not as a pattern.", text=STR, file={**FILE, "optional": True})
    def t_search(self, text: str, file: str = "") -> str:
        if not text:
            raise EditError("the text is empty")
        found = [f"{m}.hw:{i} {line.strip()}" for m in ([self.module(file)] if file else sorted(self.text))
                 for i, line in enumerate(self.text[m].splitlines(), 1) if text in line]
        return self.clip(found, "search for something longer") or "nothing found"

    @tool("Replace text in one or more files.", edits={"type": "array", "items": {
        "type": "object", "properties": {"file": STR, "old": STR, "new": STR, "all": BOOL},
        "required": ["file", "old", "new"]}})
    def t_replace(self, edits: list) -> str:
        text = dict(self.text)
        for i, e in enumerate(edits, 1):
            m = self.module(e["file"])
            old, new = e["old"], e["new"]
            n = text[m].count(old) if old else 0
            if n == 0 and (found := _loosely(text[m], old, new)):
                (a, b), new = found
                text[m] = text[m][:a] + new + text[m][b:]
                continue
            if n == 0 or n > 1 and not e.get("all"):
                there = "; the new text is already there" if new.strip() and new in text[m] else ""
                why = f"was not found{there}" if n == 0 else f"occurs {n} times; add context or set `all`"
                raise EditError(f"edit {i}: the old text {why}. Nothing was changed.")
            text[m] = text[m].replace(old, new)
        self.text = text
        return self.done()

    @tool("Create a file, or replace all of its content.", file=FILE, content=STR)
    def t_write(self, file: str, content: str) -> str:
        self.text = {**self.text, file.removesuffix(".hw"): content}
        return self.done()

    @tool("Delete a file.", file=FILE)
    def t_delete(self, file: str) -> str:
        m = self.module(file)
        self.text = {k: v for k, v in self.text.items() if k != m}
        return self.done()


class TextPlus(Text):
    name = "T+"
    writes = Text.writes | {"rename", "move", "param_add", "param_remove"}
    guide = Text.guide + """
`list`, `sig`, `show`, `callers` and `uses` understand the program: prefer them to reading whole
files. Name things as module.name (`orders.total`) or module.Type.member (`orders.Order.id`).
`rename`, `move`, `param_add` and `param_remove` update every use. They rewrite only the
definitions that change, and refuse a change that would cause new errors."""
    examples = [
        ("Fix a bug", [
            ("show", {"names": ["paging.page_count"]}),
            Text.examples[0][1][2],
            ("test", {}),
        ]),
        ("Add a parameter everywhere, then use it", [
            ("callers", {"name": "view.label"}),
            ("param_add", {"function": "view.label", "param": "prefix: Str", "value": '"page "'}),
            ("replace", {"edits": [{"file": "view.hw", "old": "return str(page)", "new": "return prefix + str(page)"}]}),
        ]),
    ]

    # -- queries
    def known(self) -> tuple[Program, str]:
        if self.program is None:
            raise EditError("the files have syntax errors\n" + self.report(self.messages, None))
        stale = self.read_from != self.text
        return self.program, "(as it was before the current syntax errors)\n" if stale else ""

    def at(self, d, line: int | None = None) -> str:
        return f"{d.module}.hw:{line or d.line}"

    def head(self, p: Program, d) -> str:
        return f"{self.at(d)} {Printer(p, '').signature(d)}"

    @tool("List the modules, or the definitions in one module with their signatures.",
          module={**STR, "optional": True})
    def t_list(self, module: str = "") -> str:
        p, note = self.known()
        if not module:
            return note + "\n".join(f"{m} ({len(p.in_module(m))} definitions)" for m in p.modules())
        if module not in p.modules():
            raise EditError(f"there is no module `{module}`; the modules are {', '.join(p.modules())}")
        return note + self.clip([self.head(p, d) for d in p.in_module(module)], "")

    @tool("Show signatures with docs; for types, also the members.", names=names_of("definitions"))
    def t_sig(self, names: list) -> str:
        p, note = self.known()
        out = []
        for n in names:
            d = locate(p, n)[0]
            if d.kind in ("fn", "test"):
                out.append(self.head(p, d) + (f"\n  doc: {d.doc}" if d.doc else ""))
            else:
                out.append(self.source(d))
        return note + "\n".join(out)

    def source(self, d) -> str:
        lines = self.read_from[d.module].splitlines()
        return f"{d.module}.hw\n" + "\n".join(f"{i} {lines[i - 1]}" for i in range(d.line, d.end + 1))

    @tool("Show the source of definitions.", names=names_of("definitions"))
    def t_show(self, names: list) -> str:
        p, note = self.known()
        return note + "\n".join(self.source(locate(p, n)[0]) for n in names)

    @tool("Show every use of a definition, field or case.", name=NAME)
    def t_callers(self, name: str) -> str:
        p, note = self.known()
        d, member, _ = locate(p, name)
        out = []
        for u, found in callers(p, d, member):
            lines = self.read_from[u.module].splitlines()
            at = sorted({u.line + s.pos[0] for s in found}) or [u.line]
            out += [f"{self.at(u, i)} in {u.name}: {lines[i - 1].strip()}" for i in at]
        return note + (self.clip(out, "") or "no uses")

    @tool("List the definitions that one definition uses, with signatures.", name=NAME)
    def t_uses(self, name: str) -> str:
        p, note = self.known()
        return note + ("\n".join(self.head(p, d) for d in uses(p, locate(p, name)[0])) or "nothing")

    # -- refactoring
    def refactor(self, act) -> str:
        """Apply a change to the graph, then rewrite the changed definitions in the files."""
        if self.read_from != self.text:
            raise EditError("fix the syntax errors first\n" + self.report(self.messages, self.program))
        old = self.program
        c = Change(old)
        act(c)
        with self.timed("check"):
            diags, _ = c.finish(self.cache)
        before = sum(d.is_error for d in self.messages)
        if sum(d.is_error for d in diags) > before:
            for d in diags:
                d.line = 0  # lines of the trial version would mislead
            raise EditError("this would cause new errors; nothing was changed\n" + self.report(diags, c.p))
        with self.timed("print"):
            self.write_back(old, c.p)
        done = self.done()
        changed = sorted({f"{self.at(d)} {d.name}" for i, d in self.program.defs.items()
                          if i not in old.defs or canon(old, old.defs[i]) != canon(self.program, d)})
        return self.clip([f"changed {len(changed)}:", *changed], "") + "\n" + done

    def write_back(self, old: Program, new: Program) -> None:
        text = dict(self.text)
        for m in sorted({*old.modules(), *new.modules()}):
            lines = text.get(m, "").splitlines(keepends=True)
            out, at = [], 0
            was = [d for d in old.in_module(m)]
            for i, d in enumerate(was):
                # each definition owns the lines after the previous one, so comments go with it
                end = len(lines) if i == len(was) - 1 else d.end
                part, at = "".join(lines[at:end]), end
                now = new.defs.get(d.id)
                if now is None or now.module != m:
                    continue
                if canon(old, d) != canon(new, now):
                    part = ("\n" if i else "") + print_def(new, now)
                out.append(part)
            kept = {d.id for d in was}
            out += ["\n" + print_def(new, d) for d in new.in_module(m) if d.id not in kept]
            text[m] = "".join(out).lstrip("\n")
        self.text = {m: t for m, t in text.items() if t.strip()}

    @tool("Rename a definition, field or case, and update every use.", name=NAME, new=STR)
    def t_rename(self, name: str, new: str) -> str:
        return self.refactor(lambda c: c.rename(name, new))

    @tool("Move a definition to another module, and update every use.", name=NAME, module=STR)
    def t_move(self, name: str, module: str) -> str:
        return self.refactor(lambda c: c.move(name, module))

    @tool("Add a last parameter to a function, and pass a value at every existing call.", function=NAME,
          param={**STR, "description": "for example `size: Int`"},
          value={**STR, "description": "expression to pass at existing calls"})
    def t_param_add(self, function: str, param: str, value: str) -> str:
        return self.refactor(lambda c: c.param_add(function, param, value))

    @tool("Remove a parameter from a function and from every call.", function=NAME, param=STR)
    def t_param_remove(self, function: str, param: str) -> str:
        return self.refactor(lambda c: c.param_remove(function, param))
