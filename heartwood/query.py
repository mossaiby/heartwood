"""Finding things in a program: definitions by name or ID, statements by handle, and users."""
from __future__ import annotations

import re
from difflib import get_close_matches
from typing import Iterator

from .graph import _FIELDS, Arm, Def, Member, MRef, Node, Program, Ref, Stmt, Ty


class EditError(Exception):
    """A request that cannot be carried out; the message is meant for the agent."""


def locate(p: Program, text: str) -> tuple[Def, Member | None, int | None]:
    """Resolve `d14`, `d14@r3`, `orders.total`, `total`, `orders."a test"`, or a field or case
    such as `orders.Order.id`. Returns the definition, the member and the revision, if given."""
    m = re.fullmatch(r'(?s)\s*(.+?)(?:@r(\d+))?\s*', text)
    if not m:
        raise EditError("a name or ID is needed")
    name, rev = m[1], int(m[2]) if m[2] else None
    if q := re.fullmatch(r'(?s)(\w+)\."(.*)"', name):
        d = p.index().get((q[1], True, q[2]))
        if d:
            return d, None, rev
    parts = name.split(".")
    if re.fullmatch(r"d\d+", parts[0]):
        d, rest = p.defs.get(int(parts[0][1:])), parts[1:]
        if d is None:
            raise EditError(f"there is no definition {parts[0]}")
    else:
        found = [d for d in p.defs.values() if d.kind != "test" and d.name == parts[0]]
        index = p.index()
        d = index.get((parts[0], False, parts[1])) if len(parts) > 1 else None
        rest = parts[2:]
        if d is None:
            if len(found) > 1:
                raise EditError(f"`{parts[0]}` is in several modules: {', '.join(sorted(x.qname for x in found))}")
            if not found:
                names = [x.qname for x in p.defs.values()]
                near = [n for n in names if n.rpartition(".")[2] == parts[-1]] or get_close_matches(name, names, 5)
                raise EditError(f"unknown definition `{name}`" + (f"; similar: {', '.join(near[:5])}" if near else ""))
            d, rest = found[0], parts[1:]
    if not rest:
        return d, None, rev
    member = next((x for x in d.members if x.name == rest[0]), None)
    if member is None or len(rest) > 1:
        has = f"; it has {', '.join(x.name for x in d.members)}" if d.members else ""
        raise EditError(f"{d.qname} has no member `{'.'.join(rest)}`{has}")
    return d, member, rev


def blocks(body: list) -> Iterator[list]:
    """The statement list itself and every list nested in it."""
    yield body
    for s in body:
        for f in _FIELDS[type(s)]:
            v = getattr(s, f)
            if f == "arms":
                for a in v:
                    yield from blocks(a.body)
            elif f in ("then", "els", "body") and v is not None:
                yield from blocks(v)


def statement(d: Def, h: int) -> tuple[list, int]:
    """The list holding statement `h`, and its position there."""
    for b in blocks(d.body):
        for i, s in enumerate(b):
            if s.h == h:
                return b, i
    raise EditError(f"d{d.id} has no statement s{h}")


def _own(x) -> Iterator:
    """Nodes and types of x, without going into nested statements."""
    if isinstance(x, list):
        for y in x:
            if not isinstance(y, Stmt):
                yield from _own(y)
    elif isinstance(x, Ty):
        yield x
        for a in x.args:
            yield from _own(a)
    elif isinstance(x, Node):
        yield x
        for f in _FIELDS[type(x)]:
            v = getattr(x, f)
            if isinstance(v, (list, Node, Ty)) and not (isinstance(v, Stmt)):
                yield from _own(v)


def _hits(x, d: Def, member: Member | None) -> bool:
    for n in _own(x):
        if member is not None:
            if isinstance(n, MRef) and n.mid == member.id:
                return True
        elif isinstance(n, Ref) and n.id == d.id or isinstance(n, Ty) and n.k == "Ref" and n.ref == d.id:
            return True
    return False


def statements(d: Def) -> Iterator[Stmt]:
    for b in blocks(d.body):
        yield from b


def callers(p: Program, d: Def, member: Member | None = None) -> list[tuple[Def, list[Stmt]]]:
    """Definitions that refer to d (or to its member), each with the statements that do.
    No statements means the reference is in the signature, a type, or a constant."""
    out = []
    for m in p.modules():
        for u in p.in_module(m):
            found = sorted((s for s in statements(u) if _hits(s, d, member)), key=lambda s: s.h)
            head = [u.params, u.ret, u.ty, u.members, u.value]
            if found or any(_hits(x, d, member) for x in head if x is not None):
                out.append((u, found))
    return out


def uses(p: Program, d: Def) -> list[Def]:
    """Definitions that d refers to."""
    ids = set()
    for x in [d.params, d.ret, d.ty, d.members, d.value, *statements(d)]:
        for n in _own(x) if x is not None else ():
            if isinstance(n, Ref):
                ids.add(n.id)
            elif isinstance(n, Ty) and n.k == "Ref":
                ids.add(n.ref)
            elif isinstance(n, MRef) and n.mid:
                ids.add(int(n.mid.partition(".")[0]))
    return sorted((p.defs[i] for i in ids if i in p.defs and i != d.id), key=lambda x: (x.module, x.ord, x.id))
