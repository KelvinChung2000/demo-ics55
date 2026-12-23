#include "board.h"
#include <cstring>

struct Core {
    uint32_t x[16] = {}, pc = 0;
    uint64_t frames = 0, retired = 0;
};

static int32_t field(uint32_t inst, int high, int low, int at) { return (inst >> low & ((2u << (high - low)) - 1)) << at; }

static uint32_t alu(uint32_t f3, uint32_t a, uint32_t b, bool alternate) {
    switch (f3) {
    case 0: return alternate ? a - b : a + b;
    case 1: return a << (b & 31);
    case 2: return int32_t(a) < int32_t(b);
    case 3: return a < b;
    case 4: return a ^ b;
    case 5: return alternate ? uint32_t(int32_t(a) >> (b & 31)) : a >> (b & 31);
    case 6: return a | b;
    default: return a & b;
    }
}

static unsigned alu_frames(uint32_t f3, uint32_t b, bool alternate, bool from_register) {
    if (f3 == 1 || f3 == 5) return 2 + from_register + (f3 == 5 && alternate && (b & 31) > 24);
    return f3 == 2 || f3 == 3 ? 2 : 1;
}

static void step(Core &core, Board &board) {
    const auto unsupported = [&](const char *what) {
        fprintf(stderr, "pc %06x: %s\n", core.pc, what);
        exit(2);
    };
    if (core.pc >= address::ROM || core.pc & 3) unsupported("the program counter left the RAM");
    uint32_t inst;
    memcpy(&inst, &board.memory[core.pc], 4);
    const uint32_t f3 = field(inst, 14, 12, 0), rd = field(inst, 11, 7, 0), a = core.x[field(inst, 18, 15, 0)], b = core.x[field(inst, 23, 20, 0)];
    const int32_t sign = int32_t(inst) >> 31, imm_i = int32_t(inst) >> 20;
    const bool alternate = inst >> 30 & 1;
    const uint64_t cycle = 4 * core.frames;
    uint32_t next = core.pc + 4, value = 0, target = rd;
    unsigned frames = 1;
    const auto aligned = [&](uint32_t at) {
        at &= 0xffffff;
        if (at & ((1u << (f3 & 3)) - 1)) unsupported("misaligned access");
        return at;
    };
    switch (inst & 0x7f) {
    case 0x37: value = inst & 0xfffff000; break;
    case 0x17: value = core.pc + (inst & 0xfffff000); break;
    case 0x6f: value = next; next = core.pc + (sign << 20 | field(inst, 19, 12, 12) | field(inst, 20, 20, 11) | field(inst, 30, 21, 1)); frames = 3; break;
    case 0x67: value = next; next = a + imm_i; frames = 3; break;
    case 0x63: {
        const bool base = f3 & 4 ? (f3 & 2 ? a < b : int32_t(a) < int32_t(b)) : a == b, taken = base != bool(f3 & 1);
        if (taken) next = core.pc + (sign << 12 | field(inst, 7, 7, 11) | field(inst, 30, 25, 5) | field(inst, 11, 8, 1));
        frames = taken ? 4 : 2;
        target = 0;
        break;
    }
    case 0x03: {
        const uint32_t at = aligned(a + imm_i);
        if (at < address::IO) memcpy(&value, &board.memory[at], 4);
        else value = board.input(at, cycle);
        value = f3 == 0 ? int8_t(value) : f3 == 1 ? int16_t(value) : f3 == 4 ? uint8_t(value) : f3 == 5 ? uint16_t(value) : value;
        frames = 3;
        break;
    }
    case 0x0b: {
        const bool texture = field(inst, 19, 15, 0) == 0;
        if (f3 == 3 || f3 > 5 || inst >> 25 > texture || (texture && (f3 != 4 || rd == 1))) unsupported("unknown indexed load");
        const uint32_t at = aligned((texture ? core.x[1] >> 25 | (inst >> 25 ? core.x[1] & 0xff00 : 0) : a) + b);
        if (at >= address::IO) unsupported("indexed load from a device");
        memcpy(&value, &board.memory[at], 4);
        value = f3 == 0 ? int8_t(value) : f3 == 1 ? int16_t(value) : f3 == 4 ? uint8_t(value) : f3 == 5 ? uint16_t(value) : value;
        frames = 3;
        if (texture) {
            if (core.x[6] != core.x[7] || core.x[7] & 0xff) unsupported("the colour map is not aligned in x6 and x7");
            value = board.memory[(core.x[7] | value) & 0xffffff];
            core.x[1] += core.x[2];
            frames = 5;
        }
        break;
    }
    case 0x23: {
        const uint32_t at = aligned(a + (sign << 11 | field(inst, 30, 25, 5) | field(inst, 11, 7, 0)));
        if (at < address::ROM) memcpy(&board.memory[at], &b, 1u << f3);
        else if (at >= address::IO) board.output(at, b, cycle);
        else unsupported("write to the ROM");
        frames = 3;
        target = 0;
        break;
    }
    case 0x13: value = alu(f3, a, imm_i, f3 == 5 && alternate); frames = alu_frames(f3, imm_i, alternate, false); break;
    case 0x33:
        if (inst >> 25 != 1) { value = alu(f3, a, b, alternate); frames = alu_frames(f3, b, alternate, true); break; }
        if (f3) unsupported("high product");
        value = a * b;
        frames = 6;
        break;
    default: unsupported("unknown instruction");
    }
    if (target) core.x[target & 15] = value;
    core.pc = next;
    core.frames += frames;
    ++core.retired;
}

int main(int argc, char **argv) {
    Board board(Options(argc, argv));
    Core core;
    while (!board.finished()) step(core, board);
    board.report();
    fprintf(stderr, "%" PRIu64 " instructions, %" PRIu64 " cycles\n", core.retired, 4 * core.frames);
    return board.exit_code.value_or(0);
}
