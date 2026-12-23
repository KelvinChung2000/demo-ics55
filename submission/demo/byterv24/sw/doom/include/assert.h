#pragma once
#define assert(x) ((x) ? (void)0 : abort())
void abort(void) __attribute__((noreturn));
