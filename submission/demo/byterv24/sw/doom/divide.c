#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "divide.h"

enum { INDEX_BITS = 10, ENTRIES = 1 << INDEX_BITS };

typedef struct { uint32_t quotient, remainder; } Division;

static uint16_t reciprocals[ENTRIES];
static uint8_t leading_zeros[256];

static Division divide_by_bits(uint32_t dividend, uint32_t divisor) {
    uint32_t quotient = 0, bit = 1;
    while (!(divisor >> 31) && divisor << 1 <= dividend) { divisor <<= 1; bit <<= 1; }
    for (; bit; bit >>= 1, divisor >>= 1) if (dividend >= divisor) { dividend -= divisor; quotient |= bit; }
    return (Division){quotient, dividend};
}

void prepare_division(void) {
    for (int value = 1; value < 256; ++value) {
        int zeros = 0;
        while (!(value << zeros & 0x80)) ++zeros;
        leading_zeros[value] = zeros;
    }
    for (uint32_t index = 0; index < ENTRIES; ++index)
        reciprocals[index] = divide_by_bits(1u << (16 + INDEX_BITS), ENTRIES + index + 1).quotient;
}

static inline Division divide(uint32_t dividend, uint32_t divisor) {
    if (divisor > dividend) return (Division){0, dividend};
    if (divisor < ENTRIES) {
        if (divisor == 0) { puts("division by zero"); exit(1); }
        return divide_by_bits(dividend, divisor);
    }
    uint32_t normal = divisor, shift = 0;
    if (normal >> 16 == 0) { normal <<= 16; shift = 16; }
    if (normal >> 24 == 0) { normal <<= 8; shift += 8; }
    const uint32_t zeros = leading_zeros[normal >> 24];
    normal <<= zeros;
    shift += zeros;
    const uint32_t reciprocal = reciprocals[normal << 1 >> (32 - INDEX_BITS)];
    uint32_t quotient = (dividend >> 16) * reciprocal >> (31 - shift);
    dividend -= quotient * divisor;
    if (dividend >= divisor && divisor < 1u << 21) {
        const uint32_t rest = (dividend >> 6) * reciprocal >> (41 - shift);
        quotient += rest;
        dividend -= rest * divisor;
    }
    for (; dividend >= divisor; dividend -= divisor) ++quotient;
    return (Division){quotient, dividend};
}

static uint32_t magnitude(int32_t value) { return value < 0 ? -(uint32_t)value : value; }

uint32_t __udivsi3(uint32_t a, uint32_t b) { return divide(a, b).quotient; }
uint32_t __umodsi3(uint32_t a, uint32_t b) { return divide(a, b).remainder; }

int32_t __divsi3(int32_t a, int32_t b) {
    const uint32_t quotient = divide(magnitude(a), magnitude(b)).quotient;
    return (a ^ b) < 0 ? -quotient : quotient;
}

int32_t __modsi3(int32_t a, int32_t b) {
    const uint32_t remainder = divide(magnitude(a), magnitude(b)).remainder;
    return a < 0 ? -remainder : remainder;
}
