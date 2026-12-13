#ifndef F_CPU
#define F_CPU 16000000UL
#endif

#include <avr/io.h>
#include <avr/interrupt.h>
#include <avr/wdt.h>
#include <util/delay.h>
#include <stdint.h>

#define FRAME_LEN 6
#define SYNC_REQ  0xA5
#define SYNC_RESP 0x5A

#define CMD_PING       0x01
#define CMD_SET_RGB    0x02
#define CMD_READ_ADC   0x03
#define CMD_SET_GPO    0x04
#define CMD_SET_SERVO  0x05
#define CMD_GET_STATUS 0x06

static volatile uint8_t servo_enabled = 0;
static volatile uint8_t servo_phase_high = 0;
static volatile uint16_t servo_pulse_ticks = 3000; /* 1500 us */

static uint8_t gpo_mask = 0;
static uint8_t cmd_count = 0;

ISR(TIMER3_COMPA_vect) {
    if (!servo_enabled) {
        PORTD &= ~(1 << PD4);
        return;
    }
    if (servo_phase_high) {
        PORTD &= ~(1 << PD4);
        OCR3A = (uint16_t)(40000U - servo_pulse_ticks);
        servo_phase_high = 0;
    } else {
        PORTD |= (1 << PD4);
        OCR3A = servo_pulse_ticks;
        servo_phase_high = 1;
    }
}

static uint8_t crc8(const uint8_t *data, uint8_t len) {
    uint8_t crc = 0x00;
    for (uint8_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (uint8_t b = 0; b < 8; b++) {
            if (crc & 0x80) {
                crc = (uint8_t)((crc << 1) ^ 0x07);
            } else {
                crc <<= 1;
            }
        }
    }
    return crc;
}

static void rgb_init(void) {
    /* PB5=OC1A (R), PB6=OC1B (G), PB7=OC1C (B), active-LOW */
    DDRB |= (1 << PB5) | (1 << PB6) | (1 << PB7);
    PORTB |= (1 << PB5) | (1 << PB6) | (1 << PB7);
    /* 8-bit Fast PWM, clk/64 (~976 Hz) */
    TCCR1A = (1 << WGM10);
    TCCR1B = (1 << WGM12) | (1 << CS11) | (1 << CS10);
}

static void rgb_set(uint8_t r, uint8_t g, uint8_t b) {
    /* Red -> PB5 / OC1A */
    if (r == 0) {
        TCCR1A &= (uint8_t)~((1 << COM1A1) | (1 << COM1A0));
        PORTB |= (1 << PB5);
    } else if (r == 255) {
        TCCR1A &= (uint8_t)~((1 << COM1A1) | (1 << COM1A0));
        PORTB &= (uint8_t)~(1 << PB5);
    } else {
        OCR1A = (uint8_t)(255 - r);
        TCCR1A = (uint8_t)((TCCR1A & ~(1 << COM1A0)) | (1 << COM1A1));
    }

    /* Green -> PB6 / OC1B */
    if (g == 0) {
        TCCR1A &= (uint8_t)~((1 << COM1B1) | (1 << COM1B0));
        PORTB |= (1 << PB6);
    } else if (g == 255) {
        TCCR1A &= (uint8_t)~((1 << COM1B1) | (1 << COM1B0));
        PORTB &= (uint8_t)~(1 << PB6);
    } else {
        OCR1B = (uint8_t)(255 - g);
        TCCR1A = (uint8_t)((TCCR1A & ~(1 << COM1B0)) | (1 << COM1B1));
    }

    /* Blue -> PB7 / OC1C */
    if (b == 0) {
        TCCR1A &= (uint8_t)~((1 << COM1C1) | (1 << COM1C0));
        PORTB |= (1 << PB7);
    } else if (b == 255) {
        TCCR1A &= (uint8_t)~((1 << COM1C1) | (1 << COM1C0));
        PORTB &= (uint8_t)~(1 << PB7);
    } else {
        OCR1C = (uint8_t)(255 - b);
        TCCR1A = (uint8_t)((TCCR1A & ~(1 << COM1C0)) | (1 << COM1C1));
    }
}

static void adc_init(void) {
    DIDR0 |= 0xF1; /* PF7, PF6, PF5, PF4, PF0 */
    DIDR2 |= (1 << ADC11D); /* PB4 */
    ADCSRA = (1 << ADEN) | (1 << ADPS2) | (1 << ADPS1) | (1 << ADPS0);
}

