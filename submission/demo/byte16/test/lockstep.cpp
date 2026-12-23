#include "Vlockstep_top.h"
#include "iss.h"
#include <fstream>
#include <iterator>
#include <random>
int main(int argc, char **argv) {
    std::ifstream f(argv[1], std::ios::binary);
    std::vector<uint8_t> image((std::istreambuf_iterator<char>(f)), {});
    Iss iss(image);
    std::vector<uint8_t> mem = image;
    mem.resize(65536);
    Verilated::commandArgs(argc, argv);
    Vlockstep_top top;
    size_t seen = 0;
    uint64_t begin = 0, iss_begin = 0;
    const uint64_t limit = argc > 2 ? strtoull(argv[2], 0, 0) : 400000000;
    const int interval = argc > 3 ? atoi(argv[3]) : 0;
    std::mt19937 rng(1);
    uint64_t jumps = 0, entries = 0;
    auto tick = [&] {
        if (interval && rng() % interval == 0)
            top.irq = 1;
        top.clk = 0;
        top.mem_rdata = mem[top.mem_addr];
        top.eval();
        top.mem_rdata = mem[top.mem_addr];
        top.eval();
        const bool w = top.mem_write;
        const uint16_t a = top.mem_addr;
        const uint8_t d = top.mem_wdata;
        if (w && a == 0xfff3)
            jumps = 0;
        jumps += top.jumped;
        if (top.entered)
            iss.entries.push_back(jumps), ++entries;
        if (w && a == 0xfff6)
            top.irq = 0;
        top.clk = 1;
        top.eval();
        return std::tuple(w, a, d);
    };
    uint16_t shadow[16] = {}, regs[16] = {};
    uint8_t low = 0;
    uint16_t last_pc = 0;
    top.rst = 1;
    for (int i = 0; i < 8; ++i)
        tick();
    top.rst = 0;
    for (uint64_t cycle = 0; cycle < limit; ++cycle) {
        const bool lo = top.lo_write, hi = top.hi_write;
        const int reg = top.write_reg;
        const uint8_t digit = top.write_digit;
        if (lo)
            low = digit;
        if (hi) {
            const uint16_t v = digit << 8 | low;
            if (shadow[reg] != v) {
                shadow[reg] = v;
                int changed = -1;
                uint64_t steps = 0;
                while (changed < 0 && steps++ < 1000000) {
                    last_pc = iss.pc;
                    iss.step();
                    for (int i = 0; i < 16; ++i)
                        if (iss.r[i] != regs[i]) {
                            regs[i] = iss.r[i];
                            changed = i;
                        }
                }
                if (changed != reg || regs[reg] != v) {
                    printf("cycle %lu: rtl r%d=%04x, iss r%d=%04x at pc %04x\n", cycle, reg, v, changed,
                           changed < 0 ? 0 : regs[changed], last_pc);
                    return 1;
                }
            }
        }
        auto [w, a, d] = tick();
        if (top.clash) {
            printf("bus clash at cycle %lu\n", cycle);
            return 1;
        }
        if (!w || top.rst)
            continue;
        while (iss.writes.size() <= seen)
            iss.step();
        const Write want = iss.writes[seen++];
        if (want.addr != a || want.data != d) {
            printf("cycle %lu write %zu: got %04x=%02x, want %04x=%02x, iss pc %04x\n", cycle, seen, a, d,
                   want.addr, want.data, iss.pc);
            return 1;
        }
        mem[a] = d;
        if (a == 0xfff8)
            putchar(d);
        if (a == 0xfff4) {
            if (d)
                begin = cycle, iss_begin = iss.cycles;
            else
                printf("timed: rtl %lu, iss %lu\n", cycle - begin, iss.cycles - iss_begin);
        }
        if (a == 0xfffc) {
            printf("halt: %zu writes match, %lu cycles, %lu interrupts\n", seen, cycle, entries);
            return 0;
        }
    }
    printf("no halt after %zu writes\n", seen);
    return 1;
}
