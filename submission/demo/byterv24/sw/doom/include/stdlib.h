#pragma once
#include <stddef.h>
void *malloc(size_t); void *calloc(size_t, size_t); void *realloc(void *, size_t); void free(void *);
void exit(int) __attribute__((noreturn)); void abort(void) __attribute__((noreturn)); int atexit(void (*)(void));
int atoi(const char *); double atof(const char *); long strtol(const char *, char **, int); int abs(int); char *getenv(const char *); int system(const char *); int rand(void); void srand(unsigned);
#define EXIT_SUCCESS 0
#define EXIT_FAILURE 1
