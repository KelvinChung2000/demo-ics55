# byterv24, a CPU that plays Doom on the fabric

byterv24 is a 32-bit RISC-V core with an 8-bit datapath, 24-bit addresses and two instructions made for Doom. It uses 787 of 800 `FABULOUS_LC`, all 5 `MACC_8x8_20`, all 10 `IOBUF` and 2 of 4 `GBUF`. The fabric has no RAM, so code, data and the screen live in an external 16 MB byte-wide memory behind a small address latch.

| Result | Value | Source |
|---|---:|---|
| Doom, 320 by 200, full detail | 13.0 frames per second | `task doom`, mean of the first 5,000 frames of `demo1` |
| Clock cycles per frame | 6,730,130 | the same run |
| Clock period | 11.450 ns, 87.3 MHz | `task timing`, ss 125 °C Cworst with clock skew |

**The frame rate is an estimate.** It multiplies simulated cycles by a clock period that no signoff STA confirms and that leaves out the external memory. `task test-doom` runs the first 40 frames on the RTL, on the mapped netlist and on the clock model of `task doom`. All three give the same cycles and pictures.

**The clock period relies on the four one-hot phases.** `byterv/flow/pnr` works out which paths a phase blocks and leaves them out. Without these exceptions the longest path is 18.9 ns, which gives 7.9 frames per second, so an STA run needs them as multicycle or false paths.

## Instruction set

RV32E with `mul` and two custom loads, with these differences.

- `x3`, `x4` and `x5` do not exist. LLVM never allocates the first two, and `-ffixed-x5` removes the third.
- `jal` and `jalr` can link only to `x0` or `x1`, which is all that a compiler emits.
- `mulh`, `mulhsu` and `mulhu` are not implemented. `sw/doom/mulh.inc` replaces each with a call when it is put in front of the assembly.
- `ecall`, `ebreak`, interrupts and traps are not implemented, and a misaligned access is not detected.
- The bus carries the low 24 address bits. Execution starts at 0.

### Custom loads

Both use opcode `0x0b` with the R-type fields. In assembly, write `.insn r 0x0b, funct3, funct7, rd, rs1, rs2`.

| Instruction | Fields | Action |
|---|---|---|
| Indexed load | `rs1` not `x0`, `funct3` as in `LOAD`, `funct7` 0 | `rd = mem[rs1 + rs2]` |
| Texel load | `rs1` is `x0`, `funct3` 4, `funct7` 0 or 1 | `rd = mem[x7 \| mem[rs2 + index]]`, then `x1 = x1 + x2` |

The texel load reads a texture, looks the byte up in a colour map and moves to the next texel. `index` is `x1 >> 25` for a wall or sprite column. With `funct7` 1 it is `(x1 >> 25) \| (x1 & 0xff00)`, for a floor. **`x6` and `x7` must both hold the address of the colour map, aligned to 256 bytes, and `rd` must not be `x1`.**

## How it works

The core comes from [byterv](../byterv/README.md) and keeps its registers, multiplier and shifter. Every 32-bit value moves as four 8-bit digits in one 4-clock frame. The program counter is now such a value too: it turns in a ring of four 8-bit registers past one 8-bit adder.

The ALU computes every address, and `x1` takes its return address straight from the ring. That replaces three parallel 14-bit adders and multiplexers, so 24-bit addresses, 1-frame `lui` and `auipc` fit in fewer cells than byterv's 16-bit ones.

| Instruction | Frames |
|---|---:|
| `add`, `sub`, logic, `lui`, `auipc` | 1 |
| `slt`, shift by a constant | 2 |
| Shift by a register | 3 |
| Load, store, `jal`, `jalr` | 3 |
| Branch, not taken and taken | 2 and 4 |
| Indexed load | 3 |
| Texel load | 5 |
| `mul` | 6 |

An arithmetic right shift by more than 24 takes one more frame.

The texel load needs no shifter. When the ALU wants digit 0, the top digit of `x1` is one flip-flop further round its ring, so 8 multiplexers give `x1 >> 25`. The ALU adds `x2` to `x1` while the address goes out, and forms the colour-map address while the texel comes in.

## Doom

`sw/doom` ports [doomgeneric](https://github.com/ozkl/doomgeneric) and runs the shareware `doom1.wad`. Both are fetched, not stored here. The first demo uses 3 MB of RAM. The program reads the WAD in place. It has no sound and saves no games.

| Address | Content |
|---|---|
| `0x000000` | 8 MB RAM: program from 0, stack down from `0x800000` |
| `0x800000` | `doom1.wad`, 4,196,020 bytes, read only |
| `0xffffe0` | Console, write a byte |
| `0xffffe4` | Exit code, write |
| `0xffffe8` | Milliseconds since reset, read |
| `0xffffec` | Key: bits 7 to 0 code, bit 8 down, bit 9 valid. Write to take the next one |
| `0xfffff0` | Address of 256 colours, `0x00RRGGBB`, write |
| `0xfffff4` | Address of a finished frame, 1 byte per pixel, write |
| `0xfffff8` | Mode, read: 0 title and menu, 1 start in E1M1, 2 time `demo1` |

The board copies the frame out of RAM when its address is written. `draw.c`, `divide.c` and `fixed.c` replace Doom's two texture loops, its division and its fixed-point arithmetic, and give the same pixels.

`pixels.S` draws a pixel with a texel load and a store, 32 clocks. `draw.c` keeps a 64 KB copy of each floor texture, so that the index needs no masks. `fuse.py` rewrites clang's assembly to use the indexed load.

## Pads

| Port | Pads, bit 0 first | Direction |
|---|---|---|
| `D[7:0]` | 5, 7, 2, 8, 9, 6, 3, 4 | in and out |
| `C[1:0]` | 0, 1 | out |

Every pad registers its input, output and enable. `board/memory_port.v` is the board-side latch.

| `C` | Command | Action |
|---|---|---|
| `00` | fetch | Send the next instruction byte, in byte order 0, 2, 1, 3. After an address, start at that address |
| `01` | load | Send the byte at the pointer, then add 1 to the pointer. Restarts an unfinished instruction |
| `10` | address | Shift `D` into the 24-bit pointer, low byte first |
| `11` | store | Write `D` at the pointer, then add 1 to the pointer |

The memory must answer within one clock period, because the port has no wait state. A `load` command can read bytes that no instruction asked for, so a read must have no side effect.

## Building and testing

`task` builds every stage and tests each one. Pass `CLANG=` and `LLD=` to the two Doom tasks.

| Task | What it checks |
|---|---|
| `test-rtl` | Each instruction against values computed in Python, 150 random programs against the instruction-set simulator |
| `test-netlist` | The mapped netlist and the RTL top through their pads, 20 random programs each from random power-up state |
| `test-route` | Every pin in the FASM traced to its driver, every truth table, carry and control set against the netlist, and no ring of unused multiplexers |
| `test-fabric` | The bitstream on the `eFPGA_top` RTL with the configuration preset, 4 programs |
| `test-spi` | The bitstream loaded over SPI, then one program, about 9 min |
| `test-doom` | 40 frames of Doom on the RTL, the mapped netlist and the clock model |

`task doom MODE=1` plays instead of timing. `task pnr` places and routes again into `build/route.fasm`, and `FASM=build/route.fasm` tests that route.
