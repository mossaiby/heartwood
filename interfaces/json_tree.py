"""J: the graph is the source of truth. Queries answer in JSON, and a change sends whole
definitions as JSON trees."""
from __future__ import annotations

import json
import re

from heartwood import Diag, Program
from heartwood.builtins import BUILTINS
from heartwood.change import Change, parse
from heartwood.graph import (
    EFFECTS, INT_MAX, INT_MIN, UNIT, Arm, Assert, Assign, Bin, Builtin, Call, CaseE, ConstE, Def, ExprS,
    Field, For, Hole, If, IfE, Index, Init, Let, ListE, Lit, Local, Match, MatchE, Member, MRef, NoneE,
    Param, PBind, PCase, PLit, PNone, PSome, PWild, RecordE, Ref, Return, SomeE, Ty, Un, While,
)
from heartwood.parser import KEYWORDS, PREC
from heartwood.query import EditError, callers, locate, statement, uses

from .base import STR, names_of, tool
from .graph_edits import NAME, GraphBase

LOWER, UPPER = r"[a-z_]\w*", r"[A-Z]\w*"


def dump(x) -> str:
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


# ---- graph to JSON ---------------------------------------------------------

class Writer:
    def __init__(self, p: Program, module: str):
        self.p, self.module = p, module

    def ty(self, t: Ty) -> str:
        return self.p.ty_name(t, self.module)

    def ref(self, r: Ref) -> str:
        return self.p.ref_name(r, self.module)

    def expr(self, e):
        x, xs = self.expr, lambda items: [self.expr(i) for i in items]
        match e:
            case Lit():
                return ["str", e.v] if isinstance(e.v, str) else e.v
            case Local():
                return e.name
            case Hole():
                return ["hole", e.name]
            case ConstE():
                return ["const", self.ref(e.ref)]
            case Call():
                return ["call", self.ref(e.ref), *xs(e.args)]
            case Builtin():
                return ["call", e.name, *xs(e.args)]
            case Field():
                return ["field", x(e.obj), self.p.member_name(e.m)]
            case Index():
                return ["index", x(e.obj), x(e.idx)]
            case RecordE():
                return ["record", self.ref(e.ref), *[[self.p.member_name(i.m), x(i.e)] for i in e.inits]]
            case CaseE():
                return ["case", f"{self.ref(e.ref)}.{self.p.member_name(e.m)}", *xs(e.args)]
            case SomeE():
                return ["some", x(e.e)]
            case NoneE():
                return ["none"]
            case ListE():
                return ["list", *xs(e.items)]
            case Un():
                return [e.op, x(e.e)]
            case Bin():
                return [e.op, x(e.l), x(e.r)]
            case IfE():
                return ["if", x(e.c), x(e.a), x(e.b)]
            case MatchE():
                return ["match", x(e.e), *[[self.pattern(a.pat), x(a.body)] for a in e.arms]]
        raise TypeError(e)

    def pattern(self, q):
        match q:
            case PWild():
                return "_"
            case PBind():
                return q.name
            case PLit():
                return ["str", q.v] if isinstance(q.v, str) else q.v
            case PSome():
                return ["some", q.name]
            case PNone():
                return ["none"]
            case PCase():
                return ["case", (self.ref(q.ref) + "." if q.ref else "") + self.p.member_name(q.m), *q.binds]
        raise TypeError(q)

    def block(self, body: list) -> list:
        return [self.stmt(s) for s in body]

    def stmt(self, s):
        out = self.bare(s)
        return ["note", s.note, out] if s.note else out

    def bare(self, s):
        x = self.expr
        match s:
            case Let():
                return ["var" if s.mut else "let", s.name, *([self.ty(s.ty)] if s.ty else []), x(s.e)]
            case Assign():
                return ["set", x(s.target), x(s.e)]
            case If():
                return ["if", x(s.c), self.block(s.then), *([self.block(s.els)] if s.els is not None else [])]
            case Match():
                return ["match", x(s.e), *[[self.pattern(a.pat), self.block(a.body)] for a in s.arms]]
            case For():
                return ["for", s.name, x(s.e), self.block(s.body)]
            case While():
                return ["while", x(s.c), self.block(s.body)]
            case Return():
                return ["return", *([x(s.e)] if s.e else [])]
            case Assert():
                return ["assert", x(s.e)]
            case ExprS():
                return ["do", x(s.e)]
        raise TypeError(s)

    def head(self, d: Def) -> list:
        """The definition without its body; for types this is everything."""
        out: list = [d.kind, d.name]
        if d.kind == "fn":
            out += [[[q.name, self.ty(q.ty)] for q in d.params], self.ty(d.ret)]
        elif d.kind == "const":
            out += [self.ty(d.ty)]
        elif d.kind in ("record", "enum"):
            out += [[[m.name, *[self.ty(t) for t in m.tys]] for m in d.members]]
        return out

    def extras(self, d: Def) -> dict:
        found = {"uses": d.effects, "doc": d.doc, "note": d.note,
                 "member_notes": {m.name: m.note for m in d.members if m.note}}
        return {k: v for k, v in found.items() if v}

    def definition(self, d: Def) -> list:
        out = self.head(d)
        if d.kind in ("fn", "test"):
            out.append(self.block(d.body))
        elif d.kind == "const":
            out.append(self.expr(d.value))
        extras = self.extras(d)
        return out + [extras] if extras else out


