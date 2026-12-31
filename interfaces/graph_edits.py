"""G: the graph is the source of truth. Queries answer in compact code with statement handles,
and changes are small edit scripts that are applied completely or not at all."""
from __future__ import annotations

import re

from heartwood import CheckCache, Diag, Program, check, load_text, to_text
from heartwood.change import Change, parse_block, parse_defs
from heartwood.graph import For, If, Stmt, While, walk
from heartwood.printer import Printer
from heartwood.query import EditError, callers, locate, statement, statements, uses

from .base import STR, Interface, names_of, tool

NAME = {**STR, "description": "module.name, module.Type.member, or an ID such as d14"}
SHOWN_AFTER_EDIT = 30  # lines; longer definitions are not repeated in full after an edit
_TARGET = r'(\w+\."[^"]*"(?:@r\d+)?|\S+)'
# No line of valid code looks like one of these, except as said at LIKE_CODE. So operations may be indented.
OPS = [(k, re.compile(r)) for k, r in {
    "edit": rf"edit {_TARGET}\s*$",
    "add": r"add (\w+)(?:\.(\w+))?\s*:(.*)$",
    "replace": r"replace s(\d+)(?:\.\.s(\d+))?:(.*)$",
    "insert": r"insert (after|before) s(\d+):(.*)$",
    "insert_edge": r"insert (start|end):(.*)$",
    "delete": r"delete s(\d+)(?:\.\.s(\d+))?\s*$",
    "body": r"body:(.*)$",
    "signature": r"signature:(.*)$",
    "define": r"define:(.*)$",
    "rename": rf'rename {_TARGET} (".*"|\w+)\s*$',
    "move": rf"move {_TARGET} (\w+)\s*$",
    "param_add": rf"param add {_TARGET} (\w+\s*:[^=]+)=(.+)$",
    "param_remove": rf"param remove {_TARGET} (\w+)\s*$",
    "member": rf"member (add|change) {_TARGET} (.+)$",
    "member_remove": rf"member remove {_TARGET}\s*$",
    "effects": rf"effects {_TARGET} \{{(.*)\}}\s*$",
    "doc": rf'doc {_TARGET} (".*")\s*$',
    "drop": rf"drop {_TARGET}\s*$",
}.items()]
TAKES_CODE = {"add", "replace", "insert", "insert_edge", "body", "signature", "define"}
LIKE_CODE = {"body", "signature", "define"}  # `body: Str` can also be a field, inside the code of another operation
WORDS = ("edit", "add", "replace", "insert", "delete", "body", "signature", "define", "rename", "move", "param", "member",
         "effects", "doc", "drop")
# A handle copied from `show` along with the code. No valid line has two words in a row like this.
_COPIED = re.compile(r"(?m)^([ \t]*)s\d+[ \t]+(?=[A-Za-z_?])")
_MARK = re.compile(r"^(\s*)\x00(\d+)\x00")


class HandlePrinter(Printer):
    """Prints statements with their handles in a left column."""

    def stmt(self, s, ind: int = 0) -> str:
        pad = "  " * ind
        return f"{self.note(s.note, ind)}{pad}\0{s.h}\0{self.stmt_text(s, ind)}\n"

    def stmt_text(self, s, ind: int) -> str:
        # print `else if` as a nested `if`, so that its handle has a place
        if isinstance(s, If) and s.els and len(s.els) == 1 and isinstance(s.els[0], If):
            c = self.expr(s.c, ind, 0, True)
            return f"if {c} {self.block(s.then, ind)} else {self.block(s.els, ind)}"
        return super().stmt_text(s, ind)

    def shown(self, d) -> str:
        lines = self.definition(d).rstrip("\n").split("\n")
        marks = [_MARK.match(x) for x in lines]
        if not any(marks):
            return "\n".join(lines)
        wide = max(len(m[2]) for m in marks if m) + 2
        return "\n".join((f"s{m[2]}".ljust(wide) + m[1] + x[m.end():]) if m else (" " * wide + x)
                         for m, x in zip(marks, lines))


