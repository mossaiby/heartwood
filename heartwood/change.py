"""Trying out changes to a program without touching the original.

A Change works on a copy that shares every definition it has not modified. The caller checks
the result and either keeps it or drops it, so an edit is applied completely or not at all.
It may keep a result with errors as a draft. Names that lead nowhere are looked up again by
the next change, so that code may come before the definitions it needs.
"""
from __future__ import annotations

import re
from copy import deepcopy

from .builtins import BUILTINS
from .checker import CheckCache, check
from .graph import Builtin, Call, Def, Diag, Let, Local, Member, MRef, Param, Program, Ref, Ty, number, walk
from .parser import KEYWORDS, Parser, SyntaxErr, lex, resolve
from .query import EditError, callers, locate, statement


def parse(code: str, module: str, what: str, rule):
    """Parse a piece of code with rule(parser), which must use all of it."""
    try:
        q = Parser(lex(code), module)
        out = rule(q)
        if q.t.k != "end":
            raise q.fail(f"unexpected {q.shown()}")
        return out, q
    except SyntaxErr as e:
        raise EditError(f"E_SYNTAX in {what}, line {e.line}:{e.col}: {e.msg}") from None


def parse_block(code: str, module: str, what: str) -> list:
    def rule(q):
        out = []
        while q.t.k != "end":
            out.append(q.stmt())
            if not q.eat(";") and q.t.k != "end" and not q.t.nl:
                raise q.fail(f"expected a new line after the statement, found {q.shown()}")
        return out
    out, q = parse(code, module, what, rule)
    if not out:
        raise EditError(f"{what} needs at least one statement")
    if q.t.com:
        out[-1].note = "\n".join(filter(None, [out[-1].note, *q.t.com]))
    return out


def parse_defs(code: str, module: str, what: str) -> list[Def]:
    q = Parser([], module)
    try:
        q.toks = lex(code)
        defs, errs = q.module_defs()
    except SyntaxErr as e:
        defs, errs = [], [e]
    if errs:
        raise EditError("\n".join(f"E_SYNTAX in {what}, line {e.line}:{e.col}: {e.msg}" for e in errs))
    if not defs:
        raise EditError(f"{what} needs at least one definition")
    return defs


