from __future__ import annotations

import gzip
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

BELS = "ABCDEFGH"
CARRY_PIN = 0
ENABLE_BUFFERS = {"C": "X0Y11.GBUF_C", "D": "X0Y11.GBUF_D"}


@dataclass(frozen=True)
class LogicCell:
    name: str
    init: int
    registered: bool
    preset: bool
    output: str
    enable: str
    reset: str
    carry: str
    inputs: tuple[str, ...]


@dataclass(frozen=True)
class Block:
    name: str
    flags: frozenset[str]
    pins: dict[str, str]


@dataclass(frozen=True)
class Netlist:
    logic: list[LogicCell]
    maccs: list[Block]
    pads: list[Block]
    clock: str
    reset: str
    enables: list[str]

    @classmethod
    def load(cls, path: Path) -> Netlist:
        logic, enables, blocks, globals_ = [], [], {"macc": [], "io": []}, {}
        for line in path.read_text().splitlines():
            kind, *rest = line.split()
            if kind == "lc":
                name, init, registered, preset, output, enable, reset, carry, *inputs = rest
                logic.append(
                    LogicCell(
                        name=name, init=int(init, 16), registered=registered == "1", preset=preset == "1", output=output,
                        enable=enable, reset=reset, carry=carry, inputs=tuple(inputs),
                    )
                )
            elif kind in blocks:
                flags = frozenset() if rest[1] == "-" else frozenset(rest[1].split(","))
                blocks[kind].append(Block(name=rest[0], flags=flags, pins=dict(pin.split("=") for pin in rest[2:])))
            elif kind == "global":
                enables.append(rest[0])
            elif kind in ("clock", "reset"):
                globals_[kind] = rest[0]
        return cls(logic=logic, maccs=blocks["macc"], pads=blocks["io"], enables=enables, **globals_)


class Fasm:
    def __init__(self, *, fasm: Path, pips: Path) -> None:
        ends: dict[str, tuple[str, str]] = {}
        with gzip.open(pips, "rt") as file:
            for line in file:
                if line.startswith("#") or not line.strip():
                    continue
                from_tile, source, to_tile, sink, _, name = line.strip().split(",")
                ends[f"{from_tile}.{name}"] = (f"{from_tile}.{source}", f"{to_tile}.{sink}")
        self.unprogrammed: dict[str, str] = {}
        for source, sink in ends.values():
            self.unprogrammed.setdefault(sink, source)
        self.driver: dict[str, str] = {}
        self.features: set[str] = set()
        self.init: dict[str, int] = {}
        self.contended: list[str] = []
        for line in fasm.read_text().splitlines():
            if "INIT" in line:
                name, value = line.split(" = 16'b")
                self.init[name.removesuffix(".INIT[15:0]")] = int(value, 2)
            elif line in ends:
                source, sink = ends[line]
                if sink in self.driver:
                    self.contended.append(sink)
                self.driver[sink] = source
            else:
                self.features.add(line)

    def source(self, wire: str) -> str:
        seen = set()
        while wire in self.driver:
            assert wire not in seen, f"routing loop at {wire}"
            seen.add(wire)
            wire = self.driver[wire]
        return wire

    def rings(self) -> set[str]:
        driver = self.unprogrammed | self.driver
        found: set[str] = set()
        settled: set[str] = set()
        for wire in driver:
            path: dict[str, None] = {}
            while wire in driver and wire not in settled and wire not in path:
                path[wire] = None
                wire = driver[wire]
            if wire in path:
                found.add(min(list(path)[list(path).index(wire) :]))
            settled.update(path)
        return found


def constant(wire: str) -> str | None:
    name = wire.split(".")[1]
    return {"GND0": "0", "VCC0": "1"}.get(name)


