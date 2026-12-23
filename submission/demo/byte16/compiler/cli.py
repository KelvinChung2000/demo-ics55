# /// script
# requires-python = ">=3.12"
# dependencies = ["llvmlite==0.50.0", "typer>=0.27", "loguru>=0.7"]
# ///
"""Compile C for byte16: out.bin is the memory image, out.map the symbols and out.s the listing."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from driver import compile_module
from frontend import Source, optimise_modules, to_ir
from loguru import logger

RUNTIME = Path(__file__).resolve().parent.parent / "sw/runtime.c"
app = typer.Typer(add_completion=False)


@app.command()
def main(
    sources: Annotated[list[Path], typer.Argument(exists=True, dir_okay=False, help="C files; the runtime is added.")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Path of the outputs, without a suffix.")],
    clang: Annotated[str, typer.Option(envvar="CLANG", help="A clang with the msp430 target.")] = "clang",
    flag: Annotated[list[str] | None, typer.Option("--flag", "-f", help="A flag for clang, such as -Iinclude.")] = None,
    unroll: Annotated[int, typer.Option(min=1, help="Unroll count of loops that rotate values.")] = 3,
) -> None:
    """Compile and link C files into a byte16 memory image."""
    flags = [f"-I{RUNTIME.parent}", *(flag or [])]
    inputs = [*(Source(path) for path in sources), Source(RUNTIME, flags=("-fno-builtin",))]
    compiled = compile_module(
        optimise_modules([to_ir(source, clang=clang, flags=flags) for source in inputs], unroll=unroll)
    )
    output.with_suffix(".bin").write_bytes(compiled.image)
    output.with_suffix(".map").write_text(
        "".join(f"{address:04x} {name}\n" for name, address in compiled.symbols.items())
    )
    output.with_suffix(".s").write_text(compiled.listing + "\n")
    logger.info("{} bytes, {} spill slots", len(compiled.image), sum(compiled.spill_slots.values()))


if __name__ == "__main__":
    app()
