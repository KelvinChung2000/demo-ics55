#!/usr/bin/env python3
import json
import os
import re
import sys
from collections import defaultdict
from functools import cache
from pathlib import Path

PERIOD = float(os.environ.get("ABC_PERIOD", "5.2"))
GATE = float(os.environ.get("ABC_GATE", "0.35"))
WIRE_TO_CARRY = 0.9
CARRY = 0.16
CARRY_TO_OUT = 0.6
CONTROL_PIN = 0.8
LAUNCH = {"dff": 0.0, "IOBUF": 0.1, "MACC_8x8_20": 1.2}


class Design:
    def __init__(self, source: Path) -> None:
        [module] = [found for found in json.loads(source.read_text())["modules"].values() if "top" in found["attributes"]]
        self.cells = {name: cell for name, cell in module["cells"].items() if "port_directions" in cell}
        self.bits: dict[str, int] = {}
        for name, net in module["netnames"].items():
            for index, bit in enumerate(net["bits"]):
                if isinstance(bit, int):
                    self.bits[f"{name}[{index + net.get('offset', 0)}]"] = bit
                    if len(net["bits"]) == 1:
                        self.bits[name] = bit
        self.driver: dict[int, tuple[str, str]] = {}
        self.sinks: dict[int, list[tuple[str, str]]] = defaultdict(list)
        for name, cell in self.cells.items():
            for port, bits in cell["connections"].items():
                for bit in bits:
                    if isinstance(bit, int) and cell["port_directions"][port] == "output":
                        self.driver[bit] = (name, port)
                    elif isinstance(bit, int):
                        self.sinks[bit].append((name, port))
        self.arrival = cache(self._arrival)
        self.required = cache(self._required)

    def registered(self, cell: dict) -> bool:
        return cell["type"] == "dff" or (cell["type"] == "lc" and int(cell["parameters"].get("FF", "0"), 2) == 1)

    def arcs(self, cell: dict, output: str) -> dict[str, float]:
        kind = cell["type"]
        if kind in LAUNCH or kind in ("GBUF", "USER_CLK", "SYS_RESET") or (output == "o" and self.registered(cell)):
            return {}
        if kind == "lc":
            if output == "co":
                return {"ci": CARRY, "i1": WIRE_TO_CARRY, "i2": WIRE_TO_CARRY}
            return {"ci": CARRY_TO_OUT, "i1": 1.0, "i2": 1.0, "i3": 1.0}
        if kind == "lut4":
            return {"i": 1.0}
        if kind == "mux4":
            return {"d": 2.0, "s": 2.0}
        return {port: GATE for port, way in cell["port_directions"].items() if way == "input"}

    def _arrival(self, bit: int) -> float:
        if bit not in self.driver:
            return 0.0
        name, output = self.driver[bit]
        cell = self.cells[name]
        latest = LAUNCH.get(cell["type"], 0.0)
        for port, delay in self.arcs(cell, output).items():
            for source in cell["connections"].get(port, []):
                if isinstance(source, int):
                    latest = max(latest, self.arrival(source) + delay)
        return latest

    def _required(self, bit: int) -> float:
        earliest = PERIOD
        for name, port in self.sinks[bit]:
            cell = self.cells[name]
            kind = cell["type"]
            if kind == "dff" or (kind == "lc" and port in ("en", "sr")):
                earliest = min(earliest, PERIOD - (0.0 if port == "d" else CONTROL_PIN))
            elif kind == "MACC_8x8_20":
                earliest = min(earliest, PERIOD - 1.8)
            elif kind == "IOBUF":
                earliest = min(earliest, PERIOD - 0.8)
            elif kind == "lc" and self.registered(cell) and port != "ci":
                earliest = min(earliest, PERIOD - 1.0)
            for output, way in cell["port_directions"].items():
                delay = self.arcs(cell, output).get(port) if way == "output" else None
                if delay is None:
                    continue
                for target in cell["connections"].get(output, []):
                    if isinstance(target, int):
                        earliest = min(earliest, self.required(target) - delay)
            if kind == "lc" and self.registered(cell) and port == "ci":
                earliest = min(earliest, PERIOD - CARRY_TO_OUT)
        return earliest


def annotate(blif: Path, design: Design) -> None:
    text = blif.read_text()
    names = dict(re.findall(r"^# (ys__n\d+)\s+(.*)$", text, re.MULTILINE))
    lines = [".default_input_arrival 0 0", f".default_output_required {PERIOD} {PERIOD}"]
    for keyword, directive in ((".inputs", ".input_arrival"), (".outputs", ".output_required")):
        declared = re.search(rf"^{re.escape(keyword)}((?:[^\n]*\\\n)*[^\n]*)$", text, re.MULTILINE)
        assert declared, f"{keyword} is missing in {blif}"
        for alias in declared[1].replace("\\\n", " ").split():
            signal = names[alias].strip().removeprefix("\\").replace(" [", "[")
            bit = design.bits[signal]
            value = design.arrival(bit) if keyword == ".inputs" else design.required(bit)
            lines.append(f"{directive} {alias} {value:.2f} {value:.2f}")
    position = text.index("\n.names")
    blif.write_text(text[:position] + "\n" + "\n".join(lines) + text[position:])


def main() -> None:
    script = Path(sys.argv[sys.argv.index("-f") + 1])
    commands = script.read_text()
    match = re.search(r"read_blif \"?([^\s;\"]+)", commands)
    assert match, f"no read_blif in {script}"
    annotate(Path(match[1]), Design(Path(os.environ["ABC_DESIGN"])))
    script.write_text(commands.replace("read_blif", "read_blif -n", 1))
    real = os.environ["ABC_EXE"]
    os.execv(real, [real, *sys.argv[1:]])


main()
