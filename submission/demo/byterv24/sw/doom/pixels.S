.macro PIXEL two_axes, at
    .insn r 0x0b, 4, \two_axes, a4, zero, a1
    sb a4, \at(a0)
.endm

.macro DRAW name, two_axes, stride, block
.section .text.\name, "ax"
.globl \name
\name:
    mv t1, a2
    mv t2, a2
    mv a2, ra
    mv ra, a3
    mv a3, sp
    mv sp, a4
    addi a5, a5, -\block
    bltz a5, 2f
1:
    .set row, 0
    .rept \block
    PIXEL \two_axes, row * \stride
    .set row, row + 1
    .endr
    addi a0, a0, \block * \stride
    addi a5, a5, -\block
    bgez a5, 1b
2:  addi a5, a5, \block
    blez a5, 4f
3:  PIXEL \two_axes, 0
    addi a0, a0, \stride
    addi a5, a5, -1
    bnez a5, 3b
4:  mv ra, a2
    mv sp, a3
    ret
.endm

DRAW draw_column, 0, 320, 6
DRAW draw_span, 1, 1, 16
