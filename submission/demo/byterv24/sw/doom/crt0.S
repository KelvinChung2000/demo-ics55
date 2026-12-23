.section .text.start,"ax"
.globl _start
_start:
    lui a0, %hi(__bss_start)
    addi a0, a0, %lo(__bss_start)
    lui a1, %hi(__bss_end)
    addi a1, a1, %lo(__bss_end)
    j 2f
1:  sw zero, 0(a0)
    addi a0, a0, 4
2:  bltu a0, a1, 1b
    lui sp, 0x800
    j main
