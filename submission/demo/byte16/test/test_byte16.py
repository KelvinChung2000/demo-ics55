from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from driver import compile_module
from features import FEATURES, LIVE_CARRY, interrupted
from frontend import Source, optimise_modules, to_ir
from random_c import EDGES, HEADER, RandomC
from route import Fasm, Netlist, mismatches

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
PIPS = ROOT.parent.parent / "test/model/fabulous/pips.txt.gz"
CONSOLE = "fff8"
SHORT_PROGRAMS = (2, 10, 17, 29)
FAULTS = {
    "open": (".LA_I1", None),
    "truth_table": ("INIT[15:0] = 16'b0", "INIT[15:0] = 16'b1"),
    "register": (".FF", None),
}


def run(*command: str | Path, seconds: int = 60) -> str:
    result = subprocess.run(
        [str(part) for part in command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=seconds
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-3000:]
    return result.stdout + result.stderr


@dataclass(frozen=True)
class Write:
    address: str
    data: str


@dataclass(frozen=True)
class Program:
    source: Path
    image: Path
    text: Path
    expected: list[Write]


def trace(path: Path) -> list[Write]:
    return [Write(*line.split()) for line in path.read_text().splitlines()]


def build(source: str, *, clang: str, folder: Path) -> Program:
    """Compile a program and record its writes on the simulator; `xx` marks data that depends on power-up state."""
    code, image, text = folder / "program.c", folder / "program.bin", folder / "program.hex"
    code.write_text(source)
    inputs = (Source(code, flags=("-w",)), Source(ROOT / "sw/runtime.c", flags=("-fno-builtin",)))
    modules = [to_ir(item, clang=clang, flags=["-fwrapv", f"-I{ROOT / 'sw'}"]) for item in inputs]
    image.write_bytes(compile_module(optimise_modules(modules, unroll=3)).image)
    text.write_text("".join(f"{byte:02x}\n" for byte in image.read_bytes()))
    run(BUILD / "reference", image, folder / "expected.txt")
    return Program(source=code, image=image, text=text, expected=trace(folder / "expected.txt"))


def assert_writes(path: Path, expected: list[Write]) -> None:
    writes = trace(path)
    known = [
        Write(write.address, "xx" if want.data == "xx" else write.data)
        for write, want in zip(writes, expected, strict=True)
    ]
    assert known == expected


IDIOMS = {
    "saturating_subtract": "a > b ? a - b : 0",
    "saturating_add": "(T)(a + b) < a ? (T)-1 : (T)(a + b)",
    "three_way_unsigned": "(a > b) - (a < b)",
    "three_way_signed": "((S)a > (S)b) - ((S)a < (S)b)",
    "absolute": "(S)a < 0 ? -a : a",
    "byte_swap": "sizeof(T) == 4 ? __builtin_bswap32(a) : sizeof(T) == 2 ? __builtin_bswap16(a) : a",
    "rotate": "(a << 3) | (a >> (8 * sizeof(T) - 3))",
    "maximum": "(S)a > (S)b ? a : b",
}


def idiom_source(expression: str, bits: int) -> str:
    """Apply one expression to every pair of edge values, out of sight of constant folding."""
    values = ", ".join(str(value & ((1 << bits) - 1)) + "u" * (bits < 32) + "ul" * (bits == 32) for value in EDGES)
    return f"""{HEADER}
typedef u{bits} T; typedef s{bits} S;
static T values[] = {{{values}}};
__attribute__((noinline)) T apply(T a, T b) {{ return {expression}; }}
int main(void) {{
    for (u16 i = 0; i < {len(EDGES)}; i++) for (u16 k = 0; k < {len(EDGES)}; k++) hex((u32)apply(values[i], values[k]));
    return 0;
}}
"""


@pytest.mark.parametrize("bits", [8, 16, 32])
@pytest.mark.parametrize("idiom", IDIOMS)
def test_compiled_idiom_matches_the_host(idiom: str, bits: int, clang: str, tmp_path: Path) -> None:
    assert_matches_host(build(idiom_source(IDIOMS[idiom], bits), clang=clang, folder=tmp_path), tmp_path)


def variadic_source(named: int) -> str:
    """Sum `named` 32-bit named arguments with three unnamed ones, each with its own weight."""
    names = [f"n{i}" for i in range(named)]
    return f"""#include <stdarg.h>
{HEADER}
static u32 values[] = {{{", ".join(f"{65537 * (i + 1)}ul" for i in range(named + 3))}}};
__attribute__((noinline)) u32 total({", ".join(f"u32 {n}" for n in names)}, ...) {{
    va_list list;
    va_start(list, {names[-1]});
    u32 sum = {" + ".join(f"{n} * {i + 2}" for i, n in enumerate(names))};
    for (u16 i = 0; i < 3; i++) sum = sum * 3 + va_arg(list, u32);
    va_end(list);
    return sum;
}}
int main(void) {{
    hex(total({", ".join(f"values[{i}]" for i in range(named + 3))}));
    return 0;
}}
"""


@pytest.mark.parametrize("named", [1, 3, 4, 6, 12])
def test_variadic_function_matches_the_host(named: int, clang: str, tmp_path: Path) -> None:
    assert_matches_host(build(variadic_source(named), clang=clang, folder=tmp_path), tmp_path)


@pytest.mark.parametrize("seed", range(100))
def test_compiled_program_matches_the_host(seed: int, clang: str, tmp_path: Path) -> None:
    assert_matches_host(build(RandomC(seed).source(), clang=clang, folder=tmp_path), tmp_path)


def printed(program: Program) -> str:
    return bytes.fromhex("".join(write.data for write in program.expected if write.address == CONSOLE)).decode()


def assert_matches_host(program: Program, tmp_path: Path) -> None:
    run("gcc", "-w", "-DHOST", "-O1", "-fwrapv", program.source, "-o", tmp_path / "host")
    assert printed(program) == run(tmp_path / "host")


def lockstep(program: Program, *arguments: str) -> str:
    return run(BUILD / "lockstep/lockstep", program.image, "10000000", *arguments)


@pytest.mark.parametrize("feature", FEATURES)
def test_c_feature_matches_the_host_and_the_rtl(feature: str, clang: str, tmp_path: Path) -> None:
    program = build(HEADER + FEATURES[feature], clang=clang, folder=tmp_path)
    assert_matches_host(program, tmp_path)
    assert f"halt: {len(program.expected)} writes match" in lockstep(program)


def assert_interrupts_are_invisible(source: str, *, mean_interval: int, clang: str, folder: Path) -> None:
    quiet = build(source, clang=clang, folder=folder)
    log = lockstep(build(interrupted(source), clang=clang, folder=folder), str(mean_interval))
    text, _, summary = log.partition("halt: ")
    assert text == printed(quiet)
    assert int(summary.split()[-2]) > 0


@pytest.mark.parametrize("mean_interval", [97, 300, 2000])
@pytest.mark.parametrize("seed", range(40, 52))
def test_interrupts_leave_a_program_unchanged_in_lockstep(
    seed: int, mean_interval: int, clang: str, tmp_path: Path
) -> None:
    source = RandomC(seed).source()
    assert_interrupts_are_invisible(source, mean_interval=mean_interval, clang=clang, folder=tmp_path)


def test_interrupts_keep_a_live_carry_in_lockstep(clang: str, tmp_path: Path) -> None:
    assert_interrupts_are_invisible(HEADER + LIVE_CARRY, mean_interval=200, clang=clang, folder=tmp_path)


@pytest.mark.parametrize("seed", range(100))
def test_rtl_matches_the_simulator_in_lockstep(seed: int, clang: str, tmp_path: Path) -> None:
    program = build(RandomC(seed).source(), clang=clang, folder=tmp_path)
    assert f"halt: {len(program.expected)} writes match" in lockstep(program)


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("stage", ["rtl_pads", "netlist"])
def test_pads_match_the_simulator(stage: str, seed: int, clang: str, tmp_path: Path) -> None:
    program = build(RandomC(seed).source(), clang=clang, folder=tmp_path)
    random_power_up = ("+verilator+rand+reset+2", f"+verilator+seed+{seed + 1}")
    files = (f"+image={program.text}", f"+trace={tmp_path / 'pads.txt'}")
    assert "PASS" in run(BUILD / stage / "Vbyte16_pads_tb", *random_power_up, *files, "+cycles=10000000")
    assert_writes(tmp_path / "pads.txt", program.expected)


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


def assert_fabric_runs(model: str, *arguments: str, seed: int, clang: str, folder: Path) -> None:
    program = build(RandomC(seed, arrays=1, functions=1, rings=1).source(), clang=clang, folder=folder)
    files = (f"+image={program.text}", f"+trace={folder / 'fabric.txt'}", *arguments)
    assert "PASS" in run(
        "vvp", "-n", BUILD / f"fabric/{model}.vvp", *files, "+cycles=20000", f"+seed={seed + 1}", seconds=7200
    )
    assert_writes(folder / "fabric.txt", program.expected)


@pytest.mark.fabric
@pytest.mark.parametrize("seed", SHORT_PROGRAMS)
def test_bitstream_on_the_fabric_rtl(seed: int, clang: str, tmp_path: Path) -> None:
    assert_fabric_runs("emulated", seed=seed, clang=clang, folder=tmp_path)


@pytest.mark.spi
def test_bitstream_loaded_over_spi(clang: str, tmp_path: Path) -> None:
    assert_fabric_runs(
        "loaded", f"+bitstream={BUILD / 'fabric/byte16.hex'}", seed=SHORT_PROGRAMS[0], clang=clang, folder=tmp_path
    )
