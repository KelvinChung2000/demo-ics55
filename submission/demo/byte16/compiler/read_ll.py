"""Read textual LLVM IR (msp430 data layout, every value named) into the 16-bit SSA of ir.py."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ir import Block, Callee, Const, Data, Func, Inst, Opd, Phi, Slot, Sym, Val, const, recompute_cfg, replace_uses

TOKEN = re.compile(
    r"""\s*(?:(;.*)|(c"(?:[^"])*")|([%@](?:"[^"]*"|[-\w$.]+))|(![-\w.]*)|("[^"]*")|(\.\.\.)|(-?\d+(?!\w))|([A-Za-z_][\w.]*)|(\#\d+)|(.))"""
)


def tokens(line: str) -> list[str]:
    out = [m.group(0).strip() for m in TOKEN.finditer(line) if not m.group(1)]
    return [t.replace('"', "") if t[:1] in "%@" else t for t in out if t]


@dataclass(frozen=True)
class Int:
    bits: int


@dataclass(frozen=True)
class Ptr:
    pass


@dataclass(frozen=True)
class Void:
    pass


@dataclass(frozen=True)
class Arr:
    n: int
    of: Type


@dataclass(frozen=True)
class Struct:
    of: tuple[Type, ...]


Type = Int | Ptr | Void | Arr | Struct


def align_of(t: Type) -> int:
    match t:
        case Int(bits):
            return 1 if bits <= 8 else 2
        case Ptr():
            return 2
        case Arr(_, of):
            return align_of(of)
        case Struct(of):
            return max(map(align_of, of), default=1)
        case _:
            raise TypeError(t)


def size_of(t: Type) -> int:
    match t:
        case Int(bits):
            return (bits + 7) // 8
        case Ptr():
            return 2
        case Arr(n, of):
            return n * size_of(of)
        case Struct(of):
            return field_offset(t, len(of))
        case _:
            raise TypeError(t)


def field_offset(t: Struct, k: int) -> int:
    off = 0
    for i, x in enumerate(t.of):
        a = align_of(x)
        off = (off + a - 1) // a * a
        if i == k:
            return off
        off += size_of(x)
    a = align_of(t)
    return (off + a - 1) // a * a


ATTR = {
    "noundef",
    "nonnull",
    "signext",
    "zeroext",
    "nuw",
    "nsw",
    "exact",
    "disjoint",
    "nneg",
    "inbounds",
    "inrange",
    "tail",
    "notail",
    "musttail",
    "fastcc",
    "ccc",
    "writeonly",
    "readonly",
    "readnone",
    "noalias",
    "nofree",
    "returned",
    "local_unnamed_addr",
    "unnamed_addr",
    "samesign",
    "internal",
    "private",
    "dso_local",
    "global",
    "constant",
    "volatile",
    "immarg",
    "nocapture",
    "nusw",
    "external",
    "writable",
    "dead_on_unwind",
    "dead_on_return",
}
WITH_ARGS = {
    "captures",
    "range",
    "align",
    "dereferenceable",
    "dereferenceable_or_null",
    "initializes",
    "memory",
    "sret",
}


class Cursor:
    def __init__(self, line: str, structs: dict[str, Type]) -> None:
        self.t = tokens(line)
        self.i = 0
        self.structs = structs
        self.flags: set[str] = set()
        self.by_value: Type | None = None

    def peek(self) -> str:
        return self.t[self.i] if self.i < len(self.t) else ""

    def next(self) -> str:
        self.i += 1
        return self.t[self.i - 1]

    def expect(self, s: str) -> None:
        got = self.next()
        assert got == s, (got, s, " ".join(self.t))

    def accept(self, s: str) -> bool:
        if self.peek() == s:
            self.i += 1
            return True
        return False

    def attrs(self) -> None:
        while True:
            p = self.peek()
            if p in ATTR:
                self.flags.add(self.next())
            elif p == "byval":
                self.next()
                self.expect("(")
                self.by_value = self.type()
                self.expect(")")
            elif p in WITH_ARGS:
                self.next()
                if self.accept("("):
                    depth = 1
                    while depth:
                        depth += {"(": 1, ")": -1}.get(self.next(), 0)
                else:
                    self.next()
            else:
                return

    def type(self) -> Type:
        self.attrs()
        t = self.next()
        if t == "ptr":
            return Ptr()
        if t == "void":
            return Void()
        if t[0] == "i" and t[1:].isdigit():
            return Int(int(t[1:]))
        if t[0] == "%":
            return self.structs[t]
        if t == "[":
            n = int(self.next())
            self.expect("x")
            of = self.type()
            self.expect("]")
            return Arr(n, of)
        if t == "{":
            of = [self.type()]
            while self.accept(","):
                of.append(self.type())
            self.expect("}")
            return Struct(tuple(of))
        raise SyntaxError(f"type {t!r} in {' '.join(self.t)}")


