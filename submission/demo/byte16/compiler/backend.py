"""Instruction selection, register allocation, layout and scheduling."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ir import ARGS, Block, Const, Func, Inst, Opd, Phi, Slot, Sym, Val, loops, recompute_cfg
from isa import LR, OPS, SP, Fmt, is_branch
from opt import most

CLOBBERED = [0, 1, 2, 3, 4, 5, 6, 7, 14]
POINTER = 6
INDIRECT = "*"
SAVED = [8, 9, 10, 11, 12, 13]
K = 15
CALL_FREQ = 1


@dataclass(eq=False)
class MI:
    """Machine instruction. n and m are the register fields; a register of 16 or more is virtual."""

    op: str
    n: int = 0
    m: int = 0
    imm: int | Sym = 0
    target: MB | str | None = None
    uses: tuple[int, ...] = ()
    defs: tuple[int, ...] = ()
    frame: tuple[str, int] | None = None

    def reads(self) -> list[int]:
        o = OPS[self.op]
        r = list(self.uses)
        if o.reads_n:
            r.append(self.n)
        if o.fmt in (Fmt.RR, Fmt.MEM):
            r.append(self.m)
        return r

    def writes(self) -> list[int]:
        return [*self.defs, self.n] if OPS[self.op].writes_n else list(self.defs)

    def rename(self, g: Callable[[int], int]) -> None:
        o = OPS[self.op]
        if o.fmt in (Fmt.RR, Fmt.MEM):
            self.m = g(self.m)
        if o.fmt not in (Fmt.BR, Fmt.BRL, Fmt.NONE):
            self.n = g(self.n)
        self.uses = tuple(map(g, self.uses))
        self.defs = tuple(map(g, self.defs))

    def __repr__(self) -> str:
        o = OPS[self.op]
        n = f"r{self.n}"
        body = {
            Fmt.RR: f"{n}, r{self.m}",
            Fmt.MEM: f"{n}, {self.imm}(r{self.m})",
            Fmt.FIX: n,
            Fmt.JUMP: n,
            Fmt.NONE: "",
            Fmt.BR: "",
            Fmt.BRL: "",
        }.get(o.fmt, f"{n}, {self.imm}")
        t = "" if self.target is None else f" {self.target.name if isinstance(self.target, MB) else self.target}"
        return f"{self.op} {body}{t}"


@dataclass(eq=False)
class MB:
    name: str
    freq: float
    insts: list[MI] = field(default_factory=list)
    succs: list[MB] = field(default_factory=list)
    prob: list[float] = field(default_factory=list)


LONG_RANGE = 8


def conflict(a: MI, b: MI) -> bool:
    """Whether b must stay after a, the flag apart."""
    p, o = OPS[a.op], OPS[b.op]
    ar, aw, br, bw = set(a.reads()), set(a.writes()), set(b.reads()), set(b.writes())
    memory = {"stw", "stb"}
    access = memory | {"ldw", "ldb"}
    return bool(
        aw & (br | bw)
        or ar & bw
        or p.p_out
        and (o.p_in or o.p_out)
        or p.p_in
        and o.p_out
        or "jsrL" in (a.op, b.op)
        or a.op in access
        and b.op in access
        and (a.op in memory or b.op in memory)
    )


def step_late(insts: list[MI]) -> list[MI]:
    """Move q = p + k below the last use of p, so that both can share a register."""
    out = list(insts)
    for step in [i for i in insts if i.op == "addi"]:
        at = out.index(step)
        copy = out[at - 1] if at else step
        if copy.op != "mov" or copy.n != step.n or copy.m < 16:
            continue
        last = at
        for k, i in enumerate(out[at + 1 :], at + 1):
            if step.n in (*i.reads(), *i.writes()) or copy.m in i.writes() or is_branch(i.op):
                break
            if copy.m in i.reads():
                last = k
        out[at - 1 : last + 1] = [*out[at + 1 : last + 1], copy, step]
    return out


def s16(n: int) -> int:
    return n - 65536 if n & 0x8000 else n


def split_edges(f: Func) -> None:
    """Give phi copies on the colder side of a conditional branch their own block."""
    ls = loops(f)
    for b in list(f.blocks):
        if len(b.succs) != 2:
            continue
        p = branch_prob(b, ls)
        k = 0 if p[0] < p[1] else 1
        s = b.succs[k]
        if not s.phis or len(s.preds) == 1 or (p[0] == p[1] and not b.succs[0].phis):
            continue
        e = Block(f"{b.name}.e{k}")
        e.insts = [Inst("br", [], [], e)]
        e.succs = [s]
        b.succs[k] = e
        for q in s.phis:
            q.args[e] = q.args.pop(b)
        f.blocks.insert(f.blocks.index(b) + 1, e)
    recompute_cfg(f)


class Select:
    def __init__(self, f: Func) -> None:
        split_edges(f)
        self.f = f
        self.next = 16
        self.reg: dict[Val, int] = {}
        self.remat: dict[int, MI] = {}
        self.tmp: dict[Phi, int] = {}
        self.loops = loops(f)
        self.freq = block_freq(f, self.loops)
        self.mb = {b: MB(f"{f.name}.{b.name}", self.freq[b]) for b in f.blocks}
        self.slot_size = list(f.slots)
        self.out_words = 0
        self.uses: dict[Val, int] = {}
        for b in f.blocks:
            for x in [v for i in b.insts for v in i.args] + [v for p in b.phis for v in p.args.values()]:
                if isinstance(x, Val):
                    self.uses[x] = self.uses.get(x, 0) + 1
        self.phi_of = {p.out: p for b in f.blocks for p in b.phis}
        self.pool: dict[tuple[Block, Const | Sym | Slot], int] = {}
        self.pre: dict[Block, list[MI]] = {b: [] for b in f.blocks}

    def fresh(self) -> int:
        self.next += 1
        return self.next - 1

    def r(self, v: Val) -> int:
        if v not in self.reg:
            self.reg[v] = self.fresh()
        return self.reg[v]

    def home(self, b: Block) -> Block:
        """The preheader of the outermost loop around b, or b itself."""
        outer = [l for l in self.loops if b in l.body]
        if not outer:
            return b
        l = max(outer, key=lambda x: len(x.body))
        ps = [p for p in l.header.preds if p not in l.body]
        return ps[0] if len(ps) == 1 else b

    def constant(self, v: Const | Sym | Slot, b: Block) -> int:
        h = self.home(b)
        if (h, v) in self.pool:
            return self.pool[h, v]
        r = self.fresh()
        i = self.load_const(r, v)
        if h is b:
            self.emit(i)
        else:
            self.pre[h].append(i)
        self.remat[r] = i
        self.pool[h, v] = r
        return r

    def load_const(self, r: int, v: Const | Sym | Slot) -> MI:
        if isinstance(v, Slot):
            return MI("movL", r, 0, v.off, frame=("lea", v.index))
        if isinstance(v, Sym):
            return MI("movL", r, 0, v)
        return MI("movi", r, 0, s16(v.n)) if -128 <= s16(v.n) < 128 else MI("movL", r, 0, v.n)

    def opd(self, v: Opd) -> int:
        return self.r(v) if isinstance(v, Val) else self.constant(v, self.cur)

    def emit(self, i: MI) -> None:
        self.out.append(i)

    def mov(self, d: int, v: Opd) -> None:
        if isinstance(v, Val):
            self.emit(MI("mov", d, self.r(v)))
        elif isinstance(v, Const) and -128 <= s16(v.n) < 128:
            self.emit(MI("movi", d, 0, s16(v.n)))
        elif self.cur.depth:
            self.emit(MI("mov", d, self.constant(v, self.cur)))
        else:
            self.emit(self.load_const(d, v))

    def compare(self, c: Opd) -> bool:
        """Set T from boolean c; the result says whether T is c or its complement."""
        i = c.defn if isinstance(c, Val) else None
        if i is not None and i.op == "addcarry":
            if self.claim(c):
                return True
            step = i.args[1]
            assert isinstance(step, Const)
            if step.n == 0xFFFF:
                self.emit(MI("ceqi", self.r(i.outs[0]), 0, -1))
                self.sets(c)
                return False
            self.cmp1("cltu", i.outs[0], step)
            self.sets(c)
            return True
        if i is None or i.op != "icmp":
            if not self.claim(c, zero=True):
                self.emit(MI("ceqi", self.opd(c), 0, 0))
                self.sets(c, zero=True)
            return False
        p, a = i.pred, i.args
        wide = len(a) == 4
        if p in ("gtu", "leu", "gts", "les"):
            a = a[2:] + a[:2] if wide else [a[1], a[0]]
            p = {"gtu": "ltu", "leu": "geu", "gts": "lts", "les": "ges"}[p]
        sense = p in ("eq", "ltu", "lts")
        base = {"eq": "ceq", "ne": "ceq", "ltu": "cltu", "geu": "cltu", "lts": "clts", "ges": "clts"}[p]
        if self.claim(c) or base == "ceq" and not wide and a[1] == Const(0) and self.claim(a[0], zero=True):
            return sense
        if wide:
            if base == "ceq":
                parts = [self.difference(a[0], a[2]), self.difference(a[1], a[3])]
                t = self.fresh()
                self.emit(MI("mov", t, parts[0]))
                self.emit(MI("or", t, parts[1]))
            else:
                self.cmp1("cltu", a[0], a[2])
                self.cmp1(base + "c", a[1], a[3])
        else:
            self.cmp1(base, a[0], a[1])
        self.sets(c)
        return sense

    def difference(self, x: Opd, y: Opd) -> int:
        """A register that is zero when x equals y."""
        if y == Const(0):
            return self.opd(x)
        t = self.fresh()
        by = self.opd(y)
        self.mov(t, x)
        self.emit(MI("xor", t, by))
        return t

    def sets(self, c: Opd, zero: bool = False) -> None:
        self.setter[c, zero] = self.out[-1]

    def claim(self, c: Opd, zero: bool = False) -> bool:
        """Make the instruction that computes this condition the last T writer, moving it down when nothing conflicts."""
        w = self.setter.get((c, zero))
        if w is None or w not in self.out:
            return False
        k = self.out.index(w)
        front: list[MI] = []
        back = [w]
        end = max(
            (n + 1 for n in range(k + 1, len(self.out)) if OPS[self.out[n].op].t_out or self.out[n].op == "jsrL"),
            default=k + 1,
        )
        if len(self.out) - k > LONG_RANGE:
            end = len(self.out)
        rest = self.out[end:]
        for q in self.out[k + 1 : end]:
            if any(conflict(x, q) for x in back):
                back.append(q)
            else:
                front.append(q)
        if any(OPS[q.op].t_out or OPS[q.op].t_in or q.op == "jsrL" for q in back[1:]):
            return False
        if end > k + 1 and any(OPS[q.op].t_in for q in rest):
            return False
        if OPS[w.op].t_in and front:
            return False
        if any(OPS[q.op].t_in and not any(OPS[x.op].t_out for x in front[:n]) for n, q in enumerate(front)):
            return False
        if len(back) + len(rest) > LONG_RANGE:
            return False
        self.out[k:] = front + back + rest
        return True

    def cmp1(self, op: str, x: Opd, y: Opd) -> None:
        d = x.defn if isinstance(x, Val) else None
        if (
            op == "ceq"
            and y == Const(0)
            and isinstance(x, Val)
            and d
            and d.op in ("and", "zext8")
            and self.uses[x] == 1
            and x not in self.reg
        ):
            mask = d.args[1] if d.op == "and" else Const(255)
            if isinstance(mask, Const) and mask.n < 256:
                t = self.fresh()
                self.mov(t, d.args[0])
                self.emit(MI("andi", t, 0, mask.n))
                return
            if d.op == "and" and not isinstance(mask, Const):
                self.emit(MI("tst", self.opd(d.args[0]), self.opd(mask)))
                return
        if isinstance(y, Const):
            n = s16(y.n)
            if op == "ceq" and -128 <= n < 128:
                self.emit(MI("ceqi", self.opd(x), 0, n))
                return
            if op == "cltu" and y.n < 128:
                self.emit(MI("cltui", self.opd(x), 0, y.n))
                return
        if not isinstance(y, Val) and not isinstance(y, Slot) and not self.cur.depth:
            self.emit(MI(op + "L", self.opd(x), 0, y.n if isinstance(y, Const) else y))
            return
        self.emit(MI(op, self.opd(x), self.opd(y)))

    def address(self, p: Opd, off: int, size: int) -> tuple[int, int]:
        lim = 32 if size == 2 else 16
        if (
            isinstance(p, Val)
            and p.defn
            and p.defn.op == "add"
            and isinstance(p.defn.args[1], Const)
            and (p.defn.block is self.cur or self.only_address(p))
        ):
            t = off + s16(p.defn.args[1].n)
            if 0 <= t < lim - 2 and t % size == 0 and isinstance(p.defn.args[0], Val):
                return self.r(p.defn.args[0]), t
        if isinstance(p, (Sym, Slot)):
            page = p.off // 16 * 16 if size == 2 else p.off // 8 * 8
            base = Sym(p.name, page) if isinstance(p, Sym) else Slot(p.index, page)
            return self.constant(base, self.cur), p.off - page + off
        return self.opd(p), off

    def two(self, op: str, o: Val, a: Opd, b: Opd) -> None:
        """o = a op b in two-address form."""
        d = self.r(o)
        if op in ("add", "and", "or", "xor") and isinstance(b, Val) and isinstance(a, Val) and self.prefer(b, a, o):
            a, b = b, a
        self.mov(d, a)
        if isinstance(b, Const):
            n = s16(b.n)
            if op == "add" and -128 <= n < 128:
                self.emit(MI("addi", d, 0, n))
                return
            if op == "and" and b.n < 256:
                self.emit(MI("andi", d, 0, b.n))
                return
        if not isinstance(b, (Val, Slot)) and not self.cur.depth:
            self.emit(MI(op + "L", d, 0, b.n if isinstance(b, Const) else b))
            return
        self.emit(MI(op, d, self.opd(b)))

    def prefer(self, b: Val, a: Val, o: Val) -> bool:
        """Whether b is the better operand to overwrite."""

        def score(v: Val) -> int:
            p = self.phi_of.get(v)
            return (
                (4 if p and o in p.args.values() else 0)
                + (2 if self.uses[v] == 1 else 0)
                + (1 if v.defn and v.defn.block is self.cur else 0)
            )

        return score(b) > score(a)

    def run(self) -> MFunc:
        f = self.f
        self.mb[f.blocks[0]]
        body: dict[Block, list[MI]] = {}
        saved = {r: self.fresh() for r in SAVED} if f.name != "main" else {}
        link = self.fresh()
        self.saved = saved
        self.link = link
        for b in f.blocks:
            self.cur = b
            self.out: list[MI] = []
            self.setter: dict[tuple[Opd, bool], MI] = {}
            self.pool = {k: v for k, v in self.pool.items() if k[0] is not b or k[0] is not self.home(b)}
            if b is f.blocks[0]:
                for r, v in saved.items():
                    self.emit(MI("mov", v, r))
                self.emit(MI("mov", link, LR))
                for k, p in enumerate(f.params):
                    if k < ARGS:
                        self.emit(MI("mov", self.r(p), k))
                    else:
                        self.emit(MI("ldw", self.r(p), SP, 0, frame=("arg", k - ARGS)))
            for p in b.phis:
                self.emit(MI("mov", self.r(p.out), self.phi_tmp(p)))
            for i in b.insts[:-1]:
                self.inst(i)
            self.copies(b)
            self.term(b.term)
            body[b] = step_late(self.out)
        for b in f.blocks:
            m = self.mb[b]
            m.succs = [self.mb[s] for s in b.succs]
            m.prob = branch_prob(b, self.loops)
            m.insts = body[b]
            if self.pre[b]:
                k = self.first_free(m)
                m.insts[k:k] = self.pre[b]
        return MFunc(
            f.name, [self.mb[b] for b in f.blocks], self.next, self.remat, self.slot_size, self.out_words, f.variadic
        )

    def first_free(self, m: MB) -> int:
        k = 0
        while k < len(m.insts) and m.insts[k].op == "mov":
            k += 1
        return k

    def phi_tmp(self, p: Phi) -> int:
        if p not in self.tmp:
            self.tmp[p] = self.fresh()
        return self.tmp[p]

    def copies(self, b: Block) -> None:
        for s in b.succs:
            for p in s.phis:
                self.mov(self.phi_tmp(p), p.args[b])

    def term(self, i: Inst) -> None:
        b = self.cur
        match i.op:
            case "cbr":
                s = self.compare(i.args[0])
                self.emit(MI("bt.kt" if s else "bf.kt", target=self.mb[b.succs[0]]))
                self.emit(MI("bra.kt", target=self.mb[b.succs[1]]))
            case "br":
                self.emit(MI("bra.kt", target=self.mb[b.succs[0]]))
            case "ret":
                for k, v in enumerate(i.args):
                    self.mov(k, v)
                for r, v in self.saved.items():
                    self.emit(MI("mov", r, v))
                self.emit(MI("jmpr", self.link, uses=(*range(len(i.args)), *self.saved, SP)))
            case "tail":
                assert i.callee
                for k, v in enumerate(i.args):
                    self.mov(k, v)
                for r, v in self.saved.items():
                    self.emit(MI("mov", r, v))
                self.emit(MI("mov", LR, self.link))
                self.emit(MI("braL", target=i.callee.name, uses=(*range(len(i.args)), *self.saved, LR, SP)))
            case "unreachable":
                self.emit(MI("bra.kt", target=self.mb[b]))
            case _:
                raise NotImplementedError(i.op)

    def inst(self, i: Inst) -> None:
        a = i.args
        o = i.outs[0] if i.outs else None
        match i.op:
            case "addcarry":
                assert o and isinstance(a[1], Const)
                self.mov(self.r(o), a[0])
                self.emit(MI("addis", self.r(o), 0, s16(a[1].n)))
                self.sets(i.outs[1])
            case "add" | "sub" | "and" | "or" | "xor":
                assert o
                if i.op == "add" and self.only_address(o):
                    return
                if i.op == "add" and isinstance(a[1], Val) and self.flag(a[1], a[0], o):
                    return
                if i.op == "and" and self.only_tested(o):
                    return
                self.two(i.op, o, a[0], a[1])
                if i.op in ("and", "or", "xor"):
                    self.sets(o, zero=True)
            case "add2" | "sub2":
                k = i.op[:3]
                lo, hi = i.outs
                x0, x1, y0, y1 = a
                if k == "add" and isinstance(x0, Val) and isinstance(y0, Val) and self.prefer(y0, x0, lo):
                    x0, x1, y0, y1 = y0, y1, x0, x1
                dl, dh = self.fresh(), self.fresh()
                self.mov(dl, x0)
                self.mov(dh, x1)
                near = k == "add" and isinstance(y0, Const) and -128 <= s16(y0.n) < 128
                by = 0 if near else self.opd(y0)
                hy = None if y1 == Const(0) and k == "add" else self.opd(y1)
                self.emit(MI("addis", dl, 0, s16(y0.n)) if near else MI(k + "s", dl, by))
                self.emit(MI("addt", dh) if hy is None else MI(k + "c", dh, hy))
                self.emit(MI("mov", self.r(lo), dl))
                self.emit(MI("mov", self.r(hi), dh))
            case "shr2":
                dl, dh = self.fresh(), self.fresh()
                self.mov(dl, a[0])
                self.mov(dh, a[1])
                top = self.fresh()
                zero = self.fresh()
                self.emit(MI("movL", top, 0, 0x8000))
                self.emit(MI("movi", zero, 0, 0))
                low = self.fresh()
                self.emit(MI("mov", low, dh))
                self.emit(MI("andi", low, 0, 1))
                self.emit(MI("movt", top, zero))
                self.emit(MI("shri", dl, 0, 1))
                self.emit(MI("or", dl, top))
                self.shift_right(dh, 1, i.pred == "ashr")
                self.emit(MI("mov", self.r(i.outs[0]), dl))
                self.emit(MI("mov", self.r(i.outs[1]), dh))
            case "shl" | "lshr" | "ashr":
                assert o
                d = self.r(o)
                if not isinstance(a[1], Const):
                    self.call([a[0], a[1]], f"__{i.op}hi3", 2, [o])
                    return
                k = a[1].n
                self.mov(d, a[0])
                if i.op == "shl" and k <= 2:
                    for _ in range(k):
                        self.emit(MI("add", d, d))
                elif i.op == "shl":
                    x = self.fresh()
                    self.emit(MI("movi" if k < 7 else "movL", x, 0, 1 << k))
                    self.emit(MI("mul", d, x))
                else:
                    self.shift_right(d, k, i.op == "ashr")
            case "mul":
                assert o
                x, y = self.opd(a[0]), self.opd(a[1])
                lo = self.fresh()
                self.emit(MI("mov", lo, x))
                self.emit(MI("mul", lo, y))
                self.emit(MI("mov", self.r(o), lo))
            case "mul32s" | "mul32u":
                if i.op[-1] == "s" and most(a[0]) < 0x8000:
                    a = a[::-1]
                x, y = self.opd(a[0]), self.opd(a[1])
                lo, hi = self.fresh(), self.fresh()
                self.emit(MI("mov", lo, x))
                self.emit(MI("mul", lo, y))
                self.emit(MI("mfhi", hi))
                if i.op[-1] == "s":
                    if most(a[0]) >= 0x8000:
                        self.emit(MI("subx", hi, y))
                    if most(a[1]) >= 0x8000:
                        self.emit(MI("subx", hi, x))
                self.emit(MI("mov", self.r(i.outs[0]), lo))
                self.emit(MI("mov", self.r(i.outs[1]), hi))
            case "zext8":
                assert o
                (
                    None
                    if self.only_tested(o)
                    else (self.mov(self.r(o), a[0]), self.emit(MI("andi", self.r(o), 0, 255)), self.sets(o, zero=True))
                )
            case "sext8" | "swpb":
                assert o
                d = self.r(o)
                self.mov(d, a[0])
                if i.op == "swpb":
                    low = self.fresh()
                    by = self.fresh()
                    self.emit(MI("mov", low, d))
                    self.emit(MI("shri", low, 0, 8))
                    self.emit(MI("movL", by, 0, 256))
                    self.emit(MI("mul", d, by))
                    self.emit(MI("or", d, low))
                    return
                if most(a[0]) >= 256:
                    self.emit(MI("andi", d, 0, 255))
                self.emit(MI("xorL", d, 0, 0x80))
                self.emit(MI("addi", d, 0, -0x80))
            case "icmp":
                assert o
                if self.lazy(o):
                    return
                s = self.compare(o)
                d = self.r(o)
                self.emit(MI("movi", d, 0, 0))
                if s:
                    self.emit(MI("addt", d))
                else:
                    self.emit(MI("subc", d, d))
                    self.emit(MI("addi", d, 0, 1))
            case "select":
                assert o
                c, x, y = a
                d = self.r(o)
                s = self.compare(c)
                if not s:
                    x, y = y, x
                xr = self.opd(x)
                self.mov(d, y)
                self.emit(MI("movt", d, xr))
            case "load" | "vload":
                assert o
                m, off = self.address(a[0], i.offset, 2)
                self.emit(MI("ldw", self.r(o), m, off))
                self.sets(o, zero=True)
            case "load8" | "vload8":
                assert o
                m, off = self.address(a[0], 0, 1)
                self.emit(MI("ldb", self.r(o), m, off))
                self.sets(o, zero=True)
            case "store":
                v = self.opd(a[0])
                m, off = self.address(a[1], i.offset, 2)
                self.emit(MI("stw", v, m, off))
            case "store8":
                v = self.opd(a[0])
                m, off = self.address(a[1], 0, 1)
                self.emit(MI("stb", v, m, off))
            case "vaaddr":
                assert o
                self.emit(MI("movL", self.r(o), 0, 2 * max(0, len(self.f.params) - ARGS), frame=("lea_arg", 0)))
            case "call":
                assert i.callee
                passed = len(a) if i.callee.name else len(a) - 1
                fixed = min(passed if i.callee.fixed is None else i.callee.fixed, ARGS)
                self.call(a, i.callee.name or INDIRECT, fixed, i.outs)
            case _:
                raise NotImplementedError(i.op)

    def shift_right(self, d: int, k: int, signed: bool) -> None:
        if signed and k == 15:
            self.emit(MI("adds", d, d))
            self.emit(MI("subc", d, d))
            return
        if k > 8:
            self.emit(MI("shri", d, 0, 8))
        self.emit(MI("shri", d, 0, k - 8 if k > 8 else k))
        if signed:
            sign = 1 << 15 - k
            self.emit(MI("xorL", d, 0, sign))
            self.emit(MI("addi" if sign <= 128 else "addL", d, 0, -sign if sign <= 128 else 0x10000 - sign))

    def flag(self, c: Val, x: Opd, o: Val) -> bool:
        """x + (0 or 1) becomes an add of T when c is a comparison used only here."""
        if not (c.defn and c.defn.op == "icmp" and self.uses[c] == 1):
            return False
        if not self.lazy_icmp(c):
            return False
        d = self.r(o)
        self.mov(d, x)
        s = self.compare(c)
        if s:
            self.emit(MI("addt", d))
        else:
            self.emit(MI("addi", d, 0, 1))
            t = self.fresh()
            self.emit(MI("movi", t, 0, 0))
            self.emit(MI("addt", t))
            self.emit(MI("sub", d, t))
        return True

    def lazy_icmp(self, v: Val) -> bool:
        return all(
            (
                i.op in ("cbr",)
                or i.op == "select"
                and i.args[0] is v
                and v not in i.args[1:]
                or i.op == "add"
                and i.args[1] is v
                and i.args[0] is not v
                and self.uses[v] == 1
            )
            for b in self.f.blocks
            for i in b.insts
            if v in i.args
        ) and not any(v in p.args.values() for b in self.f.blocks for p in b.phis)

    def lazy(self, v: Val) -> bool:
        return self.lazy_icmp(v)

    def only_tested(self, v: Val) -> bool:
        """The value feeds one comparison with zero, which tests the bits directly."""
        if self.uses[v] != 1 or v in self.reg:
            return False
        d = v.defn
        assert d
        if d.op == "and" and isinstance(d.args[1], Const) and d.args[1].n > 255:
            return False
        for b in self.f.blocks:
            for i in b.insts:
                if v in i.args:
                    return (
                        i.op == "icmp" and i.pred in ("eq", "ne") and i.args == [v, Const(0)] and self.lazy(i.outs[0])
                    )
        return False

    def only_address(self, v: Val) -> bool:
        d = v.defn
        assert d
        if not isinstance(d.args[1], Const) or not isinstance(d.args[0], Val):
            return False
        c = s16(d.args[1].n)
        for b in self.f.blocks:
            if any(v in p.args.values() for p in b.phis):
                return False
            for i in b.insts:
                if v not in i.args:
                    continue
                k = {"load": 0, "vload": 0, "load8": 0, "vload8": 0, "store": 1, "store8": 1}.get(i.op)
                if k is None or i.args[k] is not v or (k == 1 and i.args[0] is v):
                    return False
                size = 1 if i.op[-1] == "8" else 2
                t = c + i.offset
                if not (0 <= t < (30 if size == 2 else 14)) or t % size:
                    return False
        return True

    def call(self, args: list[Opd], name: str, in_regs: int, outs: list[Val]) -> None:
        used = [*range(in_regs), SP]
        if name == INDIRECT:
            self.mov(POINTER, args[0])
            args = args[1:]
            used.append(POINTER)
        for k, v in enumerate(args[in_regs:]):
            self.emit(MI("stw", self.opd(v), SP, frame=("out", k)))
        self.out_words = max(self.out_words, len(args) - in_regs)
        for k, v in enumerate(args[:in_regs]):
            self.mov(k, v)
        self.emit(MI("jsrL", target=name, uses=tuple(used), defs=tuple(CLOBBERED)))
        for k, o in enumerate(outs):
            self.emit(MI("mov", self.r(o), k))


def branch_prob(b: Block, ls: list) -> list[float]:
    if len(b.succs) < 2:
        return [1.0] * len(b.succs)
    if b.succs[0].name.endswith(".carry"):
        return [0.01, 0.99]
    inner = [l for l in ls if b in l.body]
    if inner:
        l = min(inner, key=lambda x: len(x.body))
        stay = [s in l.body for s in b.succs]
        if stay != [True, True] and any(stay):
            return [0.9 if s else 0.1 for s in stay]
    return [0.5, 0.5]


def block_freq(f: Func, ls: list) -> dict[Block, float]:
    """Static estimate by propagation, with each loop header multiplied by ten."""
    freq = {b: 0.0 for b in f.blocks}
    freq[f.blocks[0]] = 1.0
    from ir import rpo

    order = rpo(f)
    index = {b: k for k, b in enumerate(order)}
    head = {l.header: l for l in ls}
    for b in order:
        if b is not order[0]:
            freq[b] = sum(
                freq[p] * branch_prob(p, ls)[k]
                for p in b.preds
                if index[p] < index[b]
                for k, s in enumerate(p.succs)
                if s is b
            )
        if b in head:
            freq[b] *= 10
    return {b: max(x, 1e-6) for b, x in freq.items()}


@dataclass(eq=False)
class MFunc:
    name: str
    blocks: list[MB]
    next: int
    remat: dict[int, MI]
    slots: list[int]
    out_words: int
    variadic: bool
    spills: int = 0
