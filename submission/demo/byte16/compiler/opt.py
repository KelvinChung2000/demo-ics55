"""Cleanups and loop optimisations on the 16-bit SSA."""

from __future__ import annotations

from dataclasses import replace
from itertools import count

from ir import (
    ARGS,
    SIDE,
    Block,
    Callee,
    Const,
    Func,
    Inst,
    Loop,
    Opd,
    Phi,
    Slot,
    Sym,
    Val,
    const,
    dce,
    dominators,
    loops,
    recompute_cfg,
    replace_uses,
    rpo,
)
from read_ll import FOLD, fold

_names = count()
SHORT_RETURN = 12
PURE = {
    "add",
    "sub",
    "and",
    "or",
    "xor",
    "shl",
    "lshr",
    "ashr",
    "mul",
    "add2",
    "sub2",
    "shr2",
    "mul32s",
    "mul32u",
    "icmp",
    "select",
    "zext8",
    "sext8",
    "swpb",
}


def known_bytes(f: Func) -> tuple[set[Val], set[Val], set[Val]]:
    """Values known to be zero-extended bytes, sign-extended bytes and 0-or-1, optimistic over phis."""
    phis = {p.out: p for b in f.blocks for p in b.phis}
    defs = [i for b in f.blocks for i in b.insts if i.outs]
    z = set(phis) | {o for i in defs for o in i.outs}
    s = set(z)
    one = set(z)

    def zx(v: Opd) -> bool:
        return v.n < 256 if isinstance(v, Const) else v in z

    def sx(v: Opd) -> bool:
        return v.n < 128 or v.n >= 0xFF80 if isinstance(v, Const) else v in s

    def bit(v: Opd) -> bool:
        return v.n < 2 if isinstance(v, Const) else v in one

    changed = True
    while changed:
        changed = False
        for o, p in phis.items():
            for group, test in ((z, zx), (s, sx), (one, bit)):
                if o in group and not all(map(test, p.args.values())):
                    group.discard(o)
                    changed = True
        for i in defs:
            for o in i.outs:
                a = i.args
                match i.op:
                    case "zext8":
                        r = (True, False, bit(a[0]))
                    case "sext8":
                        r = (False, True, False)
                    case "load8" | "vload8":
                        r = (True, False, False)
                    case "icmp":
                        r = (True, True, True)
                    case "and":
                        r = (zx(a[0]) or zx(a[1]), sx(a[0]) and sx(a[1]), bit(a[0]) or bit(a[1]))
                    case "or" | "xor":
                        r = (zx(a[0]) and zx(a[1]), sx(a[0]) and sx(a[1]), bit(a[0]) and bit(a[1]))
                    case "lshr":
                        r = (
                            zx(a[0]) or (isinstance(a[1], Const) and a[1].n >= 8),
                            False,
                            isinstance(a[1], Const) and a[1].n >= 15,
                        )
                    case "ashr":
                        r = (False, isinstance(a[1], Const) and a[1].n >= 8, False)
                    case "select":
                        r = (zx(a[1]) and zx(a[2]), sx(a[1]) and sx(a[2]), bit(a[1]) and bit(a[2]))
                    case _:
                        r = (False, False, False)
                r = (r[0] or r[2], r[1] or r[2], r[2])
                for group, ok in ((z, r[0]), (s, r[1]), (one, r[2])):
                    if o in group and not ok:
                        group.discard(o)
                        changed = True
    return z, s, one


NEGATE = {
    "eq": "ne",
    "ne": "eq",
    "ltu": "geu",
    "geu": "ltu",
    "gtu": "leu",
    "leu": "gtu",
    "lts": "ges",
    "ges": "lts",
    "gts": "les",
    "les": "gts",
}
SWAPPED = {"eq": "eq", "ne": "ne"} | {
    f"{a}{b}": f"{'g' if a == 'l' else 'l'}{b}" for a in "lg" for b in ("tu", "eu", "ts", "es")
}


def most(v: Opd) -> int:
    """An upper bound of the unsigned value."""
    if isinstance(v, Const):
        return v.n
    d = v.defn if isinstance(v, Val) else None
    if d is None:
        return 0xFFFF
    if d.op in ("zext8", "load8", "vload8"):
        return 255
    if d.op == "icmp":
        return 1
    if d.op == "and":
        return min(map(most, d.args))
    if d.op == "lshr" and isinstance(d.args[1], Const):
        return most(d.args[0]) >> d.args[1].n
    return 0xFFFF


def byte_range(i: Inst) -> tuple[Val, int, int] | None:
    """((x + c) & 255) < n with x a byte tests a range of x: its start, its length and the sense."""
    v, n = i.args
    w = v.defn if isinstance(v, Val) and isinstance(n, Const) and n.n <= 255 else None
    d = w.args[0].defn if w and w.op == "zext8" and isinstance(w.args[0], Val) else None
    if (
        not d
        or d.op != "add"
        or not isinstance(d.args[1], Const)
        or not isinstance(d.args[0], Val)
        or most(d.args[0]) > 255
    ):
        return None
    assert isinstance(n, Const)
    low = -d.args[1].n & 255
    size = n.n
    if low + size > 256:
        low = low + size & 255
        size = 256 - size
        i.pred = {"ltu": "geu", "geu": "ltu"}[i.pred]
    if low + size > 256:
        return None
    return d.args[0], low, size


