"""Runs checked programs. Each definition is compiled to Python closures on first use.

Values never change: assigning to a field or item copies the path to it. All effects go to
a fake world (files in memory, a fixed clock, captured output), so runs are repeatable and
cannot touch the real machine.

Values: Int, Bool, Str and List are the Python types. A record is a tuple of its fields, an
enum value is (case ID, values...), Some(x) is ("Some", x) and None is ("None",).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field

from .graph import (
    INT_MAX, INT_MIN, Assert, Assign, Bin, Builtin, Call, CaseE, ConstE, Def, ExprS, Field, For, Hole,
    If, IfE, Index, Let, ListE, Lit, Local, Match, MatchE, MRef, NoneE, PBind, PCase, PLit, PNone,
    Program, PSome, PWild, RecordE, Return, SomeE, Un, While,
)

MAX_SIZE = 10_000_000  # longest Str or List
MAX_DEPTH = 2_000      # nested calls
NONE = ("None",)
UNIT_RESULT = (None,)


class Trap(Exception):
    """A run-time failure of the program, as opposed to a bug in this interpreter."""
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg
        self.trace: list[tuple[int, int]] = []  # (definition, handle), innermost first


@dataclass
class World:
    files: dict[str, str] = field(default_factory=dict)
    clock: int = 0
    out: list[str] = field(default_factory=list)


def show(v, depth: int = 4) -> str:
    """A short form of a value, for messages."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return repr(v if len(v) <= 60 else v[:57] + "...")
    if isinstance(v, int):
        return str(v)
    if depth == 0:
        return "..."
    if isinstance(v, list):
        return "[" + ", ".join([show(x, depth - 1) for x in v[:8]]) + (", ..." if len(v) > 8 else "") + "]"
    if v == NONE:
        return "None"
    if v and v[0] == "Some" and len(v) == 2:
        return f"Some({show(v[1], depth - 1)})"
    return "(" + ", ".join([show(x, depth - 1) for x in v]) + ")"


def equal(a, b) -> bool:
    """Structural equality without recursion, because values can be nested very deeply."""
    todo = [(a, b)]
    while todo:
        x, y = todo.pop()
        if isinstance(x, (list, tuple)):
            if x is y:
                continue
            if len(x) != len(y):
                return False
            todo.extend(zip(x, y))
        elif x != y:
            return False
    return True


def small(n: int) -> int:
    if INT_MIN <= n <= INT_MAX:
        return n
    raise Trap("T_OVERFLOW", "the result does not fit in Int (64 bits)")


def divide(a: int, b: int) -> int:
    if b == 0:
        raise Trap("T_DIV", "division by zero")
    q = abs(a) // abs(b)
    return small(q if (a < 0) == (b < 0) else -q)  # rounds toward zero


def remainder(a: int, b: int) -> int:
    if b == 0:
        raise Trap("T_DIV", "division by zero")
    r = abs(a) % abs(b)
    return -r if a < 0 else r


