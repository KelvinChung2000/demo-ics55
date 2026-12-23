#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include "runtime.h"

static uint32_t divide(uint32_t dividend, uint32_t divisor, uint32_t *remainder) {
    uint32_t quotient = 0, rest = 0;
    for (int bit = 31; bit >= 0; --bit) {
        rest = rest << 1 | (dividend >> bit & 1);
        if (rest >= divisor) {
            rest -= divisor;
            quotient |= 1u << bit;
        }
    }
    *remainder = rest;
    return quotient;
}

uint32_t __mulsi3(uint32_t a, uint32_t b) {
    uint32_t product = 0;
    for (; b; b >>= 1, a <<= 1) if (b & 1) product += a;
    return product;
}

uint32_t __udivsi3(uint32_t a, uint32_t b) { uint32_t rest; return divide(a, b, &rest); }
uint32_t __umodsi3(uint32_t a, uint32_t b) { uint32_t rest; divide(a, b, &rest); return rest; }

int32_t __divsi3(int32_t a, int32_t b) {
    uint32_t rest;
    const uint32_t quotient = divide(a < 0 ? -(uint32_t)a : a, b < 0 ? -(uint32_t)b : b, &rest);
    return (a ^ b) < 0 ? -quotient : quotient;
}

int32_t __modsi3(int32_t a, int32_t b) {
    uint32_t rest;
    divide(a < 0 ? -(uint32_t)a : a, b < 0 ? -(uint32_t)b : b, &rest);
    return a < 0 ? -rest : rest;
}

void *memcpy(void *to, const void *from, size_t bytes) {
    for (size_t i = 0; i < bytes; ++i) ((volatile char *)to)[i] = ((const char *)from)[i];
    return to;
}

void *memset(void *to, int value, size_t bytes) {
    for (size_t i = 0; i < bytes; ++i) ((volatile char *)to)[i] = value;
    return to;
}

static int put(char c) { *CONSOLE = c; return 1; }

static int put_number(uint32_t value, uint32_t base, int width, char pad) {
    char text[12];
    int length = 0;
    do {
        uint32_t digit;
        value = divide(value, base, &digit);
        text[length++] = digit < 10 ? '0' + digit : 'a' + digit - 10;
    } while (value);
    while (length < width) text[length++] = pad;
    for (int i = length; i--;) put(text[i]);
    return length;
}

int ee_printf(const char *format, ...) {
    va_list args;
    int written = 0;
    va_start(args, format);
    for (; *format; ++format) {
        if (*format != '%') { written += put(*format); continue; }
        char pad = ' ';
        int width = 0;
        ++format;
        if (*format == '0') { pad = '0'; ++format; }
        for (; *format >= '0' && *format <= '9'; ++format) width = width * 10 + *format - '0';
        if (*format == 'l') ++format;
        switch (*format) {
        case 'd': {
            int32_t value = va_arg(args, int32_t);
            if (value < 0) { written += put('-'); value = -value; }
            written += put_number(value, 10, width, pad);
            break;
        }
        case 'u': written += put_number(va_arg(args, uint32_t), 10, width, pad); break;
        case 'x': written += put_number(va_arg(args, uint32_t), 16, width, pad); break;
        case 's': for (const char *text = va_arg(args, const char *); *text; ++text) written += put(*text); break;
        default: written += put('%') + put(*format);
        }
    }
    va_end(args);
    return written;
}