def simplify_once(f: Func) -> None:
    z, s, one = known_bytes(f)
    table: dict[Val, Opd] = {}

    def get(v: Opd) -> Opd:
        while isinstance(v, Val) and v in table:
            v = table[v]
        return v

    for b in rpo(f):
        for p in list(b.phis):
            p.args = {q: get(v) for q, v in p.args.items()}
            vals = set(p.args.values()) - {p.out}
            if len(vals) == 1:
                table[p.out] = vals.pop()
                b.phis.remove(p)
        fresh: list[tuple[Inst, tuple[Val, int, int]]] = []
        for i in b.insts:
            i.args = a = [get(v) for v in i.args]
            if not i.outs:
                continue
            o = i.outs[0]
            if i.op in ("zext8", "sext8"):
                if isinstance(a[0], Const):
                    n = a[0].n & 255
                    table[o] = const(n - 256 if i.op == "sext8" and n > 127 else n)
                elif a[0] in (z if i.op == "zext8" else s):
                    table[o] = a[0]
                elif isinstance(a[0], Val) and a[0].defn and a[0].defn.op in ("zext8", "sext8"):
                    i.args = [a[0].defn.args[0]]
            elif i.op in ("add", "sub", "and", "or", "xor", "mul", "shl", "lshr", "ashr"):
                if (r := fold(i.op, a[0], a[1])) is not None:
                    table[o] = r
                    continue
                if i.op in ("add", "and", "or", "xor", "mul") and not isinstance(a[0], Val):
                    i.args = a = [a[1], a[0]]
                if i.op == "sub" and isinstance(a[1], Const):
                    i.op = "add"
                    i.args = a = [a[0], const(-a[1].n)]
                if (
                    i.op == "and"
                    and a[1] == Const(255)
                    and a[0] in z
                    or i.op == "and"
                    and a[1] == Const(1)
                    and a[0] in one
                ):
                    table[o] = a[0]
                    continue
                if i.op == "and" and a[1] == Const(255):
                    i.op = "zext8"
                    i.args = a[:1]
                    continue
                x = a[0].defn if isinstance(a[0], Val) else None
                if (
                    x
                    and x.op == i.op
                    and i.op in ("add", "and", "or", "xor")
                    and isinstance(a[1], Const)
                    and isinstance(x.args[1], Const)
                ):
                    i.args = [x.args[0], const(FOLD[i.op](x.args[1].n, a[1].n))]
                    i.element = 0
                if (
                    x
                    and x.op == i.op
                    and i.op in ("shl", "lshr")
                    and isinstance(a[1], Const)
                    and isinstance(x.args[1], Const)
                ):
                    k = x.args[1].n + a[1].n
                    if k > 15:
                        table[o] = const(0)
                    else:
                        i.args = [x.args[0], const(k)]
                if i.op == "mul" and isinstance(a[1], Const) and a[1].n and a[1].n & (a[1].n - 1) == 0:
                    i.op = "shl"
                    i.args = [a[0], const(a[1].n.bit_length() - 1)]
                if i.op == "and" and isinstance(a[1], Const) and x and x.op == "zext8" and a[1].n < 256:
                    i.args = [x.args[0], a[1]]
                if i.op in ("and", "zext8") and x and x.op == "or" and isinstance(a[1], Const):
                    keep = [
                        y
                        for y in x.args
                        if not (
                            isinstance(y, Val)
                            and y.defn
                            and y.defn.op == "shl"
                            and isinstance(y.defn.args[1], Const)
                            and not a[1].n >> y.defn.args[1].n
                        )
                    ]
                    if len(keep) == 1:
                        i.args = [keep[0], a[1]]
                if i.op == "lshr" and x and x.op == "zext8" and isinstance(a[1], Const) and a[1].n >= 8:
                    table[o] = const(0)
            elif i.op in ("add2", "sub2"):
                if a[2] == Const(0) and i.op == "add2" and a[3] == Const(0):
                    table[i.outs[0]] = a[0]
                    table[i.outs[1]] = a[1]
            elif i.op in ("mul32s", "mul32u") and most(a[0]) * most(a[1]) < 0x8000:
                i.op = "mul"
                table[i.outs.pop()] = const(0)
            elif i.op == "icmp":
                if len(a) == 2 and a[1] == Const(0) and isinstance(a[0], Val) and a[0] in one and i.pred == "ne":
                    table[o] = a[0]
                    continue
                if len(a) == 2 and not isinstance(a[0], Val) and isinstance(a[1], Val):
                    i.args = a = [a[1], a[0]]
                    i.pred = SWAPPED[i.pred]
                if len(a) == 2 and i.pred in ("ltu", "geu") and (r := byte_range(i)):
                    fresh.append((i, r))
                if len(a) == 2 and i.pred in ("ltu", "geu") and a[1] == Const(1):
                    i.args = [a[0], const(0)]
                    i.pred = "eq" if i.pred == "ltu" else "ne"
                if len(a) == 2 and i.pred in ("gtu", "leu") and a[1] == Const(0):
                    i.pred = "ne" if i.pred == "gtu" else "eq"
                if len(a) == 2 and isinstance(a[1], Const) and i.pred in ("gts", "les") and a[1].n != 0x7FFF:
                    i.args = [a[0], const(a[1].n + 1)]
                    i.pred = "ges" if i.pred == "gts" else "lts"
                if len(a) == 2 and isinstance(a[1], Const) and i.pred in ("gtu", "leu") and a[1].n != 0xFFFF:
                    i.args = [a[0], const(a[1].n + 1)]
                    i.pred = "geu" if i.pred == "gtu" else "ltu"
                y = i.args[0].defn if isinstance(i.args[0], Val) else None
                if i.pred in ("eq", "ne") and i.args[1:] == [Const(0)] and y and y.op == "icmp" and i.args[0] in one:
                    i.args = list(y.args)
                    i.pred = NEGATE[y.pred] if i.pred == "eq" else y.pred
            elif i.op == "xor" and a[1] == Const(1) and a[0] in one:
                pass
            elif i.op == "select" and a[1] == a[2]:
                table[o] = a[1]
            elif i.op == "select" and a[1] == Const(1) and a[2] == Const(0):
                table[o] = a[0]
            elif i.op == "select" and isinstance(a[0], Const):
                table[o] = a[1] if a[0].n else a[2]
        for i, (x, low, size) in fresh:
            t = Val()
            j = Inst("add", [x, const(-low)], [t], b)
            t.defn = j
            b.insts.insert(b.insts.index(i), j)
            i.args = [t, const(size)]
    replace_uses(f, table)
    for b in f.blocks:
        for i in b.insts:
            if (
                i.op == "xor"
                and i.args[1] == Const(1)
                and i.args[0] in one
                and isinstance(i.args[0], Val)
                and i.args[0].defn
                and i.args[0].defn.op == "icmp"
            ):
                y = i.args[0].defn
                i.op = "icmp"
                i.args = list(y.args)
                i.pred = NEGATE[y.pred]
    dce(f)
    gvn(f)
    dce(f)
    thread(f)


