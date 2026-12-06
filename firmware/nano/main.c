/*
 * claude-andon firmware for an Arduino Nano (ATmega328P, 16 MHz) driving a
 * 24 V tower light through a ULN2803A.
 *
 * Wiring (see the wiring page / README):
 *   D2 -> IN1 -> red      D3 -> IN2 -> yellow
 *   D4 -> IN3 -> green    D5 -> IN4 -> buzzer
 *
 * Serial protocol, 9600 baud 8N1, one command per line (\n or \r):
 *   R1 / R0   red on / off         Y1 / Y0   yellow
 *   G1 / G0   green                B1 / B0   buzzer
 *   X         everything off
 *   ?         replies "ANDON 1"
 *
 * Safety: if nothing arrives for 30 s (laptop asleep, daemon stopped, cable
 * pulled), all outputs switch off. The andon daemon re-sends its state every
 * few seconds, so a running daemon never trips this.
 *
 * On power-up it sweeps red -> yellow -> green once so you can see the
 * wiring is right (buzzer stays quiet).
 */
#include <avr/interrupt.h>
#include <avr/io.h>
#include <util/delay.h>

#define BAUD 9600UL
#define SILENCE_TIMEOUT_MS 30000UL

#define RED    (1 << PD2)
#define YELLOW (1 << PD3)
#define GREEN  (1 << PD4)
#define BUZZER (1 << PD5)
#define ALL    (RED | YELLOW | GREEN | BUZZER)
#define LED    (1 << PB5) /* onboard "L" LED: flickers on every command */

static volatile uint32_t ms;

ISR(TIMER1_COMPA_vect) { ms++; }

static uint32_t now(void) {
    uint32_t t;
    cli();
    t = ms;
    sei();
    return t;
}

static void uart_init(void) {
    UBRR0 = (F_CPU / (16UL * BAUD)) - 1;
    UCSR0B = (1 << RXEN0) | (1 << TXEN0);
    UCSR0C = (1 << UCSZ01) | (1 << UCSZ00);
}

static void uart_puts(const char *s) {
    while (*s) {
        while (!(UCSR0A & (1 << UDRE0))) {}
        UDR0 = *s++;
    }
}

static void set(uint8_t mask, uint8_t on) {
    if (on) PORTD |= mask; else PORTD &= ~mask;
}

static void handle(const char *cmd, uint8_t len) {
    if (len == 1 && cmd[0] == 'X') { set(ALL, 0); return; }
    if (len == 1 && cmd[0] == '?') { uart_puts("ANDON 1\n"); return; }
    if (len != 2 || (cmd[1] != '0' && cmd[1] != '1')) return;
    uint8_t on = cmd[1] == '1';
    switch (cmd[0]) {
        case 'R': set(RED, on); break;
        case 'Y': set(YELLOW, on); break;
        case 'G': set(GREEN, on); break;
        case 'B': set(BUZZER, on); break;
    }
}

int main(void) {
    DDRD |= ALL;
    PORTD &= ~ALL;
    DDRB |= LED;

    /* 1 ms tick: Timer1 CTC, prescaler 64 -> 250 kHz, compare at 249 */
    TCCR1B = (1 << WGM12) | (1 << CS11) | (1 << CS10);
    OCR1A = 249;
    TIMSK1 = (1 << OCIE1A);
    uart_init();
    sei();

    const uint8_t sweep[] = {RED, YELLOW, GREEN};
    for (uint8_t i = 0; i < 3; i++) {
        set(sweep[i], 1);
        _delay_ms(250);
        set(sweep[i], 0);
    }
    uart_puts("ANDON 1\n");

    char buf[8];
    uint8_t len = 0;
    uint32_t last_rx = now();

    for (;;) {
        if (UCSR0A & (1 << RXC0)) {
            char c = UDR0;
            last_rx = now();
            if (c == '\n' || c == '\r') {
                if (len) {
                    PORTB |= LED;
                    handle(buf, len);
                    PORTB &= ~LED;
                }
                len = 0;
            } else if (len < sizeof buf) {
                buf[len++] = c;
            } else {
                len = 0; /* overlong line: drop it */
            }
        }
        if (now() - last_rx > SILENCE_TIMEOUT_MS) {
            set(ALL, 0);
            last_rx = now(); /* re-arm; stays off until a command arrives */
        }
    }
}