class GraphBase(Interface):
    """A program that starts valid. An edit that cannot be read or carried out changes nothing.
    One that leaves errors is kept as a draft, to be finished by further edits."""
    by = "graph"

    def __init__(self, files: dict[str, str]):
        super().__init__()
        self.cache = CheckCache()
        p, diags = load_text(files)
        diags = diags or check(p, self.cache)
        if any(d.is_error for d in diags):
            raise ValueError("a graph must start from a valid program:\n" + "\n".join(d.render(p) for d in diags))
        self.program: Program = p
        self.messages = diags

    def files(self) -> dict[str, str]:
        return to_text(self.program)

    def diags(self) -> list[Diag]:
        return self.messages

    def apply(self, act) -> str:
        """Try a change on a copy, and keep it if it can be carried out."""
        c = Change(self.program)
        with self.timed("parse"):
            act(c)
        with self.timed("check"):
            diags, cache = c.finish(self.cache, {d.def_id for d in self.messages if d.is_error})
        self.program, self.cache, self.messages = c.p, cache, diags
        # finish() may have replaced definitions by checked copies
        draft = "this is a draft; fix these errors with further edits:\n" if any(d.is_error for d in diags) else ""
        return self.accepted(c, [c.p.defs[i] for i in c.touched if i in c.p.defs]) + draft + self.report(diags, c.p)

    def accepted(self, c: Change, changed: list) -> str:
        raise NotImplementedError

    def wanted(self, names: list) -> list:
        """The definitions meant by names, IDs, and names of whole modules, each once."""
        if not names:
            raise EditError(f"name definitions or modules; the modules are {', '.join(self.program.modules())}")
        out: dict = {}
        for n in names:
            whole = n.strip() in self.program.modules()
            for d in self.program.in_module(n.strip()) if whole else [locate(self.program, n)[0]]:
                out[d.id] = d
        return list(out.values())

    def find_all(self, text: str) -> list:
        """(definition, statement or None) for each match in names, docs, notes, members and code."""
        if not text:
            raise EditError("the text is empty")
        out = []
        p = self.program
        for m in p.modules():
            pr = Printer(p, m)
            for d in p.in_module(m):
                hits = [s for s in statements(d) if text in pr.stmt(s).split("{\n")[0]]
                if hits:
                    out += [(d, s) for s in sorted(hits, key=lambda s: s.h)]
                elif text in pr.definition(d if not d.body else _headless(d)) or text in d.qname:
                    out.append((d, None))
        return out


def _headless(d):
    from dataclasses import replace
    return replace(d, body=[])