def simplify(f: Func) -> None:
    for _ in range(4):
        simplify_once(f)


def gvn(f: Func) -> None:
    """Dominator-scoped common subexpression elimination of pure instructions."""
    dom = dominators(f)
    table: dict[Val, Opd] = {}
    seen: dict[tuple, list[Inst]] = {}

    def get(v: Opd) -> Opd:
        while isinstance(v, Val) and v in table:
            v = table[v]
        return v

    for b in rpo(f):
        for i in b.insts:
            i.args = [get(v) for v in i.args]
            if i.op not in PURE:
                continue
            args = (
                sorted(i.args, key=repr) if i.op in ("add", "and", "or", "xor", "mul", "mul32s", "mul32u") else i.args
            )
            key = (i.op, tuple(args), i.pred)
            for j in seen.get(key, []):
                if j.block in dom[b]:
                    table.update(zip(i.outs, j.outs))
                    break
            else:
                seen.setdefault(key, []).append(i)
    replace_uses(f, table)


def thread(f: Func) -> None:
    """Merge straight-line pairs of blocks and skip empty ones."""
    changed = True
    while changed:
        changed = False
        for b in f.blocks:
            if len(b.succs) == 2 and b.succs[0] is b.succs[1]:
                b.succs.pop()
                b.insts[-1] = Inst("br", [], [], b)
                changed = True
            if len(b.succs) == 1 and b.succs[0].preds == [b] and b.succs[0] is not b and b.succs[0] is not f.blocks[0]:
                s = b.succs[0]
                replace_uses(f, {p.out: p.args[b] for p in s.phis})
                b.insts.pop()
                b.insts += s.insts
                b.succs = s.succs
                for t in s.succs:
                    for p in t.phis:
                        p.args = {b if q is s else q: v for q, v in p.args.items()}
                f.blocks.remove(s)
                changed = True
                recompute_cfg(f)
                break
            if (
                len(b.insts) == 1
                and not b.phis
                and b.insts[0].op == "br"
                and b is not f.blocks[0]
                and b.succs[0] is not b
            ):
                s = b.succs[0]
                if s.phis and any(p in s.preds for p in b.preds):
                    continue
                for p in list(b.preds):
                    p.succs = [s if x is b else x for x in p.succs]
                for q in s.phis:
                    v = q.args.pop(b)
                    for p in b.preds:
                        q.args[p] = v
                f.blocks.remove(b)
                changed = True
                recompute_cfg(f)
                break
    recompute_cfg(f)


Lin = dict["Val | Sym | Slot | None", int]


def lin_add(a: Lin, b: Lin, k: int = 1) -> Lin:
    out = dict(a)
    for x, n in b.items():
        out[x] = (out.get(x, 0) + k * n) & 0xFFFF
        if not out[x]:
            del out[x]
    return out


def lin_of(v: Opd) -> Lin:
    if isinstance(v, Const):
        return {None: v.n} if v.n else {}
    if isinstance(v, (Sym, Slot)):
        return lin_add({(Sym(v.name) if isinstance(v, Sym) else Slot(v.index)): 1}, {None: v.off} if v.off else {})
    return {v: 1}


