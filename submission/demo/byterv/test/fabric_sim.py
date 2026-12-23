import re
import sys
from pathlib import Path

LOGIC_COLUMNS = (1, 2, 3, 4, 5, 7, 8, 9, 10, 11)
ROWS = range(1, 11)
MACC_COLUMN = 6
PAD_TILES = [f"X12Y{y}" for y in reversed(ROWS)]
PORTS = [f"D[{bit}]" for bit in range(8)] + [f"C[{bit}]" for bit in range(2)]


def pad_list(placement: Path) -> str:
    tile = {name: site.split(".")[0] for site, name in (line.split() for line in placement.read_text().splitlines())}
    return "`define PAD_LIST {" + ", ".join(f"8'd{PAD_TILES.index(tile[port])}" for port in reversed(PORTS)) + "}\n"


def configuration_overrides(fabric: Path) -> str:
    tiles = re.findall(r"^\(\* keep \*\) \w+ (Tile_(X\d+Y\d+)_\w+) \($", fabric.read_text(), re.MULTILINE)
    assert tiles, f"{fabric} holds no border tiles"
    return "".join(f"defparam fabric.fabric.{name}.Emulate_Bitstream = `Tile_{tile}_Emulate_Bitstream;\n" for name, tile in tiles)


def power_up() -> str:
    state = [f"Tile_X{x}Y{y}_LUT4x8_ha.Inst_L{bel}_FABULOUS_LC.LUT_flop" for x in LOGIC_COLUMNS for y in ROWS for bel in "ABCDEFGH"]
    macc = "Tile_X{x}Y{y}_MACC.Tile_X0Y1_MACC_bot.Inst_MACC_8x8_20.{register}"
    state += [macc.format(x=MACC_COLUMN, y=y, register=r) for y in ROWS[::2] for r in ("A_q", "B_q", "C_q", "ACC")]
    for tile in PAD_TILES:
        state += [f"Tile_{tile}_E_IO.Inst_A_IOBUF.{register}" for register in ("EN_q", "IN_q", "OUT_top_q")]
    return "task power_up;\n" + "".join(f"fabric.fabric.{register} = $urandom(power_up_seed);\n" for register in state) + "endtask\n"


def main(placement: Path, submission: Path, header: Path) -> None:
    out = header.parent
    (out / "pads.vh").write_text(pad_list(placement))
    (out / "border_tiles.vh").write_text(configuration_overrides(submission / "rtl/eFPGA/eFPGA.v"))
    (out / "power_up.vh").write_text(power_up())
    sources = [line for line in (submission / "rtl/filelist.f").read_text().split() if line]
    (out / "rtl.f").write_text(f"{header}\n" + "".join(f"{submission / source}\n" for source in sources))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