class Structs(dict[str, Type]):
    """Named struct types, resolved when first used because they may refer forwards."""

    def __init__(self) -> None:
        super().__init__()
        self.text: dict[str, str] = {}

    def __missing__(self, name: str) -> Type:
        self[name] = Cursor(self.text[name], self).type()
        return self[name]


PRED = {
    "eq": "eq",
    "ne": "ne",
    "ult": "ltu",
    "ule": "leu",
    "ugt": "gtu",
    "uge": "geu",
    "slt": "lts",
    "sle": "les",
    "sgt": "gts",
    "sge": "ges",
}
Pair = tuple[Opd, ...]


class Reader:
    def __init__(self, text: str) -> None:
        self.structs = Structs()
        self.data: list[Data] = []
        self.funcs: list[Func] = []
        self.lines = text.split("\n")
        for l in self.lines:
            if m := re.match(r"(%\S+) = type (.*)", l):
                self.structs.text[m[1].replace('"', "")] = m[2]
        i = 0
        while i < len(self.lines):
            l = self.lines[i]
            if l.startswith("@"):
                self.global_(l)
            if l.startswith("define"):
                j = i
                while self.lines[j] != "}":
                    j += 1
                self.funcs.append(FuncReader(self.lines[i:j], self.structs).f)
                i = j
            i += 1

    def global_(self, line: str) -> None:
        c = Cursor(line, self.structs)
        name = c.next()[1:]
        c.expect("=")
        c.attrs()
        t = c.type()
        d = Data(name, align_of(t), bytearray(size_of(t)), {}, False)
        self.init(c, t, d, 0)
        d.bss = not any(d.data) and not d.relocs
        self.data.append(d)

    def init(self, c: Cursor, t: Type, d: Data, at: int) -> None:
        c.attrs()
        k = c.peek()
        if k in ("zeroinitializer", "undef", "poison", "null"):
            c.next()
            return
        match t:
            case Int():
                n = {"true": 1, "false": 0}.get(k)
                n = int(k) if n is None else n
                c.next()
                d.data[at : at + size_of(t)] = (n & (1 << 8 * size_of(t)) - 1).to_bytes(size_of(t), "little")
            case Ptr():
                v = operand(c, Ptr(), {})
                assert isinstance(v[0], Sym)
                d.relocs[at] = v[0]
            case Arr(n, of):
                if k.startswith('c"'):
                    raw = c.next()[2:-1]
                    b = re.sub(
                        rb"\\(\\|[0-9A-Fa-f]{2})",
                        lambda m: b"\\" if m[1] == b"\\" else bytes([int(m[1], 16)]),
                        raw.encode("latin1"),
                    )
                    assert len(b) == n
                    d.data[at : at + n] = b
                    return
                c.expect("[")
                for j in range(n):
                    if j:
                        c.expect(",")
                    self.init(c, c.type(), d, at + j * size_of(of))
                c.expect("]")
            case Struct(of):
                c.expect("{")
                for j in range(len(of)):
                    if j:
                        c.expect(",")
                    self.init(c, c.type(), d, at + field_offset(t, j))
                c.expect("}")