# ---- JSON to graph ---------------------------------------------------------

class Reader:
    """Reads trees, reporting the path to the first mistake."""

    def __init__(self, module: str):
        self.module = module

    def bad(self, at: str, msg: str) -> EditError:
        return EditError(f"E_JSON at {at or 'the top'}: {msg}")

    def node(self, j, at: str, what: str) -> tuple[str, list]:
        if not isinstance(j, list) or not j or not isinstance(j[0], str):
            raise self.bad(at, f"expected {what} as a list starting with its kind, found {dump(j)[:60]}")
        return j[0], j[1:]

    def size(self, a: list, at: str, form: str, low: int, high: int | None = None) -> None:
        if len(a) < low or len(a) > (low if high is None else high):
            raise self.bad(at, f"expected {form}")

    def name(self, j, at: str, shape: str = LOWER) -> str:
        if not isinstance(j, str) or not re.fullmatch(shape, j, re.A) or j in KEYWORDS:
            hint = '; write text as ["str", "..."]' if isinstance(j, str) and shape == LOWER else ""
            raise self.bad(at, f"{dump(j)[:60]} is not a valid name here{hint}")
        return j

    def text(self, j, at: str) -> str:
        if not isinstance(j, str):
            raise self.bad(at, "expected text")
        if any("\ud800" <= ch <= "\udfff" for ch in j):
            raise self.bad(at, "invalid character in text")
        return j

    def note(self, j, at: str) -> str:
        """Notes in the form comments have in code, so that text and graph agree."""
        return "\n".join(x.rstrip() for x in self.text(j, at).split("\n")).strip("\n")

    def ty(self, j, at: str) -> Ty:
        if not isinstance(j, str):
            raise self.bad(at, "expected a type as text, such as \"List<Int>\"")
        try:
            return parse(j, self.module, "the type", lambda q: q.type())[0]
        except EditError as e:
            raise self.bad(at, str(e)) from None

    def list(self, j, at: str, what: str) -> list:
        if not isinstance(j, list):
            raise self.bad(at, f"expected a list of {what}")
        return j

    def exprs(self, items: list, at: str, start: int) -> list:
        return [self.expr(e, f"{at}[{i}]") for i, e in enumerate(items, start)]

    def number(self, j, at: str):
        if isinstance(j, float) or not isinstance(j, bool) and not INT_MIN <= j <= INT_MAX:
            raise self.bad(at, "only whole numbers of 64 bits exist")
        return j

    def expr(self, j, at: str):
        if isinstance(j, (bool, int, float)):
            return Lit(self.number(j, at))
        if isinstance(j, str):
            return Local(self.name(j, at))
        k, a = self.node(j, at, "an expression")
        sub = lambda i: self.expr(a[i], f"{at}[{i + 1}]")
        match k:
            case "str":
                self.size(a, at, '["str", TEXT]', 1)
                return Lit(self.text(a[0], at))
            case "hole":
                self.size(a, at, '["hole", NAME]', 1)
                return Hole(self.name(a[0], at))
            case "const":
                self.size(a, at, '["const", NAME]', 1)
                return ConstE(Ref(self.name(a[0], at, rf"(?:{LOWER}\.)?{UPPER}")))
            case "call":
                self.size(a, at, '["call", NAME, ARGUMENTS...]', 1, 999)
                name, args = self.name(a[0], at, rf"(?:{LOWER}\.)?{LOWER}"), self.exprs(a[1:], at, 2)
                return Builtin(name, args) if name in BUILTINS else Call(Ref(name), args)
            case "field":
                self.size(a, at, '["field", VALUE, NAME]', 2)
                return Field(sub(0), MRef(self.name(a[1], at)))
            case "index":
                self.size(a, at, '["index", LIST, INDEX]', 2)
                return Index(sub(0), sub(1))
            case "record":
                self.size(a, at, '["record", TYPE, [FIELD, VALUE]...]', 1, 999)
                inits = []
                for i, x in enumerate(a[1:], 2):
                    here = f"{at}[{i}]"
                    self.size(self.list(x, here, "a field and its value"), here, "[FIELD, VALUE]", 2)
                    inits.append(Init(MRef(self.name(x[0], here)), self.expr(x[1], here + "[1]")))
                return RecordE(Ref(self.name(a[0], at, rf"(?:{LOWER}\.)?{UPPER}")), inits)
            case "case":
                self.size(a, at, '["case", TYPE.CASE, VALUES...]', 1, 999)
                enum, _, case = self.name(a[0], at, rf"(?:{LOWER}\.)?{UPPER}\.{UPPER}").rpartition(".")
                return CaseE(Ref(enum), MRef(case), self.exprs(a[1:], at, 2))
            case "some":
                self.size(a, at, '["some", VALUE]', 1)
                return SomeE(sub(0))
            case "none":
                self.size(a, at, '["none"]', 0)
                return NoneE()
            case "list":
                return ListE(self.exprs(a, at, 1))
            case "if":
                self.size(a, at, '["if", CONDITION, VALUE, VALUE]', 3)
                return IfE(sub(0), sub(1), sub(2))
            case "match":
                self.size(a, at, '["match", VALUE, [PATTERN, VALUE]...]', 1, 999)
                return MatchE(sub(0), self.arms(a[1:], at, self.expr))
            case "!":
                self.size(a, at, '["!", VALUE]', 1)
                return Un("!", sub(0))
            case "-" if len(a) == 1:
                e = sub(0)
                if isinstance(e, Lit) and type(e.v) is int and e.v != INT_MIN:
                    return Lit(-e.v)
                return Un("-", e)
        if k in PREC:
            self.size(a, at, f'["{k}", LEFT, RIGHT]', 2)
            return Bin(k, sub(0), sub(1))
        raise self.bad(at, f"unknown expression `{k}`")

    def arms(self, arms: list, at: str, body) -> list:
        out = []
        for i, x in enumerate(arms, 2):
            here = f"{at}[{i}]"
            self.size(self.list(x, here, "a pattern and its result"), here, "[PATTERN, RESULT]", 2)
            out.append(Arm(self.pattern(x[0], here + "[0]"), body(x[1], here + "[1]")))
        return out

    def pattern(self, j, at: str):
        if isinstance(j, (bool, int, float)):
            return PLit(self.number(j, at))
        if isinstance(j, str):
            return PWild() if j == "_" else PBind(self.name(j, at))
        k, a = self.node(j, at, "a pattern")
        if k == "str" and len(a) == 1:
            return PLit(self.text(a[0], at))
        if k == "some" and len(a) == 1:
            return PSome(self.name(a[0], at))
        if k == "none" and not a:
            return PNone()
        if k == "case" and a:
            enum, _, case = self.name(a[0], at, rf"(?:(?:{LOWER}\.)?{UPPER}\.)?{UPPER}").rpartition(".")
            return PCase(Ref(enum) if enum else None, MRef(case), [self.name(n, at) for n in a[1:]])
        raise self.bad(at, f"unknown pattern {dump(j)[:60]}")

    def block(self, j, at: str) -> list:
        return [self.stmt(s, f"{at}[{i}]") for i, s in enumerate(self.list(j, at, "statements"))]

    def stmt(self, j, at: str):
        k, a = self.node(j, at, "a statement")
        sub = lambda i: self.expr(a[i], f"{at}[{i + 1}]")
        block = lambda i: self.block(a[i], f"{at}[{i + 1}]")
        match k:
            case "note":
                self.size(a, at, '["note", TEXT, STATEMENT]', 2)
                s = self.stmt(a[1], f"{at}[2]")
                s.note = "\n".join(filter(None, [self.note(a[0], at), s.note]))
                return s
            case "let" | "var":
                self.size(a, at, f'["{k}", NAME, VALUE] or ["{k}", NAME, TYPE, VALUE]', 2, 3)
                ty = self.ty(a[1], f"{at}[2]") if len(a) == 3 else None
                return Let(k == "var", self.name(a[0], at), ty, sub(len(a) - 1))
            case "set":
                self.size(a, at, '["set", TARGET, VALUE]', 2)
                return Assign(sub(0), sub(1))
            case "if":
                self.size(a, at, '["if", CONDITION, STATEMENTS] or ["if", CONDITION, STATEMENTS, STATEMENTS]', 2, 3)
                return If(sub(0), block(1), block(2) if len(a) == 3 else None)
            case "match":
                self.size(a, at, '["match", VALUE, [PATTERN, STATEMENTS]...]', 1, 999)
                return Match(sub(0), self.arms(a[1:], at, self.block))
            case "for":
                self.size(a, at, '["for", NAME, LIST, STATEMENTS]', 3)
                return For(self.name(a[0], at), sub(1), block(2))
            case "while":
                self.size(a, at, '["while", CONDITION, STATEMENTS]', 2)
                return While(sub(0), block(1))
            case "return":
                self.size(a, at, '["return", VALUE] or ["return"]', 0, 1)
                return Return(sub(0) if a else None)
            case "assert":
                self.size(a, at, '["assert", CONDITION]', 1)
                return Assert(sub(0))
            case "do":
                self.size(a, at, '["do", CALL]', 1)
                e = sub(0)
                if not isinstance(e, (Call, Builtin)):
                    raise self.bad(at, "only a call can stand on its own")
                return ExprS(e)
        raise self.bad(at, f"unknown statement `{k}`")

    def definition(self, j) -> Def:
        k, a = self.node(j, "", "a definition")
        extras = a.pop() if a and isinstance(a[-1], dict) else {}
        forms = {"fn": ('["fn", NAME, [[PARAMETER, TYPE]...], RESULT_TYPE, STATEMENTS]', 4), "test": ('["test", NAME, STATEMENTS]', 2),
                 "const": ('["const", NAME, TYPE, VALUE]', 3), "record": ('["record", NAME, [[FIELD, TYPE]...]]', 2),
                 "enum": ('["enum", NAME, [[CASE, TYPES...]...]]', 2)}
        if k not in forms:
            raise self.bad("[0]", f"unknown definition `{k}`; it must be one of {', '.join(forms)}")
        self.size(a, "", forms[k][0], forms[k][1])
        name = self.text(a[0], "[1]") if k == "test" else self.name(a[0], "[1]", LOWER if k == "fn" else UPPER)
        d = Def(k, self.module, name)
        if k == "fn":
            for i, x in enumerate(self.list(a[1], "[2]", "parameters")):
                here = f"[2][{i}]"
                self.size(self.list(x, here, "a name and a type"), here, "[PARAMETER, TYPE]", 2)
                d.params.append(Param(self.name(x[0], here), self.ty(x[1], here)))
            d.ret = UNIT if a[2] in ("Unit", None) else self.ty(a[2], "[3]")
            d.body = self.block(a[3], "[4]")
        elif k == "test":
            d.body = self.block(a[1], "[2]")
        elif k == "const":
            d.ty, d.value = self.ty(a[1], "[2]"), self.expr(a[2], "[3]")
        else:
            for i, x in enumerate(self.list(a[1], "[2]", "members")):
                here = f"[2][{i}]"
                self.size(self.list(x, here, "a name and types"), here, "[FIELD, TYPE]" if k == "record" else "[CASE, TYPES...]",
                          2 if k == "record" else 1, 2 if k == "record" else 999)
                d.members.append(Member("", self.name(x[0], here, LOWER if k == "record" else UPPER),
                                        [self.ty(t, here) for t in x[1:]]))
        for key, v in extras.items():
            at = f"{{{key}}}"
            if key == "uses" and k == "fn":
                if not isinstance(v, list) or any(e not in EFFECTS for e in v):
                    raise self.bad(at, f"expected a list of effects out of {', '.join(EFFECTS)}")
                d.effects = sorted(set(v))
            elif key == "doc":
                d.doc = self.text(v, at)
            elif key == "note":
                d.note = self.note(v, at)
            elif key == "member_notes" and isinstance(v, dict) and set(v) <= {m.name for m in d.members}:
                for m in d.members:
                    m.note = self.note(v.get(m.name, ""), at)
            else:
                raise self.bad(at, "unknown or misplaced; the extras are uses, doc, note and member_notes")
        return d


