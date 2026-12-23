import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

LUT_TYPES = ("$lut", "lut4")
ENABLE_FIELD = 6
KNOWN_TYPES = {*LUT_TYPES, "dff", "lc", "MACC_8x8_20", "IOBUF", "GBUF", "SYS_RESET", "USER_CLK", "$scopeinfo"}


def main(source: Path, target: Path, *, global_enables: int) -> None:
    """Write the netlist; the `global_enables` enable nets with most registers go on spare global buffers."""
    [module] = [found for found in json.loads(source.read_text())["modules"].values() if "top" in found["attributes"]]
    cells = module["cells"]
    unknown = {cell["type"] for cell in cells.values()} - KNOWN_TYPES
    assert not unknown, f"cells without a BEL: {sorted(unknown)}"
    names: dict[int, str] = {}
    for name, net in sorted(module["netnames"].items(), key=lambda item: ("$" in item[0], len(item[0]))):
        for index, bit in enumerate(net["bits"]):
            if isinstance(bit, int):
                names.setdefault(bit, name if len(net["bits"]) == 1 else f"{name}[{index}]")
    driver: dict[int, str] = {}
    users: dict[int, list[str]] = defaultdict(list)
    for name, cell in cells.items():
        for port, bits in cell["connections"].items():
            for bit in bits:
                if not isinstance(bit, int):
                    continue
                if cell["port_directions"][port] == "output":
                    driver[bit] = name
                elif port != "PAD":
                    users[bit].append(name)
    lines: list[str] = []
    zero_used = False

    def pin(cell: dict, port: str, index: int = 0) -> str:
        bits = cell["connections"].get(port, [])
        if index >= len(bits) or bits[index] == "x":
            return "-"
        bit = bits[index]
        return {"0": "0", "1": "1"}.get(bit, str(bit)) if isinstance(bit, str) else str(bit)

    def lut_function(cell: dict) -> tuple[int, list[str]]:
        if cell["type"] == "lut4":
            inputs = [pin(cell, "i", k) for k in range(4)]
            init = int(cell["parameters"].get("INIT", "0"), 2)
        else:
            width = int(cell["parameters"]["WIDTH"], 2)
            table = int(cell["parameters"]["LUT"], 2)
            inputs = [pin(cell, "A", k) for k in range(width)] + ["-"] * (4 - width)
            init = sum((table >> (index & ((1 << width) - 1)) & 1) << index for index in range(16))
        for position, net in enumerate(inputs):
            if net in "01":
                keep = int(net) << position
                init = sum((init >> (index & ~(1 << position) | keep) & 1) << index for index in range(16))
                inputs[position] = "-"
        for position in range(4):
            low = [init >> index & 1 for index in range(16) if not index >> position & 1]
            high = [init >> index & 1 for index in range(16) if index >> position & 1]
            if low == high:
                inputs[position] = "-"
        return init, inputs

    merged: set[str] = set()
    for name, cell in cells.items():
        if cell["type"] != "dff":
            continue
        data = pin(cell, "d")
        source_cell = driver.get(int(data)) if data.isdigit() and data not in "01" else None
        init, inputs = 0xAAAA, [data, "-", "-", "-"]
        if data in "01":
            init, inputs = 0xFFFF * int(data), ["-"] * 4
        elif source_cell and cells[source_cell]["type"] in LUT_TYPES and len(users[int(data)]) == 1:
            init, inputs = lut_function(cells[source_cell])
            merged.add(source_cell)
        set_value = int(cell["parameters"].get("SET", "0"), 2)
        lines.append(f"lc {name} {init:04x} 1 {set_value} {pin(cell, 'q')} {pin(cell, 'en')} {pin(cell, 'sr')} - {' '.join(inputs)}")
    for name, cell in cells.items():
        if cell["type"] in LUT_TYPES and name not in merged:
            init, inputs = lut_function(cell)
            output = pin(cell, "Y" if cell["type"] == "$lut" else "o")
            lines.append(f"lc {name} {init:04x} 0 0 {output} 1 0 - {' '.join(inputs)}")
        elif cell["type"] == "lc":
            carry = pin(cell, "ci")
            previous = driver[int(carry)] if carry.isdigit() and carry not in "01" else "-"
            enable, reset = (pin(cell, "en"), pin(cell, "sr")) if int(cell["parameters"].get("FF", "0"), 2) else ("1", "0")
            init = int(cell["parameters"].get("INIT", "0"), 2)
            operands = [pin(cell, "i1"), pin(cell, "i2")]
            carry_used = any(users[bit] for bit in cell["connections"]["co"] if isinstance(bit, int))
            if carry_used:
                zero_used |= "0" in operands
                operands = ["zero" if net == "0" else net for net in operands]
            for position, net in enumerate(("-", *operands, pin(cell, "i3"))):
                if net in "01":
                    keep = int(net) << position
                    init = sum((init >> (index & ~(1 << position) | keep) & 1) << index for index in range(16))
            operands = ["-" if net in "01" else net for net in operands]
            control = "-" if pin(cell, "i3") in "01" else pin(cell, "i3")
            chained = "seed" if previous == "-" else previous
            lines.append(
                f"lc {name} {init:04x} {int(cell['parameters'].get('FF', '0'), 2)} 0 {pin(cell, 'o')} {enable} {reset} {chained} "
                f"- {operands[0]} {operands[1]} {control}"
            )
        elif cell["type"] == "MACC_8x8_20":
            idle = all(pin(cell, f"A{k}") == "0" for k in range(8))
            flags = [parameter for parameter in ("C_REG", "ACC_OUT") if int(cell["parameters"].get(parameter, "0"), 2)]
            pins = [f"A{k}={pin(cell, f'A{k}')}" for k in range(8)]
            pins += [] if idle else [f"B{k}={pin(cell, f'B{k}')}" for k in range(8)]
            pins += [f"C{k}={pin(cell, f'C{k}')}" for k in range(20)]
            pins = [text.replace("=0", "=zero") if text.endswith("=0") else text for text in pins]
            pins += [f"ACC_RST={pin(cell, 'ACC_RST')}", f"EN={pin(cell, 'EN')}"] + [f"Q{k}={pin(cell, f'Q{k}')}" for k in range(20)]
            zero_used |= any(text.endswith("=zero") for text in pins)
            lines.append(f"macc {name} {','.join(flags)} {' '.join(pins)}")
        elif cell["type"] == "IOBUF":
            flags = [parameter for parameter in ("EN_REG", "IN_REG", "OUT_REG") if int(cell["parameters"].get(parameter, "0"), 2)]
            pad = names[cell["connections"]["PAD"][0]]
            pins = [f"IN={pin(cell, 'IN')}", f"EN={pin(cell, 'EN')}", f"OUT={pin(cell, 'OUT')}"]
            lines.append(f"io {pad} {','.join(flags) or '-'} {' '.join(pins)}")
    selects = [bit for bit, name in names.items() if name.startswith("core_i.adr_sel[")]
    lines += [f"gated {name} {' '.join(map(str, selects))}" for name in cells if name.startswith("core_i.address.bits[")]
    if zero_used:
        lines.append("lc zero 0000 0 0 zero 1 0 - - - - -")
    clock = next(pin(cell, "OUT") for name, cell in cells.items() if name == "clk_buf_i")
    reset = next(pin(cell, "OUT") for name, cell in cells.items() if name == "reset_buf_i")
    lines += [f"clock {clock}", f"reset {reset}"]
    enables = Counter(line.split()[ENABLE_FIELD] for line in lines if line.startswith("lc "))
    lines += [f"global {net}" for net, _ in Counter({net: n for net, n in enables.items() if net not in "01"}).most_common(global_enables)]
    lines += [f"net {bit} {name.replace(' ', '')}" for bit, name in names.items()]
    target.write_text("\n".join(lines) + "\n")
    print(sum(line.startswith("lc ") for line in lines), "LCs")


main(Path(sys.argv[1]), Path(sys.argv[2]), global_enables=int(sys.argv[3]))
