"""The program graph: definitions, typed trees, and references by ID.

Definitions and members (record fields, enum cases) have permanent IDs. References
hold an ID plus the last known name. The name is only used when the ID is missing.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Iterator

EFFECTS = ("Clock", "Fs", "Out")
INT_MIN, INT_MAX = -(2**63), 2**63 - 1


# ---- types -----------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Ty:
    """k is Int, Bool, Str, Unit, List, Option, Ref (a definition), or internal:
    Name (not resolved yet), Bad (unknown name), Any (after an error or hole),
    Open (not known yet, as in `[]`), Var (in builtin signatures)."""
    k: str
    args: tuple["Ty", ...] = ()
    ref: int = 0
    name: str = field(default="", compare=False)


INT, BOOL, STR, UNIT = Ty("Int"), Ty("Bool"), Ty("Str"), Ty("Unit")
ANY, OPEN = Ty("Any"), Ty("Open")


def list_of(t: Ty) -> Ty:
    return Ty("List", (t,))


def option_of(t: Ty) -> Ty:
    return Ty("Option", (t,))


# ---- nodes -----------------------------------------------------------------

@dataclass(slots=True)
class Node:
    # (line relative to the definition, column), or None if not read from text
    pos: tuple[int, int] | None = field(default=None, compare=False, repr=False, kw_only=True)


@dataclass(slots=True)
class Ref(Node):
    """A reference to a definition."""
    name: str
    id: int = 0


@dataclass(slots=True)
class MRef(Node):
    """A reference to a record field or enum case."""
    name: str
    mid: str = ""


# expressions
@dataclass(slots=True)
class Lit(Node):
    v: Any  # int, bool or str


@dataclass(slots=True)
class Hole(Node):
    name: str


@dataclass(slots=True)
class Local(Node):
    name: str


@dataclass(slots=True)
class ConstE(Node):
    ref: Ref


@dataclass(slots=True)
class Call(Node):
    ref: Ref
    args: list


@dataclass(slots=True)
class Builtin(Node):
    name: str
    args: list


@dataclass(slots=True)
class Field(Node):
    obj: Node
    m: MRef


@dataclass(slots=True)
class Index(Node):
    obj: Node
    idx: Node


@dataclass(slots=True)
class Init(Node):
    m: MRef
    e: Node


@dataclass(slots=True)
class RecordE(Node):
    ref: Ref
    inits: list


@dataclass(slots=True)
class CaseE(Node):
    ref: Ref
    m: MRef
    args: list


@dataclass(slots=True)
class SomeE(Node):
    e: Node


@dataclass(slots=True)
class NoneE(Node):
    pass


@dataclass(slots=True)
class ListE(Node):
    items: list


@dataclass(slots=True)
class Un(Node):
    op: str
    e: Node


@dataclass(slots=True)
class Bin(Node):
    op: str
    l: Node
    r: Node


@dataclass(slots=True)
class IfE(Node):
    c: Node
    a: Node
    b: Node


@dataclass(slots=True)
class Arm(Node):
    """body is an expression in MatchE, and a list of statements in Match."""
    pat: Node
    body: Any


@dataclass(slots=True)
class MatchE(Node):
    e: Node
    arms: list


# patterns
@dataclass(slots=True)
class PWild(Node):
    pass


@dataclass(slots=True)
class PBind(Node):
    name: str


@dataclass(slots=True)
class PLit(Node):
    v: Any


@dataclass(slots=True)
class PSome(Node):
    name: str


@dataclass(slots=True)
class PNone(Node):
    pass


@dataclass(slots=True)
class PCase(Node):
    ref: Ref | None  # only kept while a written qualifier cannot be resolved
    m: MRef
    binds: list


# statements
@dataclass(slots=True)
class Stmt(Node):
    h: int = field(default=0, kw_only=True)      # handle: 1 is shown as s1
    note: str = field(default="", kw_only=True)


@dataclass(slots=True)
class Let(Stmt):
    mut: bool
    name: str
    ty: Ty | None
    e: Node


@dataclass(slots=True)
class Assign(Stmt):
    target: Node
    e: Node


@dataclass(slots=True)
class If(Stmt):
    c: Node
    then: list
    els: list | None


@dataclass(slots=True)
class Match(Stmt):
    e: Node
    arms: list


@dataclass(slots=True)
class For(Stmt):
    name: str
    e: Node
    body: list


@dataclass(slots=True)
class While(Stmt):
    c: Node
    body: list


@dataclass(slots=True)
class Return(Stmt):
    e: Node | None


@dataclass(slots=True)
class Assert(Stmt):
    e: Node


@dataclass(slots=True)
class ExprS(Stmt):
    e: Node


# definitions
@dataclass(slots=True)
class Param(Node):
    name: str
    ty: Ty


@dataclass(slots=True)
class Member(Node):
    """A record field (one type) or an enum case (any number of types)."""
    id: str
    name: str
    tys: list
    note: str = ""


@dataclass(slots=True)
class Def(Node):
    kind: str  # fn, record, enum, const, test
    module: str
    name: str
    id: int = 0
    rev: int = 1
    ord: int = 0
    doc: str = ""
    note: str = ""
    next_h: int = 1
    next_m: int = 1
    params: list = field(default_factory=list)
    ret: Ty = UNIT
    effects: list = field(default_factory=list)
    members: list = field(default_factory=list)
    body: list = field(default_factory=list)
    ty: Ty | None = None
    value: Node | None = None
    # first and last line in the source file, or 0 if not read from text
    line: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)

    @property
    def key(self) -> tuple[str, bool, str]:
        return (self.module, self.kind == "test", self.name)

    @property
    def qname(self) -> str:
        return f'{self.module}."{self.name}"' if self.kind == "test" else f"{self.module}.{self.name}"


NODE_TYPES: dict[str, type] = {}


def _register(cls: type) -> None:
    for sub in cls.__subclasses__():
        # dataclass(slots=True) replaces the class, so keep only the final one
        if "__dataclass_fields__" in sub.__dict__:
            NODE_TYPES[sub.__name__] = sub
        _register(sub)


_register(Node)
_FIELDS = {c: tuple(f.name for f in fields(c) if f.name not in ("pos", "line", "end")) for c in NODE_TYPES.values()}


def walk(x: Any) -> Iterator[Node]:
    """Every node below and including x, in source order."""
    if isinstance(x, list):
        for y in x:
            yield from walk(y)
    elif isinstance(x, Node):
        yield x
        for f in _FIELDS[type(x)]:
            y = getattr(x, f)
            if isinstance(y, (list, Node)):
                yield from walk(y)


def number(d: Def) -> None:
    """Give a new handle to every statement that has none."""
    for n in walk(d.body):
        if isinstance(n, Stmt) and n.h == 0:
            n.h = d.next_h
            d.next_h += 1


# ---- program ---------------------------------------------------------------

@dataclass
class Program:
    defs: dict[int, Def] = field(default_factory=dict)
    next_id: int = 1

    def add(self, d: Def) -> Def:
        if not d.id:
            d.id = self.next_id
            self.next_id += 1
        self.defs[d.id] = d
        for m in d.members:
            if not m.id:
                m.id = f"{d.id}.{d.next_m}"
                d.next_m += 1
        number(d)
        return d

    def modules(self) -> list[str]:
        return sorted({d.module for d in self.defs.values()})

    def in_module(self, module: str) -> list[Def]:
        return sorted((d for d in self.defs.values() if d.module == module), key=lambda d: (d.ord, d.id))

    def index(self) -> dict[tuple[str, bool, str], Def]:
        return {d.key: d for d in self.defs.values()}

    def find(self, qname: str) -> Def | None:
        module, _, name = qname.partition(".")
        return self.index().get((module, False, name))

    def member(self, mid: str) -> Member | None:
        d = self.defs.get(int(mid.partition(".")[0])) if mid else None
        return next((m for m in d.members if m.id == mid), None) if d else None

    def ref_name(self, ref: Ref, module: str) -> str:
        d = self.defs.get(ref.id)
        if d is None:
            return ref.name
        return d.name if d.module == module else f"{d.module}.{d.name}"

    def member_name(self, m: MRef) -> str:
        found = self.member(m.mid)
        return found.name if found else m.name

    def ty_name(self, t: Ty, module: str = "") -> str:
        if t.k == "Ref":
            return self.ref_name(Ref(t.name or f"d{t.ref}", t.ref), module)
        if t.k in ("Name", "Bad"):
            return t.name
        if t.k in ("Any", "Open"):
            return "?"
        return t.k + (f"<{', '.join(self.ty_name(a, module) for a in t.args)}>" if t.args else "")


def canon(p: Program, x: Any) -> Any:
    """Content with names instead of IDs, and without handles, revisions or positions.
    Two programs mean the same thing, apart from IDs, exactly when these are equal."""
    if isinstance(x, Program):
        return {m: [canon(x, d) for d in x.in_module(m)] for m in x.modules()}
    if isinstance(x, list):
        return [canon(p, y) for y in x]
    if isinstance(x, Ty):
        if x.k == "Ref" and x.ref in p.defs:
            return ("ty", p.defs[x.ref].qname)
        if x.k in ("Name", "Bad", "Ref"):
            return ("ty?", x.name)
        return ("ty", x.k, [canon(p, a) for a in x.args])
    if isinstance(x, Ref):
        return ("ref", p.defs[x.id].qname) if x.id in p.defs else ("ref?", x.name)
    if isinstance(x, MRef):
        return ("member", p.member_name(x))
    if isinstance(x, Node):
        skip = ("h", "id", "rev", "ord", "next_h", "next_m")
        return (type(x).__name__, [canon(p, getattr(x, f)) for f in _FIELDS[type(x)] if f not in skip])
    return (type(x).__name__, x)  # keeps True and 1 apart


# ---- JSON ------------------------------------------------------------------

def to_json(x: Any) -> Any:
    if isinstance(x, list):
        return [to_json(y) for y in x]
    if isinstance(x, Ty):
        return {"$": "Ty", "k": x.k, "args": [to_json(a) for a in x.args], "ref": x.ref, "name": x.name}
    if isinstance(x, Node):
        return {"$": type(x).__name__, **{f: to_json(getattr(x, f)) for f in _FIELDS[type(x)]}}
    return x


def from_json(j: Any) -> Any:
    if isinstance(j, list):
        return [from_json(y) for y in j]
    if isinstance(j, dict):
        if j["$"] == "Ty":
            return Ty(j["k"], tuple(from_json(a) for a in j["args"]), j["ref"], j["name"])
        return NODE_TYPES[j["$"]](**{k: from_json(v) for k, v in j.items() if k != "$"})
    return j


# ---- diagnostics -----------------------------------------------------------

@dataclass
class Diag:
    """One message, shared by every interface. HOLE marks unfinished code; other codes are errors."""
    code: str
    msg: str
    def_id: int = 0
    h: int = 0
    module: str = ""
    line: int = 0
    col: int = 0
    expected: str = ""
    options: list[str] = field(default_factory=list)

    @property
    def is_error(self) -> bool:
        return self.code != "HOLE"

    def render(self, p: Program | None = None, by: str = "text") -> str:
        """by='text' gives file and line; by='graph' gives definition, revision and handle."""
        d = p.defs.get(self.def_id) if p else None
        if by == "graph" and d:
            where = f"d{d.id}@r{d.rev}" + (f" s{self.h}" if self.h else "")
        else:
            where = f"{self.module}.hw" + (f":{self.line}:{self.col}" if self.line else "")
        out = f"{where} {self.code}" + (f" in {d.name}" if d else "") + f": {self.msg}"
        if self.expected:
            out += f" [expected: {self.expected}]"
        if self.options:
            out += f" [options: {', '.join(self.options)}]"
        return out
