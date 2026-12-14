#!/usr/bin/env python3
"""Standalone Python driver for GraspIO Cloudio HAT (using cloudio_spi AVR firmware)."""

import atexit
import subprocess
import time
import smbus
import spidev


def _crc8(data):
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if (crc & 0x80) else (crc << 1) & 0xFF
    return crc


def _pinctrl(*args):
    subprocess.run(["pinctrl"] + list(args), check=True, stdout=subprocess.DEVNULL)


def _pin_level(pin):
    out = subprocess.check_output(["pinctrl", "lev", str(pin)], text=True)
    return int(out.strip())


# Compact 5x7 ASCII font (0x20 .. 0x7E), 5 columns LSB-top per character
_FONT5X7 = [
    [0x00,0x00,0x00,0x00,0x00],[0x00,0x00,0x5F,0x00,0x00],[0x00,0x07,0x00,0x07,0x00],[0x14,0x7F,0x14,0x7F,0x14],
    [0x24,0x2A,0x7F,0x2A,0x12],[0x23,0x13,0x08,0x64,0x62],[0x36,0x49,0x55,0x22,0x50],[0x00,0x05,0x03,0x00,0x00],
    [0x00,0x1C,0x22,0x41,0x00],[0x00,0x41,0x22,0x1C,0x00],[0x14,0x08,0x3E,0x08,0x14],[0x08,0x08,0x3E,0x08,0x08],
    [0x00,0x50,0x30,0x00,0x00],[0x08,0x08,0x08,0x08,0x08],[0x00,0x60,0x60,0x00,0x00],[0x20,0x10,0x08,0x04,0x02],
    [0x3E,0x51,0x49,0x45,0x3E],[0x00,0x42,0x7F,0x40,0x00],[0x42,0x61,0x51,0x49,0x46],[0x21,0x41,0x45,0x4B,0x31],
    [0x18,0x14,0x12,0x7F,0x10],[0x27,0x45,0x45,0x45,0x39],[0x3C,0x4A,0x49,0x49,0x30],[0x01,0x71,0x09,0x05,0x03],
    [0x36,0x49,0x49,0x49,0x36],[0x06,0x49,0x49,0x29,0x1E],[0x00,0x36,0x36,0x00,0x00],[0x00,0x56,0x36,0x00,0x00],
    [0x08,0x14,0x22,0x41,0x00],[0x14,0x14,0x14,0x14,0x14],[0x00,0x41,0x22,0x14,0x08],[0x02,0x01,0x51,0x09,0x06],
    [0x32,0x49,0x79,0x41,0x3E],[0x7E,0x11,0x11,0x11,0x7E],[0x7F,0x49,0x49,0x49,0x36],[0x3E,0x41,0x41,0x41,0x22],
    [0x7F,0x41,0x41,0x22,0x1C],[0x7F,0x49,0x49,0x49,0x41],[0x7F,0x09,0x09,0x09,0x01],[0x3E,0x41,0x49,0x49,0x7A],
    [0x7F,0x08,0x08,0x08,0x7F],[0x00,0x41,0x7F,0x41,0x00],[0x20,0x40,0x41,0x3F,0x01],[0x7F,0x08,0x14,0x22,0x41],
    [0x7F,0x40,0x40,0x40,0x40],[0x7F,0x02,0x0C,0x02,0x7F],[0x7F,0x04,0x08,0x10,0x7F],[0x3E,0x41,0x41,0x41,0x3E],
    [0x7F,0x09,0x09,0x09,0x06],[0x3E,0x41,0x51,0x21,0x5E],[0x7F,0x09,0x19,0x29,0x46],[0x46,0x49,0x49,0x49,0x31],
    [0x01,0x01,0x7F,0x01,0x01],[0x3F,0x40,0x40,0x40,0x3F],[0x1F,0x20,0x40,0x20,0x1F],[0x3F,0x40,0x38,0x40,0x3F],
    [0x63,0x14,0x08,0x14,0x63],[0x07,0x08,0x70,0x08,0x07],[0x61,0x51,0x49,0x45,0x43],[0x00,0x7F,0x41,0x41,0x00],
    [0x02,0x04,0x08,0x10,0x20],[0x00,0x41,0x41,0x7F,0x00],[0x04,0x02,0x01,0x02,0x04],[0x40,0x40,0x40,0x40,0x40],
    [0x00,0x01,0x02,0x04,0x00],[0x20,0x54,0x54,0x54,0x78],[0x7F,0x48,0x44,0x44,0x38],[0x38,0x44,0x44,0x44,0x20],
    [0x38,0x44,0x44,0x48,0x7F],[0x38,0x54,0x54,0x54,0x18],[0x08,0x7E,0x09,0x01,0x02],[0x0C,0x52,0x52,0x52,0x3E],
    [0x7F,0x08,0x04,0x04,0x78],[0x00,0x44,0x7D,0x40,0x00],[0x20,0x40,0x44,0x3D,0x00],[0x7F,0x10,0x28,0x44,0x00],
    [0x00,0x41,0x7F,0x40,0x00],[0x7C,0x04,0x18,0x04,0x78],[0x7C,0x08,0x04,0x04,0x78],[0x38,0x44,0x44,0x44,0x38],
    [0x7C,0x14,0x14,0x14,0x08],[0x08,0x14,0x14,0x18,0x7C],[0x7C,0x08,0x04,0x04,0x08],[0x48,0x54,0x54,0x54,0x20],
    [0x04,0x3F,0x44,0x40,0x20],[0x3C,0x40,0x40,0x20,0x7C],[0x1C,0x20,0x40,0x20,0x1C],[0x3C,0x40,0x30,0x40,0x3C],
    [0x44,0x28,0x10,0x28,0x44],[0x0C,0x50,0x50,0x50,0x3C],[0x44,0x64,0x54,0x4C,0x44],[0x00,0x08,0x36,0x41,0x00],
    [0x00,0x00,0x7F,0x00,0x00],[0x00,0x41,0x36,0x08,0x00],[0x10,0x08,0x08,0x10,0x08],
]


