from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from program import DATA_BASE, HALT, IMAGE_BYTES, Opcode, RandomProgram, b_type, i_type, j_type, r_type, s_type, u_type
from route import Fasm, Netlist, mismatches

ROOT = Path(__file__).parent.parent
BUILD = ROOT / "build"
SUBMISSION = ROOT.parent.parent
PIPS = SUBMISSION / "test/model/fabulous/pips.txt.gz"
WORD = 0xFFFFFFFF
BASE, LEFT, RIGHT, RESULT = 2, 8, 9, 10


def run(*command: str | Path) -> str:
    result = subprocess.run([str(part) for part in command], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, (result.stdout + result.stderr)[-3000:]
    return result.stdout + result.stderr


def trace(name: Path) -> list[tuple[int, int]]:
    return [(int(address, 16), int(data, 16)) for address, data in (line.split() for line in name.read_text().splitlines())]


def write_image(image: bytes, stem: Path) -> tuple[Path, Path]:
    binary, text = stem.with_suffix(".bin"), stem.with_suffix(".hex")
    binary.write_bytes(image)
    text.write_text("".join(f"{byte:02x}\n" for byte in image))
    return binary, text


def rtl_trace(image: bytes, folder: Path) -> list[tuple[int, int]]:
    binary, _ = write_image(image, folder / "program")
    run(BUILD / "lockstep/lockstep", binary, 200000, folder / "rtl.txt")
    return trace(folder / "rtl.txt")


def signed(value: int) -> int:
    return value - (1 << 32) if value >> 31 else value


@pytest.mark.parametrize("bench", ["primitives", "regfile"])
def test_block(bench: str) -> None:
    assert "PASS" in run("vvp", "-n", BUILD / f"blocks/{bench}.vvp")


@dataclass(frozen=True)
class Alu:
    f3: int
    evaluate: Callable[[int, int], int]
    f7: int = 0
    immediate: bool = True

    @property
    def is_shift(self) -> bool:
        return self.f3 in (1, 5) and self.f7 != 1


ALU = {
    "add": Alu(0, lambda a, b: a + b),
    "sub": Alu(0, lambda a, b: a - b, f7=32, immediate=False),
    "sll": Alu(1, lambda a, b: a << (b & 31)),
    "slt": Alu(2, lambda a, b: signed(a) < signed(b)),
    "sltu": Alu(3, lambda a, b: a < b),
    "xor": Alu(4, lambda a, b: a ^ b),
    "srl": Alu(5, lambda a, b: a >> (b & 31)),
    "sra": Alu(5, lambda a, b: signed(a) >> (b & 31), f7=32),
    "or": Alu(6, lambda a, b: a | b),
    "and": Alu(7, lambda a, b: a & b),
    "mul": Alu(0, lambda a, b: a * b, f7=1, immediate=False),
}
CORNERS = [0, 1, 2, 0x7F, 0x80, 0xFF, 0x7FFF, 0x8000, 0x12345678, 0x7FFFFFFF, 0x80000000, 0xDEADBEEF, WORD]
IMMEDIATES = [-2048, -1, 0, 1, 0x80, 2047]
BRANCHES = {
    "beq": (0, lambda a, b: a == b),
    "bne": (1, lambda a, b: a != b),
    "blt": (4, lambda a, b: signed(a) < signed(b)),
    "bge": (5, lambda a, b: signed(a) >= signed(b)),
    "bltu": (6, lambda a, b: a < b),
    "bgeu": (7, lambda a, b: a >= b),
}
LOADS = {"lb": (0, 1, True), "lh": (1, 2, True), "lw": (2, 4, False), "lbu": (4, 1, False), "lhu": (5, 2, False)}


class Checked:
    def __init__(self) -> None:
        self.program = RandomProgram(seed=0)
        self.words = self.program.words
        self.expected: list[int] = []
        self.constant(BASE, DATA_BASE)

    def constant(self, register: int, value: int) -> None:
        self.program.load_constant(rd=register, value=value & WORD)

    def store(self, register: int, value: int) -> None:
        self.words.append(s_type(imm=4 * len(self.expected), rs2=register, rs1=BASE, f3=2))
        self.expected.append(value & WORD)

    def image(self, data: bytes = b"", at: int = 0) -> bytes:
        self.constant(BASE, HALT)
        self.words += [s_type(imm=0, rs2=0, rs1=BASE, f3=0), j_type(imm=0, rd=0)]
        image = bytearray(b"".join(word.to_bytes(4, "little") for word in self.words).ljust(IMAGE_BYTES, b"\0"))
        image[at : at + len(data)] = data
        return bytes(image)

    def check(self, writes: list[tuple[int, int]]) -> None:
        memory = dict(writes)
        found = [sum(memory[DATA_BASE + 4 * index + byte] << 8 * byte for byte in range(4)) for index in range(len(self.expected))]
        assert [f"{value:08x}" for value in found] == [f"{value:08x}" for value in self.expected]


@pytest.mark.parametrize("name", ALU)
def test_register_operation(name: str, tmp_path: Path) -> None:
    operation, program = ALU[name], Checked()
    for a in CORNERS:
        program.constant(LEFT, a)
        for b in range(32) if operation.is_shift else CORNERS:
            program.constant(RIGHT, b)
            program.words.append(r_type(f7=operation.f7, rs2=RIGHT, rs1=LEFT, f3=operation.f3, rd=RESULT))
            program.store(RESULT, operation.evaluate(a, b))
    program.check(rtl_trace(program.image(), tmp_path))


@pytest.mark.parametrize("name", [name for name, operation in ALU.items() if operation.immediate])
def test_immediate_operation(name: str, tmp_path: Path) -> None:
    operation, program = ALU[name], Checked()
    for a in CORNERS:
        program.constant(LEFT, a)
        for b in range(32) if operation.is_shift else IMMEDIATES:
            field = b | operation.f7 << 5 if operation.is_shift else b
            program.words.append(i_type(opcode=Opcode.OP_IMM, imm=field, rs1=LEFT, f3=operation.f3, rd=RESULT))
            program.store(RESULT, operation.evaluate(a, b & WORD))
    program.check(rtl_trace(program.image(), tmp_path))


@pytest.mark.parametrize("name", BRANCHES)
@pytest.mark.parametrize("backward", [False, True], ids=["forward", "backward"])
def test_branch(name: str, backward: bool, tmp_path: Path) -> None:
    f3, taken = BRANCHES[name]
    program = Checked()
    for a in CORNERS[::2]:
        for b in (*CORNERS[::3], a):
            program.constant(LEFT, a)
            program.constant(RIGHT, b)
            set_flag = i_type(opcode=Opcode.OP_IMM, imm=1, rs1=0, f3=0, rd=RESULT)
            clear = i_type(opcode=Opcode.OP_IMM, imm=0, rs1=0, f3=0, rd=RESULT)
            if backward:
                program.words += [clear, j_type(imm=12, rd=0), set_flag, j_type(imm=8, rd=0)]
                program.words.append(b_type(imm=-8, rs2=RIGHT, rs1=LEFT, f3=f3))
            else:
                program.words += [set_flag, b_type(imm=8, rs2=RIGHT, rs1=LEFT, f3=f3), clear]
            program.store(RESULT, taken(a, b))
    program.check(rtl_trace(program.image(), tmp_path))


@pytest.mark.parametrize("name", LOADS)
def test_load(name: str, tmp_path: Path) -> None:
    f3, size, extend = LOADS[name]
    data, program = bytes.fromhex("80ff7f0081007e01fffeaa55"), Checked()
    source = DATA_BASE + 0x1000
    program.constant(LEFT, source + 4)
    for offset in range(0, len(data), size):
        program.words.append(i_type(opcode=Opcode.LOAD, imm=offset - 4, rs1=LEFT, f3=f3, rd=RESULT))
        program.store(RESULT, int.from_bytes(data[offset : offset + size], "little", signed=extend))
    program.check(rtl_trace(program.image(data=data, at=source), tmp_path))


@pytest.mark.parametrize(("f3", "size"), [(0, 1), (1, 2), (2, 4)], ids=["sb", "sh", "sw"])
def test_store(f3: int, size: int, tmp_path: Path) -> None:
    program = Checked()
    program.constant(RIGHT, 0xA1B2C3D4)
    for offset in range(0, 16, size):
        program.words.append(s_type(imm=offset, rs2=RIGHT, rs1=BASE, f3=f3))
    writes = rtl_trace(program.image(), tmp_path)
    digits = (0xA1B2C3D4).to_bytes(4, "little")[:size]
    assert writes[:-1] == [(DATA_BASE + at, digits[at % size]) for at in range(16)]


def test_jumps_and_upper_immediates(tmp_path: Path) -> None:
    program = Checked()
    for upper in (0, 1, 0x7FFFF, 0x80000, 0xFFFFF):
        program.words.append(u_type(opcode=Opcode.LUI, imm=upper, rd=RESULT))
        program.store(RESULT, upper << 12)
    program.words.append(j_type(imm=8, rd=RESULT))
    program.words.append(0)
    program.store(RESULT, 4 * (len(program.words) - 1))
    for displacement in (-16, 0, 2047):
        target = 4 * (len(program.words) + 4)
        program.constant(LEFT, target - displacement)
        program.words.append(i_type(opcode=Opcode.JALR, imm=displacement, rs1=LEFT, f3=0, rd=RESULT))
        program.words.append(0)
        program.store(RESULT, target - 4)
    program.check(rtl_trace(program.image(), tmp_path))


@pytest.mark.parametrize("seed", range(100))
def test_random_program_matches_iss(seed: int, tmp_path: Path) -> None:
    assert rtl_trace(RandomProgram(seed=seed).image(), tmp_path)[-1][0] == HALT


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("stage", ["rtl_pads", "netlist"])
def test_pads_match_rtl(stage: str, seed: int, tmp_path: Path) -> None:
    image = RandomProgram(seed=seed).image()
    expected = rtl_trace(image, tmp_path)
    state = ("+verilator+rand+reset+2", f"+verilator+seed+{seed + 1}")
    files = (f"+image={tmp_path / 'program.hex'}", f"+trace={tmp_path / 'pads.txt'}", "+cycles=200000")
    assert "PASS" in run(BUILD / f"{stage}/Vbyterv_pads_tb", *state, *files)
    assert trace(tmp_path / "pads.txt") == expected


@pytest.fixture(scope="module")
def netlist() -> Netlist:
    return Netlist.load(BUILD / "netlist.txt")


def test_netlist_fits_the_fabric(netlist: Netlist) -> None:
    assert (len(netlist.logic) <= 800, len(netlist.maccs) <= 5, len(netlist.pads) <= 10) == (True, True, True)


def test_route_implements_the_netlist(netlist: Netlist, fasm: Path) -> None:
    routed = Fasm(fasm=fasm, pips=PIPS)
    assert list(mismatches(netlist=netlist, fasm=routed, placement=fasm.with_suffix(".place"))) == []


FAULTS = {"open": (".LA_I1", None), "truth_table": ("INIT[15:0] = 16'b0", "INIT[15:0] = 16'b1"), "register": (".FF", None)}


@pytest.mark.parametrize("fault", FAULTS)
def test_route_check_sees_a_fault(netlist: Netlist, fasm: Path, fault: str, tmp_path: Path) -> None:
    pattern, replacement = FAULTS[fault]
    lines = fasm.read_text().splitlines()
    index = next(index for index, line in enumerate(lines) if pattern in line)
    lines[index] = lines[index].replace(pattern, replacement) if replacement else ""
    broken = tmp_path / "broken.fasm"
    broken.write_text("\n".join(line for line in lines if line) + "\n")
    assert list(mismatches(netlist=netlist, fasm=Fasm(fasm=broken, pips=PIPS), placement=fasm.with_suffix(".place")))


@pytest.mark.fabric
@pytest.mark.parametrize("seed", range(4))
def test_bitstream_on_the_fabric_rtl(seed: int, tmp_path: Path) -> None:
    image = RandomProgram(seed=seed, length=60).image()
    expected = rtl_trace(image, tmp_path)
    arguments = (f"+image={tmp_path / 'program.hex'}", f"+trace={tmp_path / 'fabric.txt'}", "+cycles=20000", f"+seed={seed + 1}")
    assert "PASS" in run("vvp", "-n", BUILD / "fabric/emulated.vvp", *arguments)
    assert trace(tmp_path / "fabric.txt") == expected


@pytest.mark.spi
def test_bitstream_loaded_over_spi(tmp_path: Path) -> None:
    image = RandomProgram(seed=1, length=60).image()
    expected = rtl_trace(image, tmp_path)
    files = (f"+image={tmp_path / 'program.hex'}", f"+trace={tmp_path / 'fabric.txt'}", f"+bitstream={BUILD / 'fabric/byterv.hex'}")
    assert "PASS" in run("vvp", "-n", BUILD / "fabric/loaded.vvp", *files, "+cycles=20000", "+seed=1")
    assert trace(tmp_path / "fabric.txt") == expected