# ---- the interface ---------------------------------------------------------

class JsonTree(GraphBase):
    name = "J"
    writes = frozenset({"put"})
    guide = """The program is a graph of definitions, read and written as JSON trees. Name things as
module.name (`orders.total`), module.Type.member (`orders.Order.id`), or by ID (`d14`).
`put` creates definitions, or replaces existing ones completely; `base` is then the revision you
saw. All of them are applied together, or none if one cannot be read. If the result has errors, it
is kept as a draft, and the reply lists them: fix them with further calls, step by step. For work
you cannot finish yet, use ["hole","todo"]. The finished program must have no errors and no holes.

Definitions: ["fn",NAME,[[PARAMETER,TYPE]...],RESULT_TYPE,STATEMENTS] (Unit if there is no result),
  ["record",NAME,[[FIELD,TYPE]...]], ["enum",NAME,[[CASE,TYPES...]...]], ["const",NAME,TYPE,VALUE],
  ["test",NAME,STATEMENTS]. An optional last item {"uses":["Fs"],"doc":"...","note":"..."} adds the rest.
Types are text: "List<orders.Order>".
Statements: ["let",NAME,VALUE] or ["let",NAME,TYPE,VALUE], the same with "var", ["set",TARGET,VALUE],
  ["if",CONDITION,STATEMENTS,STATEMENTS] (the last is optional), ["match",VALUE,[PATTERN,STATEMENTS]...],
  ["for",NAME,LIST,STATEMENTS], ["while",CONDITION,STATEMENTS], ["return",VALUE], ["assert",CONDITION],
  ["do",CALL], and ["note",TEXT,STATEMENT] to attach a comment.
Values: 5, true, a local name as "x", text as ["str","x"], ["const",NAME], ["call",NAME,ARGUMENTS...],
  ["field",VALUE,NAME], ["index",LIST,I], ["record",TYPE,[FIELD,VALUE]...], ["case","Payment.Card",VALUES...],
  ["some",VALUE], ["none"], ["list",VALUES...], ["if",CONDITION,VALUE,VALUE], ["match",VALUE,[PATTERN,VALUE]...],
  ["+",A,B] and so on for every operator, ["!",A], ["-",A].
Patterns: "_", "name", 5, true, ["str","x"], ["some","name"], ["none"], ["case","Card","name"...]."""
    examples = [
        ("Fix a bug", [
            ("show", {"names": ["paging.page_count"]}),
            ("put", {"definitions": [{"module": "paging", "base": "r1", "def": [
                "fn", "page_count", [["rows", "Int"], ["size", "Int"]], "Int", [
                    ["let", "full", ["/", "rows", "size"]],
                    ["return", ["if", ["==", ["%", "rows", "size"], 0], "full", ["+", "full", 1]]]],
                {"doc": "Pages needed to show all rows."}]}]}),
            ("test", {}),
        ]),
        ("Add a function", [
            ("put", {"definitions": [{"module": "paging", "def": [
                "fn", "is_last", [["page", "Int"], ["pages", "Int"]], "Bool", [["return", ["==", "page", "pages"]]]]}]}),
        ]),
    ]

    def writer(self, module: str) -> Writer:
        return Writer(self.program, module)

    def entry(self, d: Def, full: bool) -> dict:
        w = self.writer(d.module)
        extras = w.extras(d)
        tree = w.definition(d) if full else w.head(d) + ([extras] if extras else [])
        return {"id": f"d{d.id}", "rev": f"r{d.rev}", "module": d.module, "def": tree}

    @tool("List the modules, or the definitions in one module with their signatures.",
          module={**STR, "optional": True})
    def t_list(self, module: str = "") -> str:
        p = self.program
        if not module:
            return dump({m: len(p.in_module(m)) for m in p.modules()})
        if module not in p.modules():
            raise EditError(f"there is no module `{module}`; the modules are {', '.join(p.modules())}")
        w = self.writer(module)
        return self.clip([dump([f"d{d.id}", f"r{d.rev}", *w.head(d)]) for d in p.in_module(module)], "")

    @tool("Show signatures with docs; for types, also the members.", names=names_of("definitions"))
    def t_sig(self, names: list) -> str:
        return "\n".join(dump(self.entry(locate(self.program, n)[0], False)) for n in names)

    @tool("Show complete definitions.", names=names_of("definitions, or modules to show completely"))
    def t_show(self, names: list) -> str:
        return "\n".join(dump(self.entry(d, True)) for d in self.wanted(names))

    def places(self, hits: list) -> list[str]:
        by: dict[int, list] = {}
        for d, s in hits:
            by.setdefault(d.id, []).extend([self.short(self.program, d, s)] if s else [])
        return [dump({"id": f"d{i}", "name": self.program.defs[i].qname, "in": found}) for i, found in by.items()]

    def short(self, p: Program, d: Def, s) -> list:
        """A statement without the statements nested in it."""
        tree = Writer(p, d.module).bare(s)
        keep = {"If": 2, "Match": 2, "For": 3, "While": 2}.get(type(s).__name__)
        return tree[:keep] if keep else tree

    @tool("Show every use of a definition, field or case.", name=NAME)
    def t_callers(self, name: str) -> str:
        d, member, _ = locate(self.program, name)
        return self.clip(self.places([(u, s) for u, ss in callers(self.program, d, member) for s in ss or [None]]), "") \
            or "no uses"

    @tool("List the definitions that one definition uses, with signatures.", name=NAME)
    def t_uses(self, name: str) -> str:
        return "\n".join(dump(self.entry(d, False)) for d in uses(self.program, locate(self.program, name)[0])) or "nothing"

    @tool("Find a text in names, docs, notes and code (written as code, not as JSON). The text is taken literally, not as a pattern.", text=STR)
    def t_find(self, text: str) -> str:
        return self.clip(self.places(self.find_all(text)), "search for something longer") or "nothing found"

    @tool("Create or replace definitions, and drop others. Applied completely or not at all.",
          definitions={"type": "array", "items": {"type": "object", "required": ["module", "def"], "properties": {
              "module": STR, "base": {**STR, "description": "revision you saw, when replacing"},
              "def": {"type": "array", "description": "the definition as a tree"}}}},
          drop={**names_of("definitions to remove"), "optional": True})
    def t_put(self, definitions: list, drop: list | None = None) -> str:
        if not definitions and not drop:
            raise EditError("there is nothing to change")

        def act(c: Change) -> None:
            for n in drop or []:
                c.drop(c.find(n)[0].id)
            for i, x in enumerate(definitions, 1):
                try:
                    self.put_one(c, x)
                except EditError as e:
                    raise EditError(f"definition {i}: {e}") from None
        return self.apply(act)

    @staticmethod
    def put_one(c: Change, x: dict) -> None:
        d = Reader(x["module"]).definition(json.loads(json.dumps(x["def"])))
        old = c.p.index().get((x["module"], d.kind == "test", d.name))
        base = x.get("base", "")
        if old is None:
            if base:
                raise EditError(f"{x['module']} has no `{d.name}` to replace; leave out `base` to create it")
            c.add(x["module"], d)
            return
        c.find(f"d{old.id}@{base if base.startswith('r') else 'r' + base}" if base else f"d{old.id}", need_rev=True)
        c.define(old.id, d)

    def accepted(self, c: Change, changed: list) -> str:
        out = [f"d{d.id}@r{d.rev} {d.qname}" for d in changed]
        return "\n".join(out + (["dropped: " + ", ".join(c.dropped)] if c.dropped else [])) + "\n"

    def place(self, d: Diag, p: Program | None) -> str:
        """JSON shows no handles, so quote the statement instead."""
        x = p.defs.get(d.def_id) if p else None
        h, d.h = d.h, 0
        text = d.render(p, "graph")
        d.h = h
        if x is None or not h:
            return text
        body, i = statement(x, h)
        return f"{text}\n    {dump(self.short(p, x, body[i]))[:120]}"


__all__ = ["JsonTree", "Reader", "Writer"]
