#include <ctype.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "board.h"

int errno;
struct file { int position; };
static FILE wad_handle, console;
FILE *stdin = &console, *stdout = &console, *stderr = &console;
extern char __heap[];
static char *heap = __heap;

static void fail(const char *what) { puts(what); exit(1); }

void exit(int code) { EXIT = code; for (;;); }
void *malloc(size_t bytes) {
    uint32_t *block = (uint32_t *)heap;
    heap += (bytes + 31) & ~15u;
    if (heap > (char *)0x7f0000) return heap = (char *)block, (void *)0;
    *block = bytes;
    return block + 4;
}
void free(void *block) {}
void *calloc(size_t count, size_t bytes) { return memset(malloc(count * bytes), 0, count * bytes); }
void *realloc(void *old, size_t bytes) {
    void *fresh = malloc(bytes);
    if (old) memcpy(fresh, old, ((uint32_t *)old)[-4] < bytes ? ((uint32_t *)old)[-4] : bytes);
    return fresh;
}

void *memcpy(void *to, const void *from, size_t bytes) {
    volatile char *t = to; const char *f = from;
    if ((((uintptr_t)t | (uintptr_t)f) & 3) == 0) {
        volatile uint32_t *tw = to; const uint32_t *fw = from;
        for (; bytes >= 32; bytes -= 32, tw += 8, fw += 8) {
            tw[0] = fw[0]; tw[1] = fw[1]; tw[2] = fw[2]; tw[3] = fw[3];
            tw[4] = fw[4]; tw[5] = fw[5]; tw[6] = fw[6]; tw[7] = fw[7];
        }
        for (; bytes >= 4; bytes -= 4) *tw++ = *fw++;
        t = (char *)tw; f = (const char *)fw;
    }
    for (; bytes; --bytes) *t++ = *f++;
    return to;
}
void *memmove(void *to, const void *from, size_t bytes) {
    if (to <= from) return memcpy(to, from, bytes);
    for (volatile char *t = to; bytes--;) t[bytes] = ((const char *)from)[bytes];
    return to;
}
void *memset(void *to, int value, size_t bytes) {
    volatile char *t = to;
    for (; bytes && ((uintptr_t)t & 3); --bytes) *t++ = value;
    const uint32_t word = (value & 255) | (value & 255) << 8 | (value & 255) << 16 | (uint32_t)(value & 255) << 24;
    volatile uint32_t *tw = (void *)t;
    for (; bytes >= 16; bytes -= 16, tw += 4) tw[0] = tw[1] = tw[2] = tw[3] = word;
    for (; bytes >= 4; bytes -= 4) *tw++ = word;
    for (t = (char *)tw; bytes; --bytes) *t++ = value;
    return to;
}
int memcmp(const void *a, const void *b, size_t n) {
    const unsigned char *p = a, *q = b;
    for (; n; --n, ++p, ++q) if (*p != *q) return *p - *q;
    return 0;
}
size_t strlen(const char *s) { const char *e = s; while (*e) ++e; return e - s; }
int strncmp(const char *a, const char *b, size_t n) {
    for (; n; --n, ++a, ++b) { if (*a != *b) return (unsigned char)*a - (unsigned char)*b; if (!*a) break; }
    return 0;
}
int strcmp(const char *a, const char *b) { return strncmp(a, b, ~0u); }
int toupper(int c) { return c >= 'a' && c <= 'z' ? c - 32 : c; }
int tolower(int c) { return c >= 'A' && c <= 'Z' ? c + 32 : c; }
int strncasecmp(const char *a, const char *b, size_t n) {
    for (; n; --n, ++a, ++b) { if (tolower(*a) != tolower(*b)) return tolower(*a) - tolower(*b); if (!*a) break; }
    return 0;
}
int strcasecmp(const char *a, const char *b) { return strncasecmp(a, b, ~0u); }
char *strncpy(char *to, const char *from, size_t n) {
    char *t = to;
    for (; n && *from; --n) *t++ = *from++;
    for (; n; --n) *t++ = 0;
    return to;
}
char *strcpy(char *to, const char *from) { return memcpy(to, from, strlen(from) + 1); }
char *strcat(char *to, const char *from) { strcpy(to + strlen(to), from); return to; }
char *strchr(const char *s, int c) { for (;; ++s) { if (*s == (char)c) return (char *)s; if (!*s) return 0; } }
char *strrchr(const char *s, int c) { char *at = 0; do if (*s == (char)c) at = (char *)s; while (*s++); return at; }
char *strstr(const char *s, const char *t) { const size_t n = strlen(t); for (; *s; ++s) if (!strncmp(s, t, n)) return (char *)s; return 0; }
char *strdup(const char *s) { return strcpy(malloc(strlen(s) + 1), s); }

