"""Mid-level SSA of 16-bit values. A 32-bit LLVM value is a (low, high) pair of them."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import count

_ids = count()
ARGS = 6


@dataclass(eq=False)
class Val:
    """A 16-bit SSA value. `zext8` and `sext8` say what its upper byte is known to be."""

    defn: Inst | None = None
    zext8: bool = False
    sext8: bool = False
    boolean: bool = False
    id: int = field(default_factory=lambda: next(_ids))

    def __repr__(self) -> str:
        return f"v{self.id}"


@dataclass(frozen=True)
class Const:
    n: int

    def __repr__(self) -> str:
        return f"#{self.n}"


@dataclass(frozen=True)
class Sym:
    name: str
    off: int = 0

    def __repr__(self) -> str:
        return f"&{self.name}+{self.off}"


@dataclass(frozen=True)
class Slot:
    """Address of a frame object."""

    index: int
    off: int = 0

    def __repr__(self) -> str:
        return f"fp[{self.index}]+{self.off}"


Opd = Val | Const | Sym | Slot


def const(n: int) -> Const:
    return Const(n & 0xFFFF)


@dataclass(frozen=True)
class Callee:
    """`fixed` counts the 16-bit words of the named arguments of a variadic function.

    An empty name is a call through the pointer in the first argument.
    """

    name: str
    fixed: int | None = None


@dataclass(eq=False)
class Inst:
    """`offset` belongs to loads and stores, `element` to an add that an `inbounds` index of that size produced."""

    op: str
    args: list[Opd]
    outs: list[Val] = field(default_factory=list)
    block: Block | None = None
    pred: str = ""
    offset: int = 0
    element: int = 0
    callee: Callee | None = None

    def __repr__(self) -> str:
        note = "".join(f" [{x}]" for x in (self.pred, self.offset, self.element, self.callee) if x)
        return f"{', '.join(map(repr, self.outs))} = {self.op}{note} {', '.join(map(repr, self.args))}"


@dataclass(eq=False)
class Phi:
    out: Val
    args: dict[Block, Opd]


@dataclass(eq=False)
class Block:
    name: str
    phis: list[Phi] = field(default_factory=list)
    insts: list[Inst] = field(default_factory=list)
    succs: list[Block] = field(default_factory=list)
    preds: list[Block] = field(default_factory=list)
    depth: int = 0

    def __repr__(self) -> str:
        return self.name

    @property
    def term(self) -> Inst:
        return self.insts[-1]


@dataclass(eq=False)
class Func:
    name: str
    params: list[Val]
    blocks: list[Block]
    slots: list[int]
    variadic: bool = False


@dataclass
class Data:
    name: str
    align: int
    data: bytearray
    relocs: dict[int, Sym]
    bss: bool


SIDE = {"store", "store8", "call", "ret", "tail", "br", "cbr", "switch", "unreachable", "vload", "vload8", "addcarry"}


def recompute_cfg(f: Func) -> None:
    """Rebuild predecessor lists and drop unreachable blocks and their phi inputs."""
    seen: set[Block] = set()
    order: list[Block] = []
    stack = [f.blocks[0]]
    while stack:
        b = stack.pop()
        if b in seen:
            continue
        seen.add(b)
        stack.extend(reversed(b.succs))
    order = [b for b in f.blocks if b in seen]
    for b in order:
        b.preds = []
    for b in order:
        for s in b.succs:
            if b not in s.preds:
                s.preds.append(b)
    for b in order:
        for p in b.phis:
            p.args = {q: v for q, v in p.args.items() if q in b.preds}
            assert set(p.args) == set(b.preds), (f.name, b, p.args, b.preds)
        for i in b.insts:
            i.block = b
    f.blocks = order


def rpo(f: Func) -> list[Block]:
    seen: set[Block] = set()
    post: list[Block] = []

    def walk(b: Block) -> None:
        stack = [(b, iter(b.succs))]
        seen.add(b)
        while stack:
            x, it = stack[-1]
            for s in it:
                if s not in seen:
                    seen.add(s)
                    stack.append((s, iter(s.succs)))
                    break
            else:
                post.append(x)
                stack.pop()

    walk(f.blocks[0])
    return post[::-1]


def dominators(f: Func) -> dict[Block, set[Block]]:
    order = rpo(f)
    dom = {b: set(order) for b in order}
    dom[order[0]] = {order[0]}
    changed = True
    while changed:
        changed = False
        for b in order[1:]:
            new = set.intersection(*(dom[p] for p in b.preds)) | {b}
            if new != dom[b]:
                dom[b] = new
                changed = True
    return dom


@dataclass(eq=False)
class Loop:
    header: Block
    body: set[Block]
    latches: list[Block]


def loops(f: Func) -> list[Loop]:
    """Natural loops, innermost first; sets each block's nesting depth."""
    dom = dominators(f)
    found: dict[Block, Loop] = {}
    for b in f.blocks:
        for s in b.succs:
            if s in dom[b]:
                loop = found.setdefault(s, Loop(s, {s}, []))
                loop.latches.append(b)
                stack = [b]
                while stack:
                    x = stack.pop()
                    if x not in loop.body:
                        loop.body.add(x)
                        stack.extend(x.preds)
    for b in f.blocks:
        b.depth = sum(b in l.body for l in found.values())
    return sorted(found.values(), key=lambda l: len(l.body))


def replace_uses(f: Func, table: dict[Val, Opd]) -> None:
    def get(v: Opd) -> Opd:
        while isinstance(v, Val) and v in table:
            v = table[v]
        return v

    if not table:
        return
    for b in f.blocks:
        for p in b.phis:
            p.args = {q: get(v) for q, v in p.args.items()}
        for i in b.insts:
            i.args = [get(v) for v in i.args]


def dce(f: Func) -> None:
    """Mark and sweep, so that dead phi cycles go too."""
    phi_of = {p.out: p for b in f.blocks for p in b.phis}
    live: set[Val] = set()
    work: list[Opd] = []
    keep: set[Inst] = set()
    for b in f.blocks:
        for i in b.insts:
            if i.op in SIDE:
                keep.add(i)
                work.extend(i.args)
    while work:
        v = work.pop()
        if not isinstance(v, Val) or v in live:
            continue
        live.add(v)
        if v in phi_of:
            work.extend(phi_of[v].args.values())
        elif v.defn is not None and v.defn not in keep:
            keep.add(v.defn)
            work.extend(v.defn.args)
    for b in f.blocks:
        b.phis = [p for p in b.phis if p.out in live]
        b.insts = [i for i in b.insts if i in keep]
    for b in f.blocks:
        for i in b.insts:
            if i.op in ("add2", "sub2") and i.outs[1] not in live:
                i.op = i.op[:3]
                i.args = [i.args[0], i.args[2]]
                i.outs = i.outs[:1]
            elif i.op in ("mul32s", "mul32u") and i.outs[1] not in live:
                i.op = "mul"
                i.outs = i.outs[:1]


def dump(f: Func) -> str:
    out = [f"func {f.name}({f.params}) slots={f.slots}"]
    for b in f.blocks:
        out.append(f"{b.name}: ; depth {b.depth} preds {b.preds}")
        out += [f"    {p.out} = phi {p.args}" for p in b.phis] + [f"    {i}" for i in b.insts] + [f"    -> {b.succs}"]
    return "\n".join(out)
