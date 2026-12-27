"""Graph to text. Parsing the output gives back the same graph, apart from IDs."""
from __future__ import annotations

from .graph import (
    UNIT, Assert, Assign, Bin, Builtin, Call, CaseE, ConstE, Def, ExprS, Field, For, Hole, If, IfE,
    Index, Let, ListE, Lit, Local, Match, MatchE, NoneE, PBind, PCase, PLit, PNone, Program, PSome,
    PWild, RecordE, Return, SomeE, Un, While,
)
from .parser import PREC

WIDTH = 96
_ESC = {"\n": "\\n", "\t": "\\t", "\r": "\\r", '"': '\\"', "\\": "\\\\"}
UNARY, POSTFIX = 6, 7


def quote(s: str) -> str:
    return '"' + "".join(_ESC.get(c) or (c if c.isprintable() else f"\\u{{{ord(c):x}}}") for c in s) + '"'


def literal(v) -> str:
    return ("true" if v else "false") if isinstance(v, bool) else str(v) if isinstance(v, int) else quote(v)


class Printer:
    def __init__(self, p: Program, module: str):
        self.p, self.module = p, module

    def ty(self, t) -> str:
        return self.p.ty_name(t, self.module)

    def ref(self, r) -> str:
        return self.p.ref_name(r, self.module)

    # -- expressions
    def wrap(self, open_: str, items: list, close: str, ind: int, pad: str = "") -> str:
        """Items on one line if they fit, else one per line. Each item is a function of the indent."""
        if not items:
            return open_ + close
        one = open_ + pad + ", ".join(f(ind) for f in items) + pad + close
        if "\n" not in one and len(one) + 2 * ind <= WIDTH:
            return one
        gap = "  " * (ind + 1)
        return open_ + "\n" + "".join(f"{gap}{f(ind + 1)},\n" for f in items) + "  " * ind + close

    def args(self, args: list, ind: int) -> str:
        return self.wrap("(", [lambda i, a=a: self.expr(a, i) for a in args], ")", ind)

    def expr(self, e, ind: int = 0, level: int = 0, header: bool = False) -> str:
        """`level` is the weakest operator allowed without parentheses.
        `header` means `{` would be read as a block, so record literals need parentheses."""
        match e:
            case Lit():
                text = literal(e.v)
                return f"({text})" if level == POSTFIX and text[0] == "-" else text
            case Hole():
                return f"?{e.name}"
            case Local():
                return e.name
            case ConstE():
                return self.ref(e.ref)
            case Call():
                return self.ref(e.ref) + self.args(e.args, ind)
            case Builtin():
                return e.name + self.args(e.args, ind)
            case SomeE():
                return "Some" + self.args([e.e], ind)
            case NoneE():
                return "None"
            case CaseE():
                name = f"{self.ref(e.ref)}.{self.p.member_name(e.m)}"
                return name + (self.args(e.args, ind) if e.args else "")
            case ListE():
                return self.wrap("[", [lambda i, a=a: self.expr(a, i) for a in e.items], "]", ind)
            case Field():
                return f"{self.expr(e.obj, ind, POSTFIX, header)}.{self.p.member_name(e.m)}"
            case Index():
                return f"{self.expr(e.obj, ind, POSTFIX, header)}[{self.expr(e.idx, ind)}]"
            case RecordE():
                if header:
                    return f"({self.expr(e, ind)})"
                inits = [lambda i, x=x: f"{self.p.member_name(x.m)}: {self.expr(x.e, i)}" for x in e.inits]
                return self.wrap(self.ref(e.ref) + " {", inits, "}", ind, " ")
            case Un():
                return self.paren(e.op + self.expr(e.e, ind, UNARY, header), UNARY < level, e, ind)
            case Bin():
                prec = PREC[e.op]
                left = self.expr(e.l, ind, prec + (prec == 3), header)
                right = self.expr(e.r, ind, prec + 1, header)
                return self.paren(f"{left} {e.op} {right}", prec < level, e, ind)
            case IfE():
                if level > 0 or header:
                    return f"({self.expr(e, ind)})"
                return self.if_expr(e, ind)
            case MatchE():
                if level > 0 or header:
                    return f"({self.expr(e, ind)})"
                gap = "  " * (ind + 1)
                arms = "".join(f"{gap}{self.pattern(a.pat)} => {self.expr(a.body, ind + 1)}\n" for a in e.arms)
                return f"match {self.expr(e.e, ind, 0, True)} {{\n{arms}{'  ' * ind}}}"
        raise TypeError(f"not an expression: {e!r}")

    def paren(self, text: str, needed: bool, e, ind: int) -> str:
        # inside parentheses, record literals are allowed again, so print afresh
        return f"({self.expr(e, ind)})" if needed else text

    def if_expr(self, e: IfE, ind: int) -> str:
        c = self.expr(e.c, ind, 0, True)
        chain = isinstance(e.b, IfE)
        one = f"if {c} {{ {self.expr(e.a, ind)} }} else " + (
            self.if_expr(e.b, ind) if chain else f"{{ {self.expr(e.b, ind)} }}")
        if "\n" not in one and len(one) + 2 * ind <= WIDTH:
            return one
        gap, end = "  " * (ind + 1), "  " * ind
        tail = self.if_expr(e.b, ind) if chain else f"{{\n{gap}{self.expr(e.b, ind + 1)}\n{end}}}"
        return f"if {c} {{\n{gap}{self.expr(e.a, ind + 1)}\n{end}}} else {tail}"

    def pattern(self, q) -> str:
        match q:
            case PWild():
                return "_"
            case PBind():
                return q.name
            case PLit():
                return literal(q.v)
            case PSome():
                return f"Some({q.name})"
            case PNone():
                return "None"
            case PCase():
                name = (f"{self.ref(q.ref)}." if q.ref else "") + self.p.member_name(q.m)
                return name + (f"({', '.join(q.binds)})" if q.binds else "")
        raise TypeError(f"not a pattern: {q!r}")

    # -- statements
    def note(self, text: str, ind: int) -> str:
        return "".join(f"{'  ' * ind}// {line}".rstrip() + "\n" for line in text.split("\n")) if text else ""

    def block(self, body: list, ind: int) -> str:
        return "{\n" + "".join(self.stmt(s, ind + 1) for s in body) + "  " * ind + "}"

    def stmt(self, s, ind: int = 0) -> str:
        return f"{self.note(s.note, ind)}{'  ' * ind}{self.stmt_text(s, ind)}\n"

    def stmt_text(self, s, ind: int) -> str:
        match s:
            case Let():
                ty = f": {self.ty(s.ty)}" if s.ty else ""
                return f"{'var' if s.mut else 'let'} {s.name}{ty} = {self.expr(s.e, ind)}"
            case Assign():
                return f"{self.expr(s.target, ind)} = {self.expr(s.e, ind)}"
            case If():
                out = f"if {self.expr(s.c, ind, 0, True)} {self.block(s.then, ind)}"
                if s.els is None:
                    return out
                if len(s.els) == 1 and isinstance(s.els[0], If) and not s.els[0].note:
                    return f"{out} else {self.stmt_text(s.els[0], ind)}"
                return f"{out} else {self.block(s.els, ind)}"
            case Match():
                gap = "  " * (ind + 1)
                arms = "".join(f"{gap}{self.pattern(a.pat)} => {self.block(a.body, ind + 1)}\n" for a in s.arms)
                return f"match {self.expr(s.e, ind, 0, True)} {{\n{arms}{'  ' * ind}}}"
            case For():
                return f"for {s.name} in {self.expr(s.e, ind, 0, True)} {self.block(s.body, ind)}"
            case While():
                return f"while {self.expr(s.c, ind, 0, True)} {self.block(s.body, ind)}"
            case Return():
                return "return" + (f" {self.expr(s.e, ind)}" if s.e else "")
            case Assert():
                return f"assert {self.expr(s.e, ind)}"
            case ExprS():
                return self.expr(s.e, ind)
        raise TypeError(f"not a statement: {s!r}")

    # -- definitions
    def signature(self, d: Def) -> str:
        """The first line of a definition, without doc or body."""
        if d.kind == "test":
            return f"test {quote(d.name)}"
        if d.kind == "const":
            return f"const {d.name}: {self.ty(d.ty)}"
        if d.kind != "fn":
            return f"{d.kind} {d.name}"
        params = ", ".join(f"{q.name}: {self.ty(q.ty)}" for q in d.params)
        ret = f" -> {self.ty(d.ret)}" if d.ret != UNIT else ""
        return f"fn {d.name}({params}){ret}" + (f" uses {{ {', '.join(d.effects)} }}" if d.effects else "")

    def definition(self, d: Def) -> str:
        head = self.note(d.note, 0) + self.signature(d)
        doc = f"\n  doc {quote(d.doc)}" if d.doc else ""
        if d.kind == "const":
            return f"{head} = {self.expr(d.value)}{doc}\n"
        head += f"{doc}\n" if doc else " "
        if d.kind in ("fn", "test"):
            return f"{head}{self.block(d.body, 0)}\n"
        rows = ""
        for m in d.members:
            tys = ", ".join(self.ty(t) for t in m.tys)
            shown = f"{m.name}: {tys}" if d.kind == "record" else m.name + (f"({tys})" if tys else "")
            rows += f"{self.note(m.note, 1)}  {shown},\n"
        return f"{head}{{\n{rows}}}\n"


def print_def(p: Program, d: Def) -> str:
    return Printer(p, d.module).definition(d)


def to_text(p: Program) -> dict[str, str]:
    return {m: "\n".join(print_def(p, d) for d in p.in_module(m)) for m in p.modules()}
