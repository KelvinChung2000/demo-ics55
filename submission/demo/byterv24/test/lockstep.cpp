#include "Vcore.h"
#include "Vcore___024root.h"
#include "iss.h"
#include "verilated.h"
#include <cstring>
#include <optional>
#include <string>

constexpr uint32_t CONSOLE = 0xffffe0;
constexpr uint32_t EXIT_LAST_BYTE = 0xffffe7;

class Expectations {
  public:
    explicit Expectations(const char *writer) : writer(writer) {}
    bool match(Iss &iss, const std::vector<RegisterWrite> &queue, unsigned rd, uint32_t value, uint64_t cycle) {
        while (queue.size() == checked) iss.step();
        const RegisterWrite &expected = queue[checked++];
        if (expected.rd == rd && expected.value == value) return true;
        fprintf(stderr, "cycle %lu: %s wrote x%u=%08x, iss wrote x%u=%08x at pc %06x (%08x)\n",
                cycle, writer, rd, value, expected.rd, expected.value, expected.pc, expected.inst);
        return false;
    }

  private:
    const char *writer;
    uint64_t checked = 0;
};

class WritebackMonitor {
  public:
    bool sample(const Vcore___024root &core, Iss &iss, uint64_t cycle) {
        digits = digits >> 8 | uint32_t(core.core__DOT__result) << 24;
        advance_digits = advance_digits >> 8 | uint32_t(core.core__DOT__address) << 24;
        if (core.core__DOT__p3 && core.core__DOT__advance_write && !links.match(iss, iss.links, 1, advance_digits, cycle)) return false;
        link_digits = link_digits >> 8 | uint32_t(core.core__DOT__pc_sum) << 24;
        if (core.core__DOT__p1 && core.core__DOT__link && !links.match(iss, iss.links, 1, link_digits, cycle)) return false;
        if (!core.core__DOT__p2) return true;
        const int row = __builtin_ffs(core.core__DOT__write_row) - 1, col = __builtin_ffs(core.core__DOT__write_col) - 1;
        if (row < 0) return true;
        const unsigned slot = col * 4 + row;
        const unsigned rd = slot >= FIRST_PAIRED ? slot ^ core.core__DOT__renamed : slot;
        return rd == 0 || results.match(iss, iss.register_writes, rd, digits, cycle);
    }

  private:
    static constexpr unsigned FIRST_PAIRED = 6;
    uint32_t digits = 0, link_digits = 0, advance_digits = 0;
    Expectations results{"core"}, links{"link"};
};

class MemoryPort {
  public:
    enum Command : uint8_t { FETCH, LOAD, ADDRESS, STORE };

    explicit MemoryPort(const std::vector<uint8_t> &image) : memory(image) {}

    std::optional<MemoryWrite> clock(Command command, uint8_t data) {
        std::optional<MemoryWrite> write;
        const uint32_t base = jump ? pointer & ~3 : fetch;
        const uint32_t address = command == FETCH ? base | (slot & 1) << 1 | slot >> 1 : pointer;
        out = memory[address];
        driving = command == FETCH || command == LOAD;
        jump = command == ADDRESS;
        if (command == FETCH) fetch = (base + (slot == 3 ? 4 : 0)) & ADDRESS_MASK;
        else if (command == ADDRESS) pointer = data << 16 | pointer >> 8;
        else pointer = (pointer + 1) & ADDRESS_MASK;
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
    uint32_t pointer = 0, fetch = 0;
    uint8_t slot = 0;
    bool jump = false;
};

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: lockstep IMAGE [MAX_CYCLES] [TRACE]\n"); return 2; }
    const uint64_t max_cycles = argc > 2 ? strtoull(argv[2], nullptr, 0) : 10000000;
    std::vector<uint8_t> image(ADDRESS_MASK + 1);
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
        if (cycle == max_cycles) { fprintf(stderr, "timeout after %lu cycles, iss pc %06x\n", cycle, iss.pc); return 1; }
        if (drive_q && port.driving) { fprintf(stderr, "cycle %lu: both sides drive the data bus\n", cycle); return 1; }
        const uint8_t bus = drive_q ? dout_q : port.driving ? port.out : uint8_t(rand());
        if (const auto got = port.clock(command_q, bus)) {
            if (!drive_q) { fprintf(stderr, "cycle %lu: store without data\n", cycle); return 1; }
            while (checked == iss.writes.size()) iss.step();
            const MemoryWrite expected = iss.writes[checked++];
            if (!(expected == *got)) {
                fprintf(stderr, "cycle %lu: core wrote [%06x]=%02x, iss wrote [%06x]=%02x near pc %06x\n",
                        cycle, got->addr, got->data, expected.addr, expected.data, iss.pc);
                return 1;
            }
            if (trace) fprintf(trace, "%06x %02x\n", got->addr, got->data);
            if (got->addr == CONSOLE) putchar(got->data);
            halted = got->addr == EXIT_LAST_BYTE;
        }
        const auto command = MemoryPort::Command(core.command);
        const bool drive = core.drive;
        const uint8_t dout = core.dout;
        if (cycle > 4 && !writebacks.sample(*core.rootp, iss, cycle)) return 1;
        core.clk = 1;
        core.eval();
        core.clk = 0;
        core.rst = cycle < 6;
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
