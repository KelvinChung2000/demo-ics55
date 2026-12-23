# byterv, an RV32E CPU for the fabric

byterv is a 32-bit RISC-V core with an 8-bit datapath. It uses 789 of 800 `FABULOUS_LC`, all 5 `MACC_8x8_20`, all 10 `IOBUF` and 2 of 4 `GBUF`. The fabric has no RAM, so programs and data live in an external 64 KB byte-wide memory behind a small address latch.

| Result | Value | Source |
|---|---:|---|
| CoreMark | 2,458,376 cycles per iteration, 0.407 CoreMark/MHz | `task coremark`, RTL and mapped netlist |
| CPI on CoreMark | 8.4 | the same run |
| Clock period | 12.882 ns, 77.6 MHz | `task timing`, ss 125 °C Cworst with clock skew |
| CoreMark at that clock | 31.6 per second | product of the two |

**The clock period is an estimate.** No signoff STA confirms it. `flow/pnr` takes its delays from `../../test/model/timing/Cworst_125C` and leaves out the external memory. CoreMark ran one iteration in simulation, so the score is not a certified one.

## Instruction set

RV32E with `mul`, with these differences. A program must be compiled to avoid them, and `task coremark` shows the flags.

- `x3`, `x4` and `x5` do not exist. LLVM never allocates the first two, and `-ffixed-x5` removes the third.
- `auipc`, `fence`, `ecall`, `ebreak`, `mulh`, `mulhsu` and `mulhu` are not implemented, and neither are interrupts and traps.
- Addresses are 16 bits, execution starts at 0 and a misaligned access is not detected.

## How it works

Every 32-bit value moves as four 8-bit digits, one per clock, so a simple instruction takes one 4-clock frame. Registers are rings that turn once per frame. Registers `x6` to `x15` keep part of each ring in four `MACC_8x8_20` used as delay lines, and the fifth does `mul` and the shifts. A backward branch is predicted taken and a forward one not taken.

## Pads

| Port | Pads, bit 0 first | Direction |
|---|---|---|
| `D[7:0]` | 2, 1, 5, 0, 3, 6, 4, 7 | in and out |
| `C[1:0]` | 9, 8 | out |

Pad `i` is bit `i` of `A_IN_top`, `A_EN_top` and `A_OUT_top` on `eFPGA_top`. The clock enters on `USER_CLK` and the active-high reset on `USER_RESET`.

## Memory bus

The board needs `board/memory_port.v`, or the same logic, in a CPLD or FPGA between the pads and the memory. It samples `C` and `D` on each clock edge and drives `D` in the next cycle after a fetch or a load.

| `C` | Command | Action |
|---|---|---|
| `00` | fetch | Send the next instruction byte, in byte order 0, 2, 1, 3. After an address, start at that address |
| `01` | load | Send the byte at the pointer, then add 1 to the pointer. Restarts an unfinished instruction |
| `10` | address | Shift `D` into the 16-bit pointer, low byte first |
| `11` | store | Write `D` at the pointer, then add 1 to the pointer |

The memory must answer within one clock period, because the port has no wait state. A load, a store and a taken branch each cost two extra 4-clock frames.

## Building and testing

`task` builds every stage and tests each one, in about 5 minutes. A stage's test fails without involving the later stages.

| Task | What it checks |
|---|---|
| `test-rtl` | Block models against the fabric's primitives, each instruction against values computed in Python, 100 random programs against the instruction-set simulator |
| `test-netlist` | The mapped netlist and the RTL top through their pads, 20 random programs each from random power-up state |
| `test-route` | Every pin in the FASM traced to its driver, every truth table, carry and control set against the netlist |
| `test-fabric` | The bitstream on the `eFPGA_top` RTL with the configuration preset, 4 programs |
| `test-spi` | The bitstream loaded over SPI, then one program, about 9 min |
| `coremark` | CoreMark's reference CRCs on RTL, and the same writes from the mapped netlist. Pass `CLANG=` and `LLD=` |

`task pnr` places and routes again into `build/route.fasm`, and `FASM=build/route.fasm` tests that route. Its refinement is limited by wall time, so it does not rebuild `bitstream/byterv.fasm` byte for byte. Yosys does rebuild the netlist exactly. `flow/synth_explore.py` searched for `flow/recipe.abc`.
