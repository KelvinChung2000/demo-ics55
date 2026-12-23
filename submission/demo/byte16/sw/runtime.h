#pragma once
#define CONSOLE ((volatile char *)0xfff8)
#define TIMER ((volatile char *)0xfff4)
int ee_printf(const char *format, ...);
