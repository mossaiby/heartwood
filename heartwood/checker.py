"""Names, types, effects, exhaustiveness and holes. One checker for every interface.

Results are cached per definition. An entry stays valid while the definition's revision
and the *interfaces* of the definitions it used are unchanged, so editing a body re-checks
one definition, and editing a signature re-checks its direct users.
"""
from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from difflib import get_close_matches

from .builtins import BUILTINS
from .graph import (
    ANY, BOOL, EFFECTS, INT, OPEN, STR, UNIT, Assert, Assign, Bin, Builtin, Call, CaseE, ConstE, Def,
    Diag, ExprS, Field, For, Hole, If, IfE, Index, Let, ListE, Lit, Local, Match, MatchE, MRef, NoneE,
    PBind, PCase, PLit, PNone, Program, PSome, PWild, RecordE, Ref, Return, SomeE, Ty, Un, While,
    list_of, option_of, walk,
)
from .parser import KEYWORDS

MAX_OPTIONS = 5
# Open values never exist at run time (an item of `[]`, the content of `None`), so any use is safe
UNKNOWN = ("Any", "Bad", "Open")


def join(a: Ty, b: Ty) -> Ty | None:
    """The type that fits both, or None. Any and Open fit everything."""
    if a.k in UNKNOWN:
        return a if b.k == "Open" and a.k != "Open" else b
    if b.k in UNKNOWN:
        return a
    if a.k != b.k or a.ref != b.ref:
        return None
    args = [join(x, y) for x, y in zip(a.args, b.args)]
    return None if None in args else Ty(a.k, tuple(args), a.ref, a.name)


def has(t: Ty, *kinds: str) -> bool:
    return t.k in kinds or any(has(a, *kinds) for a in t.args)


def bind(param: Ty, t: Ty, env: dict[str, Ty]) -> bool:
    """Match a builtin's parameter type against t, filling in type variables."""
    if param.k == "Var":
        joined = join(env.get(param.name, OPEN), t)
        if joined is not None:
            env[param.name] = joined
        return joined is not None
    if t.k in UNKNOWN:
        return True
    return param.k == t.k and all(bind(p, a, env) for p, a in zip(param.args, t.args))


def fill(t: Ty, env: dict[str, Ty]) -> Ty:
    return env.get(t.name, OPEN) if t.k == "Var" else Ty(t.k, tuple(fill(a, env) for a in t.args), t.ref, t.name)


def close(name: str, known) -> list[str]:
    """The most similar valid names; if none is similar, all of them when there are few."""
    known = sorted(set(known))
    return get_close_matches(name, known, MAX_OPTIONS, 0.6) or (known if len(known) <= MAX_OPTIONS else [])


def interface(d: Def) -> tuple:
    """What users of a definition depend on. Names are left out: references use IDs."""
    return (d.kind, tuple(q.ty for q in d.params), d.ret, tuple(d.effects), d.ty,
            tuple((m.id, tuple(m.tys)) for m in d.members))


@dataclass
class CheckCache:
    clean: dict[int, tuple[int, dict[int, tuple]]] = field(default_factory=dict)
    checked: list[int] = field(default_factory=list)  # definitions checked in the last run


