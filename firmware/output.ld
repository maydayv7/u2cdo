motor_set = 0xfa68;

SECTIONS {
    .output 0x18390 : {
        *(.text.ignore_output .text.bounded_rumble)
        *(.text .text.* .rodata .rodata.*)
    }
    .state : { *(.bss .bss.* .data .data.* COMMON) }
    /DISCARD/ : { *(.comment .note.*) }
}

ASSERT(callback == ADDR(.output), "Output callback must be the first instruction")
ASSERT(SIZEOF(.output) > 0 && SIZEOF(.output) <= 0x70, "Output callback exceeds the 1.09 slot")
ASSERT(SIZEOF(.state) == 0, "Output callback needs unallocated RAM")
