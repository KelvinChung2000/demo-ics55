#include <stdint.h>
#include <string.h>
#include "doomdef.h"
#include "i_system.h"
#include "r_local.h"
#include "w_wad.h"
#include "z_zone.h"

enum { FLAT_BYTES = 64 * 64, EXPANDED_BYTES = 256 * 256, FLATS = 128, LIGHT_TABLE = 256, LIGHT_TABLES = 34 };

extern byte *ylookup[];
extern int columnofs[];
extern int firstflat;

void draw_column(byte *to, const byte *source, const lighttable_t *colormap, uint32_t position, uint32_t step, int count);
void draw_span(byte *to, const byte *source, const lighttable_t *colormap, uint32_t position, uint32_t step, int count);

void R_InitDataAligned(void) {
    static _Alignas(LIGHT_TABLE) lighttable_t aligned[LIGHT_TABLES * LIGHT_TABLE];
    R_InitData();
    colormaps = memcpy(aligned, colormaps, sizeof aligned);
}

void R_DrawColumn(void) {
    draw_column(ylookup[dc_yl] + columnofs[dc_x], dc_source, dc_colormap,
                (uint32_t)(dc_texturemid + (dc_yl - centery) * dc_iscale) << 9, (uint32_t)dc_iscale << 9, dc_yh - dc_yl + 1);
}

static void expand(uint32_t *to, const byte *flat) {
    for (int y = 0; y < 64; ++y, flat += 64) {
        const uint32_t *const row = to;
        for (int x = 0; x < 64; x += 2) {
            const uint32_t pair = flat[x] | flat[x + 1] << 16;
            *to++ = pair | pair << 8;
        }
        to += 32;
        for (int copy = 1; copy < 4; ++copy, to += 32)
            for (int word = 0; word < 32; ++word) *to++ = row[word];
    }
}

static const byte *expanded(const byte *flat) {
    static byte *copies[FLATS];
    static const byte *first;
    if (!first) {
        int lump = firstflat;
        while (!W_LumpLength(lump)) ++lump;
        first = W_CacheLumpNum(lump, PU_STATIC);
    }
    const uint32_t index = (uint32_t)(flat - first) / FLAT_BYTES;
    if (index >= FLATS) I_Error("The flat at %p is outside the first %d flats. Raise FLATS.", flat, FLATS);
    if (!copies[index]) expand(Z_Malloc(EXPANDED_BYTES, PU_CACHE, &copies[index]), flat);
    return copies[index];
}

void R_DrawSpan(void) {
    draw_span(ylookup[ds_y] + columnofs[ds_x1], expanded(ds_source), ds_colormap,
              ((uint32_t)ds_xfrac << 10 & 0xffff0000) | (ds_yfrac >> 6 & 0xffff),
              ((uint32_t)ds_xstep << 10 & 0xffff0000) | (ds_ystep >> 6 & 0xffff), ds_x2 - ds_x1 + 1);
}