static uint16_t adc_read_port(uint8_t port, uint8_t samples) {
    uint8_t ch;
    switch (port) {
        case 0: ch = 7; break;  /* S1 = A0 = PF7 (ADC7) */
        case 1: ch = 6; break;  /* S2 = A1 = PF6 (ADC6) */
        case 2: ch = 5; break;  /* S3 = A2 = PF5 (ADC5) */
        case 3: ch = 4; break;  /* IR = A3 = PF4 (ADC4) */
        case 5: ch = 0; break;  /* Temp = A5 = PF0 (ADC0) */
        case 8: ch = 11; break; /* Light = A8 = PB4 (ADC11) */
        default: return 0xFFFF;
    }

    if (samples == 0) samples = 1;
    if (samples > 16) samples = 16;

    ADCSRB = (ch & 0x08) ? (1 << MUX5) : 0;
    ADMUX = (uint8_t)((1 << REFS0) | (ch & 0x07));

    /* Discard first reading after MUX switch */
    ADCSRA |= (1 << ADSC);
    while (ADCSRA & (1 << ADSC)) {}
    (void)ADC;

    uint16_t sum = 0;
    for (uint8_t i = 0; i < samples; i++) {
        ADCSRA |= (1 << ADSC);
        while (ADCSRA & (1 << ADSC)) {}
        sum += ADC;
    }
    return (uint16_t)(sum / samples);
}

static void gpo_init(void) {
    DDRD |= (1 << PD0);
    PORTD &= (uint8_t)~(1 << PD0);
    DDRC |= (1 << PC7) | (1 << PC6);
    PORTC &= (uint8_t)~((1 << PC7) | (1 << PC6));
    gpo_mask = 0;
}

static void gpo_set(uint8_t ch, uint8_t val) {
    uint8_t on = val ? 1 : 0;
    if (ch == 1) {
        if (on) { PORTD |= (1 << PD0); gpo_mask |= 0x01; }
        else    { PORTD &= (uint8_t)~(1 << PD0); gpo_mask &= (uint8_t)~0x01; }
    } else if (ch == 2) {
        if (on) { PORTC |= (1 << PC7); gpo_mask |= 0x02; }
        else    { PORTC &= (uint8_t)~(1 << PC7); gpo_mask &= (uint8_t)~0x02; }
    } else if (ch == 3) {
        if (on) { PORTC |= (1 << PC6); gpo_mask |= 0x04; }
        else    { PORTC &= (uint8_t)~(1 << PC6); gpo_mask &= (uint8_t)~0x04; }
    }
}

static void servo_init(void) {
    DDRD |= (1 << PD4) | (1 << PD1);
    PORTD &= (uint8_t)~((1 << PD4) | (1 << PD1));
    TCCR3A = 0;
    TCCR3B = (1 << WGM32) | (1 << CS31); /* CTC, clk/8 -> 0.5 us/tick */
    TIMSK3 = 0;
    servo_enabled = 0;
}

static void servo_set(uint8_t enable, uint16_t pulse_us) {
    cli();
    if (!enable) {
        TIMSK3 = 0;
        servo_enabled = 0;
        servo_phase_high = 0;
        PORTD &= (uint8_t)~((1 << PD4) | (1 << PD1));
    } else {
        if (pulse_us < 500U) pulse_us = 500U;
        if (pulse_us > 2500U) pulse_us = 2500U;
        servo_pulse_ticks = (uint16_t)(pulse_us * 2U);
        if (!servo_enabled) {
            PORTD |= (1 << PD1); /* enable servo power */
            PORTD &= (uint8_t)~(1 << PD4);
            servo_phase_high = 0;
            TCNT3 = 0;
            OCR3A = 200U;
            TIFR3 = (1 << OCF3A);
            TIMSK3 = (1 << OCIE3A);
            servo_enabled = 1;
        }
    }
    sei();
}

static inline void miso_write(uint8_t bit) {
    if (bit) PORTB |= (1 << PB3);
    else     PORTB &= (uint8_t)~(1 << PB3);
}