def operand(c: Cursor, t: Type, env: dict[str, Pair]) -> Pair:
    c.attrs()
    k = c.next()
    limbs = 2 if t == Int(32) else 1
    if isinstance(t, Int):
        assert t.bits <= 16 or t.bits == 32, t
    if k[0] == "%":
        return env[k]
    if k[0] == "@":
        return (Sym(k[1:]),)
    if k in ("null", "undef", "poison", "zeroinitializer", "false"):
        return (const(0),) * limbs
    if k == "true":
        return (const(1),)
    if k == "getelementptr":
        c.attrs()
        c.expect("(")
        ty = c.type()
        c.expect(",")
        base = operand(c, c.type(), env)[0]
        off = 0
        first = True
        while c.accept(","):
            it = c.type()
            v = operand(c, it, env)[0]
            assert isinstance(v, Const)
            n = v.n - 65536 if v.n > 32767 else v.n
            if first:
                off += n * size_of(ty)
                first = False
            elif isinstance(ty, Struct):
                off += field_offset(ty, n)
                ty = ty.of[n]
            else:
                assert isinstance(ty, Arr)
                ty = ty.of
                off += n * size_of(ty)
        c.expect(")")
        assert isinstance(base, Sym)
        return (Sym(base.name, (base.off + off) & 0xFFFF),)
    if k == "inttoptr":
        c.expect("(")
        v = operand(c, c.type(), env)
        c.expect("to")
        c.type()
        c.expect(")")
        return v
    n = int(k)
    if limbs == 2:
        return (const(n), const(n >> 16))
    assert isinstance(t, Int)
    return (const(n & (1 << t.bits) - 1),)


