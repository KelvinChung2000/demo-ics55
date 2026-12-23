#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>

struct MemoryWrite {
    uint16_t addr;
    uint8_t data;
    bool operator==(const MemoryWrite &other) const { return addr == other.addr && data == other.data; }
};

struct RegisterWrite {
    uint32_t pc;
    uint32_t inst;
    unsigned rd;
    uint32_t value;
};

class Iss {
  public:
    std::vector<RegisterWrite> register_writes;
    std::vector<uint8_t> memory;
    uint32_t x[16] = {};
    uint32_t pc = 0;
    uint64_t retired = 0;
    std::vector<MemoryWrite> writes;

    explicit Iss(std::vector<uint8_t> image) : memory(std::move(image)) {}

    void step() {
        const uint32_t inst = load(pc, 4);
        const uint32_t opcode = inst & 0x7f, f3 = inst >> 12 & 7, f7 = inst >> 25;
        const uint32_t rd = inst >> 7 & 15, a = x[inst >> 15 & 15], b = x[inst >> 20 & 15];
        const int32_t imm_i = int32_t(inst) >> 20;
        const int32_t imm_s = (int32_t(inst) >> 25 << 5) | (inst >> 7 & 31);
        const int32_t imm_b = (int32_t(inst) >> 31 << 12) | (inst << 4 & 0x800) | (inst >> 20 & 0x7e0) | (inst >> 7 & 0x1e);
        const int32_t imm_j = (int32_t(inst) >> 31 << 20) | (inst & 0xff000) | (inst >> 9 & 0x800) | (inst >> 20 & 0x7fe);
        uint32_t next = pc + 4, value = 0;
        bool writes_rd = true;
        switch (opcode) {
        case 0x37: value = inst & 0xfffff000; break;
        case 0x6f: value = pc + 4; next = pc + imm_j; break;
        case 0x67: value = pc + 4; next = (a + imm_i) & ~1u; break;
        case 0x63: writes_rd = false; if (taken(f3, a, b)) next = pc + imm_b; break;
        case 0x03: {
            const unsigned size = 1u << (f3 & 3);
            value = load(a + imm_i, size);
            if (f3 == 0) value = int8_t(value);
            if (f3 == 1) value = int16_t(value);
            break;
        }
        case 0x23: writes_rd = false; store(a + imm_s, b, 1u << (f3 & 3)); break;
        case 0x13: value = alu(f3, a, imm_i, f3 == 5 && (f7 & 0x20)); break;
        case 0x33:
            if (f7 == 1 && f3) { fprintf(stderr, "iss: unsupported instruction %08x at %04x\n", inst, pc); exit(2); }
            value = f7 == 1 ? a * b : alu(f3, a, b, f7 & 0x20); break;
        default: fprintf(stderr, "iss: unsupported instruction %08x at %04x\n", inst, pc); exit(2);
        }
        if (writes_rd && rd) {
            x[rd] = value;
            register_writes.push_back({pc, inst, rd, value});
        }
        pc = next & 0xffff;
        ++retired;
    }

  private:
    static bool taken(uint32_t f3, uint32_t a, uint32_t b) {
        const bool base = (f3 & 4) ? ((f3 & 2) ? a < b : int32_t(a) < int32_t(b)) : a == b;
        return base != bool(f3 & 1);
    }
    static uint32_t alu(uint32_t f3, uint32_t a, uint32_t b, bool alt) {
        switch (f3) {
        case 0: return alt ? a - b : a + b;
        case 1: return a << (b & 31);
        case 2: return int32_t(a) < int32_t(b);
        case 3: return a < b;
        case 4: return a ^ b;
        case 5: return alt ? uint32_t(int32_t(a) >> (b & 31)) : a >> (b & 31);
        case 6: return a | b;
        default: return a & b;
        }
    }
    uint32_t load(uint32_t addr, unsigned size) const {
        if (addr % size) { fprintf(stderr, "iss: misaligned access %08x at pc %04x\n", addr, pc); exit(2); }
        uint32_t value = 0;
        for (unsigned i = 0; i < size; ++i) value |= uint32_t(memory[(addr + i) & 0xffff]) << (8 * i);
        return value;
    }
    void store(uint32_t addr, uint32_t value, unsigned size) {
        if (addr % size) { fprintf(stderr, "iss: misaligned access %08x at pc %04x\n", addr, pc); exit(2); }
        for (unsigned i = 0; i < size; ++i) {
            const uint16_t at = (addr + i) & 0xffff;
            memory[at] = value >> (8 * i);
            writes.push_back({at, memory[at]});
        }
    }
};