class Graph(GraphBase):
    name = "G"
    writes = frozenset({"edit"})
    guide = """The program is a graph of definitions, not files. Each definition has an ID and a
revision (`d14@r3`), and each statement has a handle (`s2`), shown on the left by `show`.
Name things as module.name (`orders.total`), module.Type.member (`orders.Order.id`), or by ID.
`show` also takes the name of a module, and shows all of it.
Use `edit` to change the program with a script. All its operations are applied together, or none
if one of them cannot be read or carried out. If the result has errors, it is kept as a draft, and
the reply lists them: fix them with further edits, step by step. For work you cannot finish yet,
use a hole such as `?todo`. The finished program must have no errors and no holes.
Each operation starts on a new line. Code follows on the same line, or on the next lines, indented.

edit d14@r3                      choose what the next lines change, and the revision you saw
replace s2: CODE                 also `replace s2..s4: CODE`, for neighbours in one block
insert after s1: CODE            also `before s1`, `insert start: CODE`, `insert end: CODE`
delete s3                        also `delete s3..s5`
body: CODE                       replace the whole body
signature: fn f(a: Int) -> Int   replace the signature only; callers are not changed
define: DEFINITION               replace everything
These need no `edit` line, and accept names or IDs:
add orders: DEFINITIONS          create definitions in a module, new or existing
rename orders.Order.id number    every use follows
move orders.money format
param add orders.total rate: Int = 100     the value is passed at every existing call
param remove orders.total rate
member add orders.Order note: Str          a new last field, or a case such as `Card(Str)`
member change orders.Order id: Str         another type for a field or case
member remove orders.Order.note
effects orders.save { Fs, Out }
doc orders.total "Sum in cents."
drop orders.old

Handles stay the same when other statements change. The reply to an edit shows what was changed as
it is now, with new revisions and handles, so there is no need to show it again. Names in new code are looked up after the whole script is applied."""
    examples = [
        ("Fix a bug", [
            ("show", {"names": ["paging.page_count"]}),
            ("edit", {"script": "edit paging.page_count@r1\n"
                                "replace s2: return if rows % size == 0 { full } else { full + 1 }"}),
            ("test", {}),
        ]),
        ("Add a parameter everywhere, then use it", [
            ("callers", {"name": "view.label"}),
            ("edit", {"script": "param add view.label prefix: Str = \"page \"\nedit view.label@r1\n"
                                "replace s1:\n  let number = str(page)\n  return prefix + number"}),
        ]),
    ]

    # -- queries
    def printer(self, module: str) -> HandlePrinter:
        return HandlePrinter(self.program, module)

    def tag(self, d) -> str:
        return f"d{d.id}@r{d.rev}"

    def head(self, d) -> str:
        return f"{self.tag(d)} {d.module}: {self.printer(d.module).signature(d)}"

    def line(self, d, s) -> str:
        text = Printer(self.program, d.module).stmt_text(s, 0).split("\n")[0]
        return f"s{s.h} {text}"

    @tool("List the modules, or the definitions in one module with their signatures.",
          module={**STR, "optional": True})
    def t_list(self, module: str = "") -> str:
        p = self.program
        if not module:
            return "\n".join(f"{m} ({len(p.in_module(m))} definitions)" for m in p.modules())
        if module not in p.modules():
            raise EditError(f"there is no module `{module}`; the modules are {', '.join(p.modules())}")
        return self.clip([f"{self.tag(d)} {self.printer(module).signature(d)}" for d in p.in_module(module)], "")

    @tool("Show signatures with docs; for types, also the members.", names=names_of("definitions"))
    def t_sig(self, names: list) -> str:
        out = []
        for n in names:
            d = locate(self.program, n)[0]
            out.append(self.head(d) + (f"\n  doc: {d.doc}" if d.doc else "") if d.kind in ("fn", "test") else self.full(d))
        return "\n".join(out)

    def full(self, d) -> str:
        return f"{self.tag(d)} {d.module}\n{self.printer(d.module).shown(d)}"

    @tool("Show definitions, with statement handles.", names=names_of("definitions, or modules to show completely"))
    def t_show(self, names: list) -> str:
        text = "\n".join(self.full(d) for d in self.wanted(names))
        return self.clip(text.split("\n"), "use `list`, and show fewer definitions at once")

    @tool("Show every use of a definition, field or case.", name=NAME)
    def t_callers(self, name: str) -> str:
        d, member, _ = locate(self.program, name)
        return self.clip(self.places([(u, s) for u, ss in callers(self.program, d, member) for s in ss or [None]]), "") \
            or "no uses"

    def places(self, hits: list) -> list[str]:
        out, last = [], None
        for d, s in hits:
            if d is not last:
                out.append(f"{self.tag(d)} {d.qname}")
                last = d
            if s:
                out.append("  " + self.line(d, s))
        return out

    @tool("List the definitions that one definition uses, with signatures.", name=NAME)
    def t_uses(self, name: str) -> str:
        return "\n".join(self.head(d) for d in uses(self.program, locate(self.program, name)[0])) or "nothing"

    @tool("Find a text in names, docs, notes and code. The text is taken literally, not as a pattern.", text=STR)
    def t_find(self, text: str) -> str:
        return self.clip(self.places(self.find_all(text)), "search for something longer") or "nothing found"

    # -- edits
    @tool("Change the program with an edit script. Applied completely or not at all.", script=STR)
    def t_edit(self, script: str) -> str:
        self.lines_parsed += script.count("\n") + 1
        ops = self.read_script(script)
        return self.apply(lambda c: self.run(c, ops))

    @staticmethod
    def read_script(script: str) -> list[tuple[str, list[str], str]]:
        """(operation, arguments, code) for each operation."""
        ops: list[tuple[str, list, list]] = []
        column = 0  # where the last operation started
        for n, raw in enumerate(script.replace("\r\n", "\n").split("\n"), 1):
            line = raw.lstrip()
            at = len(raw) - len(line)
            in_code = bool(ops) and ops[-1][0] in TAKES_CODE
            found = next(((k, m) for k, r in OPS if (m := r.match(line))), None)
            if found and found[0] in LIKE_CODE and in_code and at not in (0, column):
                found = None
            word = line.split()[0].rstrip(":") if line else ""
            if found:
                k, m = found
                column = at
                args = [x for x in m.groups()]
                code = [args.pop()] if k in TAKES_CODE else []
                ops.append((k, args, code))
            elif in_code and (at or word not in WORDS or ops[-1][0] in ("add", "define")):
                ops[-1][2].append(raw)
            elif line:
                raise EditError(f"script line {n}: " + (
                    f"this is not a valid form of `{word}`" if word in WORDS else "expected an operation")
                    + f": {line.strip()[:80]}")
        if not ops:
            raise EditError("the script is empty")
        return [(k, a, _COPIED.sub(r"\1", "\n".join(c))) for k, a, c in ops]

    def run(self, c: Change, ops: list) -> None:
        now = None  # the definition chosen by `edit`
        for k, a, code in ops:
            if k in ("replace", "insert", "insert_edge", "delete", "body", "signature", "define"):
                if now is None:
                    raise EditError(f"`{k.split('_')[0]}` needs an `edit ID@REVISION` line before it")
                if now not in c.p.defs:
                    raise EditError("the definition being edited was dropped earlier in this script")
                module, kind = c.p.defs[now].module, c.p.defs[now].kind
                if kind not in ("fn", "test") and k not in ("signature", "define"):
                    raise EditError(f"{c.p.defs[now].qname} ({kind}) has no statements; use " + (
                        "`define`" if kind == "const" else "`member add`, `member change`, `member remove` or `define`"))
            match k:
                case "edit":
                    d, member = c.find(a[0], need_rev=True)
                    if member:
                        raise EditError(f"edit a whole definition: {d.qname}")
                    now = d.id
                case "add":
                    for d in parse_defs(code, a[0], f"`add {a[0]}`"):
                        if a[1] and d.name != a[1]:
                            raise EditError(f"`add {a[0]}.{a[1]}` defines `{d.name}`; use `add {a[0]}:` for any definitions")
                        if old := c.p.index().get((a[0], d.kind == "test", d.name)):
                            raise EditError(f"{a[0]} already has a definition named `{d.name}`; to replace it, use"
                                            f" `edit {self.tag(old)}` and then `define:`")
                        c.add(a[0], d)
                case "replace":
                    what = f"`replace s{a[0]}`"
                    new = None if a[1] else self.new_head(c, now, int(a[0]), code, module, what)
                    c.splice(now, int(a[0]), int(a[1] or a[0]), new or parse_block(code, module, what))
                case "insert":
                    c.insert(now, int(a[1]), parse_block(code, module, f"`insert {a[0]} s{a[1]}`"), a[0] == "after")
                case "insert_edge":
                    c.insert(now, None, parse_block(code, module, f"`insert {a[0]}`"), a[0] == "end")
                case "delete":
                    c.splice(now, int(a[0]), int(a[1] or a[0]), [])
                case "body":
                    c.body(now, parse_block(code, module, "`body`"))
                case "signature":
                    c.signature(now, code)
                case "define":
                    new = parse_defs(code, module, "`define`")
                    if len(new) != 1:
                        raise EditError("`define` takes one definition; use `add` for more")
                    c.define(now, new[0])
                case "rename":
                    c.rename(*a)
                case "move":
                    c.move(*a)
                case "param_add":
                    c.param_add(*a)
                case "param_remove":
                    c.param_remove(*a)
                case "member":
                    c.member(a[1], a[2], a[0] == "change")
                case "member_remove":
                    c.member_remove(a[0])
                case "effects":
                    d, _ = c.find(a[0])
                    if d.kind != "fn":
                        raise EditError("only functions declare effects")
                    c.own(d.id).effects = sorted({x.strip() for x in a[1].split(",") if x.strip()})
                case "doc":
                    d, member = c.find(a[0])
                    if member:
                        raise EditError("only definitions have a doc")
                    c.own(d.id).doc = parse_defs(f'test {a[1]} {{}}', d.module, "`doc`")[0].name
                case "drop":
                    d, member = c.find(a[0])
                    if member:
                        raise EditError("use `member remove` for a field or case")
                    c.drop(d.id)

    @staticmethod
    def new_head(c: Change, did: int, h: int, code: str, module: str, what: str) -> list | None:
        """`replace s2: if x > 1 {` changes only the first line of a block, and keeps what is inside."""
        if not code.rstrip().endswith("{") or "\n" in code.strip():
            return None
        body, i = statement(c.own(did), h)
        old = body[i]
        if not isinstance(old, (If, For, While)):
            return None
        new = parse_block(code + "}", module, what)
        if len(new) != 1 or type(new[0]) is not type(old):
            return None
        if isinstance(old, If):
            new[0].then, new[0].els = old.then, old.els
        else:
            new[0].body = old.body
        return new

    def accepted(self, c: Change, changed: list) -> str:
        """What changed, as it is now: what is needed to go on without reading again."""
        out, brief = ["applied; the current state:"], []
        for d in changed:
            old = c.before.defs.get(d.id)
            if d.id not in c.code:
                brief.append(f"{self.tag(d)} {d.qname}")
                continue
            if old and (now := self.full(d)).count("\n") <= SHOWN_AFTER_EDIT:
                out.append(now)
                continue
            seen = {s.h for s in statements(old)} if old else set()
            new = [s for s in statements(d) if s.h not in seen]
            line = f"{self.tag(d)} {d.qname}"
            if old and new:
                line += "\n" + "\n".join("  " + self.line(d, s)[:60] for s in new)
            elif new:
                line += f" (s{min(s.h for s in new)}..s{max(s.h for s in new)}, in order)"
            out.append(line)
        if brief:
            out.append("also changed: " + ", ".join(brief))
        if c.dropped:
            out.append("dropped: " + ", ".join(c.dropped))
        return "\n".join(out) + "\n"

    def place(self, d: Diag, p: Program | None) -> str:
        """For code the agent has not seen with handles yet, quote the statement as well."""
        text = d.render(p, "graph")
        x = p.defs.get(d.def_id) if p else None
        old = self.program.defs.get(d.def_id)
        if x is None or not d.h or old and any(s.h == d.h for s in walk(old.body) if isinstance(s, Stmt)):
            return text
        body, i = statement(x, d.h)
        return f"{text}\n    {Printer(p, x.module).stmt_text(body[i], 0).split(chr(10))[0][:80]}"
