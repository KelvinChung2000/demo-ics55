"""C to one optimised LLVM IR module, with LLVM's O3 pipeline and an extra unroll of loops that rotate values."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import llvmlite.binding as llvm

TARGET = "msp430"
KEPT = {"main", "interrupt", "memcpy", "memset", "memmove"}
CLANG_FLAGS = (f"--target={TARGET}", "-O3", "-ffreestanding", "-S", "-emit-llvm", "-Xclang", "-disable-llvm-passes")
FUNCTION = re.compile(r"define .*?@([\w.]+)\(")
LABEL = re.compile(r"([\w.]+):")
CONDITIONAL_BRANCH = re.compile(r"\s+br i1 ")
LOOP_NOTE = re.compile(r", !llvm.loop !\d+")
FIRST_METADATA = 90000


@dataclass(frozen=True)
class Source:
    path: Path
    flags: tuple[str, ...] = ()


@cache
def initialise() -> None:
    for option in ("--enable-dfa-jump-thread", "--enable-gvn-sink"):
        llvm.set_option("byte16", option)
    llvm.initialize_all_targets()
    llvm.initialize_all_asmprinters()


def to_ir(source: Source, *, clang: str, flags: Sequence[str]) -> str:
    command = [clang, *CLANG_FLAGS, *flags, *source.flags, str(source.path), "-o", "-"]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def link(modules: Sequence[str]) -> llvm.ModuleRef:
    initialise()
    linked = llvm.parse_assembly(modules[0])
    for text in modules[1:]:
        linked.link_in(llvm.parse_assembly(text))
    for value in [*linked.functions, *linked.global_variables]:
        if not value.is_declaration and value.name not in KEPT and not value.name.startswith("__"):
            value.linkage = "internal"
    return linked


def run_o3(module: llvm.ModuleRef) -> None:
    machine = llvm.Target.from_triple(TARGET).create_target_machine(opt=3)
    options = llvm.create_pipeline_tuning_options(speed_level=3)
    options.loop_vectorization = False
    options.slp_vectorization = False
    builder = llvm.create_pass_builder(machine, options)
    builder.getModulePassManager().run(module, builder)
    naming = llvm.create_new_module_pass_manager()
    naming.add_instruction_namer_pass()
    naming.run(module, builder)


def rotating_loops(module: llvm.ModuleRef) -> set[tuple[str, str]]:
    """Single-block loops in which one phi takes the value of another."""
    found: set[tuple[str, str]] = set()
    for function in module.functions:
        for block in function.blocks:
            phis = {inst.name: inst for inst in block.instructions if inst.opcode == "phi"}
            for phi in phis.values():
                for value, latch in zip(phi.operands, phi.incoming_blocks, strict=True):
                    rotated = (
                        value.name in phis
                        and value.name != phi.name
                        and str(value).lstrip().startswith(f"%{value.name} = phi")
                    )
                    if rotated and latch.name == block.name:
                        found.add((function.name, block.name))
    return found


def request_unroll(text: str, loops: set[tuple[str, str]], count: int) -> str:
    lines = text.split("\n")
    notes: list[str] = []
    function = block = ""
    for index, line in enumerate(lines):
        if match := FUNCTION.match(line):
            function = match[1]
        if match := LABEL.match(line):
            block = match[1]
        if (function, block) in loops and CONDITIONAL_BRANCH.match(line):
            node = FIRST_METADATA + len(notes)
            lines[index] = f"{LOOP_NOTE.sub('', line)}, !llvm.loop !{node}"
            notes += [
                f"!{node} = distinct !{{!{node}, !{node + 1}}}",
                f'!{node + 1} = !{{!"llvm.loop.unroll.count", i32 {count}}}',
            ]
    return "\n".join(lines + notes)


def optimise_modules(modules: Sequence[str], *, unroll: int) -> str:
    """Link, optimise, unroll the rotating loops `unroll` times and optimise again."""
    module = link(modules)
    run_o3(module)
    loops = rotating_loops(module)
    if unroll > 1:
        module = llvm.parse_assembly(request_unroll(str(module), loops, unroll))
        run_o3(module)
    return str(module)
