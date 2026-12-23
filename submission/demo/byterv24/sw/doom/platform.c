#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "board.h"
#include "divide.h"
#include "doomgeneric.h"
#include "w_file.h"

struct color { uint32_t b : 8, g : 8, r : 8, a : 8; };
extern struct color colors[256];

static wad_file_t wad;
extern wad_file_class_t stdc_wad_file;

static wad_file_t *open_wad(char *path) {
    if (strcmp(path, "doom1.wad") != 0) return 0;
    wad.file_class = &stdc_wad_file;
    wad.mapped = WAD;
    wad.length = WAD_BYTES;
    return &wad;
}
static void close_wad(wad_file_t *file) {}
static size_t read_wad(wad_file_t *file, unsigned offset, void *to, size_t bytes) {
    memcpy(to, WAD + offset, bytes);
    return bytes;
}
wad_file_class_t stdc_wad_file = {open_wad, close_wad, read_wad};

void DG_Init(void) {}
extern pixel_t *I_VideoBuffer;
void DG_DrawFrame(void) {}
void I_FinishUpdate(void) { PALETTE = (uint32_t)colors; FRAME = (uint32_t)I_VideoBuffer; }
void DG_SleepMs(uint32_t ms) {}
uint32_t DG_GetTicksMs(void) { return MILLIS; }
int DG_GetKey(int *pressed, unsigned char *key) {
    const uint32_t event = KEY;
    if (!(event & KEY_VALID)) return 0;
    KEY = 0;
    *pressed = (event & KEY_DOWN) != 0;
    *key = event;
    return 1;
}
void DG_SetWindowTitle(const char *title) {}

static char *arguments[] = {"doom", "-iwad", "doom1.wad", "-mb", "2", 0, 0, 0, 0};
enum { FIXED_ARGUMENTS = 5 };

static int append(int count, char *argument) {
    arguments[count] = argument;
    return count + 1;
}

int main(void) {
    int count = FIXED_ARGUMENTS;
    switch (MODE) {
    case MODE_TITLE: break;
    case MODE_PLAY: count = append(append(append(count, "-warp"), "1"), "1"); break;
    case MODE_TIMEDEMO: count = append(append(count, "-timedemo"), "demo1"); break;
    default: puts("The MODE register holds no known mode. Set it to 0, 1 or 2."); exit(1);
    }
    prepare_division();
    doomgeneric_Create(count, arguments);
    for (;;) doomgeneric_Tick();
}