class Interp:
    def __init__(self, p: Program, world: World | None = None, fuel: int = 5_000_000):
        self.p, self.world, self.fuel = p, world or World(), fuel
        self.code: dict[int, object] = {}
        self.consts: dict[int, object] = {}
        self.at = (0, 0)
        self.calls: list[tuple[int, int]] = []

    # -- limits
    def burn(self, n: int = 1) -> None:
        self.fuel -= n
        if self.fuel < 0:
            raise Trap("T_FUEL", "the program ran for too long")

    def sized(self, n: int) -> None:
        if n > MAX_SIZE:
            raise Trap("T_SIZE", f"a value would exceed {MAX_SIZE} items")
        self.burn(1 + n // 16)

    # -- calls
    def call(self, did: int, args: list):
        self.burn()
        if len(self.calls) >= MAX_DEPTH:
            raise Trap("T_STACK", f"more than {MAX_DEPTH} nested calls")
        body = self.code.get(did)
        d = self.p.defs[did]
        if body is None:
            body = self.code[did] = self.block(d, d.body)
        saved = self.at
        self.calls.append(saved)
        self.at = (did, 0)
        done = body({q.name: a for q, a in zip(d.params, args)})
        self.calls.pop()  # left in place when a Trap passes, to give the trace
        self.at = saved
        return done[0] if done else None

    def const(self, did: int):
        if did not in self.consts:
            d = self.p.defs[did]
            saved, self.at = self.at, (did, 0)
            self.consts[did] = self.expr(d, d.value)({})
            self.at = saved
        return self.consts[did]

    def run(self, did: int, args: list | None = None):
        """Call a definition from outside. Raises Trap, with its trace filled in."""
        limit = sys.getrecursionlimit()
        sys.setrecursionlimit(max(limit, 400_000))
        try:
            return self.call(did, args or [])
        except RecursionError:
            t = Trap("T_STACK", "expressions and calls are nested too deeply")
            t.trace = [self.at]
            raise t from None
        except Trap as t:
            t.trace = [self.at, *[c for c in reversed(self.calls) if c[0]]]
            raise
        finally:
            self.calls.clear()
            sys.setrecursionlimit(limit)

    # -- expressions: each returns a function from the local variables to a value
    def slot(self, m: MRef) -> int:
        """Position of a field in its record. The checker leaves a field unbound only on a value
        that can never exist, such as an item of `[]`; that code is never reached, so -1 is fine."""
        d = self.p.defs.get(int(m.mid.partition(".")[0])) if m.mid else None
        ids = [x.id for x in d.members] if d else []
        return ids.index(m.mid) if m.mid in ids else -1

    def expr(self, d: Def, e):
        sub = lambda x: self.expr(d, x)
        match e:
            case Lit():
                v = e.v
                return lambda env: v
            case Local():
                name = e.name
                return lambda env: env[name]
            case Hole():
                def hole(env):
                    raise Trap("T_HOLE", f"reached the unfinished part ?{e.name}")
                return hole
            case ConstE():
                did = e.ref.id
                return lambda env: self.const(did)
            case Call():
                did, args = e.ref.id, [sub(a) for a in e.args]
                return lambda env: self.call(did, [a(env) for a in args])
            case Builtin():
                f, args = getattr(self, "b_" + e.name), [sub(a) for a in e.args]
                return lambda env: f(*[a(env) for a in args])
            case Field():
                obj, i = sub(e.obj), self.slot(e.m)
                return lambda env: obj(env)[i]
            case Index():
                obj, idx = sub(e.obj), sub(e.idx)
                return lambda env: self.item(obj(env), idx(env))
            case RecordE():
                inits = [(self.slot(x.m), sub(x.e)) for x in e.inits]

                def record(env):
                    out = [None] * len(inits)
                    for i, f in inits:  # evaluated in the order written
                        out[i] = f(env)
                    return tuple(out)
                return record
            case CaseE():
                mid, args = e.m.mid, [sub(a) for a in e.args]
                return lambda env: (mid, *[a(env) for a in args])
            case SomeE():
                inner = sub(e.e)
                return lambda env: ("Some", inner(env))
            case NoneE():
                return lambda env: NONE
            case ListE():
                items = [sub(a) for a in e.items]
                return lambda env: [a(env) for a in items]
            case Un():
                inner = sub(e.e)
                if e.op == "!":
                    return lambda env: not inner(env)
                return lambda env: small(-inner(env))
            case Bin():
                return self.binary(e.op, sub(e.l), sub(e.r))
            case IfE():
                c, a, b = sub(e.c), sub(e.a), sub(e.b)
                return lambda env: a(env) if c(env) else b(env)
            case MatchE():
                value, arms = sub(e.e), [(self.pattern(a.pat), sub(a.body)) for a in e.arms]

                def match_(env):
                    v = value(env)
                    for test, body in arms:
                        if test(v, env):
                            return body(env)
                    raise AssertionError("no arm matched a checked match")
                return match_
        raise TypeError(f"not an expression: {e!r}")

    def binary(self, op: str, l, r):
        match op:
            case "&&":
                return lambda env: l(env) and r(env)
            case "||":
                return lambda env: l(env) or r(env)
            case "==":
                return lambda env: equal(l(env), r(env))
            case "!=":
                return lambda env: not equal(l(env), r(env))
            case "<":
                return lambda env: l(env) < r(env)
            case "<=":
                return lambda env: l(env) <= r(env)
            case ">":
                return lambda env: l(env) > r(env)
            case ">=":
                return lambda env: l(env) >= r(env)
            case "+":
                def add(env):
                    a, b = l(env), r(env)
                    if isinstance(a, str):
                        self.sized(len(a) + len(b))
                        return a + b
                    return small(a + b)
                return add
            case "-":
                return lambda env: small(l(env) - r(env))
            case "*":
                return lambda env: small(l(env) * r(env))
            case "/":
                return lambda env: divide(l(env), r(env))
            case "%":
                return lambda env: remainder(l(env), r(env))
        raise TypeError(op)

    def item(self, xs: list, i: int):
        if not 0 <= i < len(xs):
            raise Trap("T_INDEX", f"index {i} is outside a list of length {len(xs)}")
        return xs[i]

    def pattern(self, q):
        """A function that tests a value and, on success, stores the names."""
        match q:
            case PWild():
                return lambda v, env: True
            case PBind():
                def bind_(v, env):
                    env[q.name] = v
                    return True
                return bind_
            case PLit():
                want = q.v
                return lambda v, env: v == want
            case PNone():
                return lambda v, env: v[0] == "None"
            case PSome() | PCase():
                tag = "Some" if isinstance(q, PSome) else q.m.mid
                names = [q.name] if isinstance(q, PSome) else q.binds

                def case(v, env):
                    if v[0] != tag:
                        return False
                    env.update(zip(names, v[1:]))
                    return True
                return case
        raise TypeError(f"not a pattern: {q!r}")

    # -- statements: each returns None to go on, or a one-item tuple to return
    def block(self, d: Def, body: list):
        steps = [((d.id, s.h), self.stmt(d, s)) for s in body]

        def run(env):
            for at, step in steps:
                self.at = at
                self.fuel -= 1
                if self.fuel < 0:
                    self.burn(0)
                done = step(env)
                if done is not None:
                    return done
            return None
        return run

    def stmt(self, d: Def, s):
        sub = lambda x: self.expr(d, x)
        at = (d.id, s.h)
        match s:
            case Let():
                name, value = s.name, sub(s.e)

                def let(env):
                    env[name] = value(env)
                return let
            case Assign():
                return self.assign(d, s)
            case If():
                c, then = sub(s.c), self.block(d, s.then)
                els = self.block(d, s.els) if s.els is not None else lambda env: None
                return lambda env: then(env) if c(env) else els(env)
            case Match():
                value, arms = sub(s.e), [(self.pattern(a.pat), self.block(d, a.body)) for a in s.arms]

                def match_(env):
                    v = value(env)
                    for test, body in arms:
                        if test(v, env):
                            return body(env)
                    raise AssertionError("no arm matched a checked match")
                return match_
            case For():
                name, items, body = s.name, sub(s.e), self.block(d, s.body)

                def for_(env):
                    for x in items(env):
                        self.burn()
                        env[name] = x
                        done = body(env)
                        if done is not None:
                            return done
                return for_
            case While():
                c, body = sub(s.c), self.block(d, s.body)

                def while_(env):
                    while True:
                        self.at = at
                        self.burn()
                        if not c(env):
                            return None
                        done = body(env)
                        if done is not None:
                            return done
                return while_
            case Return():
                if s.e is None:
                    return lambda env: UNIT_RESULT
                value = sub(s.e)
                return lambda env: (value(env),)
            case Assert():
                return self.assert_(d, s)
            case ExprS():
                value = sub(s.e)

                def do(env):
                    value(env)
                return do
        raise TypeError(f"not a statement: {s!r}")

    def assign(self, d: Def, s: Assign):
        path, root = [], s.target
        while not isinstance(root, Local):
            path.append(self.slot(root.m) if isinstance(root, Field) else self.expr(d, root.idx))
            root = root.obj
        path.reverse()
        name, value = root.name, self.expr(d, s.e)

        def put(old, keys: list, v):
            if not keys:
                return v
            k, rest = keys[0], keys[1:]
            if isinstance(old, list):
                self.sized(len(old))
                new = old[:]
                new[k] = put(self.item(old, k), rest, v)
                return new
            return (*old[:k], put(old[k], rest, v), *old[k + 1:])

        def assign_(env):
            keys = [k if isinstance(k, int) else k(env) for k in path]
            v = value(env)
            env[name] = put(env[name], keys, v)
        return assign_

    def assert_(self, d: Def, s: Assert):
        e = s.e
        if isinstance(e, Bin) and e.op not in ("&&", "||"):
            box: list = [None, None]

            def keep(i, f):
                def g(env):
                    v = f(env)
                    box[i] = v
                    return v
                return g
            ok = self.binary(e.op, keep(0, self.expr(d, e.l)), keep(1, self.expr(d, e.r)))

            def compare(env):
                if not ok(env):
                    raise Trap("T_ASSERT", f"assertion failed: {show(box[0])} {e.op} {show(box[1])} is false")
            return compare
        cond = self.expr(d, e)

        def plain(env):
            if not cond(env):
                raise Trap("T_ASSERT", "assertion failed")
        return plain

    # -- built-in functions
    def b_len(self, x):
        return len(x)

    def b_push(self, xs, x):
        self.sized(len(xs) + 1)
        return [*xs, x]

    def b_concat(self, a, b):
        self.sized(len(a) + len(b))
        return a + b

    def b_slice(self, x, a, b):
        if not 0 <= a <= b <= len(x):
            raise Trap("T_INDEX", f"slice {a} to {b} is outside a value of length {len(x)}")
        self.sized(b - a)
        return x[a:b]

    def b_contains(self, x, y):
        self.sized(len(x))
        if isinstance(x, str):
            return y in x
        for v in x:
            if equal(v, y):
                return True
        return False

    def b_sort(self, xs):
        self.sized(len(xs))
        return sorted(xs)

    def b_range(self, a, b):
        self.sized(max(0, b - a))
        return list(range(a, b))

    def b_abs(self, n):
        return small(abs(n))

    def b_min(self, a, b):
        return min(a, b)

    def b_max(self, a, b):
        return max(a, b)

    def b_str(self, x):
        return x if isinstance(x, str) else ("true" if x else "false") if isinstance(x, bool) else str(x)

    def b_parse_int(self, s):
        digits = s[1:] if s[:1] == "-" else s
        if not (digits.isascii() and digits.isdigit()) or len(digits) > 40:
            return NONE
        n = int(s)
        return ("Some", n) if INT_MIN <= n <= INT_MAX else NONE

    def b_find(self, s, part):
        self.sized(len(s))
        i = s.find(part)
        return NONE if i < 0 else ("Some", i)

    def b_split(self, s, sep):
        if not sep:
            raise Trap("T_ARG", "split needs a separator that is not empty")
        self.sized(len(s))
        return s.split(sep)

    def b_join(self, xs, sep):
        self.sized(sum([len(x) for x in xs]) + len(sep) * len(xs))
        return sep.join(xs)

    def b_trim(self, s):
        return s.strip()

    def b_upper(self, s):
        return s.upper()

    def b_lower(self, s):
        return s.lower()

    def b_print(self, s):
        self.burn(1 + len(s) // 16)
        self.world.out.append(s + "\n")

    def b_read_file(self, path):
        return ("Some", self.world.files[path]) if path in self.world.files else NONE

    def b_write_file(self, path, text):
        self.world.files[path] = text

    def b_now(self):
        return self.world.clock

    def b_printed(self):
        return "".join(self.world.out)

    def b_set_clock(self, t):
        self.world.clock = t


@dataclass
class TestResult:
    name: str
    ok: bool
    code: str = ""
    msg: str = ""
    trace: list[str] = field(default_factory=list)


def describe(p: Program, trace: list[tuple[int, int]], limit: int = 8) -> list[str]:
    out = [p.defs[d].qname + (f" s{h}" if h else "") for d, h in trace if d]
    return out if len(out) <= limit else out[:limit] + [f"... {len(out) - limit} more"]


def run_tests(p: Program, match: str = "", fuel: int = 5_000_000) -> list[TestResult]:
    """Run tests whose name contains `match`, each in a new world. The program must have no errors."""
    out = []
    for module in p.modules():
        for d in p.in_module(module):
            if d.kind != "test" or match not in d.qname:
                continue
            try:
                Interp(p, fuel=fuel).run(d.id)
                out.append(TestResult(d.qname, True))
            except Trap as t:
                out.append(TestResult(d.qname, False, t.code, t.msg, describe(p, t.trace)))
    return out