class Cloudio:
    OLED_ADDR = 0x3C
    PIN_SW = 4
    PIN_GIO = 25
    PIN_BUZZER = 18
    PIN_IR_LED = 22
    PIN_AVR_RST = 7
    PIN_MUX_A = 23
    PIN_MUX_B = 24

    CMD_PING = 0x01
    CMD_SET_RGB = 0x02
    CMD_READ_ADC = 0x03
    CMD_SET_GPO = 0x04
    CMD_SET_SERVO = 0x05
    CMD_GET_STATUS = 0x06

    def __init__(self, i2c_bus=1, spi_hz=25000, init_oled=True):
        self._closed = False
        atexit.register(self.buzzer_off)

        # Configure Raspberry Pi direct GPIOs; always force buzzer OFF
        _pinctrl("set", str(self.PIN_BUZZER), "op", "dl")
        _pinctrl("set", str(self.PIN_SW), "ip", "pu")
        _pinctrl("set", str(self.PIN_GIO), "ip", "pu")
        _pinctrl("set", str(self.PIN_IR_LED), "op", "dl")

        # Connect Pi SPI0 to ATmega32U4 & hold AVR RESET HIGH
        _pinctrl("set", "9,10,11", "a0")
        _pinctrl("set", str(self.PIN_AVR_RST), "op", "dh")
        _pinctrl("set", str(self.PIN_MUX_A), "op", "dl")
        _pinctrl("set", str(self.PIN_MUX_B), "op", "dh")

        self.spi = spidev.SpiDev()
        self.spi.open(0, 0)
        self.spi.max_speed_hz = spi_hz
        self.spi.mode = 0

        self.bus = smbus.SMBus(i2c_bus)
        self._oled_ready = False
        if init_oled:
            self.oled_init()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.buzzer_off()
            _pinctrl("set", str(self.PIN_IR_LED), "op", "dl")
        except Exception:
            pass
        try:
            self.spi.close()
        except Exception:
            pass
        try:
            self.bus.close()
        except Exception:
            pass

    # --- Low-level AVR SPI RPC ---
    def _xfer(self, cmd, p0=0, p1=0, p2=0, retries=3):
        frame = [0xA5, cmd & 0xFF, p0 & 0xFF, p1 & 0xFF, p2 & 0xFF]
        frame.append(_crc8(frame))
        last_rx = None
        for _ in range(retries):
            self.spi.xfer2(list(frame))
            time.sleep(0.005)
            rx = self.spi.xfer2([0, 0, 0, 0, 0, 0])
            last_rx = rx
            if (
                len(rx) == 6
                and rx[0] == 0x5A
                and rx[1] == (cmd & 0xFF)
                and rx[5] == _crc8(rx[:5])
            ):
                return rx[2], rx[3], rx[4]
            time.sleep(0.005)
        raise IOError(f"Cloudio SPI error for cmd=0x{cmd:02x}: last_rx={last_rx}")

    def ping(self):
        r0, r1, r2 = self._xfer(self.CMD_PING)
        if r0 != ord("C"):
            raise IOError(f"Unexpected PING magic: {r0}")
        return f"cloudio-spi {r1}.{r2}"

    def status(self):
        gpo_mask, servo_en, cmd_count = self._xfer(self.CMD_GET_STATUS)
        return {"gpo_mask": gpo_mask, "servo_enabled": bool(servo_en), "cmd_count": cmd_count}

    # --- ATmega32U4 peripherals ---
    def set_rgb(self, r, g, b):
        r = max(0, min(255, int(r)))
        g = max(0, min(255, int(g)))
        b = max(0, min(255, int(b)))
        self._xfer(self.CMD_SET_RGB, r, g, b)

    def read_adc(self, port, samples=8):
        samples = max(1, min(16, int(samples)))
        hi, lo, _ = self._xfer(self.CMD_READ_ADC, port, samples, 0)
        val = (hi << 8) | lo
        if val == 0xFFFF:
            raise ValueError(f"Invalid ADC port: {port}")
        return val

    def read_temp_c(self, samples=8):
        raw = self.read_adc(5, samples=samples)
        # Matches stock C32u4.hex formula: ((raw * 0.004) - 0.5) / 0.01
        return round(((raw * 0.004) - 0.5) / 0.01, 2)

    def read_temp_f(self, samples=8):
        return round(self.read_temp_c(samples=samples) * 1.8 + 32.0, 2)

    def read_light(self, samples=8):
        return self.read_adc(8, samples=samples)

    def read_ir(self, samples=8):
        # Stock gnit drives GPIO 22 HIGH during port-3 IR read, then LOW
        _pinctrl("set", str(self.PIN_IR_LED), "op", "dh")
        time.sleep(0.005)
        try:
            return self.read_adc(3, samples=samples)
        finally:
            _pinctrl("set", str(self.PIN_IR_LED), "op", "dl")

    def read_s1(self, samples=8):
        return self.read_adc(0, samples=samples)

    def read_s2(self, samples=8):
        return self.read_adc(1, samples=samples)

    def read_s3(self, samples=8):
        return self.read_adc(2, samples=samples)

    def set_gpo(self, channel, value):
        if channel not in (1, 2, 3):
            raise ValueError("GPO channel must be 1 (X1), 2 (X2), or 3 (X3)")
        self._xfer(self.CMD_SET_GPO, channel, 1 if value else 0, 0)

    def set_servo(self, angle=None, pulse_us=None):
        if pulse_us is None:
            if angle is None:
                raise ValueError("Specify angle (0..180) or pulse_us (500..2500)")
            angle = max(0.0, min(180.0, float(angle)))
            pulse_us = int(round(500 + (angle / 180.0) * 2000))
        pulse_us = max(500, min(2500, int(pulse_us)))
        self._xfer(self.CMD_SET_SERVO, 1, (pulse_us >> 8) & 0xFF, pulse_us & 0xFF)

    def detach_servo(self):
        self._xfer(self.CMD_SET_SERVO, 0, 0, 0)

    # --- Raspberry Pi direct GPIOs ---
    def read_sw(self):
        return _pin_level(self.PIN_SW) == 0

    def read_gio(self):
        return _pin_level(self.PIN_GIO) == 0

    def buzzer_on(self):
        _pinctrl("set", str(self.PIN_BUZZER), "op", "dh")

    def buzzer_off(self):
        _pinctrl("set", str(self.PIN_BUZZER), "op", "dl")

    def beep(self, duration=0.08):
        self.buzzer_on()
        try:
            time.sleep(max(0.005, float(duration)))
        finally:
            self.buzzer_off()

    # --- 128x64 SSD1306 OLED on I2C (0x3C) ---
    def _oled_cmd(self, *cmds):
        for c in cmds:
            self.bus.write_byte_data(self.OLED_ADDR, 0x00, c & 0xFF)

    def oled_init(self):
        init_cmds = (
            0xAE,       # display off
            0xD5, 0x80, # clock div
            0xA8, 0x3F, # multiplex 1/64
            0xD3, 0x00, # display offset
            0x40,       # start line 0
            0x8D, 0x14, # charge pump on
            0x20, 0x00, # horizontal addressing mode
            0xA1,       # seg remap
            0xC8,       # com scan dec
            0xDA, 0x12, # com pins
            0x81, 0xCF, # contrast
            0xD9, 0xF1, # precharge
            0xDB, 0x40, # vcomh
            0xA4,       # resume RAM display
            0xA6,       # normal (non-inverted)
            0xAF,       # display on
        )
        self._oled_cmd(*init_cmds)
        self._oled_ready = True
        self.oled_clear()

    def oled_clear(self):
        self.oled_buffer(bytearray(1024))

    def oled_set_power(self, on):
        self._oled_cmd(0xAF if on else 0xAE)

    def oled_set_contrast(self, contrast):
        val = max(0, min(255, int(contrast)))
        self._oled_cmd(0x81, val)

    def oled_buffer(self, buf):
        if not self._oled_ready:
            self.oled_init()
        if len(buf) != 1024:
            raise ValueError("OLED buffer must be 1024 bytes (128x64)")
        self._oled_cmd(0x21, 0, 127, 0x22, 0, 7)
        for i in range(0, 1024, 16):
            self.bus.write_i2c_block_data(self.OLED_ADDR, 0x40, list(buf[i : i + 16]))

    def oled_text(self, lines):
        if isinstance(lines, str):
            lines = lines.splitlines()
        buf = bytearray(1024)
        for page, line in enumerate(lines[:8]):
            col = 0
            for ch in line[:21]:
                o = ord(ch)
                glyph = _FONT5X7[o - 0x20] if 0x20 <= o <= 0x7E else _FONT5X7[0]
                base = page * 128 + col
                for k in range(5):
                    if col + k < 128:
                        buf[base + k] = glyph[k]
                col += 6
        self.oled_buffer(buf)
