.macro SAVE instruction
    \instruction a0, -16(sp)
    \instruction a1, -20(sp)
    \instruction a2, -24(sp)
    \instruction a3, -28(sp)
    \instruction a4, -32(sp)
    \instruction a5, -36(sp)
.endm

.section .text.mulh,"ax"
.globl __mulh_on_stack, __mulhsu_on_stack, __mulhu_on_stack
__mulh_on_stack:
    SAVE sw
    lw a0, -8(sp)
    lw a1, -12(sp)
    srai a5, a1, 31
    and a5, a5, a0
    j signed_left
__mulhsu_on_stack:
    SAVE sw
    lw a0, -8(sp)
    lw a1, -12(sp)
    li a5, 0
signed_left:
    srai a4, a0, 31
    and a4, a4, a1
    add a5, a5, a4
    j multiply
__mulhu_on_stack:
    SAVE sw
    lw a0, -8(sp)
    lw a1, -12(sp)
    li a5, 0
multiply:
    sw a5, -40(sp)
    srli a2, a0, 16
    srli a3, a1, 16
    slli a0, a0, 16
    srli a0, a0, 16
    slli a1, a1, 16
    srli a1, a1, 16
    mul a4, a0, a1
    mul a1, a2, a1
    mul a0, a0, a3
    mul a2, a2, a3
    srli a4, a4, 16
    add a1, a1, a4
    slli a4, a1, 16
    srli a4, a4, 16
    add a0, a0, a4
    srli a0, a0, 16
    srli a1, a1, 16
    add a0, a0, a1
    add a0, a0, a2
    lw a5, -40(sp)
    sub a0, a0, a5
    sw a0, -8(sp)
    SAVE lw
    ret
