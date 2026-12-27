"""Text to graph: lexer, parser, name resolution, and loading a set of modules.

Case decides what a name can be, so parsing never needs type information: types,
constants and enum cases start with an upper-case letter; everything else is lower-case.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .builtins import BUILTINS
from .graph import (
    EFFECTS, INT_MAX, INT_MIN, UNIT, Arm, Assert, Assign, Bin, Builtin, Call, CaseE, ConstE, Def,
    Diag, ExprS, Field, For, Hole, If, IfE, Index, Init, Let, ListE, Lit, Local, Match, MatchE,
    Member, MRef, NoneE, Param, PBind, PCase, PLit, PNone, Program, PSome, PWild, RecordE, Ref,
    Return, SomeE, Stmt, Ty, Un, While, canon, walk,
)

DEF_WORDS = {"fn", "record", "enum", "const", "test"}
KEYWORDS = DEF_WORDS | {"let", "var", "if", "else", "match", "for", "in", "while", "return", "assert", "true", "false"}
PREC = {"||": 1, "&&": 2, "==": 3, "!=": 3, "<": 3, "<=": 3, ">": 3, ">=": 3, "+": 4, "-": 4, "*": 5, "/": 5, "%": 5}
COMPARE = 3

_TOKEN = re.compile(r"""
    (?P<ws>[ \t\r]+) | (?P<nl>\n) | (?P<com>//[^\n]*)
  | (?P<int>[0-9][0-9_]*)
  | (?P<str>"(?:[^"\\\n]|\\.)*")
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>->|=>|==|!=|<=|>=|&&|\|\||[-+*/%]=|[-+*/%<>=!(){}\[\],.:;?])
""", re.X)
_ESC = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


class SyntaxErr(Exception):
    def __init__(self, msg: str, line: int, col: int):
        super().__init__(msg)
        self.msg, self.line, self.col = msg, line, col


@dataclass(slots=True)
class Tok:
    k: str  # int, str, lower, upper, kw, op, end
    v: object
    line: int
    col: int
    nl: bool                      # first token on its line
    com: list[str] = field(default_factory=list)  # comments not yet attached to anything


def unescape(body: str, line: int, col: int) -> str:
    def sub(m: re.Match) -> str:
        if m[1]:
            n = int(m[1], 16)
            if n > 0x10FFFF or 0xD800 <= n <= 0xDFFF:
                raise SyntaxErr("invalid character code in string", line, col)
            return chr(n)
        if m[2] not in _ESC:
            raise SyntaxErr(f"unknown escape \\{m[2]} in string", line, col)
        return _ESC[m[2]]
    return re.sub(r"\\(?:u\{([0-9a-fA-F]{1,6})\}|(.))", sub, body)


def lex(src: str) -> list[Tok]:
    toks: list[Tok] = []
    pending: list[str] = []
    i, line, start, fresh = 0, 1, 0, True
    while i < len(src):
        m = _TOKEN.match(src, i)
        col = i - start + 1
        if not m:
            what = "unterminated string" if src[i] == '"' else f"unexpected character {src[i]!r}"
            raise SyntaxErr(what, line, col)
        k, v, i = m.lastgroup, m[0], m.end()
        if k == "ws":
            continue
        if k == "nl":
            line, start, fresh = line + 1, i, True
            continue
        if k == "com":
            text = v[2:].rstrip()
            text = text[1:] if text.startswith(" ") else text
            # a comment at the end of a line belongs to that line
            (pending if fresh or not toks else toks[-1].com).append(text)
            continue
        val: object = v
        if k == "int":
            val = int(v)
        elif k == "str":
            val = unescape(v[1:-1], line, col)
        elif k == "id":
            k = "kw" if v in KEYWORDS else "upper" if v[0].isupper() else "lower"
        toks.append(Tok(k, val, line, col, fresh, pending))
        pending, fresh = [], False
    toks.append(Tok("end", "end of file", line, len(src) - start + 1, True, pending))
    return toks


class Parser:
    def __init__(self, toks: list[Tok], module: str):
        self.toks, self.module, self.i = toks, module, 0
        self.base = 1          # line where the current definition starts
        self.no_record = False  # inside a header such as `if ... {`
        self.depth = 0         # inside ( or [, where lines may break anywhere

    # -- helpers
    @property
    def t(self) -> Tok:
        return self.toks[self.i]

    def fail(self, msg: str, t: Tok | None = None) -> SyntaxErr:
        t = t or self.t
        return SyntaxErr(msg, t.line, t.col)

    def at(self, *ops: str) -> bool:
        return self.t.k in ("op", "kw") and self.t.v in ops

    def next(self) -> Tok:
        t = self.t
        self.i += 1
        return t

    def eat(self, op: str) -> bool:
        if self.at(op):
            self.i += 1
            return True
        return False

    def shown(self) -> str:
        return "end of file" if self.t.k == "end" else f"`{self.t.v}`" if self.t.k != "str" else "a string"

    def need(self, op: str, where: str) -> Tok:
        if not self.at(op):
            raise self.fail(f"expected `{op}` {where}, found {self.shown()}")
        return self.next()

    def name(self, k: str, what: str) -> str:
        if self.t.k != k:
            case = "a lower-case" if k == "lower" else "an upper-case"
            raise self.fail(f"expected {what} ({case} name), found {self.shown()}")
        return self.next().v

    def pos(self, t: Tok | None = None) -> tuple[int, int]:
        t = t or self.t
        return (t.line - self.base, t.col)

    def comments(self, start: int) -> str:
        """Take every unattached comment since `start`, so none is lost."""
        out: list[str] = []
        for t in self.toks[start:self.i]:
            out += t.com
            t.com = []
        return "\n".join(out)

    def items(self, close: str, one) -> list:
        """Comma-separated items up to `close`; a trailing comma is fine."""
        out = []
        while not self.at(close):
            out.append(one())
            if not self.eat(","):
                break
        self.need(close, "or `,`")
        return out

    def nested(self, f, *, depth: int):
        saved = self.no_record, self.depth
        self.no_record, self.depth = False, depth
        try:
            return f()
        finally:
            self.no_record, self.depth = saved

    # -- types
    def type(self) -> Ty:
        if self.t.k == "lower":
            module = self.next().v
            self.need(".", "after the module name")
            return Ty("Name", name=f"{module}.{self.name('upper', 'a type')}")
        n = self.name("upper", "a type")
        if n in ("Int", "Bool", "Str"):
            return Ty(n)
        if n in ("List", "Option"):
            self.need("<", f"after {n}")
            arg = self.type()
            self.need(">", f"to close {n}")
            return Ty(n, (arg,))
        return Ty("Name", name=n)

    # -- expressions
    def expr(self, level: int = 1):
        left = self.unary()
        while self.t.k == "op" and self.t.v in PREC and PREC[self.t.v] >= level:
            t = self.t
            if t.v == "-" and t.nl and not self.depth:
                break  # a new line starting with - is not a continuation
            self.next()
            prec = PREC[t.v]
            left = Bin(t.v, left, self.expr(prec + 1), pos=self.pos(t))
            if prec == COMPARE and self.at("==", "!=", "<", "<=", ">", ">="):
                raise self.fail("comparisons cannot be chained; use `&&`")
        return left

    def unary(self):
        t = self.t
        if self.eat("!"):
            return Un("!", self.unary(), pos=self.pos(t))
        if self.eat("-"):
            if self.t.k == "int":  # so that the smallest Int can be written
                return Lit(-self.int_value(True), pos=self.pos(t))
            e = self.unary()
            if isinstance(e, Lit) and type(e.v) is int and e.v != INT_MIN:
                return Lit(-e.v, pos=self.pos(t))
            return Un("-", e, pos=self.pos(t))
        return self.postfix()

    def int_value(self, negated: bool = False) -> int:
        t = self.next()
        if t.v > (-INT_MIN if negated else INT_MAX):
            raise self.fail("number does not fit in Int (64 bits)", t)
        return t.v

    def postfix(self):
        e = self.atom()
        while True:
            t = self.t
            if self.at("."):
                self.next()
                e = Field(e, MRef(self.name("lower", "a field"), pos=self.pos(t)), pos=self.pos(t))
            elif self.at("[") and not t.nl:
                self.next()
                idx = self.nested(self.expr, depth=1)
                self.need("]", "to close the index")
                e = Index(e, idx, pos=self.pos(t))
            elif self.at("(") and not t.nl:
                raise self.fail("only a function name can be called; Heartwood has no methods or function values")
            else:
                return e

    def args(self) -> list:
        self.need("(", "")
        return self.nested(lambda: self.items(")", self.expr), depth=1)

    def is_call(self) -> bool:
        return self.at("(") and not self.t.nl

    def atom(self):
        t = self.t
        p = self.pos()
        if t.k == "int":
            return Lit(self.int_value(), pos=p)
        if t.k == "str":
            return Lit(self.next().v, pos=p)
        if self.at("true", "false"):
            return Lit(self.next().v == "true", pos=p)
        if self.eat("?"):
            return Hole(self.name("lower", "a hole name"), pos=p)
        if self.eat("("):
            e = self.nested(self.expr, depth=1)
            self.need(")", "to close the parenthesis")
            return e
        if self.eat("["):
            return ListE(self.nested(lambda: self.items("]", self.expr), depth=1), pos=p)
        if self.eat("if"):
            return self.if_expr(p)
        if self.eat("match"):
            e = self.header()
            return MatchE(e, self.arms(lambda: self.nested(self.expr, depth=0)), pos=p)
        if t.k == "lower":
            name = self.next().v
            if self.is_call():
                args = self.args()
                return Builtin(name, args, pos=p) if name in BUILTINS else Call(Ref(name, pos=p), args, pos=p)
            after = self.toks[min(self.i + 1, len(self.toks) - 1)]
            if self.at(".") and after.k == "upper":
                self.next()
                return self.upper(f"{name}.", p)
            follow = self.toks[self.i + 2] if after.k == "lower" else None
            if self.at(".") and follow and follow.k == "op" and follow.v == "(" and not follow.nl:
                self.next()
                return Call(Ref(f"{name}.{self.next().v}", pos=p), self.args(), pos=p)
            return Local(name, pos=p)
        if t.k == "upper":
            return self.upper("", p)
        raise self.fail(f"expected an expression, found {self.shown()}")

    def upper(self, prefix: str, p):
        """A constant, record literal, enum case, Some or None."""
        name = prefix + self.next().v
        if name == "None":
            return NoneE(pos=p)
        if name == "Some":
            args = self.args()
            if len(args) != 1:
                raise self.fail("Some takes exactly one value")
            return SomeE(args[0], pos=p)
        if self.at(".") and self.toks[self.i + 1].k == "upper":
            self.next()
            m = MRef(self.t.v, pos=self.pos())
            self.next()
            return CaseE(Ref(name, pos=p), m, self.args() if self.is_call() else [], pos=p)
        if self.at("{") and not self.t.nl and not self.no_record:
            self.next()
            return RecordE(Ref(name, pos=p), self.nested(lambda: self.items("}", self.init), depth=1), pos=p)
        return ConstE(Ref(name, pos=p), pos=p)

    def init(self) -> Init:
        p = self.pos()
        name = self.name("lower", "a field")
        self.need(":", "after the field name")
        return Init(MRef(name, pos=p), self.expr(), pos=p)

    def header(self):
        """An expression followed by `{`, so record literals need parentheses."""
        saved = self.no_record, self.depth
        self.no_record, self.depth = True, 0
        try:
            return self.expr()
        finally:
            self.no_record, self.depth = saved

    def braced(self):
        self.need("{", "before the value")
        e = self.nested(self.expr, depth=0)
        self.need("}", "after the value")
        return e

    def if_expr(self, p) -> IfE:
        c = self.header()
        a = self.braced()
        self.need("else", "because an `if` used as a value needs both branches")
        q = self.pos()
        return IfE(c, a, self.if_expr(q) if self.eat("if") else self.braced(), pos=p)

    def arms(self, body) -> list:
        self.need("{", "to open the match")
        out = []
        while not self.at("}"):
            p = self.pos()
            pat = self.pattern()
            self.need("=>", "after the pattern")
            out.append(Arm(pat, body(), pos=p))
            block = isinstance(out[-1].body, list)  # a block already ends with `}`
            if not self.eat(",") and not block and not self.at("}") and not self.t.nl:
                raise self.fail(f"expected a new line or `,` between match arms, found {self.shown()}")
        self.next()
        return out

    def binder(self) -> str:
        return self.name("lower", "a name or `_`")

    def pattern(self):
        t, p = self.t, self.pos()
        if t.k == "lower" and self.toks[self.i + 1].v != ".":
            name = self.next().v
            return PWild(pos=p) if name == "_" else PBind(name, pos=p)
        if t.k == "int":
            return PLit(self.int_value(), pos=p)
        if self.eat("-"):
            if self.t.k != "int":
                raise self.fail("expected a number after `-`")
            return PLit(-self.int_value(True), pos=p)
        if t.k == "str":
            return PLit(self.next().v, pos=p)
        if self.at("true", "false"):
            return PLit(self.next().v == "true", pos=p)
        parts = [self.next().v] if t.k in ("lower", "upper") else []
        while parts and self.eat("."):
            parts.append(self.name("upper", "an enum case"))
        if not parts:
            raise self.fail(f"expected a pattern, found {self.shown()}")
        binds: list[str] = []
        if self.is_call():
            self.next()
            binds = self.items(")", self.binder)
        if parts == ["None"] and not binds:
            return PNone(pos=p)
        if parts == ["Some"]:
            if len(binds) != 1:
                raise self.fail("the pattern is `Some(name)`", t)
            return PSome(binds[0], pos=p)
        qualifier = Ref(".".join(parts[:-1]), pos=p) if len(parts) > 1 else None
        return PCase(qualifier, MRef(parts[-1], pos=p), binds, pos=p)

    # -- statements
    def block(self) -> list:
        self.need("{", "to open the block")
        saved = self.no_record, self.depth
        self.no_record, self.depth = False, 0
        out = []
        while not self.at("}"):
            if self.t.k == "end":
                raise self.fail("missing `}` before the end of the file")
            out.append(self.stmt())
            if not self.eat(";") and not self.at("}") and not self.t.nl:
                raise self.fail(f"expected a new line after the statement, found {self.shown()}")
        self.next()
        self.no_record, self.depth = saved
        return out

    def stmt(self) -> Stmt:
        start, p = self.i, self.pos()
        s = self.stmt_body()
        s.pos = p
        s.note = self.comments(start)
        return s

    def stmt_body(self) -> Stmt:
        if self.at("let", "var"):
            mut = self.next().v == "var"
            name = self.binder()
            ty = self.type() if self.eat(":") else None
            self.need("=", "and a starting value")
            return Let(mut, name, ty, self.expr())
        if self.eat("if"):
            c = self.header()
            then = self.block()
            els = None
            if self.eat("else"):
                els = [self.stmt()] if self.at("if") else self.block()
            return If(c, then, els)
        if self.eat("match"):
            return Match(self.header(), self.arms(self.block))
        if self.eat("for"):
            name = self.binder()
            self.need("in", "after the loop name")
            return For(name, self.header(), self.block())
        if self.eat("while"):
            return While(self.header(), self.block())
        if self.eat("return"):
            return Return(None if self.at("}", ";") or self.t.nl else self.expr())
        if self.eat("assert"):
            return Assert(self.expr())
        t = self.t
        e = self.expr()
        if self.eat("="):
            return Assign(e, self.expr())
        if self.t.k == "op" and self.t.v in ("+=", "-=", "*=", "/=", "%="):
            raise self.fail(f"Heartwood has no `{self.t.v}`; write `x = x {self.t.v[0]} ...`")
        if not isinstance(e, (Call, Builtin)):
            raise self.fail("this expression does nothing; a value on its own must be a call (use `return` to return it)", t)
        return ExprS(e)

    # -- definitions
    def extras(self, d: Def) -> None:
        while self.t.k == "lower" and self.t.v in ("doc", "uses"):
            t = self.next()
            if t.v == "doc":
                if self.t.k != "str":
                    raise self.fail("expected a string after `doc`")
                d.doc = self.next().v
            else:
                if d.kind != "fn":
                    raise self.fail("only functions declare effects", t)
                self.need("{", "after `uses`")
                names = self.items("}", lambda: self.name("upper", "an effect"))
                for n in names:
                    if n not in EFFECTS:
                        raise self.fail(f"unknown effect {n}; the effects are {', '.join(EFFECTS)}", t)
                d.effects = sorted(set(names))

    def member(self, enum: bool) -> Member:
        start, p = self.i, self.pos()
        if enum:
            name, tys = self.name("upper", "an enum case"), []
            if self.eat("("):
                tys = self.items(")", self.type)
        else:
            name = self.name("lower", "a field")
            self.need(":", "after the field name")
            tys = [self.type()]
        return Member("", name, tys, self.comments(start), pos=p)

    def param(self) -> Param:
        p = self.pos()
        name = self.name("lower", "a parameter")
        self.need(":", "after the parameter name")
        return Param(name, self.type(), pos=p)

    def definition(self) -> Def:
        start = self.i
        self.base, self.depth, self.no_record = self.t.line, 0, False
        if not self.at(*DEF_WORDS):
            raise self.fail(f"expected fn, record, enum, const or test, found {self.shown()}")
        line, p = self.t.line, self.pos()
        kind = self.next().v
        if kind == "test":
            if self.t.k != "str":
                raise self.fail("expected the test name as a string")
            name = self.next().v
        else:
            name = self.name("lower" if kind == "fn" else "upper", f"a {kind} name")
        d = Def(kind, self.module, name, pos=p, line=line)
        if kind == "fn":
            self.need("(", "after the function name")
            d.params = self.items(")", self.param)
            if self.eat("->"):
                if self.t.k == "upper" and self.t.v == "Unit":
                    self.next()
                else:
                    d.ret = self.type()
        elif kind == "const":
            self.need(":", "and a type after the constant name")
            d.ty = self.type()
            self.need("=", "after the constant type")
            d.value = self.expr()
        self.extras(d)
        if kind in ("fn", "test"):
            d.body = self.block()
        elif kind in ("record", "enum"):
            self.need("{", f"to open the {kind}")
            d.members = self.items("}", lambda: self.member(kind == "enum"))
        d.end = self.toks[self.i - 1].line
        d.note = self.comments(start)
        return d

    def module_defs(self) -> tuple[list[Def], list[SyntaxErr]]:
        """All definitions. After an error, continue at the next one, to report more at once."""
        defs, errs = [], []
        while self.t.k != "end":
            start = self.i
            try:
                defs.append(self.definition())
            except SyntaxErr as e:
                errs.append(e)
                self.i = max(self.i, start + 1)
                while self.t.k != "end" and not (self.t.nl and self.t.col == 1 and self.at(*DEF_WORDS)):
                    self.i += 1
        if self.t.com:
            if defs:
                defs[-1].note = "\n".join(filter(None, [defs[-1].note, *self.t.com]))
            elif not errs:
                errs.append(SyntaxErr("a comment needs a definition to belong to", 1, 1))
        return defs, errs


# ---- resolution ------------------------------------------------------------

def resolve(p: Program, module: str, x, index: dict | None = None) -> None:
    """Replace names of definitions with IDs. Unknown names stay, for the checker to report."""
    index = p.index() if index is None else index

    def lookup(name: str) -> int:
        m, dot, n = name.rpartition(".")
        d = index.get((m if dot else module, False, n))
        return d.id if d else 0

    def ty(t: Ty | None) -> Ty | None:
        if t is None:
            return None
        if t.k in ("Name", "Bad"):
            found = lookup(t.name)
            return Ty("Ref", ref=found, name=t.name) if found else Ty("Bad", name=t.name)
        return Ty(t.k, tuple(ty(a) for a in t.args), t.ref, t.name)

    for n in walk(x):
        if isinstance(n, Ref):
            n.id = n.id or lookup(n.name)
        elif isinstance(n, (Let, Param)):
            n.ty = ty(n.ty)
        elif isinstance(n, Member):
            n.tys = [ty(t) for t in n.tys]
        elif isinstance(n, Def):
            n.ret, n.ty = ty(n.ret), ty(n.ty)
        elif isinstance(n, PCase) and n.ref:
            # `Shape.Circle(r)` is stored as `Circle(r)`; the matched type implies the enum
            d = p.defs.get(lookup(n.ref.name))
            m = next((m for m in d.members if m.name == n.m.name), None) if d else None
            if m:
                n.m.mid, n.ref = m.id, None


def parse_modules(files: dict[str, str]) -> tuple[list[Def], list[Diag]]:
    defs: list[Def] = []
    diags: list[Diag] = []
    for module, src in sorted(files.items()):
        if not re.fullmatch(r"[a-z][a-z0-9_]*", module) or module in KEYWORDS:
            diags.append(Diag("E_SYNTAX", f"`{module}` is not a valid module name", module=module))
            continue
        try:
            found, errs = Parser(lex(src), module).module_defs()
        except SyntaxErr as e:
            found, errs = [], [e]
        for i, d in enumerate(found):
            d.ord = i
        defs += found
        diags += [Diag("E_SYNTAX", e.msg, module=module, line=e.line, col=e.col) for e in errs]
    return defs, diags


def load_text(files: dict[str, str], prev: Program | None = None,
              prev_files: dict[str, str] | None = None) -> tuple[Program | None, list[Diag]]:
    """Read modules (name -> source) into a program.

    With `prev`, definitions keep their IDs by name, and unchanged ones keep their
    revision, handles and nodes. `prev` shares those nodes and must not be used afterwards.
    On a syntax error the program is None and `prev` is untouched.

    `prev_files` is the text `prev` was read from. Then only changed files are parsed, unless
    the set of names changed, which can alter what a name means in every file.
    """
    same = {m for m in files if prev and prev_files and prev_files.get(m) == files[m]}
    defs, diags = parse_modules({m: s for m, s in files.items() if m not in same})
    if diags:
        return None, diags
    if same:
        kept = [d for d in prev.defs.values() if d.module in same]
        keys = [d.key for d in defs + kept]
        if set(keys) == {d.key for d in prev.defs.values()} and len(set(keys)) == len(keys) == len(prev.defs):
            return _merge(defs, prev, kept), []
        defs, _ = parse_modules(files)
    return _merge(defs, prev, []), []


def _merge(defs: list[Def], prev: Program | None, kept: list[Def]) -> Program:
    """Build a program from parsed definitions, plus those kept from `prev` as they are."""
    p = Program(next_id=prev.next_id if prev else 1)
    old_index = prev.index() if prev else {}
    olds: dict[int, Def] = {}
    for d in defs:
        old = old_index.pop(d.key, None)
        if old:
            olds[old.id] = old
            d.id, d.rev, d.next_h, d.next_m = old.id, old.rev, old.next_h, old.next_m
            ids = {m.name: m.id for m in old.members}
            for m in d.members:
                m.id = ids.pop(m.name, "")
        p.add(d)
    p.defs.update((d.id, d) for d in kept)
    index: dict = {}
    for d in p.defs.values():
        index.setdefault(d.key, d)  # with duplicate names, the first one wins
    for d in defs:
        resolve(p, d.module, d, index)
        old = olds.get(d.id)
        if old is None:
            continue
        if canon(prev, old) == canon(p, d):
            for a, b in zip(walk(old), walk(d)):
                a.pos = b.pos
                if isinstance(a, (Ref, MRef)):
                    a.name = b.name
            old.line, old.end, old.ord = d.line, d.end, d.ord
            p.defs[d.id] = old
        else:
            d.rev = old.rev + 1
    return p
