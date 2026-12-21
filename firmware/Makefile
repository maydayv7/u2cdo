OUT ?= ../build/firmware
CALLBACKS := ignore_output bounded_rumble
IMAGES := $(addprefix $(OUT)/,$(addsuffix .bin,$(CALLBACKS)))
WARN := -std=c99 -Wall -Wextra -Werror

.PHONY: all check
.SECONDARY:
.DELETE_ON_ERROR:

all: $(IMAGES) $(IMAGES:.bin=.dis)

$(OUT):
	mkdir -p $@

$(OUT)/%.o: %.c output.h Makefile | $(OUT)
	tc32-elf-gcc $(WARN) -Os -ffreestanding -nostdinc -fno-builtin -ffunction-sections -c $< -o $@

$(OUT)/%.elf: $(OUT)/%.o output.ld
	tc32-elf-ld -N -T output.ld -e $* --defsym callback=$* $< -o $@

$(OUT)/%.bin: $(OUT)/%.elf
	tc32-elf-objcopy -O binary --only-section=.output $< $@

$(OUT)/%.dis: $(OUT)/%.elf
	cd $(OUT) && tc32-elf-objdump -d $*.elf > $*.dis

$(OUT)/test_output: test_output.c $(addsuffix .c,$(CALLBACKS)) output.h Makefile | $(OUT)
	$(CC) $(WARN) -O2 $(filter %.c,$^) -o $@

check: all $(OUT)/test_output
	$(OUT)/test_output
	PYTHONPATH=.. python3 -B check.py $(OUT)
	cd $(OUT) && sha256sum --check $(abspath outputs.sha256)