class Builder:
    """Materialises linear combinations at the end of a block."""

    def __init__(self, b: Block) -> None:
        self.b = b

    def emit(self, op: str, *args: Opd) -> Opd:
        r = fold(op, args[0], args[1])
        if r is not None:
            return r
        v = Val()
        i = Inst(op, list(args), [v], self.b)
        v.defn = i
        self.b.insts.insert(len(self.b.insts) - 1, i)
        return v

    def lin(self, l: Lin) -> Opd:
        acc: Opd | None = None
        terms = sorted(
            (x for x in l if x is not None), key=lambda x: (not isinstance(x, (Sym, Slot)), l[x] >= 0x8000, repr(x))
        )
        for x in terms:
            n = l[x]
            neg = n >= 0x8000
            m = (65536 - n) if neg else n
            t: Opd = (
                x
                if m == 1
                else self.emit("shl", x, const(m.bit_length() - 1))
                if m & (m - 1) == 0
                else self.emit("mul", x, const(m))
            )
            acc = (
                (self.emit("sub", const(0), t) if neg else t)
                if acc is None
                else self.emit("sub" if neg else "add", acc, t)
            )
        c = const(l.get(None, 0))
        return c if acc is None else self.emit("add", acc, c) if c.n else acc


def preheader(f: Func, l: Loop) -> Block:
    outside = [p for p in l.header.preds if p not in l.body]
    if len(outside) == 1 and len(outside[0].succs) == 1:
        return outside[0]
    ph = Block(l.header.name + ".ph")
    ph.insts = [Inst("br", [], [], ph)]
    ph.succs = [l.header]
    for p in outside:
        p.succs = [ph if s is l.header else s for s in p.succs]
    for q in l.header.phis:
        inc = {p: q.args.pop(p) for p in outside}
        if len(set(inc.values())) == 1:
            q.args[ph] = next(iter(inc.values()))
        else:
            v = Val()
            ph.phis.append(Phi(v, inc))
            q.args[ph] = v
    f.blocks.insert(f.blocks.index(l.header), ph)
    recompute_cfg(f)
    return ph


def reduce_loop(f: Func, l: Loop) -> None:
    """Give each family of addresses and products that is linear in the iteration count its own induction variable."""
    if len(l.latches) != 1:
        return
    latch = l.latches[0]
    ph = preheader(f, l)
    loops(f)
    inside = {o for b in l.body for i in b.insts for o in i.outs} | {p.out for b in l.body for p in b.phis}
    build = Builder(ph)
    start: dict[Val, Lin] = {}
    step: dict[Val, Lin] = {}

    def inv(v: Opd) -> bool:
        return not isinstance(v, Val) or v not in inside

    basic: set[Val] = set()

    def chain(v: Opd, root: Val, seen: int = 0) -> Lin | None:
        """v - root as an invariant, following adds inside the loop."""
        if v is root:
            return {}
        d = v.defn if isinstance(v, Val) else None
        if d is None or inv(v) or seen > 8:
            return None
        if d.op == "add2" and v is d.outs[0]:
            x, y, k = d.args[0], d.args[2], 1
        elif d.op in ("add", "sub"):
            x, y, k = d.args[0], d.args[1], 1 if d.op == "add" else -1
        else:
            return None
        if inv(y) and (r := chain(x, root, seen + 1)) is not None:
            return lin_add(r, lin_of(y), k)
        if k == 1 and inv(x) and (r := chain(y, root, seen + 1)) is not None:
            return lin_add(r, lin_of(x))
        return None

    for p in l.header.phis:
        if (d := chain(p.args[latch], p.out)) is not None:
            start[p.out] = lin_of(p.args[ph])
            step[p.out] = d
            basic.add(p.out)

    def get(v: Opd) -> tuple[Lin, Lin] | None:
        if inv(v):
            return lin_of(v), {}
        return (start[v], step[v]) if isinstance(v, Val) and v in start else None

    order = [b for b in rpo(f) if b in l.body]
    for b in order:
        for i in b.insts:
            if i.op == "add2" and (x := get(i.args[0])) and (y := get(i.args[2])):
                start[i.outs[0]] = lin_add(x[0], y[0])
                step[i.outs[0]] = lin_add(x[1], y[1])
            if i.op not in ("add", "sub", "shl", "mul"):
                continue
            x, y = get(i.args[0]), get(i.args[1])
            if x is None or y is None or i.op == "shl" and not isinstance(i.args[1], Const):
                continue
            o = i.outs[0]
            if i.op in ("add", "sub"):
                k = 1 if i.op == "add" else -1
                start[o] = lin_add(x[0], y[0], k)
                step[o] = lin_add(x[1], y[1], k)
            else:
                if not x[1] and y[1]:
                    x, y = y, x
                    other = i.args[0]
                else:
                    other = i.args[1]
                if y[1]:
                    continue
                if isinstance(other, Const):
                    k = 1 << other.n if i.op == "shl" else other.n
                    start[o] = lin_add({}, x[0], k)
                    step[o] = lin_add({}, x[1], k)
                elif i.op == "mul" and set(x[1]) <= {None}:
                    s = build.emit("mul", build.lin(x[0]), other)
                    start[o] = lin_of(s)
                    step[o] = lin_add({}, lin_of(other), x[1].get(None, 0))
    varying = {v for v in start if step[v]}
    affine_inst = {v.defn for v in varying if v.defn is not None}
    latch_adds = {p.args[latch] for p in l.header.phis if p.out in basic}
    sinks: list[Val] = []
    for b in f.blocks:
        for i in b.insts:
            for k, v in enumerate(i.args):
                if (
                    isinstance(v, Val)
                    and v in varying
                    and v not in basic
                    and i not in affine_inst
                    and v not in latch_adds
                    and v not in sinks
                ):
                    sinks.append(v)
        for p in b.phis:
            for v in p.args.values():
                if isinstance(v, Val) and v in varying and v not in basic and v not in latch_adds and v not in sinks:
                    sinks.append(v)
    families: dict[tuple, tuple[Val, int, Val]] = {}
    table: dict[Val, Opd] = {}
    by_iv = {(tuple(sorted(start[p].items(), key=repr)), tuple(sorted(step[p].items(), key=repr))): p for p in basic}
    for v in sinks:
        base = {x: n for x, n in start[v].items() if x is not None}
        off = start[v].get(None, 0)
        whole = (tuple(sorted(start[v].items(), key=repr)), tuple(sorted(step[v].items(), key=repr)))
        if whole in by_iv:
            table[v] = by_iv[whole]
            continue
        key = (tuple(sorted(base.items(), key=repr)), tuple(sorted(step[v].items(), key=repr)))
        single_add = (
            v.defn is not None and v.defn.op == "add" and isinstance(v.defn.args[1], Const) and v.defn.args[0] in basic
        )
        if single_add:
            continue
        if key in families:
            phi, base_off, _ = families[key]
        else:
            phi = Val()
            base_off = off
            nxt = Val()
            s = build.lin(step[v])
            inc = Inst("add", [phi, s], [nxt], latch)
            nxt.defn = inc
            latch.insts.insert(len(latch.insts) - 1, inc)
            l.header.phis.append(Phi(phi, {ph: build.lin(start[v]), latch: nxt}))
            families[key] = (phi, base_off, nxt)
        d = (off - base_off) & 0xFFFF
        if not d:
            table[v] = phi
        else:
            n = Val()
            before = v.defn
            assert before and before.block
            i = Inst("add", [phi, const(d)], [n], before.block)
            n.defn = i
            before.block.insts.insert(before.block.insts.index(before), i)
            table[v] = n
    replace_uses(f, table)
    dce(f)