class FuncReader:
    def __init__(self, lines: list[str], structs: dict[str, Type]) -> None:
        self.structs = structs
        self.env: dict[str, Pair] = {}
        c = Cursor(lines[0], structs)
        c.expect("define")
        self.ret = c.type()
        name = c.next()[1:]
        c.expect("(")
        params: list[Val] = []
        variadic = False
        while not c.accept(")"):
            c.accept(",")
            if c.accept("..."):
                variadic = True
                continue
            t = c.type()
            c.attrs()
            vs = tuple(Val() for _ in range(2 if t == Int(32) else 1))
            assert isinstance(t, Ptr) or t in (Int(1), Int(8), Int(16), Int(32)), t
            parameter = c.next()
            assert parameter[0] == "%", f"unknown attribute {parameter} of {name}"
            self.env[parameter] = vs
            params += vs
        self.f = Func(name, params, [], [], variadic)
        self.blocks: dict[str, Block] = {}
        self.exit_of: dict[str, Block] = {}
        body: list[tuple[str, list[str]]] = []
        label = "%entry"
        for l in lines[1:]:
            if m := re.match(r'("?[-\w$.]+"?):', l):
                label = "%" + m[1].replace('"', "")
            elif l.strip():
                if not body or body[-1][0] != label:
                    body.append((label, []))
                body[-1][1].append(l)
        joined: list[tuple[str, list[str]]] = []
        for name_, ls in body:
            out: list[str] = []
            open_ = False
            for l in ls:
                if open_:
                    out[-1] += " " + l
                else:
                    out.append(l)
                if re.match(r"\s*switch", l):
                    open_ = True
                if open_ and "]" in l:
                    open_ = False
            joined.append((name_, out))
        self.pending: list[tuple[Block, str, Pair, list[tuple[Cursor, Type, str]]]] = []
        self.alias: list[tuple[Pair, Pair]] = []
        self.edges: dict[tuple[str, Block], list[Block]] = {}
        for n, ls in joined:
            for l in ls:
                c = Cursor(l, structs)
                if c.peek()[0] == "%" and c.t[1] == "=":
                    self.predeclare(c)
        for n, _ in joined:
            self.blocks[n] = Block(n[1:])
        for n, ls in joined:
            self.cur = self.blocks[n]
            self.f.blocks.append(self.cur)
            self.label = n
            for l in ls:
                self.inst(l)
            self.exit_of.setdefault(n, self.cur)
        for blk, n, outs, inc in self.pending:
            for k, o in enumerate(outs):
                args: dict[Block, Opd] = {}
                for c, t, src in inc:
                    save = c.i
                    v = operand(c, t, self.env)
                    c.i = save
                    for b in self.edges.get((src, blk), [self.exit_of[src]]):
                        args[b] = v[k]
                assert isinstance(o, Val)
                blk.phis.append(Phi(o, args))
        table: dict[Val, Opd] = {}
        for placeholders, real in self.alias:
            for v, r in zip(placeholders, real):
                assert isinstance(v, Val)
                table[v] = r
        replace_uses(self.f, table)
        recompute_cfg(self.f)

    def predeclare(self, c: Cursor) -> None:
        """Every name gets fresh values first, because a phi may refer forwards."""
        name = c.next()
        c.next()
        wide = self.width(c)
        self.env[name] = tuple(Val() for _ in range(wide))

    def width(self, c: Cursor) -> int:
        save = c.i
        c.attrs()
        op = c.next()
        c.attrs()
        if op in ("icmp", "getelementptr", "alloca", "ptrtoint", "inttoptr"):
            w = 1
        elif op in ("trunc", "zext", "sext", "freeze"):
            t = c.type()
            operand_skip(c)
            if op != "freeze":
                c.expect("to")
                t = c.type()
            w = 2 if t == Int(32) else 1
        elif op == "select" or op == "va_arg":
            c.type()
            operand_skip(c)
            c.expect(",")
            w = 2 if c.type() == Int(32) else 1
        else:
            w = 2 if c.type() == Int(32) else 1
        c.i = save
        return w

    def emit(
        self,
        op: str,
        args: list[Opd],
        *,
        n: int = 1,
        pred: str = "",
        offset: int = 0,
        element: int = 0,
        callee: Callee | None = None,
    ) -> list[Val]:
        outs = [Val() for _ in range(n)]
        i = Inst(op, args, outs, self.cur, pred=pred, offset=offset, element=element, callee=callee)
        for o in i.outs:
            o.defn = i
        self.cur.insts.append(i)
        return i.outs

    def e1(self, op: str, a: Opd, b: Opd, *, element: int = 0) -> Opd:
        r = fold(op, a, b)
        return r if r is not None else self.emit(op, [a, b], element=element)[0]

    def ext(self, v: Opd, t: Type, signed: bool) -> Opd:
        assert isinstance(t, Int)
        if t.bits == 1:
            return self.e1("sub", const(0), v) if signed else v
        if t.bits >= 16:
            return v
        if isinstance(v, Const):
            return const((v.n & (1 << t.bits) - 1) - (1 << t.bits if signed and v.n >> t.bits - 1 & 1 else 0))
        if t.bits != 8:
            if not signed:
                return self.e1("and", v, const((1 << t.bits) - 1))
            return self.e1("ashr", self.e1("shl", v, const(16 - t.bits)), const(16 - t.bits))
        return self.emit("sext8" if signed else "zext8", [v])[0]

    def sign(self, v: Opd) -> Opd:
        return const(-(v.n >> 15)) if isinstance(v, Const) else self.emit("ashr", [v, const(15)])[0]

    @staticmethod
    def is_sext(p: Pair) -> bool:
        lo, hi = p
        if isinstance(lo, Const) and isinstance(hi, Const):
            return hi.n == (0xFFFF if lo.n & 0x8000 else 0)
        if isinstance(hi, Val) and hi.defn and hi.defn.op == "ashr" and hi.defn.args == [lo, Const(15)]:
            return True
        return hi == Const(0) and isinstance(lo, Val) and lo in NNEG

    def inst(self, line: str) -> None:
        c = Cursor(line, self.structs)
        name = None
        if c.t[1:2] == ["="]:
            name = c.next()
            c.next()
        c.attrs()
        op = c.next()
        c.attrs()

        def rand(t: Type) -> Pair:
            return operand(c, t, self.env)

        def bind(*v: Opd) -> None:
            assert name
            assert len(v) == len(self.env[name]), line
            self.alias.append((self.env[name], v))
            self.env[name] = v

        match op:
            case "add" | "sub" | "and" | "or" | "xor":
                t = c.type()
                a = rand(t)
                c.expect(",")
                b = rand(t)
                if t == Int(32):
                    if op in ("add", "sub"):
                        if b == (Const(0), Const(0)):
                            bind(*a)
                        else:
                            bind(*self.emit(op + "2", [a[0], a[1], b[0], b[1]], n=2))
                    else:
                        bind(self.e1(op, a[0], b[0]), self.e1(op, a[1], b[1]))
                else:
                    if t == Int(1) and op in ("add", "sub"):
                        op = "xor"
                    if t == Int(8) and op == "add" and isinstance(b[0], Const):
                        b = (self.ext(b[0], t, True),)
                    bind(self.e1(op, a[0], b[0]))
            case "mul":
                t = c.type()
                a = rand(t)
                c.expect(",")
                b = rand(t)
                if t != Int(32):
                    bind(self.e1("mul", a[0], b[0]))
                    return
                if self.is_sext(a) and self.is_sext(b):
                    bind(*self.emit("mul32s", [a[0], b[0]], n=2))
                    return
                lo, hi = self.emit("mul32u", [a[0], b[0]], n=2)
                high: Opd = hi
                for x, y in ((a[1], b[0]), (b[1], a[0])):
                    if x != Const(0):
                        high = self.e1("add", high, self.e1("mul", y, x))
                bind(lo, high)
            case "udiv" | "urem" | "sdiv" | "srem":
                t = c.type()
                a = rand(t)
                c.expect(",")
                b = rand(t)
                s = op[0] == "s"
                assert isinstance(t, Int)
                if t.bits < 32:
                    if t.bits < 16:
                        a = (self.ext(a[0], t, s),)
                        b = (self.ext(b[0], t, s),)
                    bind(*self.emit("call", [a[0], b[0]], callee=Callee(f"__{op}hi3")))
                else:
                    bind(*self.emit("call", [*a, *b], n=2, callee=Callee(f"__{op}si3")))
            case "shl" | "lshr" | "ashr":
                t = c.type()
                a = rand(t)
                c.expect(",")
                b = rand(t)
                if t == Int(32):
                    bind(*self.shift32(op, a, b))
                    return
                x = a[0]
                if op != "shl":
                    x = self.ext(x, t, op == "ashr")
                bind(self.e1(op, x, b[0]))
            case "icmp":
                c.attrs()
                p = c.next()
                t = c.type()
                a = rand(t)
                c.expect(",")
                b = rand(t)
                bind(self.icmp(PRED[p], t, a, b))
            case "select":
                c.type()
                cond = rand(Int(1))[0]
                c.expect(",")
                t = c.type()
                a = rand(t)
                c.expect(",")
                c.type()
                b = rand(t)
                bind(*(self.select(cond, x, y) for x, y in zip(a, b)))
            case "zext" | "sext" | "trunc":
                nneg = "nneg" in c.flags
                t = c.type()
                a = rand(t)
                c.expect("to")
                u = c.type()
                assert isinstance(t, Int) and isinstance(u, Int)
                if op == "trunc":
                    bind(self.e1("and", a[0], const(1)) if u.bits == 1 else a[0]) if u != Int(32) else bind(*a)
                    return
                lo = self.ext(a[0], t, op == "sext")
                if nneg and isinstance(lo, Val):
                    NNEG.add(lo)
                if u.bits == 32:
                    bind(lo, self.sign(lo) if op == "sext" else const(0))
                else:
                    bind(lo)
            case "freeze":
                t = c.type()
                bind(*rand(t))
            case "ptrtoint" | "inttoptr":
                t = c.type()
                a = rand(t)
                c.expect("to")
                u = c.type()
                if u == Int(32):
                    bind(a[0], const(0))
                else:
                    bind(a[0])
            case "alloca":
                t = c.type()
                n = 1
                if c.accept(",") and c.peek() != "align":
                    n_ = operand(c, c.type(), self.env)[0]
                    assert isinstance(n_, Const)
                    n = n_.n
                self.f.slots.append((size_of(t) * n + 1) & ~1)
                bind(Slot(len(self.f.slots) - 1))
            case "getelementptr":
                bind(self.gep(c))
            case "load":
                vol = "volatile" in c.flags
                t = c.type()
                c.expect(",")
                c.type()
                p = rand(Ptr())[0]
                pre = "v" if vol else ""
                if t in (Int(8), Int(1)):
                    v = self.emit(pre + "load8", [p])[0]
                    v.zext8 = True
                    bind(v)
                elif isinstance(t, Int) and t.bits < 16:
                    raise NotImplementedError(line)
                elif t == Int(32):
                    bind(*self.emit(pre + "load", [p]), *self.emit(pre + "load", [p], offset=2))
                else:
                    bind(*self.emit(pre + "load", [p]))
            case "store":
                t = c.type()
                v = rand(t)
                c.expect(",")
                c.type()
                p = rand(Ptr())[0]
                if t in (Int(8), Int(1)):
                    self.emit("store8", [v[0], p], n=0)
                elif isinstance(t, Int) and t.bits < 16:
                    raise NotImplementedError(line)
                else:
                    for k, x in enumerate(v):
                        self.emit("store", [x, p], n=0, offset=2 * k)
            case "phi":
                t = c.type()
                inc: list[tuple[Cursor, Type, str]] = []
                assert name
                while True:
                    c.expect("[")
                    sub = Cursor("", self.structs)
                    sub.t = c.t
                    sub.i = c.i
                    operand_skip(c)
                    c.expect(",")
                    src = c.next()
                    c.expect("]")
                    inc.append((sub, t, src))
                    if not c.accept(","):
                        break
                self.pending.append((self.cur, name, self.env[name], inc))
            case "br":
                if c.accept("label"):
                    self.cur.succs = [self.blocks[c.next()]]
                    self.emit("br", [], n=0)
                else:
                    c.type()
                    v = rand(Int(1))[0]
                    c.expect(",")
                    c.expect("label")
                    a1 = c.next()
                    c.expect(",")
                    c.expect("label")
                    b1 = c.next()
                    self.cond_br(v, self.blocks[a1], self.blocks[b1])
            case "switch":
                self.switch(c)
            case "ret":
                t = c.type()
                v = () if t == Void() else rand(t)
                if isinstance(t, Int) and t.bits == 8 and self.ret == Int(8):
                    v = (v[0],)
                self.emit("ret", list(v), n=0)
            case "unreachable":
                self.emit("unreachable", [], n=0)
            case "call":
                self.call(c, name, bind)
            case "va_arg":
                c.type()
                p = rand(Ptr())[0]
                c.expect(",")
                t = c.type()
                at = self.emit("load", [p])[0]
                n = 2 if t == Int(32) else 1
                vs = [self.emit("load", [at], offset=2 * k)[0] for k in range(n)]
                self.emit("store", [self.e1("add", at, const(2 * n)), p], n=0)
                bind(*vs)
            case _:
                raise NotImplementedError(line)

    def cond_br(self, v: Opd, yes: Block, no: Block) -> None:
        if isinstance(v, Const):
            self.cur.succs = [yes if v.n else no]
            self.emit("br", [], n=0)
        else:
            self.cur.succs = [yes, no]
            self.emit("cbr", [v], n=0)

    def select(self, cond: Opd, a: Opd, b: Opd) -> Opd:
        if isinstance(cond, Const):
            return a if cond.n else b
        return a if a == b else self.emit("select", [cond, a, b])[0]

    def arithmetic(self, op: str, a: Pair, b: Pair) -> Pair:
        return tuple(self.emit(f"{op}2", [*a, *b], n=2)) if len(a) == 2 else (self.e1(op, a[0], b[0]),)

    def icmp(self, p: str, t: Type, a: Pair, b: Pair) -> Opd:
        if t == Int(32):
            if self.is_sext(a) and self.is_sext(b):
                a, b = a[:1], b[:1]
            elif a[1] == b[1] == Const(0):
                a, b = a[:1], b[:1]
                p = p.replace("s", "u")
        elif isinstance(t, Int) and t.bits < 16 and t.bits > 1:
            a = (self.ext(a[0], t, p[-1] == "s"),)
            b = (self.ext(b[0], t, p[-1] == "s"),)
        v = self.emit("icmp", [*a, *b], pred=p)[0]
        v.boolean = True
        return v

    def shift32(self, op: str, a: Pair, b: Pair) -> Pair:
        if not isinstance(b[0], Const):
            return tuple(self.emit("call", [*a, b[0]], n=2, callee=Callee(f"__{op}si3")))
        k = b[0].n
        fill = self.sign(a[1]) if op == "ashr" else const(0)
        if k == 0:
            return a
        if op == "shl":
            if k >= 16:
                return (const(0), self.e1("shl", a[0], const(k - 16)))
            if k == 1:
                return tuple(self.emit("add2", [a[0], a[1], a[0], a[1]], n=2))
            return (
                self.e1("shl", a[0], const(k)),
                self.e1("or", self.e1("shl", a[1], const(k)), self.e1("lshr", a[0], const(16 - k))),
            )
        if k >= 16:
            return (self.e1(op, a[1], const(k - 16)), fill)
        if k == 1:
            return tuple(self.emit("shr2", list(a), n=2, pred=op))
        return (
            self.e1("or", self.e1("lshr", a[0], const(k)), self.e1("shl", a[1], const(16 - k))),
            self.e1(op, a[1], const(k)),
        )

    def gep(self, c: Cursor) -> Opd:
        c.attrs()
        inb = "inbounds" in c.flags
        ty = c.type()
        c.expect(",")
        c.type()
        base = operand(c, Ptr(), self.env)[0]
        off = 0
        first = True
        scaled: list[tuple[Opd, int]] = []
        while c.accept(","):
            it = c.type()
            v = operand(c, it, self.env)[0]
            if first:
                size = size_of(ty)
                first = False
            elif isinstance(ty, Struct):
                assert isinstance(v, Const)
                off += field_offset(ty, v.n)
                ty = ty.of[v.n]
                continue
            else:
                assert isinstance(ty, Arr)
                ty = ty.of
                size = size_of(ty)
            if isinstance(v, Const):
                off += (v.n - 65536 if v.n > 32767 else v.n) * size
            else:
                scaled.append((v, size))
        for v, size in scaled:
            base = self.e1("add", base, self.e1("mul", v, const(size)), element=size if inb else 0)
        return self.e1("add", base, const(off))

    def switch(self, c: Cursor) -> None:
        t = c.type()
        v = operand(c, t, self.env)[0]
        assert isinstance(t, Int) and t.bits <= 16
        c.expect(",")
        c.expect("label")
        default = self.blocks[c.next()]
        c.expect("[")
        if t.bits < 16:
            v = self.ext(v, t, False)
        cases: list[tuple[int, Block]] = []
        while not c.accept("]"):
            c.type()
            n = operand(c, t, self.env)[0]
            c.expect(",")
            c.expect("label")
            assert isinstance(n, Const)
            cases.append((n.n, self.blocks[c.next()]))
        src = self.label

        def edge(to: Block) -> None:
            self.edges.setdefault((src, to), [])
            self.edges[src, to].append(self.cur)

        def chain(cs: list[tuple[int, Block]]) -> None:
            if not cs:
                self.cur.succs = [default]
                self.emit("br", [], n=0)
                edge(default)
                return
            for i, (n, to) in enumerate(cs):
                q = self.emit("icmp", [v, const(n)], pred="eq")[0]
                q.boolean = True
                edge(to)
                last = i == len(cs) - 1
                nxt = default if last else self.fresh(f"{self.cur.name}.sw")
                self.cur.succs = [to, nxt]
                self.emit("cbr", [q], n=0)
                if last:
                    edge(default)
                else:
                    self.cur = nxt
                    self.f.blocks.append(nxt)

        chain(cases)

    def fresh(self, name: str) -> Block:
        return Block(name)

    def private_copy(self, source: Opd, size: int) -> Slot:
        self.f.slots.append((size + 1) & ~1)
        copy = Slot(len(self.f.slots) - 1)
        self.emit("call", [copy, source, const(size)], n=0, callee=Callee("memcpy"))
        return copy

    def call(self, c: Cursor, name: str | None, bind) -> None:
        t = c.type()
        named: list[Type] | None = None
        if c.accept("("):
            named = []
            while not c.accept("..."):
                named.append(c.type())
                c.expect(",")
            c.expect(")")
        callee = c.next()
        c.expect("(")
        args: list[Pair] = []
        types: list[Type] = []
        while not c.accept(")"):
            c.accept(",")
            at = c.type()
            types.append(at)
            args.append(operand(c, at, self.env))
            if c.by_value is not None:
                args[-1] = (self.private_copy(args[-1][0], size_of(c.by_value)),)
                c.by_value = None
        if callee[0] == "%":
            args.insert(0, self.env[callee])
            types.insert(0, Ptr())
            callee = "@"
        fn = callee[1:]
        a = args
        if fn.startswith("llvm."):
            kind = fn.split(".")[1]
            if kind in ("lifetime", "assume", "va_end", "experimental"):
                return
            if kind == "va_start":
                self.emit("store", [self.emit("vaaddr", [])[0], a[0][0]], n=0)
                return
            if kind in ("umax", "umin", "smax", "smin"):
                p = {"umax": "ugt", "umin": "ult", "smax": "sgt", "smin": "slt"}[kind]
                q = self.icmp(PRED[p], t, a[0], a[1])
                bind(*(self.select(q, x, y) for x, y in zip(a[0], a[1])))
                return
            if kind == "abs":
                q = self.icmp("lts", t, a[0], (const(0),) * len(a[0]))
                neg = self.arithmetic("sub", (const(0),) * len(a[0]), a[0])
                bind(*(self.select(q, x, y) for x, y in zip(neg, a[0])))
                return
            if kind in ("usub", "uadd") and fn.split(".")[2] == "sat":
                raw = self.arithmetic(kind[1:], a[0], a[1])
                limit = const(0 if kind == "usub" else 0xFFFF)
                clamped = self.icmp("ltu", t, a[0], a[1]) if kind == "usub" else self.icmp("ltu", t, raw, a[0])
                bind(*(self.select(clamped, limit, x) for x in raw))
                return
            if kind in ("ucmp", "scmp"):
                sense = kind[0]
                above = self.icmp(f"gt{sense}", types[0], a[0], a[1])
                below = self.icmp(f"lt{sense}", types[0], a[0], a[1])
                low = self.e1("sub", above, below)
                bind(low, self.sign(low)) if t == Int(32) else bind(low)
                return
            if kind == "bswap" and t == Int(32):
                bind(*(self.emit("swpb", [x])[0] for x in reversed(a[0])))
                return
            if kind in ("fshl", "fshr"):
                k = a[2][0]
                assert isinstance(k, Const) and isinstance(t, Int)
                n = k.n % t.bits
                left = n if kind == "fshl" else t.bits - n
                if t.bits == 32:
                    x = self.shift32("shl", a[0], (const(left),))
                    y = self.shift32("lshr", a[1], (const(32 - left),))
                    bind(*(self.e1("or", p_, q_) for p_, q_ in zip(x, y)))
                else:
                    bind(
                        self.e1(
                            "or",
                            self.e1("shl", a[0][0], const(left)),
                            self.e1("lshr", self.ext(a[1][0], t, False), const(t.bits - left)),
                        )
                    )
                return
            if kind == "bitreverse" and t == Int(1):
                bind(a[0][0])
                return
            if kind == "bswap" and t == Int(16):
                bind(self.emit("swpb", [a[0][0]])[0])
                return
            if kind in ("memcpy", "memset", "memmove"):
                self.emit("call", [x[0] for x in a[:3]], n=0, callee=Callee(kind))
                return
            raise NotImplementedError(fn)
        flat = [x for p_ in a for x in p_]
        fixed = None if named is None else sum(2 if t_ == Int(32) else 1 for t_ in named)
        n = 0 if t == Void() else 2 if t == Int(32) else 1
        out = self.emit("call", flat, n=n, callee=Callee(fn, fixed))
        if name:
            bind(*out)


