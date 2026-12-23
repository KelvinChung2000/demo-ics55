#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <utility>
#include <vector>

constexpr uint32_t ADDRESS_MASK = 0xffffff;

struct MemoryWrite {
    uint32_t addr;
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
    std::vector<RegisterWrite> register_writes, links;
    std::vector<MemoryWrite> writes;
    std::vector<uint8_t> memory;
    uint32_t x[16] = {};
    uint32_t pc = 0;
    uint64_t retired = 0;

    explicit Iss(std::vector<uint8_t> image) : memory(std::move(image)) {}

    void step() {
        const uint32_t inst = load(pc, 4);
        const uint32_t opcode = inst & 0x7f, f3 = inst >> 12 & 7, f7 = inst >> 25;
        const uint32_t rd = inst >> 7 & 31, a = x[inst >> 15 & 15], b = x[inst >> 20 & 15];
        const int32_t imm_i = int32_t(inst) >> 20;
        const int32_t imm_s = (int32_t(inst) >> 25 << 5) | (inst >> 7 & 31);
        const int32_t imm_b = (int32_t(inst) >> 31 << 12) | (inst << 4 & 0x800) | (inst >> 20 & 0x7e0) | (inst >> 7 & 0x1e);
        const int32_t imm_j = (int32_t(inst) >> 31 << 20) | (inst & 0xff000) | (inst >> 9 & 0x800) | (inst >> 20 & 0x7fe);
        uint32_t next = pc + 4, value = 0;
        bool writes_rd = true;
        switch (opcode) {
        case 0x37: value = inst & 0xfffff000; break;
        case 0x17: value = pc + (inst & 0xfffff000); break;
        case 0x6f: next = pc + imm_j; break;
        case 0x67: next = a + imm_i; break;
        case 0x63: writes_rd = false; if (taken(f3, a, b)) next = pc + imm_b; break;
        case 0x03: {
            value = extended(f3, load(a + imm_i, 1u << (f3 & 3)));
            break;
        }
        case 0x0b: {
            const bool texture = (inst >> 15 & 31) == 0;
            if (f3 == 3 || f3 > 5 || f7 > texture || (texture && (f3 != 4 || rd == 1))) unsupported(inst);
            const uint32_t index = !texture ? a : x[1] >> 25 | (f7 ? x[1] & 0xff00 : 0);
            value = extended(f3, load(index + b, 1u << (f3 & 3)));
            if (texture) {
                if (x[6] != x[7] || x[7] & 0xff) unsupported(inst);
                value |= x[7];
                if (rd) register_writes.push_back({pc, inst, rd, value});
                value = load(value, 1);
                x[1] += x[2];
                links.push_back({pc, inst, 1, x[1]});
            }
            break;
        }
        case 0x23: writes_rd = false; store(a + imm_s, b, 1u << (f3 & 3)); break;
        case 0x13: value = alu(f3, a, imm_i, f3 == 5 && (f7 & 0x20)); break;
        case 0x33:
            if (f7 == 1 && f3) unsupported(inst);
            value = f7 == 1 ? a * b : alu(f3, a, b, f7 & 0x20); break;
        default: unsupported(inst);
        }
        const bool jumps = opcode == 0x6f || opcode == 0x67;
        if (jumps && (rd > 1 || next & 3)) unsupported(inst);
        if (jumps && rd) {
            x[rd] = pc + 4;
            links.push_back({pc, inst, rd, pc + 4});
        } else if (writes_rd && rd) {
            x[rd & 15] = value;
            register_writes.push_back({pc, inst, rd, value});
        }
        pc = next;
        ++retired;
    }

  private:
    [[noreturn]] void unsupported(uint32_t inst) const {
        fprintf(stderr, "iss: unsupported instruction %08x at %06x\n", inst, pc);
        exit(2);
    }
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
    static uint32_t extended(uint32_t f3, uint32_t value) {
        return f3 == 0 ? int8_t(value) : f3 == 1 ? int16_t(value) : value;
    }
    void check_aligned(uint32_t addr, unsigned size) const {
        if (addr % size == 0) return;
        fprintf(stderr, "iss: misaligned access %08x at pc %06x\n", addr, pc);
        exit(2);
    }
    uint32_t load(uint32_t addr, unsigned size) const {
        check_aligned(addr, size);
        uint32_t value = 0;
        for (unsigned i = 0; i < size; ++i) value |= uint32_t(memory[(addr + i) & ADDRESS_MASK]) << (8 * i);
        return value;
    }
    void store(uint32_t addr, uint32_t value, unsigned size) {
        check_aligned(addr, size);
        for (unsigned i = 0; i < size; ++i) {
            const uint32_t at = (addr + i) & ADDRESS_MASK;
            memory[at] = value >> (8 * i);
            writes.push_back({at, memory[at]});
        }
    }
};
