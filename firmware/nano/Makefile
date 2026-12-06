# Build and flash the andon firmware onto an Arduino Nano.
#   make            build main.hex
#   make flash      flash it (PORT=/dev/ttyUSB0 by default)
#
# Most Nano clones ship the old bootloader (57600 baud). If flashing fails
# with "not in sync", try: make flash UPLOAD_BAUD=115200

MCU         = atmega328p
F_CPU       = 16000000UL
PORT       ?= /dev/ttyUSB0
UPLOAD_BAUD ?= 57600

CFLAGS = -mmcu=$(MCU) -DF_CPU=$(F_CPU) -Os -Wall -Wextra -std=gnu11

all: main.hex

main.elf: main.c
	avr-gcc $(CFLAGS) -o $@ $<
	avr-size --mcu=$(MCU) $@

main.hex: main.elf
	avr-objcopy -O ihex -R .eeprom $< $@

flash: main.hex
	avrdude -p m328p -c arduino -P $(PORT) -b $(UPLOAD_BAUD) -D -U flash:w:main.hex:i

clean:
	rm -f main.elf main.hex

.PHONY: all flash clean
