from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from program import Opcode, b_type, i_type, j_type, r_type, s_type
from route import Fasm, Netlist, mismatches
from test_byterv import ALU, BRANCHES, CORNERS, FAULTS, IMMEDIATES, LOADS, WORD, trace
from wide import (
    DATA_BASE,
    EXIT,
    LINK,
    ORIGIN,
    POSITION,
    SHADES,
    STEP,
    Image,
    WideProgram,
    indexed_load,
    texel,
    texture_load,
    upper,
    wide_image,
)

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
PIPS = ROOT.parent.parent / "test/model/fabulous/pips.txt.gz"
BASE, LEFT, RIGHT, RESULT = 2, 8, 9, 10
BRANCH_REACH, JUMP_REACH = 0xFFC, 0xFFFFC


def run(*command: str | Path) -> str:
    result = subprocess.run([str(part) for part in command], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, (result.stdout + result.stderr)[-3000:]
    return result.stdout + result.stderr


def write_image(image: Image, stem: Path) -> tuple[Path, Path]:
    binary, text = stem.with_suffix(".bin"), stem.with_suffix(".hex")
    with binary.open("wb") as file:
        for address, data in image.items():
            file.seek(address)
            file.write(data)
    text.write_text(
        "".join(f"@{address:06x}\n" + "".join(f"{byte:02x}\n" for byte in data) for address, data in image.items())
    )
    return binary, text


def rtl_trace(image: Image, folder: Path) -> list[tuple[int, int]]:
    binary, _ = write_image(image, folder / "program")
    run(BUILD / "lockstep/lockstep", binary, "300000", folder / "rtl.txt")
    return trace(folder / "rtl.txt")


class Checked:
    def __init__(self) -> None:
        self.program = WideProgram(seed=0)
        self.words = self.program.words
        self.expected: list[int] = []
        self.constant(BASE, DATA_BASE)

    @property
    def here(self) -> int:
        return ORIGIN + 4 * len(self.words)

    def constant(self, register: int, value: int) -> None:
        self.program.load_constant(rd=register, value=value & WORD)

    def store(self, register: int, value: int) -> None:
        self.words.append(s_type(imm=4 * len(self.expected), rs2=register, rs1=BASE, f3=2))
        self.expected.append(value & WORD)

    def image(self, data: bytes = b"\0", at: int = DATA_BASE) -> Image:
        self.program.finish()
        return wide_image(words=self.words, data=data, at=at)

    def check(self, writes: list[tuple[int, int]]) -> None:
        memory = dict(writes)
        found = [
            sum(memory[DATA_BASE + 4 * index + byte] << 8 * byte for byte in range(4))
            for index in range(len(self.expected))
        ]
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


@pytest.mark.parametrize("kind", ["branch", "jump"])
def test_longest_displacement(kind: str, tmp_path: Path) -> None:
    program = Checked()
    reach = BRANCH_REACH if kind == "branch" else JUMP_REACH

    def go(displacement: int) -> int:
        return b_type(imm=displacement, rs2=0, rs1=0, f3=0) if kind == "branch" else j_type(imm=displacement, rd=LINK)

    program.constant(LINK, 0)
    start = program.here
    program.words += [go(reach), 0]
    middle = len(program.words)
    program.store(LINK, 0 if kind == "branch" else start + reach + 8)
    image = program.image()
    image[start + reach] = b"".join(
        word.to_bytes(4, "little") for word in (j_type(imm=8, rd=0), 0, go(ORIGIN + 4 * middle - (start + reach + 8)))
    )
    if kind == "jump":
        program.expected[0] = start + reach + 12
    program.check(rtl_trace(image, tmp_path))


@pytest.mark.parametrize("name", LOADS)
def test_load(name: str, tmp_path: Path) -> None:
    f3, size, extend = LOADS[name]
    data, program = bytes.fromhex("80ff7f0081007e01fffeaa55"), Checked()
    source = 0x7FFFF8
    program.constant(LEFT, source + 4)
    for offset in range(0, len(data), size):
        program.words.append(i_type(opcode=Opcode.LOAD, imm=offset - 4, rs1=LEFT, f3=f3, rd=RESULT))
        program.store(RESULT, int.from_bytes(data[offset : offset + size], "little", signed=extend))
    program.check(rtl_trace(program.image(data=data, at=source), tmp_path))


@pytest.mark.parametrize("name", LOADS)
def test_indexed_load(name: str, tmp_path: Path) -> None:
    f3, size, extend = LOADS[name]
    data, program = bytes.fromhex("80ff7f0081007e01fffeaa55"), Checked()
    source = 0x7FFFF8
    program.constant(LEFT, source + 4)
    for offset in range(0, len(data), size):
        program.constant(RIGHT, offset - 4)
        for rs1, rs2 in ((LEFT, RIGHT), (RIGHT, LEFT)):
            program.words.append(indexed_load(f3=f3, rs1=rs1, rs2=rs2, rd=RESULT))
            program.store(RESULT, int.from_bytes(data[offset : offset + size], "little", signed=extend))
    program.check(rtl_trace(program.image(data=data, at=source), tmp_path))


@pytest.mark.parametrize("two_axes", [False, True], ids=["column", "flat"])
@pytest.mark.parametrize("step", [0, 1 << 25, 0x01234567, 0xFFFFFFFF, 0x8000FF00])
def test_texture_load(two_axes: bool, step: int, tmp_path: Path) -> None:
    program, source, shades, position = Checked(), 0x700080, 0x712300, 0x7BCDEF01
    texels = bytes(index * 167 >> 3 & 0xFF for index in range(0x10000))
    shaded = bytes(value * 29 + 7 & 0xFF for value in range(256))
    program.constant(LEFT, source)
    program.constant(POSITION, position)
    program.constant(STEP, step)
    for register in SHADES:
        program.constant(register, shades)
    for register in (RIGHT, RESULT, RESULT + 1, RESULT + 2):
        program.words.append(texture_load(source=LEFT, rd=register, two_axes=two_axes))
    program.constant(BASE, DATA_BASE)
    for register in (RIGHT, RESULT, RESULT + 1, RESULT + 2):
        program.store(register, shaded[texels[texel(position=position, two_axes=two_axes)]])
        position = position + step & WORD
    program.store(POSITION, position)
    image = program.image(data=texels, at=source) | {shades: shaded}
    program.check(rtl_trace(image, tmp_path))


@pytest.mark.parametrize(("f3", "size"), [(0, 1), (1, 2), (2, 4)], ids=["sb", "sh", "sw"])
def test_store(f3: int, size: int, tmp_path: Path) -> None:
    program = Checked()
    program.constant(RIGHT, 0xA1B2C3D4)
    for offset in range(0, 16, size):
        program.words.append(s_type(imm=offset, rs2=RIGHT, rs1=BASE, f3=f3))
    writes = rtl_trace(program.image(), tmp_path)
    digits = (0xA1B2C3D4).to_bytes(4, "little")[:size]
    assert writes[:-4] == [(DATA_BASE + at, digits[at % size]) for at in range(16)]


def test_upper_immediates(tmp_path: Path) -> None:
    program = Checked()
    for value in (0, 1, 0x7FFFF, 0x80000, 0xFFFFF):
        program.words.append(upper(value=value, rd=RESULT))
        program.store(RESULT, value << 12)
        expected = program.here + (value << 12)
        program.words.append(upper(value=value, rd=RESULT, pc_relative=True))
        program.store(RESULT, expected)
    program.check(rtl_trace(program.image(), tmp_path))


@pytest.mark.parametrize("base", [LEFT, LINK], ids=["other_base", "link_is_base"])
@pytest.mark.parametrize("displacement", [-2048, -16, 0, 2047 & ~3])
def test_jump_register(base: int, displacement: int, tmp_path: Path) -> None:
    program = Checked()
    target = program.here + 16
    program.constant(base, target - displacement)
    program.words += [i_type(opcode=Opcode.JALR, imm=displacement, rs1=base, f3=0, rd=LINK), 0]
    program.store(LINK, target - 4)
    program.check(rtl_trace(program.image(), tmp_path))


@pytest.mark.parametrize("seed", range(150))
def test_random_program_matches_iss(seed: int, tmp_path: Path) -> None:
    assert rtl_trace(WideProgram(seed=seed).wide_image(), tmp_path)[-1][0] == EXIT + 3


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("stage", ["rtl", "netlist"])
def test_pads_match_rtl(stage: str, seed: int, tmp_path: Path) -> None:
    expected = rtl_trace(WideProgram(seed=seed).wide_image(), tmp_path)
    files = (f"image={tmp_path / 'program.bin'}", f"trace={tmp_path / 'pads.txt'}")
    run(
        BUILD / f"system_{stage}/system",
        *files,
        f"seed={seed + 1}",
        "cycles=300000",
        "clock_ns=1",
        "frames=1",
        "mode=0",
    )
    assert trace(tmp_path / "pads.txt") == expected


@pytest.fixture(scope="module")
def netlist() -> Netlist:
    return Netlist.load(BUILD / "netlist.txt")


def test_netlist_fits_the_fabric(netlist: Netlist) -> None:
    assert (len(netlist.logic) <= 800, len(netlist.maccs) <= 5, len(netlist.pads) <= 10) == (True, True, True)


def test_route_implements_the_netlist(netlist: Netlist, fasm: Path) -> None:
    routed = Fasm(fasm=fasm, pips=PIPS)
    assert list(mismatches(netlist=netlist, fasm=routed, placement=fasm.with_suffix(".place"))) == []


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
    expected = rtl_trace(WideProgram(seed=seed, length=60).wide_image(), tmp_path)
    files = (f"+image={tmp_path / 'program.hex'}", f"+trace={tmp_path / 'fabric.txt'}")
    assert "PASS" in run("vvp", "-n", BUILD / "fabric/emulated.vvp", *files, "+cycles=20000", f"+seed={seed + 1}")
    assert trace(tmp_path / "fabric.txt") == expected


@pytest.mark.spi
def test_bitstream_loaded_over_spi(tmp_path: Path) -> None:
    expected = rtl_trace(WideProgram(seed=1, length=60).wide_image(), tmp_path)
    files = (
        f"+image={tmp_path / 'program.hex'}",
        f"+trace={tmp_path / 'fabric.txt'}",
        f"+bitstream={BUILD / 'fabric/byterv24.hex'}",
    )
    assert "PASS" in run("vvp", "-n", BUILD / "fabric/loaded.vvp", *files, "+cycles=20000", "+seed=1")
    assert trace(tmp_path / "fabric.txt") == expected
