#include "Vsystem.h"
#include "verilated.h"
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

namespace map {
constexpr uint32_t WAD = 0x800000, IO = 0xffffe0, CONSOLE = 0xffffe0, EXIT = 0xffffe4, MILLIS = 0xffffe8, KEY = 0xffffec;
constexpr uint32_t PALETTE = 0xfffff0, FRAME = 0xfffff4;
}
constexpr unsigned WIDTH = 320, HEIGHT = 200;

class Board {
  public:
    Board(const char *image, const char *wad, std::string folder, double clock_ns)
        : memory(1 << 24), folder(std::move(folder)), clock_ns(clock_ns) {
        load(image, 0, map::WAD);
        load(wad, map::WAD, map::IO - map::WAD);
    }

    uint8_t read(uint32_t address, uint64_t cycle) const {
        if (address < map::IO) return memory[address];
        const uint32_t word = (address & ~3u) == map::MILLIS ? uint32_t(double(cycle) * clock_ns * 1e-6) : 0;
        return word >> 8 * (address & 3);
    }

    void write(uint32_t address, uint8_t data, uint64_t cycle) {
        if (address < map::WAD) { memory[address] = data; return; }
        if (address < map::IO) { fprintf(stderr, "write to ROM at %06x in cycle %" PRIu64 "\n", address, cycle); exit(1); }
        registers[address - map::IO] = data;
        if (address == map::CONSOLE) putchar(data), fflush(stdout);
        if (address == map::EXIT) { fprintf(stderr, "exit %u in cycle %" PRIu64 "\n", data, cycle); exit(data); }
        if (address == map::FRAME + 3) show(cycle);
    }

    unsigned frames = 0;

  private:
    uint32_t reg(uint32_t address) const { return word(registers, address - map::IO); }
    static uint32_t word(const std::vector<uint8_t> &from, uint32_t at) { return from[at] | from[at + 1] << 8 | from[at + 2] << 16 | from[at + 3] << 24; }

    void load(const char *path, uint32_t at, size_t room) {
        FILE *file = fopen(path, "rb");
        if (!file || !fread(&memory[at], 1, room, file)) { fprintf(stderr, "cannot read %s\n", path); exit(2); }
        fclose(file);
    }

    void show(uint64_t cycle) {
        char name[32];
        snprintf(name, sizeof name, "/frame%05u.ppm", frames++);
        FILE *file = fopen((folder + name).c_str(), "wb");
        if (!file) { perror(name); exit(2); }
        fprintf(file, "P6 %u %u 255\n", WIDTH, HEIGHT);
        const uint32_t pixels = reg(map::FRAME), palette = reg(map::PALETTE);
        for (unsigned i = 0; i < WIDTH * HEIGHT; ++i) {
            const uint32_t colour = word(memory, palette + 4 * memory[pixels + i]);
            for (int shift = 16; shift >= 0; shift -= 8) fputc(colour >> shift & 0xff, file);
        }
        fclose(file);
        fprintf(stderr, "frame %u at cycle %" PRIu64 ", %.1f ms after the last\n", frames - 1, cycle, double(cycle - last) * clock_ns * 1e-6);
        last = cycle;
    }

    std::vector<uint8_t> memory, registers = std::vector<uint8_t>(32);
    std::string folder;
    double clock_ns;
    uint64_t last = 0;
};

int main(int argc, char **argv) {
    if (argc != 6) { fprintf(stderr, "usage: doom IMAGE WAD FOLDER FRAMES CLOCK_NS\n"); return 2; }
    Board board(argv[1], argv[2], argv[3], atof(argv[5]));
    const unsigned frames = atoi(argv[4]);
    Verilated::randReset(2);
    Vsystem system;
    system.clk = 0;
    system.user_reset = 1;
    system.eval();
    for (uint64_t cycle = 0; board.frames < frames; ++cycle) {
        const uint32_t address = system.address;
        if (system.write && !system.user_reset) board.write(address, system.write_data, cycle);
        system.read_data = board.read(address, cycle);
        system.clk = 1;
        system.eval();
        system.clk = 0;
        if (cycle == 8) system.user_reset = 0;
        system.eval();
    }
    return 0;
}
