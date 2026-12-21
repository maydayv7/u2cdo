OUT ?= ../build/firmware
WARN := -std=c99 -Wall -Wextra -Werror
HOOKS := ringhook vhooka vhookb hgamea hgameb hbuzza hbuzzb hidle \
         hstickl hstickr hscan hidletask hunplug hota hsweep resthook hstall \
         battpct hpcta hpctb wdog stall sram ringtail input rumble
MODULES := ring settings power battery hooks input rumble
OBJECTS := $(addprefix $(OUT)/,$(addsuffix .o,$(MODULES)))

.PHONY: all check bundle
.SECONDARY:
.DELETE_ON_ERROR:

all: $(OUT)/report_map.bin $(OUT)/controller.dis \
     $(addprefix $(OUT)/,$(addsuffix .bin,$(HOOKS)))

$(OUT):
	mkdir -p $@

$(OUT)/input.o: input.h
$(OUT)/rumble.o: output.h

$(OUT)/%.o: %.c Makefile | $(OUT)
	tc32-elf-gcc $(WARN) -Os -ffreestanding -nostdinc -fno-builtin -ffunction-sections -c $< -o $@

$(OUT)/%.dis: $(OUT)/%.elf
	cd $(OUT) && tc32-elf-objdump -d $*.elf > $*.dis

$(OUT)/report_map.bin: report_map.py | $(OUT)
	python3 -B $< $@

$(OUT)/hooks.o: controller/hooks.s | $(OUT)
	tc32-elf-as $< -o $@

$(OUT)/%.o: controller/%.c controller/settings.h Makefile | $(OUT)
	tc32-elf-gcc -Wall -Werror -Os -ffreestanding -nostdinc -fno-builtin -ffunction-sections -fdata-sections -c $< -o $@

$(OUT)/controller.elf: $(OBJECTS) controller/controller.ld
	tc32-elf-ld -N -T controller/controller.ld $(OBJECTS) -o $@

$(addprefix $(OUT)/,$(addsuffix .bin,$(HOOKS))): $(OUT)/%.bin: $(OUT)/controller.elf
	tc32-elf-objcopy -O binary -j .$* $< $@

$(OUT)/test_settings: controller/test_settings.c controller/test_runtime.c controller/settings.c \
                     controller/power.c controller/ring.c controller/battery.c controller/settings.h \
                     input.c input.h rumble.c output.h Makefile | $(OUT)
	$(CC) -std=gnu99 -Wall -Werror -O2 -DHOST -DHOST_TEST $(filter %.c,$^) -o $@

$(OUT)/test_input: test_input.c input.c input.h Makefile | $(OUT)
	$(CC) $(WARN) -O2 -DHOST_TEST $(filter %.c,$^) -o $@

$(OUT)/test_output: test_output.c rumble.c output.h Makefile | $(OUT)
	$(CC) $(WARN) -O2 $(filter %.c,$^) -o $@

bundle: all
	cd $(OUT) && sha256sum --check $(abspath outputs.sha256)
	python3 -B bundle.py $(OUT) > $(OUT)/_tc32.py
	cp $(OUT)/_tc32.py ../u2cdo/_tc32.py

check: all $(OUT)/test_output $(OUT)/test_input $(OUT)/test_settings
	$(OUT)/test_settings
	$(OUT)/test_output > $(OUT)/output.samples
	$(OUT)/test_input > $(OUT)/input.samples
	python3 -B bundle.py $(OUT) | cmp - ../u2cdo/_tc32.py
	PYTHONPATH=.. python3 -B check.py $(OUT)
	cd $(OUT) && sha256sum --check $(abspath outputs.sha256)
