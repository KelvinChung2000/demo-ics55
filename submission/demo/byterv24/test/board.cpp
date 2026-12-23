#include "Vsystem.h"
#include "board.h"
#include "verilated.h"

int main(int argc, char **argv) {
    const Options options(argc, argv);
    Board board(options);
    FILE *trace = options.has("trace") ? fopen(options.text("trace").c_str(), "w") : nullptr;
    const uint64_t limit = options.has("cycles") ? uint64_t(options.number("cycles")) : ~0ull;
    Verilated::randReset(2);
    Verilated::randSeed(options.has("seed") ? int(options.number("seed")) : 1);
    constexpr uint64_t RESET_CYCLES = 8;
    Vsystem system;
    system.clk = 0;
    system.user_reset = 1;
    system.eval();
    uint32_t written = 0;
    for (uint64_t cycle = 0; !board.finished(); ++cycle) {
        if (cycle == limit) Options::fail("the program did not end within the cycle limit");
        const uint32_t at = system.address;
        const bool is_io = at >= address::IO;
        if (system.write && !system.user_reset) {
            const uint8_t data = system.write_data;
            if (trace) fprintf(trace, "%06x %02x\n", at, data);
            written = written >> 8 | uint32_t(data) << 24;
            if (!is_io) board.memory[at] = data;
            else if ((at & ~3u) == address::CONSOLE) board.output(address::CONSOLE, data, cycle);
            else if ((at & 3) == 3) board.output(at & ~3u, written, cycle);
        }
        system.read_data = is_io ? board.input(at & ~3u, cycle) >> 8 * (at & 3) : board.memory[at];
        system.clk = 1;
        system.eval();
        system.clk = 0;
        if (cycle == RESET_CYCLES) system.user_reset = 0;
        system.eval();
    }
    if (trace) fclose(trace);
    board.report();
    return board.exit_code.value_or(0);
}