static void handle_command(const uint8_t *rx, uint8_t *tx) {
    uint8_t cmd = rx[1];
    uint8_t p0 = rx[2], p1 = rx[3], p2 = rx[4];
    uint8_t r0 = 0, r1 = 0, r2 = 0;

    cmd_count++;

    switch (cmd) {
        case CMD_PING:
            r0 = 0x43;
            r1 = 1;
            r2 = 0;
            break;
        case CMD_SET_RGB:
            rgb_set(p0, p1, p2);
            r0 = p0; r1 = p1; r2 = p2;
            break;
        case CMD_READ_ADC: {
            uint16_t val = adc_read_port(p0, p1);
            r0 = (uint8_t)(val >> 8);
            r1 = (uint8_t)(val & 0xFF);
            r2 = p0;
            break;
        }
        case CMD_SET_GPO:
            gpo_set(p0, p1);
            r0 = gpo_mask;
            r1 = p0;
            r2 = p1 ? 1 : 0;
            break;
        case CMD_SET_SERVO: {
            uint16_t us = (uint16_t)(((uint16_t)p1 << 8) | p2);
            servo_set(p0, us);
            uint16_t cur_us = servo_pulse_ticks / 2U;
            r0 = servo_enabled;
            r1 = (uint8_t)(cur_us >> 8);
            r2 = (uint8_t)(cur_us & 0xFF);
            break;
        }
        case CMD_GET_STATUS:
            r0 = gpo_mask;
            r1 = servo_enabled;
            r2 = cmd_count;
            break;
        default:
            cmd = (uint8_t)(cmd | 0x80);
            r0 = 0xEE;
            break;
    }

    tx[0] = SYNC_RESP;
    tx[1] = cmd;
    tx[2] = r0;
    tx[3] = r1;
    tx[4] = r2;
    tx[5] = crc8(tx, 5);
}

int main(void) {
    MCUSR = 0;
    wdt_disable();
    CLKPR = (1 << CLKPCE);
    CLKPR = 0;
    USBCON = 0;
    SPCR = 0;

    /* SPI GPIO pins: PB1=SCK (in), PB2=MOSI (in), PB3=MISO (out), PB4=ADC11 (in, no pull-up) */
    DDRB &= (uint8_t)~((1 << PB0) | (1 << PB1) | (1 << PB2) | (1 << PB4));
    DDRB |= (1 << PB3);
    PORTB |= (1 << PB0); /* harmless pull-up on unused SS */
    PORTB &= (uint8_t)~((1 << PB1) | (1 << PB2) | (1 << PB3) | (1 << PB4));

    rgb_init();
    adc_init();
    gpo_init();
    servo_init();

    /* Timer0 clk/1024 (~64 us/tick) for >2ms SCK-idle frame sync */
    TCCR0A = 0;
    TCCR0B = (1 << CS02) | (1 << CS00);
    TIMSK0 = 0;
    TCNT0 = 0;

    sei();

    /* Brief startup blue pulse so user sees new firmware boot */
    rgb_set(0, 0, 32);
    _delay_ms(200);
    rgb_set(0, 0, 0);

    uint8_t rx_buf[FRAME_LEN];
    uint8_t tx_buf[FRAME_LEN] = {SYNC_RESP, CMD_PING, 0x43, 1, 0, 0};
    tx_buf[5] = crc8(tx_buf, 5);

    uint8_t byte_idx = 0;
    uint8_t bit_pos = 0;
    uint8_t cur_rx = 0;
    uint8_t cur_tx = tx_buf[0];
    uint8_t sck_prev = (uint8_t)((PINB >> PB1) & 1);
    miso_write(cur_tx & 0x80);

    while (1) {
        uint8_t pinb = PINB;
        uint8_t sck = (uint8_t)((pinb >> PB1) & 1);

        if (sck) {
            TCNT0 = 0;
        } else if (TCNT0 >= 32) {
            TCNT0 = 32;
            if (byte_idx != 0 || bit_pos != 0) {
                byte_idx = 0;
                bit_pos = 0;
                cur_rx = 0;
                cur_tx = tx_buf[0];
                miso_write(cur_tx & 0x80);
            }
        }

        if (sck && !sck_prev) {
            /* Rising edge: sample MOSI */
            cur_rx = (uint8_t)((cur_rx << 1) | ((pinb >> PB2) & 1));
        } else if (!sck && sck_prev) {
            /* Falling edge: advance bit & shift out next MISO */
            TCNT0 = 0;
            bit_pos++;
            if (bit_pos < 8) {
                cur_tx <<= 1;
                miso_write(cur_tx & 0x80);
            } else {
                bit_pos = 0;
                rx_buf[byte_idx] = cur_rx;
                cur_rx = 0;
                byte_idx++;
                if (byte_idx < FRAME_LEN) {
                    cur_tx = tx_buf[byte_idx];
                    miso_write(cur_tx & 0x80);
                } else {
                    byte_idx = 0;
                    if (rx_buf[0] == SYNC_REQ && rx_buf[5] == crc8(rx_buf, 5)) {
                        handle_command(rx_buf, tx_buf);
                    }
                    cur_tx = tx_buf[0];
                    miso_write(cur_tx & 0x80);
                    TCNT0 = 0;
                }
            }
        }
        sck_prev = sck;
    }
}
