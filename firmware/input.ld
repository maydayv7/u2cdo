ENTRY(send_input)
notify_input = 0x1458c;
finish_input = 0x1abc;

SECTIONS {
    .input 0xb908 : {
        *(.text.send_input)
        *(.text .text.* .rodata .rodata.*)
    }
    .state : { *(.bss .bss.* .data .data.* COMMON) }
    /DISCARD/ : { *(.comment .note.*) }
}

ASSERT(send_input == ADDR(.input), "Input packer must be the first instruction")
ASSERT(SIZEOF(.input) > 0 && ADDR(.input) + SIZEOF(.input) <= 0xbad4, "Input packer exceeds the 1.09 slot")
ASSERT(SIZEOF(.state) == 0, "Input packer needs unallocated RAM")