def operand_skip(c: Cursor) -> None:
    c.attrs()
    k = c.next()
    if k in ("getelementptr", "inttoptr"):
        while c.peek() != "(":
            c.next()
        depth = 0
        while True:
            depth += {"(": 1, ")": -1}.get(c.next(), 0)
            if not depth:
                return


NNEG: set[Val] = set()


def s16(n: int) -> int:
    return n - 65536 if n & 0x8000 else n


FOLD: dict[str, Callable[[int, int], int]] = {
    "add": lambda x, y: x + y,
    "sub": lambda x, y: x - y,
    "and": lambda x, y: x & y,
    "or": lambda x, y: x | y,
    "xor": lambda x, y: x ^ y,
    "mul": lambda x, y: x * y,
    "shl": lambda x, y: x << y,
    "lshr": lambda x, y: x >> y,
    "ashr": lambda x, y: s16(x) >> min(y, 15),
}


def fold(op: str, a: Opd, b: Opd) -> Opd | None:
    if isinstance(a, Const) and isinstance(b, Const):
        return const(FOLD[op](a.n, b.n))
    if op == "add" and isinstance(a, Const):
        a, b = b, a
    if op == "add" and isinstance(b, Const) and isinstance(a, Sym):
        return Sym(a.name, (a.off + b.n) & 0xFFFF)
    if op == "add" and isinstance(b, Const) and isinstance(a, Slot):
        return Slot(a.index, (a.off + b.n) & 0xFFFF)
    if b == Const(0):
        return const(0) if op in ("and", "mul") else a
    if a == Const(0) and op in ("or", "xor"):
        return b
    if a == Const(0) and op in ("and", "mul", "shl", "lshr", "ashr"):
        return a
    if b == Const(1) and op == "mul":
        return a
    if a == Const(1) and op == "mul":
        return b
    if b == Const(0xFFFF) and op == "and":
        return a
    return None