class DefChecker:
    def __init__(self, p: Program, d: Def):
        self.p, self.d = p, d
        self.diags: list[Diag] = []
        self.used: dict[int, tuple] = {}
        self.scopes: list[dict[str, tuple[Ty, bool]]] = [{}]
        self.h = 0
        self.pure = d.kind == "const"

    # -- reporting
    def err(self, code: str, msg: str, node=None, expected: Ty | None = None, options=()) -> Ty:
        rel, col = (node.pos if node is not None and node.pos else (0, 0))
        line = self.d.line + rel if self.d.line and node is not None and node.pos else self.d.line
        shown = self.show(expected) if expected else ""
        self.diags.append(Diag(code, msg, self.d.id, self.h, self.d.module, line, col or 1, shown, list(options)))
        return ANY

    def show(self, t: Ty) -> str:
        return self.p.ty_name(t, self.d.module)

    # -- lookups
    def target(self, ref: Ref, kind: str, what: str, node) -> Def | None:
        d = self.p.defs.get(ref.id)
        if d and d.kind == kind:
            self.used[d.id] = interface(d)
            ref.name = self.p.ref_name(ref, self.d.module)
            return d
        if d:
            self.err("E_NAME", f"`{self.p.ref_name(ref, self.d.module)}` is a {d.kind}, not a {what}", node)
            return None
        names = [self.p.ref_name(Ref("", x.id), self.d.module) for x in self.p.defs.values() if x.kind == kind]
        hint = ""
        head, dot, method = ref.name.partition(".")
        if kind == "fn":
            names += BUILTINS
            if dot and self.local(head):
                hint = f"; Heartwood has no methods, write `{method}({head}, ...)`"
        # a similar last part is a better hint than a similar module name
        last = ref.name.rpartition(".")[2]
        options = [n for n in names if n.rpartition(".")[2] == last] or close(ref.name, names)
        self.err("E_NAME", f"unknown {what} `{ref.name}`{hint}", node, options=options[:MAX_OPTIONS])
        return None

    def member(self, d: Def, m: MRef, code: str, node):
        found = next((x for x in d.members if x.id == m.mid), None)
        if not found:
            name = self.p.member_name(m)
            found = next((x for x in d.members if x.name == name), None)
        if not found:
            what = "field" if d.kind == "record" else "case"
            self.err(code, f"{d.name} has no {what} `{self.p.member_name(m)}`", node,
                     options=close(m.name, [x.name for x in d.members]))
            return None
        m.mid, m.name = found.id, found.name
        return found

    def ty(self, t: Ty | None, node) -> Ty:
        """Check a written type."""
        if t is None:
            return ANY
        d = self.p.defs.get(t.ref) if t.k == "Ref" else None
        if t.k in ("Bad", "Name") or t.k == "Ref" and d is None:
            names = ["Int", "Bool", "Str", "List", "Option"] + [
                self.p.ref_name(Ref("", x.id), self.d.module)
                for x in self.p.defs.values() if x.kind in ("record", "enum")]
            return self.err("E_NAME", f"unknown type `{self.show(t)}`", node, options=close(self.show(t), names))
        if d:
            self.used[d.id] = interface(d)
            if d.kind not in ("record", "enum"):
                return self.err("E_NAME", f"`{self.show(t)}` is a {d.kind}, not a type", node)
        for a in t.args:
            self.ty(a, node)
        return t

    def of(self, t: Ty) -> Def | None:
        """The definition behind a type."""
        d = self.p.defs.get(t.ref) if t.k == "Ref" else None
        if d:
            self.used[d.id] = interface(d)
        return d

    # -- locals
    def local(self, name: str) -> tuple[Ty, bool] | None:
        return next((s[name] for s in reversed(self.scopes) if name in s), None)

    def declare(self, name: str, t: Ty, node, mut: bool = False) -> None:
        if name == "_":
            return
        if self.local(name):
            self.err("E_SHADOW", f"`{name}` is already defined here; choose another name"
                     " (or make it a `var` and assign to it)", node)
        self.scopes[-1][name] = (t, mut)

    # -- expressions
    def expr(self, e, want: Ty | None = None, why: str = "") -> Ty:
        """Type of e. With `want`, report a mismatch and use `want` to settle open types."""
        t = self.synth(e, want)
        if t == UNIT:
            return self.err("E_TYPE", "this call returns nothing, so it cannot be used as a value", e, want)
        if want is None:
            return t
        joined = join(want, t)
        if joined is None:
            self.err("E_TYPE", f"{why or 'this'} has type {self.show(t)}", e, want)
            return want
        return joined

    def synth(self, e, want: Ty | None) -> Ty:
        want = want or OPEN
        match e:
            case Lit():
                return BOOL if isinstance(e.v, bool) else INT if isinstance(e.v, int) else STR
            case Hole():
                t = want if want.k != "Open" else None
                self.err("HOLE", f"?{e.name} still has to be written", e, t)
                return ANY
            case Local():
                found = self.local(e.name)
                if found:
                    return found[0]
                names = [n for s in self.scopes for n in s]
                return self.err("E_NAME", f"unknown name `{e.name}`", e, options=close(e.name, names))
            case ConstE():
                d = self.target(e.ref, "const", "constant", e)
                return d.ty if d else ANY
            case Call():
                return self.call(e)
            case Builtin():
                return self.builtin(e)
            case Field():
                t = self.expr(e.obj)
                d = self.of(t)
                if d and d.kind == "record":
                    m = self.member(d, e.m, "E_FIELD", e.m)
                    return m.tys[0] if m else ANY
                if t.k not in UNKNOWN and not (d and d.kind == "record"):
                    self.err("E_FIELD", f"{self.show(t)} has no fields", e)
                return ANY
            case Index():
                t = self.expr(e.obj)
                self.expr(e.idx, INT, "the index")
                if t.k == "List":
                    return t.args[0]
                if t.k not in UNKNOWN:
                    hint = "; use slice(s, i, i + 1) for a character" if t == STR else ""
                    self.err("E_TYPE", f"only a List can be indexed, not {self.show(t)}{hint}", e)
                return ANY
            case RecordE():
                return self.record(e)
            case CaseE():
                d = self.target(e.ref, "enum", "enum", e)
                m = self.member(d, e.m, "E_CASE", e.m) if d else None
                self.arguments(e.args, m.tys if m else None, f"case {e.m.name}", e)
                return Ty("Ref", ref=d.id) if d else ANY
            case SomeE():
                return option_of(self.expr(e.e, want.args[0] if want.k == "Option" else None))
            case NoneE():
                return option_of(OPEN)
            case ListE():
                t = want.args[0] if want.k == "List" else OPEN
                for x in e.items:
                    t = self.expr(x, t, "this item")
                return list_of(t)
            case Un():
                t = BOOL if e.op == "!" else INT
                self.expr(e.e, t, f"the operand of `{e.op}`")
                return t
            case Bin():
                return self.binary(e)
            case IfE():
                self.expr(e.c, BOOL, "the condition")
                return self.expr(e.b, self.expr(e.a, want, "this branch"), "this branch")
            case MatchE():
                t = want

                def body(arm):
                    nonlocal t
                    t = self.expr(arm.body, t, "this arm")
                self.arms(e, body)
                return t
        raise TypeError(f"not an expression: {e!r}")

    def binary(self, e: Bin) -> Ty:
        if e.op in ("&&", "||"):
            self.expr(e.l, BOOL, f"the left side of `{e.op}`")
            self.expr(e.r, BOOL, f"the right side of `{e.op}`")
            return BOOL
        if e.op in ("==", "!="):
            self.expr(e.r, self.expr(e.l), "the right side")
            return BOOL
        allowed = (INT, STR) if e.op in ("+", "<", "<=", ">", ">=") else (INT,)
        left = self.expr(e.l)
        if left.k in UNKNOWN:
            left = self.expr(e.r)
        elif left in allowed:
            hint = "the right side"
            if left == STR and e.op == "+":
                hint += " (use str(...) to convert)"
            self.expr(e.r, left, hint)
        else:
            self.expr(e.r)
        if left not in allowed and left.k not in UNKNOWN:
            hint = "; use concat(a, b) for lists" if left.k == "List" and e.op == "+" else ""
            self.err("E_TYPE", f"`{e.op}` works on {' or '.join(map(self.show, allowed))}, not {self.show(left)}{hint}", e)
        return (left if len(allowed) == 2 else INT) if e.op in "+-*/%" else BOOL

    def arguments(self, args: list, tys: list | None, what: str, node, names: list | None = None) -> None:
        if tys is not None and len(args) != len(tys):
            parts = [f"{n}: {self.show(t)}" for n, t in zip(names, tys)] if names else [self.show(t) for t in tys]
            self.err("E_ARGS", f"{what} takes {len(tys)} argument{'s' * (len(tys) != 1)}"
                     f" ({', '.join(parts)}), but got {len(args)}", node)
            tys = None
        for i, a in enumerate(args):
            self.expr(a, tys[i] if tys else None, f"argument {names[i] if names and tys else i + 1}")

    def effects(self, name: str, needed, node) -> None:
        missing = sorted(set(needed) - set(self.d.effects))
        if self.pure and needed:
            self.err("E_EFFECT", f"a constant cannot use effects, but `{name}` uses {', '.join(needed)}", node)
        elif missing and self.d.kind == "fn":
            uses = f"uses {{ {', '.join(sorted({*needed, *self.d.effects}))} }}"
            self.err("E_EFFECT", f"`{name}` uses {', '.join(missing)}, which {self.d.name} does not declare",
                     node, options=[uses])

    def call(self, e: Call) -> Ty:
        d = self.target(e.ref, "fn", "function", e)
        if not d:
            self.arguments(e.args, None, "", e)
            return ANY
        self.arguments(e.args, [q.ty for q in d.params], d.name, e, [q.name for q in d.params])
        if self.pure:
            self.err("E_CONST", "a constant can only use operators, built-in functions and other constants", e)
        else:
            self.effects(d.name, d.effects, e)
        return d.ret

    def builtin(self, e: Builtin) -> Ty:
        sigs = BUILTINS[e.name]
        first = self.expr(e.args[0]) if e.args else None
        fits = [s for s in sigs if s.params and first and bind(s.params[0], first, {})] or sigs
        sig = fits[0]
        if sig.effect:
            self.effects(e.name, [sig.effect], e)
        if sig.test_only and self.d.kind != "test":
            self.err("E_TEST_ONLY", f"{e.name} can only be used directly in a test", e)
        if len(e.args) != len(sig.params):
            shown = ", ".join(self.sig_ty(t) for t in sig.params)
            self.err("E_ARGS", f"{e.name} takes {len(sig.params)} argument{'s' * (len(sig.params) != 1)}"
                     f" ({shown}), but got {len(e.args)}", e)
            for a in e.args[1:]:
                self.expr(a)
            return ANY
        env: dict[str, Ty] = {}
        if first and not bind(sig.params[0], first, env):
            wants = " or ".join(dict.fromkeys(self.sig_ty(s.params[0]) for s in sigs))
            self.err("E_TYPE", f"argument 1 of {e.name} must be {wants}, not {self.show(first)}", e.args[0])
        unsure = first is not None and first.k in UNKNOWN and len(sigs) > 1
        for i, a in enumerate(e.args[1:], 1):
            t = self.expr(a, None if unsure else fill(sig.params[i], env), f"argument {i + 1} of {e.name}")
            if not unsure:
                bind(sig.params[i], t, env)
        if unsure and len({s.ret for s in sigs}) > 1:
            return ANY
        return fill(sig.ret, env)

    def sig_ty(self, t: Ty) -> str:
        return "T" if t.k == "Var" else t.k + (f"<{self.sig_ty(t.args[0])}>" if t.args else "")

    def record(self, e: RecordE) -> Ty:
        d = self.target(e.ref, "record", "record", e)
        seen = set()
        for x in e.inits:
            m = self.member(d, x.m, "E_FIELD", x) if d else None
            self.expr(x.e, m.tys[0] if m else None, f"field {x.m.name}")
            if x.m.name in seen:
                self.err("E_FIELD", f"field `{x.m.name}` is given twice", x)
            seen.add(x.m.name)
        if not d:
            return ANY
        missing = [f"{m.name}: {self.show(m.tys[0])}" for m in d.members if m.name not in seen]
        if missing:
            self.err("E_FIELD", f"{d.name} is missing fields: {', '.join(missing)}", e)
        return Ty("Ref", ref=d.id)

    # -- match
    def arms(self, e, body) -> None:
        """Check the patterns of a Match or MatchE, calling body(arm) with the names in scope."""
        t = self.expr(e.e)
        d = self.of(t)
        full = {"true", "false"} if t == BOOL else {"Some", "None"} if t.k == "Option" else None
        if d and d.kind == "enum":
            full = {m.name for m in d.members}
        elif t.k in ("List", "Ref"):
            self.err("E_MATCH", f"cannot match on {self.show(t)}; it must be an enum, Option, Int, Str or Bool", e.e)
            t, d = ANY, None
        seen: set = set()
        for arm in e.arms:
            q = arm.pat
            self.scopes.append({})
            key = None
            names: list[tuple[str, Ty]] = []
            fits = t.k in UNKNOWN
            match q:
                case PWild() | PBind():
                    fits, key = True, "_"
                    names = [(q.name, t)] if isinstance(q, PBind) else []
                case PLit():
                    fits = fits or t == (BOOL if isinstance(q.v, bool) else INT if isinstance(q.v, int) else STR)
                    key = str(q.v).lower() if isinstance(q.v, bool) else q.v
                case PSome():
                    fits, key = fits or t.k == "Option", "Some"
                    names = [(q.name, t.args[0] if t.k == "Option" else ANY)]
                case PNone():
                    fits, key = fits or t.k == "Option", "None"
                case PCase():
                    fits, key = fits or bool(d), q.m.name
                    m = None
                    if q.ref:
                        fits = True
                        self.err("E_CASE", f"unknown case `{q.ref.name}.{q.m.name}`; write just the case name", q,
                                 options=close(q.m.name, full or ()))
                    elif d:
                        m = self.member(d, q.m, "E_CASE", q)
                        key = q.m.name
                        if m and len(m.tys) != len(q.binds):
                            shown = f"({', '.join(self.show(x) for x in m.tys)})" if m.tys else "no values"
                            self.err("E_ARGS", f"case {m.name} holds {shown}, but the pattern names {len(q.binds)}", q)
                            m = None
                    names = [(n, m.tys[i] if m else ANY) for i, n in enumerate(q.binds)]
            if not fits:
                self.err("E_MATCH", f"this pattern cannot match a value of type {self.show(t)}", q,
                         options=sorted(full or ()))
            elif key in seen or "_" in seen or full is not None and full <= seen:
                self.err("E_MATCH", "this arm can never be reached", q)
            seen.add(key)
            for n, nt in names:
                self.declare(n, nt, q)
            body(arm)
            self.scopes.pop()
        if "_" in seen or t.k in UNKNOWN:
            return
        if full is None:
            self.err("E_MATCH", f"a match on {self.show(t)} needs a final `_` arm", e)
        elif full - seen:
            self.err("E_MATCH", f"missing cases: {', '.join(sorted(full - seen))}", e)

    # -- statements
    def block(self, body: list) -> None:
        self.scopes.append({})
        for s in body:
            self.stmt(s)
        self.scopes.pop()

    def stmt(self, s) -> None:
        saved, self.h = self.h, s.h
        self.stmt_body(s)
        self.h = saved

    def stmt_body(self, s) -> None:
        match s:
            case Let():
                want = self.ty(s.ty, s) if s.ty else None
                t = self.expr(s.e, want, f"the value of {s.name}")
                if want is None and has(t, "Open"):
                    self.err("E_INFER", f"the type of `{s.name}` is unclear; write it, as in"
                             f" `{s.name}: {'Option' if t.k == 'Option' else 'List'}<Int>`", s)
                    t = ANY
                self.declare(s.name, want or t, s, s.mut)
            case Assign():
                root = s.target
                while isinstance(root, (Field, Index)):
                    root = root.obj
                if not isinstance(root, Local):
                    self.err("E_ASSIGN", "only a variable, or a field or item of one, can be assigned to", s)
                    self.expr(s.e)
                    return
                found = self.local(root.name)
                if found and not found[1]:
                    self.err("E_ASSIGN", f"`{root.name}` cannot change; declare it with `var`"
                             " (parameters and loop names must be copied into a `var` first)", s)
                self.expr(s.e, self.expr(s.target), "the new value")
            case If():
                self.expr(s.c, BOOL, "the condition")
                self.block(s.then)
                if s.els is not None:
                    self.block(s.els)
            case Match():
                self.arms(s, lambda arm: self.block(arm.body))
            case For():
                t = self.expr(s.e)
                if t.k not in ("List", *UNKNOWN):
                    hint = "; use range(0, n)" if t == INT else ""
                    self.err("E_TYPE", f"`for` needs a List, not {self.show(t)}{hint}", s.e)
                self.scopes.append({})
                self.declare(s.name, t.args[0] if t.k == "List" else ANY, s)
                self.block(s.body)
                self.scopes.pop()
            case While():
                self.expr(s.c, BOOL, "the condition")
                self.block(s.body)
            case Return():
                if s.e is None:
                    if self.d.ret != UNIT:
                        self.err("E_RETURN", "a value must be returned here", s, self.d.ret)
                elif self.d.ret == UNIT:
                    self.err("E_RETURN", f"{self.d.name} declares no return type, so it cannot return a value", s)
                    self.expr(s.e)
                else:
                    self.expr(s.e, self.d.ret, "the returned value")
            case Assert():
                self.expr(s.e, BOOL, "the condition")
            case ExprS():
                t = self.synth(s.e, None)
                if t.k not in ("Unit", "Any", "Bad"):
                    self.err("E_UNUSED", f"this call returns {self.show(t)}, which is ignored; built-in functions"
                             " return a new value instead of changing one (use `let _ = ...` to ignore it on purpose)", s)

    def returns(self, body: list) -> bool:
        """Whether a block can never reach its end."""
        for s in body:
            if isinstance(s, Return):
                return True
            if isinstance(s, If) and s.els is not None and self.returns(s.then) and self.returns(s.els):
                return True
            if isinstance(s, Match) and s.arms and all(self.returns(a.body) for a in s.arms):
                return True
            if isinstance(s, While) and isinstance(s.c, Lit) and s.c.v is True:
                return True
        return False

    def run(self) -> list[Diag]:
        d = self.d
        for q in d.params:
            self.declare(q.name, self.ty(q.ty, q), q)
        names: set[str] = set()
        for m in d.members:
            for t in m.tys:
                self.ty(t, m)
            if m.name in names:
                self.err("E_DUP", f"`{m.name}` is defined twice in {d.name}", m)
            names.add(m.name)
        if d.kind == "const":
            self.ty(d.ty, d)
            self.expr(d.value, d.ty, "the value")
        elif d.kind in ("fn", "test"):
            if d.ret != UNIT:
                self.ty(d.ret, d)
            self.block(d.body)
            if d.ret != UNIT and not self.returns(d.body):
                self.err("E_RETURN", f"{d.name} can reach its end without returning a value", d, d.ret)
        return self.diags


