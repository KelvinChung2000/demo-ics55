ENTRY(_start)
SECTIONS {
    . = 0;
    .text : { *(.text.start) *(.text .text.*) }
    .rodata : { *(.rodata .rodata.* .srodata .srodata.*) }
    .data : { . = ALIGN(4); *(.data .data.* .sdata .sdata.*) }
    .bss : { . = ALIGN(4); __bss_start = .; *(.sbss .sbss.* .bss .bss.* COMMON) . = ALIGN(4); __bss_end = .; }
    ASSERT(. < 0xe000, "image leaves less than 8 KB of stack")
    /DISCARD/ : { *(.comment .riscv.attributes .eh_frame*) }
}
