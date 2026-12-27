"""Random programs, built directly as graphs.

Programs are well typed by construction, so one generator serves two properties: text
round trips, and "checked programs never crash the interpreter". With messy=True, holes and
unknown names are mixed in; such programs must still survive the round trip.
"""
from __future__ import annotations

from random import Random

from heartwood.graph import (
    BOOL, INT, INT_MAX, INT_MIN, STR, UNIT, Arm, Assert, Assign, Bin, Builtin, Call, CaseE, ConstE,
    Def, ExprS, Field, For, Hole, If, IfE, Index, Init, Let, ListE, Lit, Local, Match, MatchE, Member,
    MRef, NoneE, Param, PBind, PCase, PLit, PNone, Program, PSome, PWild, RecordE, Ref, Return, SomeE,
    Ty, Un, While, list_of, option_of,
)

STRINGS = ["", "a", "tea bag", 'quote " and \\', "line\nbreak", "tab\t", "é ü 漢", "\u0000\u200b", "// no comment", "{ }"]
NOTES = ["", "", "", "why this is here", "two\nlines", "  indented", "", 'with "quotes" // and more']


class Gen:
    def __init__(self, seed: int, messy: bool = False):
        self.r, self.messy = Random(seed), messy
        self.p = Program()
        self.n = 0
        self.records: list[Def] = []
        self.enums: list[Def] = []
        self.fns: list[Def] = []
        self.consts: list[Def] = []
        self.vars: list[tuple[str, Ty, bool]] = []
        self.d: Def | None = None

    def name(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n}"

    def note(self) -> str:
        return self.r.choice(NOTES)

    def ty(self, depth: int = 2) -> Ty:
        k = self.r.randrange(8 if depth else 5)
        if k < 3:
            return (INT, STR, BOOL)[k]
        if k < 5:
            pool = self.records + self.enums
            return Ty("Ref", ref=self.r.choice(pool).id) if pool else INT
        return (list_of if k < 7 else option_of)(self.ty(depth - 1))

    def add(self, d: Def) -> Def:
        d.module, d.ord, d.note = self.r.choice("ab"), self.n, self.note()
        if d.kind != "test" or self.r.random() < 0.5:
            d.doc = self.r.choice(["", "", "What it does.", 'odd "doc"\n\\ text'])
        return self.p.add(d)

    # -- expressions
    def lit(self, t: Ty) -> Lit:
        r = self.r
        if t == INT:
            return Lit(r.choice([0, 1, 2, 3, -1, -7, 25, 100, INT_MAX, INT_MIN]))
        return Lit(r.choice([True, False]) if t == BOOL else r.choice(STRINGS))

    def leaf(self, t: Ty):
        """The smallest value of a type; always ends, since enums have a case without values."""
        if t.k in ("Int", "Bool", "Str"):
            return self.lit(t)
        if t.k == "List":
            return ListE([])
        if t.k == "Option":
            return NoneE()
        d = self.p.defs[t.ref]
        if d.kind == "enum":
            return CaseE(Ref("", d.id), MRef(d.members[0].name), [])
        return RecordE(Ref("", d.id), [Init(MRef(m.name), self.leaf(m.tys[0])) for m in d.members])

    def expr(self, t: Ty, depth: int):
        r = self.r
        if self.messy and r.random() < 0.05:
            return r.choice([Hole("todo"), Local("nowhere"), ConstE(Ref("GONE")), Call(Ref("a.gone"), [])])
        usable = [Local(n) for n, vt, _ in self.vars if vt == t]
        for n, vt, _ in self.vars:
            if vt.k == "Ref" and self.p.defs[vt.ref].kind == "record":
                usable += [Field(Local(n), MRef(m.name)) for m in self.p.defs[vt.ref].members if m.tys[0] == t]
            if vt == list_of(t):
                usable.append(Index(Local(n), Lit(0)))
        usable += [ConstE(Ref("", c.id)) for c in self.consts if c.ty == t]
        if usable and r.random() < 0.4:
            return r.choice(usable)
        if depth <= 0:
            return self.leaf(t)
        sub = lambda u: self.expr(u, depth - 1)
        k = r.randrange(10)
        if k == 0:
            return IfE(sub(BOOL), sub(t), sub(t))
        if k == 1:
            return self.match(depth, lambda: self.expr(t, depth - 1), MatchE)
        pure = self.d is None or self.d.kind == "const"
        fns = [f for f in self.fns if f.ret == t and set(f.effects) <= set(self.d.effects)] if not pure else []
        if k in (2, 3) and fns:
            f = r.choice(fns)
            return Call(Ref("", f.id), [sub(q.ty) for q in f.params])
        if t == INT:
            if k == 4:
                return Builtin("len", [sub(STR)])
            if k == 5:
                return Builtin(r.choice(["min", "max"]), [sub(INT), sub(INT)])
            if k == 6 and not pure and "Clock" in self.d.effects:
                return Builtin("now", [])
            if k == 7:
                e = sub(INT)
                return Un("-", e) if not isinstance(e, Lit) else e
            return Bin(r.choice("+-*/%"), sub(INT), sub(INT))
        if t == STR:
            if k == 4:
                return Builtin("str", [sub(r.choice([INT, BOOL]))])
            if k == 5:
                return Builtin("join", [sub(list_of(STR)), sub(STR)])
            return Bin("+", sub(STR), sub(STR))
        if t == BOOL:
            if k == 4:
                return Un("!", sub(BOOL))
            if k in (5, 6):
                return Bin(r.choice(["&&", "||"]), sub(BOOL), sub(BOOL))
            u = self.ty(1) if k == 7 else r.choice([INT, STR])
            left = sub(u)
            return Bin(r.choice(["==", "!="] if k == 7 else ["<", "<=", ">", ">="]), left, sub(u))
        if t.k == "List":
            if k == 4:
                return Builtin("push", [sub(t), sub(t.args[0])])
            if k == 5:
                return Builtin("concat", [sub(t), sub(t)])
            if k == 6 and t.args[0] == STR:
                return Builtin("split", [sub(STR), Lit(",")])
            if k == 7 and t.args[0] == INT:
                return Builtin("range", [Lit(0), Lit(r.randrange(5))])
            return ListE([sub(t.args[0]) for _ in range(r.randrange(4))])
        if t.k == "Option":
            if k == 4 and t.args[0] == INT:
                return Builtin("parse_int", [sub(STR)])
            return SomeE(sub(t.args[0]))
        d = self.p.defs[t.ref]
        if d.kind == "enum":
            m = r.choice(d.members)
            return CaseE(Ref("", d.id), MRef(m.name), [sub(u) for u in m.tys])
        inits = [Init(MRef(m.name), sub(m.tys[0])) for m in d.members]
        r.shuffle(inits)
        return RecordE(Ref("", d.id), inits)

    def match(self, depth: int, body, cls):
        """A complete Match or MatchE over a random type."""
        r = self.r
        t = r.choice([INT, STR, BOOL, option_of(self.ty(1))] + [Ty("Ref", ref=d.id) for d in self.enums] * 2)
        value = self.expr(t, depth - 1)
        if t.k == "Ref":
            pats = [(PCase(None, MRef(m.name), [r.choice(["_", self.name("m")]) for _ in m.tys]), m.tys)
                    for m in self.p.defs[t.ref].members]
        elif t.k == "Option":
            pats = [(PSome(self.name("m")), [t.args[0]]), (PNone(), [])]
        elif t == BOOL:
            pats = [(PLit(True), []), (PLit(False), [])]
        else:
            pats = [(PLit(v), []) for v in ((0, -5) if t == INT else ("a", "line\nbreak"))]
            pats.append(r.choice([(PWild(), []), (PBind(self.name("m")), [t])]))
        arms = []
        for q, tys in pats:
            names = q.binds if isinstance(q, PCase) else [q.name] if isinstance(q, (PSome, PBind)) else []
            n = len(self.vars)
            self.vars += [(x, u, False) for x, u in zip(names, tys) if x != "_"]
            arms.append(Arm(q, body()))
            del self.vars[n:]
        return cls(value, arms)

    # -- statements
    def block(self, depth: int) -> list:
        n = len(self.vars)
        out = [self.stmt(depth) for _ in range(self.r.randrange(4))]
        del self.vars[n:]
        return out

    def stmt(self, depth: int):
        s = self.stmt_body(depth)
        s.note = self.note()
        return s

    def stmt_body(self, depth: int):
        r = self.r
        k = r.randrange(12 if depth else 5)
        if k in (3, 4):
            targets = [(Local(n), t) for n, t, mut in self.vars if mut]
            for e, t in targets[:]:
                if t.k == "List":
                    targets.append((Index(e, self.expr(INT, 1)), t.args[0]))
                elif t.k == "Ref" and self.p.defs[t.ref].kind == "record":
                    targets += [(Field(e, MRef(m.name)), m.tys[0]) for m in self.p.defs[t.ref].members]
            if targets:
                e, t = r.choice(targets)
                return Assign(e, self.expr(t, 2))
        if k <= 4:
            t, mut, name = self.ty(), r.random() < 0.5, self.name("v")
            e = self.expr(t, 3)
            self.vars.append((name, t, mut))
            return Let(mut, name, t, e)
        if k == 5:
            return If(self.expr(BOOL, 2), self.block(depth - 1), r.choice([None, self.block(depth - 1)]))
        if k == 6:
            return self.match(3, lambda: self.block(depth - 1), Match)
        if k == 7:
            t, name = self.ty(1), self.name("x")
            e = self.expr(list_of(t), 2)
            self.vars.append((name, t, False))
            body = self.block(depth - 1)
            self.vars.pop()
            return For(name, e, body)
        if k == 8:
            return While(self.expr(BOOL, 2), self.block(depth - 1))
        if k == 9:
            return Assert(self.expr(BOOL, 2))
        if k == 10 and "Out" in self.d.effects:
            return ExprS(Builtin("print", [self.expr(STR, 2)]))
        return Return(self.expr(self.d.ret, 2) if self.d.ret != UNIT else None)

    # -- programs
    def program(self) -> Program:
        r = self.r
        for _ in range(3):
            tys = [self.ty() for _ in range(r.randrange(4))]
            d = Def("record", "", self.name("R"), members=[Member("", self.name("f"), [t], self.note()) for t in tys])
            self.records.append(self.add(d))
            d = Def("enum", "", self.name("E"))
            d.members = [Member("", self.name("C"), [self.ty() for _ in range(i and r.randrange(3))], self.note())
                         for i in range(r.randrange(1, 4))]
            self.enums.append(self.add(d))
        for _ in range(3):
            t = self.ty()
            self.d = Def("const", "", self.name("K"), ty=t)
            self.d.value = self.expr(t, 2)
            self.consts.append(self.add(self.d))
        for i in range(6):
            test = i % 3 == 2
            effects = [e for e in ("Clock", "Out") if r.random() < 0.5]
            self.d = d = Def("test" if test else "fn", "", self.name("test " if test else "fn_"))
            if test:
                d.name += r.choice(STRINGS)
            else:
                d.params = [Param(self.name("p"), self.ty()) for _ in range(r.randrange(4))]
                d.ret, d.effects = r.choice([UNIT, self.ty(), self.ty()]), effects
            self.vars = [(q.name, q.ty, False) for q in d.params]
            d.body = [self.stmt(3) for _ in range(r.randrange(1, 6))]
            if d.ret != UNIT:
                d.body.append(Return(self.expr(d.ret, 2)))
            if test:
                d.effects = []
            self.add(d)
            if not test:
                self.fns.append(d)
        return self.p
