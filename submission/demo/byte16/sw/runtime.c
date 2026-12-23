#include "runtime.h"
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
static uint32_t divide(uint32_t dividend, uint32_t divisor, uint32_t *remainder) {
    uint32_t rest = 0;
    for (int bit = 32; bit; --bit) {
        rest = rest << 1 | (dividend >> 31);
        dividend <<= 1;
        if (rest >= divisor) {
            rest -= divisor;
            dividend |= 1;
        }
    }
    *remainder = rest;
    return dividend;
}
uint32_t __udivsi3(uint32_t a, uint32_t b) {
    uint32_t r;
    return divide(a, b, &r);
}
uint32_t __uremsi3(uint32_t a, uint32_t b) {
    uint32_t r;
    divide(a, b, &r);
    return r;
}
int32_t __sdivsi3(int32_t a, int32_t b) {
    uint32_t r, q = divide(a < 0 ? -(uint32_t)a : a, b < 0 ? -(uint32_t)b : b, &r);
    return (a ^ b) < 0 ? -q : q;
}
int32_t __sremsi3(int32_t a, int32_t b) {
    uint32_t r;
    divide(a < 0 ? -(uint32_t)a : a, b < 0 ? -(uint32_t)b : b, &r);
    return a < 0 ? -r : r;
}
uint16_t __udivhi3(uint16_t a, uint16_t b) {
    uint32_t r;
    return divide(a, b, &r);
}
uint16_t __uremhi3(uint16_t a, uint16_t b) {
    uint32_t r;
    divide(a, b, &r);
    return r;
}
int16_t __sdivhi3(int16_t a, int16_t b) { return __sdivsi3(a, b); }
int16_t __sremhi3(int16_t a, int16_t b) { return __sremsi3(a, b); }
uint16_t __shlhi3(uint16_t a, uint16_t n) {
    for (; n; --n)
        a <<= 1;
    return a;
}
uint16_t __lshrhi3(uint16_t a, uint16_t n) {
    for (; n; --n)
        a >>= 1;
    return a;
}
int16_t __ashrhi3(int16_t a, uint16_t n) {
    for (; n; --n)
        a >>= 1;
    return a;
}
uint32_t __shlsi3(uint32_t a, uint16_t n) {
    for (; n; --n)
        a <<= 1;
    return a;
}
uint32_t __lshrsi3(uint32_t a, uint16_t n) {
    for (; n; --n)
        a >>= 1;
    return a;
}
int32_t __ashrsi3(int32_t a, uint16_t n) {
    for (; n; --n)
        a >>= 1;
    return a;
}
void *memcpy(void *to, const void *from, size_t bytes) {
    for (size_t i = 0; i < bytes; ++i)
        ((volatile char *)to)[i] = ((const char *)from)[i];
    return to;
}

void *memset(void *to, int value, size_t bytes) {
    for (size_t i = 0; i < bytes; ++i)
        ((volatile char *)to)[i] = value;
    return to;
}

static int put(char c) {
    *CONSOLE = c;
    return 1;
}

static int put_number(uint32_t value, uint32_t base, int width, char pad) {
    char text[12];
    int length = 0;
    do {
        uint32_t digit;
        value = divide(value, base, &digit);
        text[length++] = digit < 10 ? '0' + digit : 'a' + digit - 10;
    } while (value);
    while (length < width)
        text[length++] = pad;
    for (int i = length; i--;)
        put(text[i]);
    return length;
}

int ee_printf(const char *format, ...) {
    va_list args;
    int written = 0;
    va_start(args, format);
    for (; *format; ++format) {
        if (*format != '%') {
            written += put(*format);
            continue;
        }
        char pad = ' ';
        int width = 0, wide = 0;
        ++format;
        if (*format == '0') {
            pad = '0';
            ++format;
        }
        for (; *format >= '0' && *format <= '9'; ++format)
            width = width * 10 + *format - '0';
        if (*format == 'l') {
            wide = 1;
            ++format;
        }
        switch (*format) {
        case 'd': {
            int32_t value = wide ? va_arg(args, int32_t) : va_arg(args, int);
            if (value < 0) {
                written += put('-');
                value = -value;
            }
            written += put_number(value, 10, width, pad);
            break;
        }
        case 'u':
            written += put_number(wide ? va_arg(args, uint32_t) : va_arg(args, unsigned), 10, width, pad);
            break;
        case 'x':
            written += put_number(wide ? va_arg(args, uint32_t) : va_arg(args, unsigned), 16, width, pad);
            break;
        case 's':
            for (const char *text = va_arg(args, const char *); *text; ++text)
                written += put(*text);
            break;
        default:
            written += put('%') + put(*format);
        }
    }
    va_end(args);
    return written;
}