class Change:
    def __init__(self, p: Program):
        self.before = p
        self.p = Program(dict(p.defs), p.next_id)
        self.touched: dict[int, Def] = {}
        self.dropped: list[str] = []
        self.lost = False  # whether a field or case was removed
        self.pending: list[tuple[str, object]] = []  # code whose names are looked up at the end
        self.code: set[int] = set()  # definitions given new code, whose handles were never shown

    # -- basics
    def own(self, did: int) -> Def:
        """A private copy of a definition, with a new revision."""
        if did not in self.touched:
            d = deepcopy(self.p.defs[did])
            d.rev += 1
            self.p.defs[did] = self.touched[did] = d
        return self.touched[did]

    def find(self, text: str, need_rev: bool = False) -> tuple[Def, object]:
        d, member, rev = locate(self.p, text)
        now = d.rev - (d.id in self.touched)  # what the agent has seen, before this change
        if need_rev and rev is None:
            raise EditError(f"say which revision this is based on, as in d{d.id}@r{now}")
        if rev is not None and rev != now:
            raise EditError(f"stale: {d.qname} is now d{d.id}@r{now}, not r{rev}; show it again first")
        return d, member

    def taken(self, module: str, test: bool, name: str) -> None:
        if (module, test, name) in self.p.index():
            raise EditError(f"{module} already has a definition named `{name}`")

    def finish(self, cache: CheckCache, broken: set[int] = frozenset()) -> tuple[list[Diag], CheckCache]:
        """Look up names in new code and check. Returns the messages and the cache to keep.
        `broken` holds the definitions that had errors before this change."""
        index = self.p.index()
        for did in list(self.p.defs) if self.dropped or self.lost else [i for i in broken if i in self.p.defs]:
            self.relink(did)
        for module, x in self.pending:
            resolve(self.p, module, x, index)
        for d in self.touched.values():
            number(d)
        trial = CheckCache(dict(cache.clean))
        return check(self.p, trial, copy=True), trial

    def relink(self, did: int) -> None:
        """Have the names in a definition that lead nowhere looked up again."""
        def gone(t: Ty | None) -> bool:
            return t is not None and (t.k in ("Name", "Bad") or t.k == "Ref" and t.ref not in self.p.defs or any(map(gone, t.args)))

        def forget(t: Ty | None) -> Ty | None:
            if t is None or not gone(t):
                return t
            return Ty(t.k, tuple(map(forget, t.args)), t.ref, t.name) if t.args else Ty("Name", name=t.name)

        def loose(n) -> bool:
            return (isinstance(n, Ref) and n.id not in self.p.defs or isinstance(n, MRef) and not self.p.member(n.mid)
                    or isinstance(n, (Let, Param)) and gone(n.ty) or isinstance(n, Member) and any(map(gone, n.tys))
                    or isinstance(n, Def) and (gone(n.ret) or gone(n.ty)))

        if not any(loose(n) for n in walk(self.p.defs[did])):
            return
        if did not in self.touched:  # the content stays the same, so the revision does too
            self.p.defs[did] = deepcopy(self.p.defs[did])
        d = self.p.defs[did]
        for n in walk(d):
            if isinstance(n, Ref) and n.id not in self.p.defs:
                n.id = 0
            elif isinstance(n, MRef) and not self.p.member(n.mid):
                n.mid = ""
            elif isinstance(n, (Let, Param)):
                n.ty = forget(n.ty)
            elif isinstance(n, Member):
                n.tys = [forget(t) for t in n.tys]
            elif isinstance(n, Def):
                n.ret, n.ty = forget(n.ret), forget(n.ty)
        self.pending.append((d.module, d))

    # -- definitions
    def add(self, module: str, d: Def) -> Def:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", module) or module in KEYWORDS:
            raise EditError(f"`{module}` is not a valid module name")
        self.taken(module, d.kind == "test", d.name)
        d.module, d.line = module, 0
        d.ord = max((x.ord for x in self.p.defs.values() if x.module == module), default=-1) + 1
        self.p.add(d)
        self.touched[d.id] = d
        self.code.add(d.id)
        self.pending.append((module, d))
        return d

    def define(self, did: int, new: Def) -> Def:
        """Replace everything but the identity. Members keep their IDs by name."""
        d = self.own(did)
        if new.kind != d.kind or new.name != d.name:
            raise EditError(f"this must still define {d.kind} {d.name}; use rename for a new name")
        ids = {m.name: m.id for m in d.members}
        self.lost |= not set(ids) <= {m.name for m in new.members}
        for m in new.members:
            m.id = ids.pop(m.name, "")
            if not m.id:
                m.id = f"{d.id}.{d.next_m}"
                d.next_m += 1
        for f in ("doc", "note", "params", "ret", "effects", "members", "body", "ty", "value"):
            setattr(d, f, getattr(new, f))
        self.code.add(did)
        self.pending.append((d.module, d))
        return d

    def drop(self, did: int) -> None:
        d = self.p.defs.pop(did)
        self.touched.pop(did, None)
        self.dropped.append(d.qname)

    def signature(self, did: int, code: str) -> None:
        d = self.own(did)
        if d.kind != "fn":
            raise EditError("only functions have a signature; use define for the rest")
        new = parse_defs(code + "\n{}", d.module, "signature")
        if len(new) != 1 or new[0].kind != "fn" or new[0].name != d.name:
            raise EditError(f"the signature must have the form `fn {d.name}(...) -> Type uses {{ ... }}`")
        d.params, d.ret, d.effects = new[0].params, new[0].ret, new[0].effects
        self.pending.append((d.module, d))

    def member(self, text: str, code: str, change: bool) -> None:
        """Add a field or case at the end of a type, or give an existing one another type."""
        d, member = self.find(text)
        if member or d.kind not in ("record", "enum"):
            raise EditError(f"{text} is not a record or enum")
        new, _ = parse(code, d.module, "the field or case", lambda q: q.member(d.kind == "enum"))
        old = next((m for m in d.members if m.name == new.name), None)
        if change and not old:
            raise EditError(f"{d.qname} has no member `{new.name}`; it has {', '.join(m.name for m in d.members)}")
        if old and not change:
            raise EditError(f"{d.qname} already has `{new.name}`; use `member change` to change its type")
        d = self.own(d.id)
        if old:
            next(m for m in d.members if m.name == new.name).tys = new.tys
        else:
            new.id = f"{d.id}.{d.next_m}"
            d.next_m += 1
            d.members.append(new)
        self.code.add(d.id)
        self.pending.append((d.module, new))

    def member_remove(self, text: str) -> None:
        d, member = self.find(text)
        if not member:
            raise EditError("name a field or case, as in orders.Order.id")
        d = self.own(d.id)
        d.members = [m for m in d.members if m.id != member.id]
        self.lost = True
        self.code.add(d.id)

    # -- statements
    def splice(self, did: int, first: int, last: int, new: list) -> None:
        """Replace statements first..last (handles of one block) by new ones."""
        d = self.own(did)
        body, i = statement(d, first)
        end, j = statement(d, last)
        if end is not body or j < i:
            raise EditError(f"s{first} and s{last} are not in order in the same block")
        body[i:j + 1] = new
        self._new(d, new)

    def insert(self, did: int, at: int | None, new: list, after: bool = True) -> None:
        """Insert next to statement `at`, or at the start or end of the body."""
        d = self.own(did)
        if d.kind not in ("fn", "test"):
            raise EditError(f"{d.qname} has no body")
        body, i = (d.body, len(d.body) - 1 if after else 0) if at is None else statement(d, at)
        body[i + after:i + after] = new
        self._new(d, new)

    def body(self, did: int, new: list) -> None:
        d = self.own(did)
        if d.kind not in ("fn", "test"):
            raise EditError(f"{d.qname} has no body")
        d.body = new
        self._new(d, new)

    def _new(self, d: Def, new: list) -> None:
        self.code.add(d.id)
        self.pending.append((d.module, new))

    # -- refactoring
    def rename(self, text: str, new: str) -> None:
        d, member = self.find(text)
        lower = d.kind == "record" if member else d.kind == "fn"
        if d.kind == "test":
            new = new[1:-1] if len(new) > 1 and new[0] == new[-1] == '"' else new
        elif not re.fullmatch(r"[a-z_]\w*" if lower else r"[A-Z]\w*", new, re.A) or new in KEYWORDS:
            raise EditError(f"`{new}` is not a valid name here; it must start with "
                            f"{'a lower' if lower else 'an upper'}-case letter")
        if member:
            if any(m.name == new for m in d.members):
                raise EditError(f"{d.qname} already has `{new}`")
            next(m for m in self.own(d.id).members if m.id == member.id).name = new
            return
        if new in BUILTINS or new in ("Int", "Bool", "Str", "Unit", "List", "Option", "Some", "None"):
            raise EditError(f"`{new}` is built in")
        self.taken(d.module, d.kind == "test", new)
        self.own(d.id).name = new

    def move(self, text: str, module: str) -> None:
        d, member = self.find(text)
        if member:
            raise EditError("only whole definitions can be moved")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", module) or module in KEYWORDS:
            raise EditError(f"`{module}` is not a valid module name")
        self.taken(module, d.kind == "test", d.name)
        d = self.own(d.id)
        d.module = module
        d.ord = max((x.ord for x in self.p.defs.values() if x.module == module and x.id != d.id), default=-1) + 1

    def _calls(self, did: int):
        """Every call of a function, each in a private copy of the definition around it."""
        for u, _ in callers(self.p, self.p.defs[did]):
            u = self.own(u.id)
            for n in walk(u):
                if isinstance(n, Call) and n.ref.id == did:
                    yield u, n

    def param_add(self, text: str, param: str, value: str) -> None:
        """Add a last parameter, and pass `value` at every existing call."""
        d, member = self.find(text)
        if member or d.kind != "fn":
            raise EditError(f"{text} is not a function")
        q, _ = parse(param, d.module, "the parameter", lambda x: x.param())
        e, _ = parse(value, d.module, "the value for existing calls", lambda x: x.expr())
        if any(isinstance(n, Local) for n in walk(e)):
            raise EditError("the value for existing calls cannot use local names; it must make sense at every call")
        resolve(self.p, d.module, [q, e])
        for _, call in self._calls(d.id):
            call.args.append(deepcopy(e))
        self.own(d.id).params.append(q)

    def param_remove(self, text: str, name: str) -> None:
        """Remove a parameter, and its value at every call."""
        d, member = self.find(text)
        names = [q.name for q in d.params]
        if member or name not in names:
            raise EditError(f"{d.qname} has no parameter `{name}`" + (f"; it has {', '.join(names)}" if names else ""))
        i = names.index(name)
        for u, call in self._calls(d.id):
            if i < len(call.args):
                gone = call.args.pop(i)
                if any(self._has_effects(n) for n in walk(gone)):
                    raise EditError(f"a call in {u.qname} passes a value with effects for `{name}`;"
                                    " removing it would change what the program does, so edit that call first")
        del self.own(d.id).params[i]

    def _has_effects(self, n) -> bool:
        if isinstance(n, Call):
            d = self.p.defs.get(n.ref.id)
            return bool(d and d.effects)
        return isinstance(n, Builtin) and any(s.effect for s in BUILTINS[n.name])


__all__ = ["Change", "EditError", "parse", "parse_block", "parse_defs"]
