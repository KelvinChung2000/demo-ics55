from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import IntEnum

IMAGE_BYTES = 65536
DATA_BASE = 0x8000
HALT = 0xFFFC


class Opcode(IntEnum):
    LOAD = 0x03
    OP_IMM = 0x13
    STORE = 0x23
    OP = 0x33
    LUI = 0x37
    BRANCH = 0x63
    JALR = 0x67
    JAL = 0x6F


def r_type(*, f7: int, rs2: int, rs1: int, f3: int, rd: int) -> int:
    return f7 << 25 | rs2 << 20 | rs1 << 15 | f3 << 12 | rd << 7 | Opcode.OP


def i_type(*, opcode: Opcode, imm: int, rs1: int, f3: int, rd: int) -> int:
    return (imm & 0xFFF) << 20 | rs1 << 15 | f3 << 12 | rd << 7 | opcode


def s_type(*, imm: int, rs2: int, rs1: int, f3: int) -> int:
    return (imm >> 5 & 0x7F) << 25 | rs2 << 20 | rs1 << 15 | f3 << 12 | (imm & 31) << 7 | Opcode.STORE


def b_type(*, imm: int, rs2: int, rs1: int, f3: int) -> int:
    fields = (imm >> 12 & 1) << 31 | (imm >> 5 & 0x3F) << 25 | (imm >> 1 & 15) << 8 | (imm >> 11 & 1) << 7
    return fields | rs2 << 20 | rs1 << 15 | f3 << 12 | Opcode.BRANCH


def u_type(*, opcode: Opcode, imm: int, rd: int) -> int:
    return (imm & 0xFFFFF) << 12 | rd << 7 | opcode


def j_type(*, imm: int, rd: int) -> int:
    fields = (imm >> 20 & 1) << 31 | (imm >> 1 & 0x3FF) << 21 | (imm >> 11 & 1) << 20 | (imm >> 12 & 0xFF) << 12
    return fields | rd << 7 | Opcode.JAL


ABSENT_REGISTERS = (3, 4, 5)
BASE_REGISTER = 2
COUNTER_REGISTER = 1
SCRATCH = [r for r in range(16) if r not in (BASE_REGISTER, COUNTER_REGISTER, *ABSENT_REGISTERS)]


@dataclass
class RandomProgram:
    seed: int
    length: int = 400
    words: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)

    def reg(self) -> int:
        return self.rng.choice(SCRATCH[:6] if self.rng.random() < 0.6 else SCRATCH)

    def immediate(self) -> int:
        return self.rng.choice([self.rng.randint(-2048, 2047), self.rng.randint(-4, 4), -2048, 2047])

    def load_constant(self, *, rd: int, value: int) -> None:
        upper = (value + 0x800) >> 12
        self.words.append(u_type(opcode=Opcode.LUI, imm=upper, rd=rd))
        self.words.append(i_type(opcode=Opcode.OP_IMM, imm=value, rs1=rd, f3=0, rd=rd))

    def alu(self) -> None:
        rng = self.rng
        f3 = rng.randrange(8)
        match rng.randrange(8):
            case 0:
                self.words.append(r_type(f7=1, rs2=self.reg(), rs1=self.reg(), f3=0, rd=self.reg()))
            case 1:
                self.words.append(u_type(opcode=Opcode.LUI, imm=rng.getrandbits(20), rd=self.reg()))
            case 2 | 3 | 4:
                f7 = rng.choice([0, 32]) if f3 in (0, 5) else 0
                self.words.append(r_type(f7=f7, rs2=self.reg(), rs1=self.reg(), f3=f3, rd=self.reg()))
            case _:
                imm = self.immediate()
                if f3 in (1, 5):
                    imm = rng.randrange(32) | (rng.choice([0, 0x400]) if f3 == 5 else 0)
                self.words.append(i_type(opcode=Opcode.OP_IMM, imm=imm, rs1=self.reg(), f3=f3, rd=self.reg()))

    def memory(self) -> None:
        rng = self.rng
        size = rng.randrange(3)
        imm = rng.randrange(0, 64) >> size << size
        if rng.random() < 0.5:
            self.words.append(s_type(imm=imm, rs2=self.reg(), rs1=BASE_REGISTER, f3=size))
        else:
            f3 = size | (4 if size < 2 and rng.random() < 0.5 else 0)
            self.words.append(i_type(opcode=Opcode.LOAD, imm=imm, rs1=BASE_REGISTER, f3=f3, rd=self.reg()))

    def simple(self) -> None:
        if self.rng.random() < 0.35:
            self.memory()
        else:
            self.alu()

    def branch_forward(self) -> None:
        skipped = self.rng.randrange(1, 5)
        f3 = self.rng.choice([0, 1, 4, 5, 6, 7])
        self.words.append(b_type(imm=4 * (skipped + 1), rs2=self.reg(), rs1=self.reg(), f3=f3))
        for _ in range(skipped):
            self.simple()

    def loop(self) -> None:
        self.words.append(i_type(opcode=Opcode.OP_IMM, imm=self.rng.randrange(1, 5), rs1=0, f3=0, rd=COUNTER_REGISTER))
        start = len(self.words)
        for _ in range(self.rng.randrange(0, 5)):
            self.simple()
        self.words.append(i_type(opcode=Opcode.OP_IMM, imm=-1, rs1=COUNTER_REGISTER, f3=0, rd=COUNTER_REGISTER))
        for _ in range(self.rng.randrange(0, 2)):
            self.simple()
        self.words.append(b_type(imm=4 * (start - len(self.words)), rs2=0, rs1=COUNTER_REGISTER, f3=1))

    def jump(self) -> None:
        skipped = self.rng.randrange(0, 4)
        if self.rng.random() < 0.5:
            self.words.append(j_type(imm=4 * (skipped + 1), rd=self.reg()))
        else:
            base = self.rng.choice(SCRATCH[1:])
            target = 4 * (len(self.words) + skipped + 2)
            upper = (target + 0x800) >> 12
            self.words.append(u_type(opcode=Opcode.LUI, imm=upper, rd=base))
            self.words.append(i_type(opcode=Opcode.JALR, imm=target, rs1=base, f3=0, rd=self.reg()))
        for _ in range(skipped):
            self.simple()

    def image(self) -> bytes:
        for register in (COUNTER_REGISTER, *SCRATCH[1:]):
            self.load_constant(rd=register, value=self.rng.choice([self.rng.getrandbits(32), self.rng.getrandbits(8), 0]))
        self.load_constant(rd=BASE_REGISTER, value=DATA_BASE)
        while len(self.words) < self.length:
            emit = self.rng.choices([self.simple, self.branch_forward, self.loop, self.jump], [12, 3, 1, 1])[0]
            emit()
        for register in (r for r in range(16) if r not in ABSENT_REGISTERS):
            self.words.append(s_type(imm=128 + 4 * register, rs2=register, rs1=BASE_REGISTER, f3=2))
        self.load_constant(rd=BASE_REGISTER, value=HALT)
        self.words.append(s_type(imm=0, rs2=0, rs1=BASE_REGISTER, f3=0))
        self.words.append(j_type(imm=0, rd=0))
        code = b"".join(word.to_bytes(4, "little") for word in self.words)
        image = bytearray(code.ljust(IMAGE_BYTES, b"\0"))
        image[DATA_BASE : DATA_BASE + 256] = self.rng.randbytes(256)
        return bytes(image)
