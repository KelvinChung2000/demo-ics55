#pragma once
#include <stdint.h>

#define WAD ((unsigned char *)0x800000)
#define WAD_BYTES 4196020

#define CONSOLE (*(volatile char *)0xffffe0)
#define EXIT (*(volatile uint32_t *)0xffffe4)
#define MILLIS (*(volatile uint32_t *)0xffffe8)
#define KEY (*(volatile uint32_t *)0xffffec)
#define PALETTE (*(volatile uint32_t *)0xfffff0)
#define FRAME (*(volatile uint32_t *)0xfffff4)
#define MODE (*(volatile uint32_t *)0xfffff8)

enum Mode { MODE_TITLE, MODE_PLAY, MODE_TIMEDEMO };
enum { KEY_VALID = 0x200, KEY_DOWN = 0x100 };
