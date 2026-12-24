SECTIONS {
    . = 0;
    .text : { *(.text.entry) *(.text .text.*) *(.rodata .rodata.*) . = ALIGN(4); }
    /DISCARD/ : { *(.comment .note* .riscv.attributes) }
    .forbidden : { *(*) }
    ASSERT(SIZEOF(.forbidden) == 0, "bFLT requires only PC-relative code and constants")
}
ASSERT(_start == 0, "bFLT entry must be the first instruction")
