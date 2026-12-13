MCU = atmega32u4
F_CPU = 16000000UL
CFLAGS = -mmcu=$(MCU) -DF_CPU=$(F_CPU) -Os -Wall -Wextra -std=gnu11
TARGET = cloudio_spi
BACKUP_HEX ?= $(HOME)/cloudio_backup/flash.hex

all: $(TARGET).hex

$(TARGET).elf: $(TARGET).c
	avr-gcc $(CFLAGS) -o $@ $<
	avr-size --format=avr --mcu=$(MCU) $@

$(TARGET).hex: $(TARGET).elf
	avr-objcopy -O ihex -R .eeprom $< $@

flash: $(TARGET).hex
	sudo pinctrl set 18 op dl
	sudo pinctrl set 9,10,11 a0
	sudo pinctrl set 7 ip pn
	sudo pinctrl set 23 op dl
	sudo pinctrl set 24 op dh
	sudo avrdude -c linuxspi -P /dev/spidev0.0:/dev/gpiochip0:7 -p m32u4 -B 20kHz -U flash:w:$(TARGET).hex:i
	sudo pinctrl set 7 op dh

restore:
	sudo pinctrl set 18 op dl
	sudo pinctrl set 9,10,11 a0
	sudo pinctrl set 7 ip pn
	sudo pinctrl set 23 op dl
	sudo pinctrl set 24 op dh
	sudo avrdude -c linuxspi -P /dev/spidev0.0:/dev/gpiochip0:7 -p m32u4 -B 20kHz -U flash:w:$(BACKUP_HEX):i
	sudo pinctrl set 23 op dl
	sudo pinctrl set 24 op dl
	sudo pinctrl set 7 ip pn

clean:
	rm -f $(TARGET).elf $(TARGET).hex
