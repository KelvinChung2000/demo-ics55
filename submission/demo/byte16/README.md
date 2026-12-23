# byte16, a 16-bit CPU for the fabric

byte16 is a 16-bit CPU with its own instruction set and C compiler. It uses 795 of 800 `FABULOUS_LC`, all 5 `MACC_8x8_20`, all 10 `IOBUF` and all 4 `GBUF`. Programs and data live in an external 64 KB byte-wide memory, as for [byterv](../byterv/README.md), the RV32E CPU that shares its router and cell models.

| Result | byte16 | byterv | Source |
|---|---:|---:|---|
| CoreMark, LLVM 22 for both | 1,073,724 cycles | 2,109,072 cycles | RTL simulation, one iteration |
| Clock period | 12.704 ns | 12.882 ns | `task timing`, ss 125 °C Cworst with clock skew |
| Time per iteration | 13.64 ms | 27.17 ms | product of the two |

**The clock period is an estimate.** No signoff STA confirms it, and it leaves out the external memory. The `byterv` cycle count is for a build with the same LLVM version and passes as byte16, which `byterv`'s own `task coremark` does not make. CoreMark ran one iteration in simulation, so the score is not a certified one.

## Instruction set

There are 16 registers of 16 bits. `r15` is the stack pointer, `r14` the link register and `r8` to `r13` are callee-saved. `T` is a one-bit flag. `int` and pointers are 16 bits, `long` is 32 bits.

An instruction is two bytes, `{m, n}` then `{major, k}`. A literal adds two bytes.

| Major | Instructions |
|---|---|
| 0 | `mov and or xor movt tst ceq add adds addc cltu clts cltuc cltsc`, register to register |
| 1 | `mul mfhi jmpr sub subs subc subx` |
| 2 | Major 0 with a 16-bit literal, and `addt` |
| 4 to 7 | `stw ldw stb ldb` with an offset of 0 to 31 bytes, 0 to 15 for bytes |
| 8 | Branches on `T` with a slot, and far branches and calls with a 16-bit target |
| 9 to 15 | `addi addis movi andi ceqi cltui shri` with an 8-bit immediate |

An ALU instruction takes 2 clocks, a word load or store 6, a byte load 6, a byte store 5, `mul` and `shri` 4, a near branch 4 if taken inside its 256-byte page, 5 if taken to another page and 3 if not taken. The instruction after a load must not read `T`. `compiler/isa.py` holds the encoding and `test/iss.h` the exact behaviour. There are no traps and no misaligned word accesses.

## Pads and memory bus

Pad `i` is bit `i` of `A_IN_top`, `A_EN_top` and `A_OUT_top` on `eFPGA_top`; `bitstream/byte16.place` gives the pad of each port. The clock enters on `USER_CLK`. **Hold the active-high `USER_RESET` for at least 8 clocks.** Every test does so, and shorter resets are not tested.

The board needs `board/memory_port.v`, or the same logic. It is not the `byterv` one.

| `C` | Command | Action |
|---|---|---|
| `00` | fetch | Send the next instruction byte. After an address, start there. After its low byte alone, start there in the same page |
| `01` | load | Send the bytes at the address, then the instruction byte read during the address |
| `1x` | address | Take `D`, first a turnaround cycle, then the low and the high byte. `C[0]` is 1 for a store, then 1 for a byte |

After the address of a store, `D` holds the data for one or two cycles and the latch ignores `C`.

## Interrupts

The latch makes interrupts, so they use no logic in the fabric. At a taken branch it can send a jump to the handler in place of the program. `irq` is a level, synchronous to `clk`, that stays high until the handler clears its source.

A C program defines `void interrupt(void)`, and the compiler adds the code that saves the registers and `T`. Writing 1 to `0xfff3` enables interrupts and 0 disables them. The vector is at `0xfff0`, and a write to `0xfff2` makes the next jump return. A block of code with no taken branch is never interrupted.

## Compiling

`uv run --script compiler/cli.py main.c -o main` writes `main.bin`, `main.map` and `main.s`. It needs a `clang` with the msp430 target, in `CLANG` or `--clang`. LLVM does the C front end and the machine-independent passes, and `compiler/` the rest. It rejects floating point and 64-bit integers. There is no heap and no C library beyond `sw/runtime.c`. A program writes text to `0xfff8` and ends when `main` returns.

## Building and testing

`task CLANG=...` builds every stage and tests each one. The tools are yosys, verilator, iverilog, cargo, uv and gcc.

| Task | What it checks |
|---|---|
| `test-rtl` | 100 random C programs, 24 idioms, 5 variadic calls and 5 C features against the host compiler, and the RTL against the simulator in lockstep, also with interrupts at random times |
| `test-netlist` | The mapped netlist and the RTL top through their pads, 20 programs each from random power-up state |
| `test-route` | Every pin in the FASM traced to its driver, every truth table, carry and control set against the netlist |
| `test-fabric` | The bitstream on the `eFPGA_top` RTL with the configuration preset, 4 programs |
| `test-spi` | The bitstream loaded over SPI, then one program |
| `coremark` | CoreMark's reference CRCs on RTL, and the same writes from the mapped netlist |
| `timing` | Nothing. It prints the clock period and the worst paths of the FASM |
| `pnr` | Nothing. It makes a new route in `build/route.fasm`; test it with `FASM=build/route.fasm` |
