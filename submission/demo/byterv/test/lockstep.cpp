#include "Vcore.h"
#include "Vcore___024root.h"
#include "iss.h"
#include "verilated.h"
#include <cstring>
#include <optional>
#include <string>

constexpr uint16_t TIMER = 0xfff4;
constexpr uint16_t CONSOLE = 0xfff8;
constexpr uint16_t HALT = 0xfffc;

class WritebackMonitor {
  public:
    bool sample(const Vcore___024root &core, Iss &iss, uint64_t cycle) {
        digits = digits >> 8 | uint32_t(core.core__DOT__result) << 24;
        if (!core.core__DOT__p2) return true;
        const int row = __builtin_ffs(core.core__DOT__write_row) - 1, col = __builtin_ffs(core.core__DOT__write_col) - 1;
        if (row < 0) return true;
        const unsigned slot = col * 4 + row;
        const unsigned rd = slot >= FIRST_PAIRED ? slot ^ core.core__DOT__renamed : slot;
        if (rd == 0) return true;
        while (iss.register_writes.size() == checked) iss.step();
        const RegisterWrite &expected = iss.register_writes[checked++];
        if (expected.rd == rd && expected.value == digits) return true;
        fprintf(stderr, "cycle %lu: core wrote x%u=%08x, iss wrote x%u=%08x at pc %04x (%08x)\n",
                cycle, rd, digits, expected.rd, expected.value, expected.pc, expected.inst);
        return false;
    }

  private:
    static constexpr unsigned FIRST_PAIRED = 6;
    uint32_t digits = 0;
    uint64_t checked = 0;
};

class MemoryPort {
  public:
    enum Command : uint8_t { FETCH, LOAD, ADDRESS, STORE };

    explicit MemoryPort(const std::vector<uint8_t> &image) : memory(image) {}

    std::optional<MemoryWrite> clock(Command command, uint8_t data) {
        std::optional<MemoryWrite> write;
        const uint16_t base = jump ? pointer & ~3 : fetch;
        const uint16_t address = command == FETCH ? base | (slot & 1) << 1 | slot >> 1 : pointer;
        out = memory[address];
        driving = command == FETCH || command == LOAD;
        jump = command == ADDRESS;
        if (command == FETCH) fetch = base + (slot == 3 ? 4 : 0);
        else if (command == ADDRESS) pointer = data << 8 | pointer >> 8;
        else ++pointer;
        slot = command == FETCH ? (slot + 1) & 3 : 0;
        if (command == STORE) {
            memory[address] = data;
            write = MemoryWrite{address, data};
        }
        return write;
    }

    bool driving = false;
    uint8_t out = 0;

  private:
    std::vector<uint8_t> memory;
    uint16_t pointer = 0, fetch = 0;
    uint8_t slot = 0;
    bool jump = false;
};

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: lockstep IMAGE [MAX_CYCLES] [TRACE]\n"); return 2; }
    const uint64_t max_cycles = argc > 2 ? strtoull(argv[2], nullptr, 0) : 10000000;
    std::vector<uint8_t> image(65536);
    FILE *file = fopen(argv[1], "rb");
    if (!file) { perror(argv[1]); return 2; }
    if (!fread(image.data(), 1, image.size(), file)) { fprintf(stderr, "%s is empty\n", argv[1]); return 2; }
    fclose(file);
    FILE *trace = argc > 3 ? fopen(argv[3], "w") : nullptr;
    if (argc > 3 && !trace) { perror(argv[3]); return 2; }

    Iss iss(image);
    MemoryPort port(image);
    Vcore core;
    WritebackMonitor writebacks;
    auto command_q = MemoryPort::ADDRESS;
    bool drive_q = false;
    uint8_t dout_q = 0;
    uint64_t cycle = 0, checked = 0;
    core.clk = 0;
    core.rst = 1;
    core.din = 0;
    core.eval();
    for (bool halted = false; !halted; ++cycle) {
        if (cycle == max_cycles) { fprintf(stderr, "timeout after %lu cycles, iss pc %04x\n", cycle, iss.pc); return 1; }
        if (drive_q && port.driving) { fprintf(stderr, "cycle %lu: both sides drive the data bus\n", cycle); return 1; }
        const uint8_t bus = drive_q ? dout_q : port.driving ? port.out : uint8_t(rand());
        if (const auto got = port.clock(command_q, bus)) {
            if (!drive_q) { fprintf(stderr, "cycle %lu: store without data\n", cycle); return 1; }
            while (checked == iss.writes.size()) iss.step();
            const MemoryWrite expected = iss.writes[checked++];
            if (!(expected == *got)) {
                fprintf(stderr, "cycle %lu: core wrote [%04x]=%02x, iss wrote [%04x]=%02x near pc %04x\n",
                        cycle, got->addr, got->data, expected.addr, expected.data, iss.pc);
                return 1;
            }
            if (trace) fprintf(trace, "%04x %02x\n", got->addr, got->data);
            if (got->addr == CONSOLE) putchar(got->data);
            if (got->addr == TIMER) fprintf(stderr, "timer %u: cycle %lu, instruction %lu\n", got->data, cycle, iss.retired);
            halted = got->addr == HALT;
        }
        const auto command = MemoryPort::Command(core.command);
        const bool drive = core.drive;
        const uint8_t dout = core.dout;
        if (cycle > 4 && !writebacks.sample(*core.rootp, iss, cycle)) return 1;
        core.clk = 1;
        core.eval();
        core.clk = 0;
        core.rst = cycle < 3;
        core.din = bus;
        core.eval();
        command_q = cycle > 4 ? command : MemoryPort::ADDRESS;
        drive_q = drive && cycle > 4;
        dout_q = dout;
    }
    if (trace) fclose(trace);
    fprintf(stderr, "ok: %lu cycles, %lu instructions, CPI %.3f, %lu bytes checked\n",
            cycle, iss.retired, double(cycle) / iss.retired, checked);
    return 0;
}