static uint32_t parse(const char **text, unsigned base) {
    uint32_t value = 0;
    for (;; ++*text) {
        const int c = tolower(**text), digit = c >= 'a' ? c - 'a' + 10 : c - '0';
        if (digit < 0 || digit >= (int)base) return value;
        value = value * base + digit;
    }
}
int atoi(const char *s) {
    while (*s == ' ') ++s;
    const int negative = *s == '-';
    s += negative;
    const int value = parse(&s, 10);
    return negative ? -value : value;
}
double atof(const char *s) { fail("libc: atof is not supported"); }
int abs(int x) { return x < 0 ? -x : x; }
int sscanf(const char *s, const char *format, ...) {
    va_list args;
    va_start(args, format);
    int *out = va_arg(args, int *);
    va_end(args);
    for (; *format == ' '; ++format) while (*s == ' ') ++s;
    for (; *format && *format != '%'; ++format) if (*s++ != *format) return 0;
    unsigned base = format[1] == 'x' ? 16 : format[1] == 'o' ? 8 : 10;
    const int negative = *s == '-';
    s += negative;
    if (format[1] == 'i' && *s == '0') { base = 8; if (s[1] == 'x') { base = 16; s += 2; } }
    const char *start = s;
    const uint32_t value = parse(&s, base);
    if (s == start) return 0;
    *out = negative ? -value : value;
    return 1;
}

int vsnprintf(char *to, size_t room, const char *format, va_list args) {
    size_t length = 0;
#define EMIT(c) do { if (length + 1 < room) to[length] = (c); ++length; } while (0)
    for (; *format; ++format) {
        if (*format != '%') { EMIT(*format); continue; }
        int left = 0, zero = 0, width = 0, precision = -1;
        for (++format; *format == '-' || *format == '0' || *format == '+'; ++format) { left |= *format == '-'; zero |= *format == '0'; }
        width = parse(&format, 10);
        if (*format == '.') { ++format; precision = parse(&format, 10); }
        while (*format == 'l' || *format == 'h') ++format;
        char digits[12];
        const char *text = digits;
        int size = 0, negative = 0;
        switch (*format) {
        case 'c': digits[0] = va_arg(args, int); size = 1; break;
        case 's': text = va_arg(args, const char *); size = strlen(text); if (precision >= 0 && size > precision) size = precision; break;
        case '%': digits[0] = '%'; size = 1; break;
        case 'd': case 'i': case 'u': case 'x': case 'X': case 'p': {
            uint32_t value = va_arg(args, uint32_t);
            const unsigned base = *format == 'd' || *format == 'i' || *format == 'u' ? 10 : 16;
            if ((*format == 'd' || *format == 'i') && (int32_t)value < 0) { negative = 1; value = -value; }
            char *at = digits + 12;
            do { const unsigned digit = value % base; *--at = digit < 10 ? '0' + digit : 'a' + digit - 10; value /= base; } while (value);
            text = at; size = digits + 12 - at;
            if (precision > size) { zero = 1; width = precision + negative; }
            break;
        }
        default: fail("libc: unsupported printf conversion");
        }
        if (negative && zero) EMIT('-');
        if (!left) for (int i = size + negative; i < width; ++i) EMIT(zero ? '0' : ' ');
        if (negative && !zero) EMIT('-');
        for (int i = 0; i < size; ++i) EMIT(text[i]);
        if (left) for (int i = size + negative; i < width; ++i) EMIT(' ');
    }
    if (room) to[length < room ? length : room - 1] = 0;
    return length;
}
int snprintf(char *to, size_t room, const char *format, ...) { va_list a; va_start(a, format); const int n = vsnprintf(to, room, format, a); va_end(a); return n; }
int sprintf(char *to, const char *format, ...) { va_list a; va_start(a, format); const int n = vsnprintf(to, 0x7fffffff, format, a); va_end(a); return n; }
int vfprintf(FILE *f, const char *format, va_list args) {
    char line[512];
    const int n = vsnprintf(line, sizeof line, format, args);
    for (const char *c = line; *c; ++c) CONSOLE = *c;
    return n;
}
int vprintf(const char *format, va_list a) { return vfprintf(stdout, format, a); }
int printf(const char *format, ...) { va_list a; va_start(a, format); const int n = vfprintf(stdout, format, a); va_end(a); return n; }
int fprintf(FILE *f, const char *format, ...) { va_list a; va_start(a, format); const int n = vfprintf(f, format, a); va_end(a); return n; }
int putchar(int c) { CONSOLE = c; return c; }
int puts(const char *s) { while (*s) putchar(*s++); putchar('\n'); return 0; }

FILE *fopen(const char *path, const char *mode) {
    if (strcmp(path, "doom1.wad") == 0) return &wad_handle;
    errno = ENOENT;
    return 0;
}
int fclose(FILE *f) { return 0; }
int fflush(FILE *f) { return 0; }
size_t fread(void *to, size_t size, size_t count, FILE *f) { fail("libc: fread is not supported"); }
size_t fwrite(const void *from, size_t size, size_t count, FILE *f) { fail("libc: fwrite is not supported"); }
int fseek(FILE *f, long offset, int whence) { fail("libc: fseek is not supported"); }
long ftell(FILE *f) { fail("libc: ftell is not supported"); }
int remove(const char *path) { fail("libc: remove is not supported"); }
int rename(const char *from, const char *to) { fail("libc: rename is not supported"); }
int mkdir(const char *path, unsigned mode) { return -1; }
int system(const char *command) { fail("libc: system is not supported"); }

#define FLOATING(name) void name(void) { fail("libc: floating point is not supported: " #name); }
FLOATING(__mulsf3) FLOATING(__divsf3) FLOATING(__addsf3) FLOATING(__ltdf2) FLOATING(__fixsfsi) FLOATING(__floatsisf) FLOATING(__extendsfdf2) FLOATING(__subsf3) FLOATING(__floatunsisf)
double fabs(double x) { fail("libc: floating point is not supported: fabs"); }
