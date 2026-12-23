.section .text.start,"ax"
.globl _start
_start:
    .irp register, ra, s0, s1, a0, a1, a2, a3, a4, a5
    li \register, 0
    .endr
    lui a0, %hi(__bss_start)
    addi a0, a0, %lo(__bss_start)
    lui a1, %hi(__bss_end)
    addi a1, a1, %lo(__bss_end)
    j 2f
1:  sw zero, 0(a0)
    addi a0, a0, 4
2:  bltu a0, a1, 1b
    lui sp, 0x10
    addi sp, sp, -16
    jal ra, main
    lui a0, 0x10
    sb zero, -4(a0)
3:  j 3b
