OUT ?= ../build/firmware
CALLBACKS := ignore_output bounded_rumble
IMAGES := $(addprefix $(OUT)/,$(addsuffix .bin,$(CALLBACKS) input))
WARN := -std=c99 -Wall -Wextra -Werror

.PHONY: all check bundle
.SECONDARY:
.DELETE_ON_ERROR:

all: $(IMAGES) $(IMAGES:.bin=.dis) $(OUT)/report_map.bin

$(OUT):
	mkdir -p $@

$(OUT)/input.o: input.h
$(addprefix $(OUT)/,$(addsuffix .o,$(CALLBACKS))): output.h

$(OUT)/%.o: %.c Makefile | $(OUT)
	tc32-elf-gcc $(WARN) -Os -ffreestanding -nostdinc -fno-builtin -ffunction-sections -c $< -o $@

$(OUT)/input.elf: $(OUT)/input.o input.ld
	tc32-elf-ld -N -T input.ld $< -o $@

$(OUT)/%.elf: $(OUT)/%.o output.ld
	tc32-elf-ld -N -T output.ld -e $* --defsym callback=$* $< -o $@

$(OUT)/%.bin: $(OUT)/%.elf
	tc32-elf-objcopy -O binary --only-section=.output --only-section=.input $< $@

$(OUT)/%.dis: $(OUT)/%.elf
	cd $(OUT) && tc32-elf-objdump -d $*.elf > $*.dis

$(OUT)/report_map.bin: report_map.py | $(OUT)
	python3 -B $< $@

$(OUT)/test_input: test_input.c input.c input.h Makefile | $(OUT)
	$(CC) $(WARN) -O2 -DHOST_TEST $(filter %.c,$^) -o $@

$(OUT)/test_output: test_output.c $(addsuffix .c,$(CALLBACKS)) output.h Makefile | $(OUT)
	$(CC) $(WARN) -O2 $(filter %.c,$^) -o $@

bundle: all
	cd $(OUT) && sha256sum --check $(abspath outputs.sha256)
	python3 -B bundle.py $(OUT) > $(OUT)/_tc32.py
	cp $(OUT)/_tc32.py ../u2cdo/_tc32.py

check: all $(OUT)/test_output $(OUT)/test_input
	$(OUT)/test_output > $(OUT)/output.samples
	$(OUT)/test_input > $(OUT)/input.samples
	python3 -B bundle.py $(OUT) | cmp - ../u2cdo/_tc32.py
	PYTHONPATH=.. python3 -B check.py $(OUT)
	cd $(OUT) && sha256sum --check $(abspath outputs.sha256)