def bounded(f: Func, l: Loop, dom: dict[Block, set[Block]]) -> bool:
    """An `inbounds` access of 2-byte or larger elements on every iteration caps the count at 32768."""
    latch = l.latches[0]
    return any(i.op == "add" and i.element >= 2 and b in dom[latch] for b in l.body for i in b.insts)


def count_loop(f: Func, l: Loop, access: bool, capped: list[tuple[list[Opd], Block]]) -> None:
    """Turn `do { } while (++i < n)` on an otherwise unused i into a count down to zero."""
    if len(l.latches) != 1:
        return
    latch = l.latches[0]
    t = latch.term
    if t.op != "cbr" or l.header not in latch.succs:
        return
    c = t.args[0].defn if isinstance(t.args[0], Val) else None
    if c is None or c.op != "icmp" or c.block not in l.body:
        return
    dom = dominators(f)
    wide = len(c.args) == 4
    loop_if = latch.succs[0] is l.header
    pred = c.pred if loop_if else NEGATE[c.pred]
    if pred not in ("ltu", "ne"):
        return
    a = c.args[:2] if wide else c.args[:1]
    n = c.args[2:] if wide else c.args[1:]
    inside = {o for b in l.body for i in b.insts for o in i.outs} | {p.out for b in l.body for p in b.phis}
    if any(x in inside for x in n):
        return
    add = a[0].defn if isinstance(a[0], Val) else None
    if add is None or add.block not in l.body:
        return
    if wide:
        if add.op != "add2" or a != add.outs or add.args[2:] != [Const(1), Const(0)]:
            return
        ivs = add.args[:2]
    else:
        if add.op != "add" or not isinstance(add.args[1], Const):
            return
        ivs = add.args[:1]
    phis = [p for v in ivs for p in l.header.phis if p.out is v]
    if len(phis) != len(ivs) or any(p.args[latch] is not o for p, o in zip(phis, add.outs)):
        return
    ph = next(p for p in l.header.preds if p is not latch) if len(l.header.preds) == 2 else preheader(f, l)
    inits = [p.args[ph] for p in phis]
    step = add.args[1].n if isinstance(add.args[1], Const) and not wide else 1
    if any(x != Const(0) for x in inits) and (wide or pred == "ltu"):
        return
    uses = [i for b in f.blocks for i in b.insts if any(v in i.args for v in [*ivs, *add.outs])]
    puse = [p for b in f.blocks for p in b.phis if any(v in p.args.values() for v in [*ivs, *add.outs])]
    if any(i not in (add, c) for i in uses) or any(p not in phis for p in puse):
        return
    if step & (step - 1) or step >= 0x8000:
        return
    if pred == "ltu" and step != 1:
        return
    if pred == "ne" and step != 1:
        return
    guarded = pred == "ne" or nonzero(f, n, ph, dom)
    if wide:
        if access:
            capped.append((n, l.header))
        elif not any(m == n and h in dom[latch] for m, h in capped):
            return
    if len(ph.succs) != 1:
        ph = preheader(f, l)
    build = Builder(ph)
    total = n[0] if inits[0] == Const(0) else build.emit("sub", n[0], inits[0])
    if not guarded:
        q = Val(boolean=True)
        i = Inst("icmp", [total, const(0)], [q], ph, pred="eq")
        q.defn = i
        ph.insts.insert(len(ph.insts) - 1, i)
        m = Val()
        j = Inst("select", [q, const(1), total], [m], ph)
        m.defn = j
        ph.insts.insert(len(ph.insts) - 1, j)
        total = m
    total = build.emit("add", total, const(-1))
    phi = Val()
    nxt = Val()
    q = Val(boolean=True)
    dec = Inst("addcarry", [phi, const(-1)], [nxt, q], latch)
    nxt.defn = q.defn = dec
    l.header.phis.append(Phi(phi, {ph: total, latch: nxt}))
    latch.insts[-1:-1] = [dec]
    t.args = [q]
    if not loop_if:
        latch.succs.reverse()
    dce(f)


