ENTRY(_start)
SECTIONS {
    . = 0;
    .text : { *(.text.start) *(.text .text.*) }
    .rodata : { *(.rodata .rodata.* .srodata .srodata.*) }
    .data : { . = ALIGN(4); *(.data .data.* .sdata .sdata.*) }
    .bss : { . = ALIGN(4); __bss_start = .; *(.sbss .sbss.* .bss .bss.* COMMON) . = ALIGN(4); __bss_end = .; }
    __heap = ALIGN(., 16);
    ASSERT(. < 0x400000, "Doom leaves less than 4 MB of RAM")
    /DISCARD/ : { *(.comment .riscv.attributes .eh_frame*) }
}
