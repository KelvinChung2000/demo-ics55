from __future__ import annotations

from program import (
    ABSENT_REGISTERS,
    BASE_REGISTER,
    COUNTER_REGISTER,
    SCRATCH,
    Opcode,
    RandomProgram,
    i_type,
    j_type,
    r_type,
    s_type,
    u_type,
)

ORIGIN = 0x5A7000
DATA_BASE = 0xC58000
EXIT = 0xFFFFE4
AUIPC = 0x17
LINK = COUNTER_REGISTER
INDEXED = 0x0B
POSITION, STEP, SHADES = 1, 2, (6, 7)

type Image = dict[int, bytes]


def upper(*, value: int, rd: int, pc_relative: bool = False) -> int:
    word = u_type(opcode=Opcode.LUI, imm=value, rd=rd)
    return word & ~0x7F | AUIPC if pc_relative else word


def indexed_load(*, f3: int, rs1: int, rs2: int, rd: int) -> int:
    return rs2 << 20 | rs1 << 15 | f3 << 12 | rd << 7 | INDEXED


def texture_load(*, source: int, rd: int, two_axes: bool) -> int:
    return two_axes << 25 | indexed_load(f3=4, rs1=0, rs2=source, rd=rd)


def texel(*, position: int, two_axes: bool) -> int:
    return position >> 25 | (position & 0xFF00 if two_axes else 0)


def assemble(words: list[int]) -> bytes:
    return b"".join(word.to_bytes(4, "little") for word in words)


def wide_image(*, words: list[int], data: bytes, at: int = DATA_BASE) -> Image:
    start = [upper(value=ORIGIN >> 12, rd=8), i_type(opcode=Opcode.JALR, imm=0, rs1=8, f3=0, rd=0)]
    return {0: assemble(start), ORIGIN: assemble(words), at: data}


class WideProgram(RandomProgram):
    def alu(self) -> None:
        if self.rng.random() < 0.1:
            self.words.append(upper(value=self.rng.getrandbits(20), rd=self.reg(), pc_relative=True))
        else:
            super().alu()

    def indexed(self) -> None:
        size = self.rng.randrange(3)
        index = self.rng.choice(SCRATCH[1:])
        self.words.append(
            i_type(opcode=Opcode.OP_IMM, imm=self.rng.randrange(0, 256) >> size << size, rs1=0, f3=0, rd=index)
        )
        operands = self.rng.sample([BASE_REGISTER, index], 2)
        f3 = size | (4 if size < 2 and self.rng.random() < 0.5 else 0)
        self.words.append(indexed_load(f3=f3, rs1=operands[0], rs2=operands[1], rd=self.reg()))

    def texture(self) -> None:
        source = self.rng.choice([register for register in SCRATCH[1:] if register not in SHADES])
        others = [register for register in SCRATCH if register not in (source, *SHADES)]
        two_axes = self.rng.random() < 0.5
        position, step = self.rng.getrandbits(32), self.rng.getrandbits(32)
        self.load_constant(rd=POSITION, value=position)
        self.load_constant(rd=STEP, value=step)
        for register in SHADES:
            self.load_constant(rd=register, value=DATA_BASE)
        for _ in range(self.rng.randrange(1, 5)):
            row = position & 0xFF00 if two_axes else 0
            self.load_constant(rd=source, value=DATA_BASE + self.rng.randrange(128) - row)
            self.words.append(texture_load(source=source, rd=self.rng.choice(others), two_axes=two_axes))
            position = position + step & 0xFFFFFFFF
            for _ in range(self.rng.randrange(3)):
                self.words.append(
                    r_type(
                        f7=self.rng.choice([0, 1]),
                        rs2=self.reg(),
                        rs1=self.reg(),
                        f3=0,
                        rd=self.rng.choice(others),
                    )
                )
                self.words.append(
                    r_type(f7=0, rs2=self.reg(), rs1=self.reg(), f3=self.rng.choice([1, 5]), rd=self.rng.choice(others))
                )
        self.load_constant(rd=BASE_REGISTER, value=DATA_BASE)

    def jump(self) -> None:
        skipped = self.rng.randrange(0, 4)
        link, base = self.rng.choice([0, LINK]), self.rng.choice([LINK, *SCRATCH[1:]])
        match self.rng.randrange(3):
            case 0:
                self.words.append(j_type(imm=4 * (skipped + 1), rd=link))
            case 1:
                self.load_constant(rd=base, value=ORIGIN + 4 * (len(self.words) + skipped + 3) - 16)
                self.words.append(i_type(opcode=Opcode.JALR, imm=16, rs1=base, f3=0, rd=link))
            case _:
                self.words.append(upper(value=0, rd=base, pc_relative=True))
                self.words.append(i_type(opcode=Opcode.JALR, imm=4 * (skipped + 2), rs1=base, f3=0, rd=link))
        for _ in range(skipped):
            self.simple()

    def subroutine(self) -> None:
        body = self.rng.randrange(1, 4)
        self.words.append(j_type(imm=4 * (body + 2), rd=0))
        for _ in range(body):
            self.simple()
        self.words.append(i_type(opcode=Opcode.JALR, imm=0, rs1=LINK, f3=0, rd=0))
        self.words.append(j_type(imm=-4 * (body + 1), rd=LINK))

    def finish(self) -> None:
        self.load_constant(rd=BASE_REGISTER, value=EXIT)
        self.words.append(s_type(imm=0, rs2=0, rs1=BASE_REGISTER, f3=2))
        self.words.append(j_type(imm=0, rd=0))

    def wide_image(self) -> Image:
        for register in (LINK, *SCRATCH[1:]):
            self.load_constant(
                rd=register, value=self.rng.choice([self.rng.getrandbits(32), self.rng.getrandbits(8), 0])
            )
        self.load_constant(rd=BASE_REGISTER, value=DATA_BASE)
        while len(self.words) < self.length:
            self.rng.choices(
                [self.simple, self.branch_forward, self.loop, self.jump, self.subroutine, self.indexed, self.texture],
                [12, 3, 1, 1, 1, 3, 1],
            )[0]()
        for register in (r for r in range(16) if r not in ABSENT_REGISTERS):
            self.words.append(s_type(imm=128 + 4 * register, rs2=register, rs1=BASE_REGISTER, f3=2))
        self.finish()
        return wide_image(words=self.words, data=self.rng.randbytes(256))