def nonzero(f: Func, n: list[Opd], at: Block, dom: dict[Block, set[Block]]) -> bool:
    if all(isinstance(x, Const) for x in n):
        return any(isinstance(x, Const) and x.n for x in n)
    lo = n[0]
    for b in dom[at]:
        t = b.term if b.insts else None
        if not t or t.op != "cbr":
            continue
        c = t.args[0].defn if isinstance(t.args[0], Val) else None
        if (
            c is None
            or c.op != "icmp"
            or c.pred not in ("eq", "ne")
            or any(x != Const(0) for x in c.args[len(c.args) // 2 :])
            or c.args[0] is not lo
        ):
            continue
        good = b.succs[1] if c.pred == "eq" else b.succs[0]
        if good in dom[at] and good.preds == [b]:
            return True
    return False


def split_conditions(f: Func) -> None:
    """Branch on each half of a short-circuit condition instead of computing a boolean."""
    changed = True
    while changed:
        changed = False
        uses: dict[Val, int] = {}
        for b in f.blocks:
            for v in [v for i in b.insts for v in i.args] + [v for p in b.phis for v in p.args.values()]:
                if isinstance(v, Val):
                    uses[v] = uses.get(v, 0) + 1
        for b in f.blocks:
            t = b.term
            c = t.args[0] if t.op == "cbr" else None
            d = c.defn if isinstance(c, Val) and uses[c] == 1 else None
            if not isinstance(c, Val) or d is None or d.block is None:
                continue
            if (
                d.op == "icmp"
                and d.pred in ("eq", "ne")
                and d.args[1:] == [Const(0)]
                and isinstance(d.args[0], Val)
                and uses[d.args[0]] == 1
                and d.args[0].boolean
            ):
                t.args = [d.args[0]]
                b.succs = b.succs if d.pred == "ne" else b.succs[::-1]
                d.block.insts.remove(d)
                changed = True
                break
            if d.op == "select" and c.boolean and d.args[2] == Const(0):
                x, y, both = d.args[0], d.args[1], True
            elif d.op == "select" and c.boolean and d.args[1] == Const(1):
                x, y, both = d.args[0], d.args[2], False
            elif (
                d.op in ("and", "or")
                and d.args[0] != d.args[1]
                and all(isinstance(v, Val) and v.boolean for v in d.args)
            ):
                x, y, both = d.args[0], d.args[1], d.op == "and"
            else:
                continue
            yes, no = b.succs
            n = Block(f"{b.name}.sc{next(_names)}")
            out = no if both else yes
            stay = yes if both else no
            moved: list[Inst] = []
            if isinstance(y, Val) and y.defn and y.defn.block is b and uses[y] == 1:
                moved = [y.defn]
                b.insts.remove(y.defn)
            d.block.insts.remove(d)
            t.args = [x]
            b.succs = [n, no] if both else [yes, n]
            n.insts = [*moved, Inst("cbr", [y], [], n)]
            n.succs = [yes, no]
            for p in out.phis:
                p.args[n] = p.args[b]
            for p in stay.phis:
                p.args[n] = p.args.pop(b)
            f.blocks.insert(f.blocks.index(b) + 1, n)
            recompute_cfg(f)
            changed = True
            break


def reuse_tested(f: Func) -> None:
    """On the edge where x == c is known, a phi takes x instead of the constant."""
    for b in f.blocks:
        t = b.term
        c = t.args[0].defn if t.op == "cbr" and isinstance(t.args[0], Val) else None
        if (
            c is None
            or c.op != "icmp"
            or c.pred not in ("eq", "ne")
            or len(c.args) != 2
            or not isinstance(c.args[1], Const)
        ):
            continue
        s = b.succs[0 if c.pred == "eq" else 1]
        for p in s.phis:
            if p.args[b] == c.args[1]:
                p.args[b] = c.args[0]


def low_byte(f: Func) -> None:
    """Load only the byte that is used, and compare bytes without a mask."""
    users: dict[Val, list[Inst | Phi]] = {}
    for b in f.blocks:
        for i in b.insts:
            for v in i.args:
                if isinstance(v, Val):
                    users.setdefault(v, []).append(i)
        for p in b.phis:
            for v in p.args.values():
                if isinstance(v, Val):
                    users.setdefault(v, []).append(p)
    for b in f.blocks:
        for i in list(b.insts):
            if (
                i.op != "icmp"
                or i.pred not in ("eq", "ne")
                or i.args[1:] != [Const(0)]
                or not isinstance(i.args[0], Val)
            ):
                continue
            z = i.args[0].defn
            if z is None or z.op != "zext8" or len(users[z.outs[0]]) != 1 or not isinstance(z.args[0], Val):
                continue
            x = z.args[0].defn
            if x is None or x.block is None or x.op != "xor" or len(users[x.outs[0]]) != 1:
                continue
            if any(isinstance(v, (Sym, Slot)) for v in x.args):
                continue
            new: list[Opd] = []
            for v in x.args:
                if isinstance(v, Const):
                    new.append(const(v.n & 255))
                    continue
                assert isinstance(v, Val)
                o = Val()
                j = Inst("zext8", [v], [o], x.block)
                o.defn = j
                x.block.insts.insert(x.block.insts.index(x), j)
                new.append(o)
                users.setdefault(v, []).append(j)
                users[v].remove(x)
            i.args = new
    for b in f.blocks:
        for i in b.insts:
            if i.op != "load":
                continue
            u = users.get(i.outs[0], [])
            if u and all(
                isinstance(j, Inst)
                and (
                    j.op in ("zext8", "sext8")
                    or j.op == "store8"
                    and j.args[0] is i.outs[0]
                    and j.args[1] is not i.outs[0]
                    or j.op == "and"
                    and isinstance(j.args[1], Const)
                    and j.args[1].n < 256
                )
                for j in u
            ):
                if i.offset:
                    p = Val()
                    k = Inst("add", [i.args[0], const(i.offset)], [p], b)
                    p.defn = k
                    b.insts.insert(b.insts.index(i), k)
                    i.args = [p]
                i.op = "load8"
                i.offset = 0


def hoist(f: Func) -> None:
    """Move pure instructions with invariant operands in front of the loop."""
    for h in [l.header for l in loops(f)]:
        l = next((x for x in loops(f) if x.header is h), None)
        if l is None:
            continue
        inside = {o for b in l.body for i in b.insts for o in i.outs} | {p.out for b in l.body for p in b.phis}
        ph: Block | None = None
        for b in [x for x in rpo(f) if x in l.body]:
            for i in list(b.insts):
                if i.op in PURE and i.op != "icmp" and i.op != "select" and not any(v in inside for v in i.args):
                    ph = ph or preheader(f, l)
                    b.insts.remove(i)
                    ph.insts.insert(len(ph.insts) - 1, i)
                    i.block = ph
                    inside -= set(i.outs)
    loops(f)


def split_increments(f: Func) -> None:
    """A 32-bit counter in memory takes its high half only when the low half carries."""
    changed = True
    while changed:
        changed = False
        uses: dict[Val, int] = {}
        for b in f.blocks:
            for v in [v for i in b.insts for v in i.args] + [v for p in b.phis for v in p.args.values()]:
                if isinstance(v, Val):
                    uses[v] = uses.get(v, 0) + 1
        for b in f.blocks:
            for i in b.insts:
                if (
                    i.op != "add2"
                    or i.args[3] != Const(0)
                    or not isinstance(i.args[2], Const)
                    or not 0 < i.args[2].n < 128
                ):
                    continue
                lo, hi = (v.defn if isinstance(v, Val) else None for v in i.args[:2])
                if (
                    not lo
                    or not hi
                    or lo.op != "load"
                    or hi.op != "load"
                    or lo.args != hi.args
                    or hi.offset != lo.offset + 2
                    or lo.block is not b
                    or hi.block is not b
                ):
                    continue
                if any(uses.get(v, 0) != 1 for v in [*i.outs, *lo.outs, *hi.outs]):
                    continue
                st = [j for j in b.insts if j.op == "store" and j.args[0] in i.outs]
                if (
                    len(st) != 2
                    or any(j.args[1] != lo.args[0] for j in st)
                    or {j.offset for j in st} != {lo.offset, hi.offset}
                    or st[0].args[0] is not i.outs[0]
                    or st[0].offset != lo.offset
                ):
                    continue
                span = b.insts[min(b.insts.index(lo), b.insts.index(hi)) : b.insts.index(st[1]) + 1]
                if any(j.op in SIDE and j not in st for j in span) or any(
                    j not in (lo, hi, i, *st) and j.op.startswith("load") for j in span
                ):
                    continue
                k = b.insts.index(st[1])
                q = Val(boolean=True)
                inc = Inst("addcarry", [lo.outs[0], i.args[2]], [i.outs[0], q], b)
                q.defn = i.outs[0].defn = inc
                rest = Block(f"{b.name}.inc{next(_names)}")
                cold = Block(rest.name + ".carry")
                rest.insts = b.insts[k + 1 :]
                rest.succs = b.succs
                body = [j for j in b.insts[:k] if j not in (hi, i, st[0])]
                b.insts = [*body, st[0], inc, Inst("cbr", [q], [], b)]
                b.insts.remove(inc)
                b.insts.remove(st[0])
                b.insts[-1:-1] = [inc, st[0]]
                n = Val()
                add = Inst("add", [hi.outs[0], const(1)], [n], cold)
                n.defn = add
                cold.insts = [
                    hi,
                    add,
                    Inst("store", [n, st[1].args[1]], [], cold, offset=st[1].offset),
                    Inst("br", [], [], cold),
                ]
                b.succs = [cold, rest]
                cold.succs = [rest]
                for s in rest.succs:
                    for p in s.phis:
                        p.args[rest] = p.args.pop(b)
                f.blocks[f.blocks.index(b) + 1 : f.blocks.index(b) + 1] = [rest]
                f.blocks.append(cold)
                recompute_cfg(f)
                changed = True
                break
            if changed:
                break


def mark_booleans(f: Func) -> None:
    one = known_bytes(f)[2]
    for b in f.blocks:
        for i in b.insts:
            for o in i.outs:
                o.boolean = o in one


def sink(f: Func) -> None:
    """Move a pure instruction into the only block that uses it when that block runs less often."""
    dom = dominators(f)
    changed = True
    while changed:
        changed = False
        users: dict[Val, list[Block]] = {}
        for b in f.blocks:
            for i in b.insts:
                for v in i.args:
                    if isinstance(v, Val):
                        users.setdefault(v, []).append(b)
            for p in b.phis:
                for q, v in p.args.items():
                    if isinstance(v, Val):
                        users.setdefault(v, []).append(q)
        for b in f.blocks:
            if len(b.succs) < 2:
                continue
            for i in list(b.insts):
                if i.op not in PURE or not i.outs:
                    continue
                u = {x for o in i.outs for x in users.get(o, [])}
                if len(u) != 1 or b in u:
                    continue
                t = next(iter(u))
                while t is not b and t.preds != [b]:
                    t = t.preds[0] if len(t.preds) == 1 else b
                if t is b or b not in dom[t] or t.depth > b.depth or t.preds != [b]:
                    continue
                b.insts.remove(i)
                t.insts.insert(0, i)
                i.block = t
                changed = True


def follow_steps(f: Func) -> None:
    """After q = p + c, address from q what other blocks address from p, so that p can end at q."""
    dom = dominators(f)
    carried = {v for b in f.blocks for p in b.phis for v in p.args.values()}
    for step in [i for b in f.blocks for i in b.insts if i.op == "add" and i.outs[0] in carried]:
        p, c = step.args
        if not isinstance(p, Val) or not isinstance(c, Const) or not 0 < c.n < 32:
            continue
        for b in f.blocks:
            if b is step.block or step.block not in dom[b]:
                continue
            for i in b.insts:
                if i.op == "add" and i.args[0] is p and isinstance(i.args[1], Const) and i.args[1] != c:
                    i.args = [step.outs[0], const(i.args[1].n - c.n)]


def optimise(f: Func) -> None:
    dce(f)
    simplify(f)
    mark_booleans(f)
    split_conditions(f)
    simplify(f)
    capped: list[tuple[list[Opd], Block]] = []
    for header in [l.header for l in loops(f)]:
        l = next((x for x in loops(f) if x.header is header), None)
        if l is None:
            continue
        access = len(l.latches) == 1 and bounded(f, l, dominators(f))
        reduce_loop(f, l)
        count_loop(f, next(x for x in loops(f) if x.header is header), access, capped)
    simplify(f)
    low_byte(f)
    simplify(f)
    hoist(f)
    split_increments(f)
    mark_booleans(f)
    split_conditions(f)
    reuse_tested(f)
    loops(f)
    follow_steps(f)
    sink(f)
    dce(f)
    loops(f)


def early_return(f: Func) -> Func | None:
    """The first test of f with its short way to a return, or None. Its other way is a jump to the whole of f."""
    entry = f.blocks[0]
    if len(entry.succs) != 2 or f.variadic or len(f.params) > ARGS or f.slots and uses_slot(entry):
        return None
    if entry.preds or any(i.op in SIDE for i in entry.insts[:-1]):
        return None
    for short, rest in (entry.succs, entry.succs[::-1]):
        way = reachable(short)
        insts = [i for b in way for i in b.insts]
        returns = all(b.succs or b.term.op == "ret" for b in way) and not any(l.header in way for l in loops(f))
        if not returns or rest in way or len(insts) > SHORT_RETURN or any(i.op == "call" for i in insts):
            continue
        if any(uses_slot(b) for b in way) or not any(i.op == "call" for b in reachable(rest) for i in b.insts):
            continue
        quick = copy_blocks(f, [b for b in f.blocks if b is entry or b in way])
        jump = Inst("tail", list(quick.params), callee=Callee(f"{f.name}.slow"))
        quick.blocks[0].succs[entry.succs.index(rest)] = rejoin = Block("rejoin", insts=[jump])
        quick.blocks.append(rejoin)
        recompute_cfg(quick)
        dce(quick)
        sink(quick)
        loops(quick)
        return quick
    return None


def copy_blocks(f: Func, blocks: list[Block]) -> Func:
    """A copy of f with these blocks alone, whose edges to other blocks still lead into f."""
    block = {b: Block(b.name) for b in blocks}
    values = [
        *f.params,
        *(p.out for b in blocks for p in b.phis),
        *(o for b in blocks for i in b.insts for o in i.outs),
    ]
    value = {v: Val(zext8=v.zext8, sext8=v.sext8, boolean=v.boolean) for v in values}

    def new(v: Opd) -> Opd:
        return value[v] if isinstance(v, Val) else v

    for b, c in block.items():
        c.succs = [block.get(s, s) for s in b.succs]
        c.phis = [Phi(value[p.out], {block[q]: new(v) for q, v in p.args.items() if q in block}) for p in b.phis]
        for i in b.insts:
            copy = replace(i, args=[new(v) for v in i.args], outs=[value[o] for o in i.outs], block=c)
            for o in copy.outs:
                o.defn = copy
            c.insts.append(copy)
    return Func(f.name, [value[v] for v in f.params], list(block.values()), [])


def reachable(b: Block) -> set[Block]:
    seen: set[Block] = set()
    stack = [b]
    while stack:
        x = stack.pop()
        if x not in seen:
            seen.add(x)
            stack.extend(x.succs)
    return seen


def uses_slot(b: Block) -> bool:
    values = [v for i in b.insts for v in i.args] + [v for p in b.phis for v in p.args.values()]
    return any(isinstance(v, Slot) for v in values)