def mismatches(*, netlist: Netlist, fasm: Fasm, placement: Path) -> Iterator[str]:
    site = {name: place for place, name in (line.split() for line in placement.read_text().splitlines())}
    names = [cell.name for cell in netlist.logic] + [block.name for block in netlist.maccs + netlist.pads]
    names += [f"global.{net}" for net in netlist.enables]
    if set(names) != set(site):
        yield f"placement and netlist differ in {sorted(set(names) ^ set(site))[:5]}"
        return
    if len(set(site.values())) != len(site):
        yield "two cells share a site"
    yield from (f"wire {wire} has two drivers" for wire in fasm.contended)
    yield from (f"unprogrammed multiplexers drive each other in a ring at {wire}" for wire in sorted(fasm.rings()))

    source: dict[str, str] = {}
    for cell in netlist.logic:
        tile, bel = site[cell.name].split(".")
        source[cell.output] = f"{tile}.L{bel}_O"
    for block in netlist.maccs:
        tile = site[block.name].split(".")[0]
        source |= {net: f"{tile}.{pin}" for pin, net in block.pins.items() if pin.startswith("Q")}
    for block in netlist.pads:
        tile = site[block.name].split(".")[0]
        if block.pins["OUT"] != "-":
            source[block.pins["OUT"]] = f"{tile}.A_OUT"

    def check(wire: str, net: str, where: str) -> Iterator[str]:
        found = fasm.source(wire)
        wanted = {"0": "0", "1": "1"}.get(net) or source[net]
        if (constant(found) or found) != wanted:
            yield f"{where}: {wire} comes from {found}, not {wanted}"

    clock, reset = "X0Y11.GBUF_A_OUT", "X0Y11.GBUF_B_OUT"
    for buffer, wanted in (("X0Y11.GBUF_A_IN", "X0Y11.USER_CLOCK"), ("X0Y11.GBUF_B_IN", "X0Y11.SYS_RESET_RESET")):
        if fasm.source(buffer) != wanted:
            yield f"{buffer} comes from {fasm.source(buffer)}, not {wanted}"
    globals_ = {netlist.clock: clock, netlist.reset: reset}
    for net in netlist.enables:
        buffer = ENABLE_BUFFERS[site[f"global.{net}"].split(".")[1]]
        globals_[net] = f"{buffer}_OUT"
        yield from check(f"{buffer}_IN", net, "global enable")
    for cell in netlist.logic:
        tile, bel = site[cell.name].split(".")
        pin = f"{tile}.L{bel}_"
        table = fasm.init[f"{tile}.{bel}"]
        found = [fasm.source(f"{pin}I{k}") for k in range(4)]
        pins: list[int | None] = []
        for index, net in enumerate(cell.inputs):
            if index == CARRY_PIN and cell.carry not in ("-", "seed"):
                pins.append(CARRY_PIN)
            elif net == "-":
                pins.append(None)
            elif source[net] in found:
                pins.append(found.index(source[net]))
            else:
                yield f"{cell.name}: no LUT pin at {pin}I* reaches {source[net]}"
                pins.append(None)
        operands = sorted(source[net] for net in cell.inputs[1:3] if net != "-")
        if cell.carry != "-" and len(operands) == 2 and sorted(found[1:3]) != operands:
            yield f"{cell.name}: I1 and I2 carry {found[1:3]}, not {operands}"
        for code in range(16):
            bits = [0 if position is None else code >> position & 1 for position in pins]
            if table >> code & 1 != cell.init >> sum(bit << index for index, bit in enumerate(bits)) & 1:
                yield f"{cell.name}: truth table differs at {code:04b}"
                break
        if ("I0mux" in {f.split(".")[-1] for f in fasm.features if f.startswith(f"{tile}.{bel}.")}) != (cell.carry != "-"):
            yield f"{cell.name}: I0mux does not follow the carry chain"
        if cell.carry not in ("-", "seed"):
            below = site[cell.carry].split(".")
            carry = fasm.source(f"{pin}Ci")
            if carry != f"{below[0]}.L{below[1]}_Co":
                yield f"{cell.name}: carry comes from {carry}"
        if (f"{tile}.{bel}.FF" in fasm.features) != cell.registered:
            yield f"{cell.name}: FF bit is wrong"
        if (f"{tile}.{bel}.SET_NORESET" in fasm.features) != cell.preset:
            yield f"{cell.name}: SET_NORESET bit is wrong"
        if cell.registered:
            for control, net in (("EN", cell.enable), ("SR", cell.reset)):
                wanted = globals_.get(net) or {"0": "0", "1": "1"}.get(net) or source[net]
                root = fasm.source(f"{pin}{control}")
                if (constant(root) or root) != wanted:
                    yield f"{cell.name}: {control} comes from {root}, not {wanted}"
            if fasm.source(f"{pin}CLK") != clock:
                yield f"{cell.name}: clock comes from {fasm.source(f'{pin}CLK')}"
    for block in netlist.maccs + netlist.pads:
        tile = site[block.name].split(".")[0]
        prefix = "" if block in netlist.maccs else "A_"
        flags = {f.split(".")[-1] for f in fasm.features if f.startswith(f"{tile}.A.")}
        if flags != block.flags:
            yield f"{block.name}: options {sorted(flags)}, not {sorted(block.flags)}"
        for pin, net in block.pins.items():
            if pin.startswith("Q") or pin == "OUT" or net == "-":
                continue
            yield from check(f"{tile}.{prefix}{pin}", net, block.name)
