"""Compile a linked LLVM IR module into a memory image."""

from __future__ import annotations

import random
from dataclasses import dataclass

from backend import INDIRECT, Select
from emit import INTERRUPT, Program, assemble, crt0, finish, interrupt_entry
from ir import Sym
from opt import early_return, optimise
from read_ll import Reader
from regalloc import allocate, share_slots


@dataclass(frozen=True)
class Compiled:
    image: bytes
    symbols: dict[str, int]
    listing: str
    spill_slots: dict[str, int]


def compile_module(text: str) -> Compiled:
    """Compile `main` and every function it reaches."""
    reader = Reader(text)
    rng = random.Random(1)
    functions = {function.name: function for function in reader.funcs}
    interrupts = INTERRUPT in functions
    program = Program(crt0(interrupts=interrupts) + (interrupt_entry() if interrupts else []), reader.data)
    todo = [
        "main",
        *([INTERRUPT] if interrupts else []),
        *(s.name for data in reader.data for s in data.relocs.values() if s.name in functions),
    ]
    spill_slots: dict[str, int] = {}
    while todo:
        name = todo.pop()
        if name in spill_slots:
            continue
        function = functions[name]
        optimise(function)
        parts = [function]
        if quick := early_return(function):
            parts.append(quick)
            function.name += ".slow"
        for part in parts:
            machine = Select(part).run()
            allocate(machine)
            share_slots(machine)
            insts = [inst for block in machine.blocks for inst in block.insts]
            todo += [str(inst.target) for inst in insts if inst.op == "jsrL" and inst.target != INDIRECT]
            todo += [inst.imm.name for inst in insts if isinstance(inst.imm, Sym) and inst.imm.name in functions]
            finish(machine, rng, program)
            spill_slots[part.name] = machine.spills
    image, symbols, items = assemble(program)
    listing = "\n".join(f"{item}:" if isinstance(item, str) else f"    {item}" for item in items)
    return Compiled(image=image, symbols=symbols, listing=listing, spill_slots=spill_slots)
