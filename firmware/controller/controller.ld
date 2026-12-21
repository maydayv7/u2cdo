motor_set = 0xfa68;
notify_input = 0x1458c;
finish_input = 0x1abc;
led_driver = 0xd36c;
save_settings = 0xd538;
stock_chords = 0xcfa4;
stock_vendor_a = 0xf56c;
stock_vendor_b = 0xf594;
flash_unlock = 0xbd00;
flash_erase = 0xfe98;
stock_crc = 0xaf80;
stock_limit = 0x890;
stock_isqrt = 0x84c;
stock_scan = 0xc3a8;
stock_save_mappings = 0xd7d4;
stock_idle = 0xd190;
stock_connected_bt = 0xa28c;
stock_connected_24g = 0xe088;
stock_da58 = 0xda58;
stock_reboot = 0xd056;
stock_sweep = 0xb388;
stock_send = 0xeb7c;
stock_clear = 0x103f8;
__udivsi3 = 0x850c;
__divsi3 = 0x8504;

SECTIONS
{
    .wdog 0x20 : AT(0x6020) { *(.text.rest_main_poll) *(.text.rest_poll) }
    .hstickl 0xa90 : AT(0x6a90) { *(.hstickl) }
    .hstickr 0xabc : AT(0x6abc) { *(.hstickr) }
    .sram 0x1210 : AT(0x7210) { *(.text.scan_hook) *(.text.trigger) *(.text.remap_buttons) }
    .stall 0x248c : AT(0x848c) { *(.text.stall_hook) }
    .battpct 0x9cec : { *(.text.battery_pct) *(.rodata.PCT_AT) }
    .hbuzza 0xa0f8 : { *(.hbuzza) }
    .hsweep 0xa2dc : { *(.hsweep) }
    .hidletask 0xa480 : { *(.hidletask) }
    .resthook 0xa484 : { *(.resthook) }
    .hstall 0xa4ae : { *(.hstall) }
    .hpcta 0xb5b6 : { *(.hpcta) }
    .hpctb 0xb5c0 : { *(.hpctb) }
    .input 0xb908 : { *input.o(.text.send_input .text* .rodata*) }
    .hscan 0xc910 : { *(.hscan) }
    .hidle 0xd1c8 : { *(.hidle) }
    .ringhook 0xd4f0 : { *(.ringhook) }
    .hbuzzb 0xdaa8 : { *(.hbuzzb) }
    .hgamea 0xdce6 : { *(.hgamea) }
    .hunplug 0xea88 : { *(.hunplug) }
    .hgameb 0xeaf4 : { *(.hgameb) }
    .vhooka 0xf83c : { *(.vhooka) }
    .vhookb 0xf842 : { *(.vhookb) }
    .hota 0x178cc : { *(.hota) }
    .rumble 0x18390 : { *rumble.o(.text.rumble) }
    .ringtail 0x18400 : { *(.text*) *(.rodata*) *(.battans) }
    .rest : { *(.text*) *(.data*) *(.bss*) *(COMMON) }
    /DISCARD/ : { *(.comment) }
}
ASSERT(send_input == 0xb908 && SIZEOF(.input) <= 0x1cc, "Input packer exceeds its slot")
ASSERT(rumble == 0x18390 && SIZEOF(.rumble) <= 0x70, "Rumble exceeds its slot")
ASSERT(SIZEOF(.sram) <= 0x12d0 - 0x1210, "scan_hook outside the dead RAM code at 0x1210")
ASSERT(SIZEOF(.ringtail) <= 0x18ff0 - 0x18400, "the Home ring's code overflows the blank area")
ASSERT(SIZEOF(.ringhook) == 4 && SIZEOF(.vhooka) == 4 && SIZEOF(.vhookb) == 4 && SIZEOF(.resthook) == 4 && SIZEOF(.hstall) == 4, "unexpected hook size")
ASSERT(rest_main_poll == 0x20 && SIZEOF(.wdog) <= 0xb4 - 0x20, "the watchdog outside the dead RAM code at 0x20")
ASSERT(stall_hook == 0x248c && SIZEOF(.stall) <= 0x2500 - 0x248c, "stall_hook outside the dead RAM code at 0x248c")
ASSERT(SIZEOF(.hgamea) == 4 && SIZEOF(.hgameb) == 4 && SIZEOF(.hbuzza) == 4 && SIZEOF(.hbuzzb) == 4 && SIZEOF(.hidle) == 4 && SIZEOF(.hstickl) == 4 && SIZEOF(.hstickr) == 4 && SIZEOF(.hscan) == 4, "a settings hook isn't one tjl")
ASSERT(SIZEOF(.battpct) <= 0x9d40 - 0x9cec, "battery_pct outside the dead count-leading-zeros and ffs at 0x9cea")
ASSERT(SIZEOF(.hpcta) == 2 && SIZEOF(.hpctb) == 4, "the percentage hooks aren't one tj and one tjl")
ASSERT(SIZEOF(.rest) == 0, "unplaced code or data")