def _global(p: Program) -> list[Diag]:
    """Rules that no single definition can check: names and constant cycles."""
    out: list[Diag] = []

    def err(d: Def, code: str, msg: str) -> None:
        out.append(Diag(code, msg, d.id, 0, d.module, d.line, 1 if d.line else 0))

    seen: dict = {}
    for d in sorted(p.defs.values(), key=lambda d: (d.module, d.ord, d.id)):
        if d.key in seen:
            err(d, "E_DUP", f"{d.module} already has a definition named `{d.name}`")
        seen[d.key] = d
        shape = {"test": r"(?s).*", "fn": r"[a-z_][A-Za-z0-9_]*"}.get(d.kind, r"[A-Z][A-Za-z0-9_]*")
        if not re.fullmatch(shape, d.name) or d.name in KEYWORDS:
            err(d, "E_NAME", f"`{d.name}` is not a valid {d.kind} name")
        elif d.kind == "fn" and d.name in BUILTINS or d.name in ("Int", "Bool", "Str", "Unit", "List", "Option", "Some", "None"):
            err(d, "E_DUP", f"`{d.name}` is built in; choose another name")
        if any(x not in EFFECTS for x in d.effects):
            err(d, "E_EFFECT", f"the effects are {', '.join(EFFECTS)}")

    uses = {d.id: [n.ref.id for n in walk(d.value) if isinstance(n, ConstE)]
            for d in p.defs.values() if d.kind == "const"}
    done: set[int] = set()
    for start in uses:
        path: list[int] = []
        stack = [(start, iter(uses[start]))] if start not in done else []
        path += [start] if stack else []
        while stack:
            at, rest = stack[-1]
            nxt = next(rest, None)
            if nxt is None:
                stack.pop()
                done.add(path.pop())
            elif nxt in path:
                loop = [p.defs[i].name for i in path[path.index(nxt):] + [nxt]]
                err(p.defs[at], "E_CYCLE", f"constants depend on each other: {' -> '.join(loop)}")
            elif nxt in uses and nxt not in done:
                path.append(nxt)
                stack.append((nxt, iter(uses[nxt])))
    return out


def check(p: Program, cache: CheckCache | None = None, copy: bool = False) -> list[Diag]:
    """All messages, in source order. Also binds field and case names to their IDs.

    With `copy`, definitions are copied before anything is bound, so that a program sharing
    them with `p` stays as it was. Use it to try out a change that may be rejected.
    """
    cache = cache if cache is not None else CheckCache()
    cache.checked = []
    diags = _global(p)
    faces = {i: interface(d) for i, d in p.defs.items()}
    for d in list(p.defs.values()):
        entry = cache.clean.get(d.id)
        if entry and entry[0] == d.rev and all(faces.get(i) == f for i, f in entry[1].items()):
            continue
        if copy:
            d = p.defs[d.id] = deepcopy(d)
        c = DefChecker(p, d)
        found = c.run()
        cache.checked.append(d.id)
        diags += found
        if found:
            cache.clean.pop(d.id, None)  # with messages, always check again
        else:
            cache.clean[d.id] = (d.rev, c.used)
    order = {d.id: (d.module, d.ord, d.id) for d in p.defs.values()}
    return sorted(diags, key=lambda x: (order[x.def_id], x.line, x.col))
