"""The instruction set: one table that the assembler, scheduler and register allocator share.

A 16-bit instruction is byte 0 = {m, n} and byte 1 = {major, k}. Registers r0-r14, sp = r15, link = r14.
T is the one-bit flag, P the state that the last multiplication or shift leaves for mfhi and subx.
A branch ends in kt (slot killed when taken), al (slot always runs) or kn (slot runs only when taken).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

SP, LR = 15, 14


class Fmt(Enum):
    RR = "Rn, Rm"
    LIT = "Rn, #imm16"
    FIX = "Rn "
    JUMP = "Rm"
    I8 = "Rn, #imm8"
    SH = "Rn, #k"
    MEM = "Rn, d(Rm)"
    BR = "disp8"
    BRL = "#abs16"
    NONE = ""


@dataclass(frozen=True)
class Op:
    fmt: Fmt
    major: int
    code: int = 0
    reads_n: bool = True
    writes_n: bool = True
    t_in: bool = False
    t_out: bool = False
    p_in: bool = False
    p_out: bool = False
    extra: int = 0
    signed: bool = False
    scale: int = 1


RR = {
    "mov": 0,
    "and": 1,
    "or": 2,
    "xor": 3,
    "movt": 4,
    "tst": 5,
    "ceq": 7,
    "add": 8,
    "adds": 9,
    "addc": 10,
    "cltu": 12,
    "clts": 13,
    "cltuc": 14,
    "cltsc": 15,
}
SUBTRACT = {"sub": 12, "subs": 13, "subc": 14}
INVERTED = {"cltu", "clts", "cltuc", "cltsc"}


def _rr(name: str) -> dict[str, bool]:
    compare = name in ("tst", "ceq", *INVERTED)
    return {
        "reads_n": name != "mov",
        "writes_n": not compare,
        "t_in": name in ("addc", "subc", "movt", "cltuc", "cltsc"),
        "t_out": compare or name in ("and", "or", "xor", "addc", "subc", "adds", "subs"),
    }


OPS: dict[str, Op] = {}
for _n, _c in RR.items():
    OPS[_n] = Op(Fmt.RR, 0, _c, **_rr(_n))
    OPS[_n + "L"] = Op(Fmt.LIT, 2, _c, **_rr(_n))
for _n, _c in SUBTRACT.items():
    OPS[_n] = Op(Fmt.RR, 1, _c, **_rr(_n))
OPS |= {
    "mul": Op(Fmt.RR, 1, 0, p_out=True, extra=2),
    "mfhi": Op(Fmt.FIX, 1, 8, reads_n=False, p_in=True),
    "jmpr": Op(Fmt.JUMP, 1, 2, writes_n=False),
    "subx": Op(Fmt.RR, 1, 15, p_in=True, p_out=True),
    "addt": Op(Fmt.FIX, 2, 11, t_in=True),
    "stw": Op(Fmt.MEM, 4, writes_n=False, extra=5, scale=2),
    "ldw": Op(Fmt.MEM, 5, reads_n=False, extra=5, scale=2, t_out=True),
    "stb": Op(Fmt.MEM, 6, writes_n=False, extra=4),
    "ldb": Op(Fmt.MEM, 7, reads_n=False, extra=4, t_out=True),
    "addi": Op(Fmt.I8, 9, signed=True),
    "addis": Op(Fmt.I8, 10, t_out=True, signed=True),
    "movi": Op(Fmt.I8, 11, reads_n=False, signed=True),
    "andi": Op(Fmt.I8, 12, t_out=True),
    "ceqi": Op(Fmt.I8, 13, writes_n=False, t_out=True, signed=True),
    "cltui": Op(Fmt.I8, 14, writes_n=False, t_out=True),
    "shri": Op(Fmt.SH, 15, p_out=True, extra=2),
    "nop": Op(Fmt.NONE, 0, 0, reads_n=False, writes_n=False),
}
BRANCH = {"bt.kt": 0, "bt.al": 1, "bt.kn": 2, "bf.kt": 4, "bf.al": 5, "bf.kn": 6, "bra.kt": 8, "bra.al": 9}
FAR = {"btL": 12, "bfL": 13, "braL": 14, "jsrL": 15}
for _n, _c in BRANCH.items():
    OPS[_n] = Op(Fmt.BR, 8, _c, reads_n=False, writes_n=False, t_in=_n[:3] != "bra")
for _n, _c in FAR.items():
    OPS[_n] = Op(Fmt.BRL, 8, _c, reads_n=False, writes_n=False, t_in=_n[:2] in ("bt", "bf"))

LOADS = {"ldw", "ldb"}
STORES = {"stw", "stb"}


def is_branch(op: str) -> bool:
    return OPS[op].major == 8 or op == "jmpr"


def is_bus(op: str) -> bool:
    return op in LOADS or op in STORES or is_branch(op)


def words(op: str) -> int:
    return 2 if OPS[op].fmt in (Fmt.LIT, Fmt.BRL) else 1


def encode(op: str, n: int, m: int, imm: int) -> list[int]:
    """Bytes of one instruction. A branch's imm is its displacement in words from the next instruction."""
    o = OPS[op]
    match o.fmt:
        case Fmt.RR:
            return [m << 4 | n, o.major << 4 | o.code]
        case Fmt.FIX:
            return [n, o.major << 4 | o.code]
        case Fmt.JUMP:
            return [n << 4, o.major << 4 | o.code]
        case Fmt.LIT:
            word = ~imm if op[:-1] in INVERTED else imm
            return [n, o.major << 4 | o.code, word & 255, word >> 8 & 255]
        case Fmt.SH:
            assert 1 <= imm <= 8
            h = 1 << 8 - imm
            return [h & 0xF0 | n, o.major << 4 | h & 15]
        case Fmt.I8:
            assert (-128 <= imm < 128) if o.signed else (0 <= imm < (128 if op == "cltui" else 256)), (op, imm)
            byte = ~imm if op == "cltui" else imm
            return [byte & 0xF0 | n, o.major << 4 | byte & 15]
        case Fmt.MEM:
            assert imm % o.scale == 0 and 0 <= imm // o.scale < 16, (op, imm)
            return [n << 4 | m, o.major << 4 | (imm & 14 | imm >> 4 if o.scale == 2 else imm)]
        case Fmt.BR:
            assert -128 <= imm < 128
            byte = imm << 1 & 0xFE | (imm < 0)
            return [byte & 0xF0 | o.code, o.major << 4 | byte & 15]
        case Fmt.BRL:
            return [o.code, o.major << 4 | 2, imm & 255, imm >> 8 & 255]
        case Fmt.NONE:
            return [0, 0]
