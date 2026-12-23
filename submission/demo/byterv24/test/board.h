#pragma once
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <map>
#include <optional>
#include <string>
#include <vector>

namespace address {
constexpr uint32_t ROM = 0x800000, IO = 0xffffe0, CONSOLE = 0xffffe0, EXIT = 0xffffe4, MILLIS = 0xffffe8, KEY = 0xffffec;
constexpr uint32_t PALETTE = 0xfffff0, FRAME = 0xfffff4, MODE = 0xfffff8, LAST_WORD = 0xfffffc;
}

class Options {
  public:
    Options(int argc, char **argv) {
        for (int i = 1; i < argc; ++i) {
            const std::string argument = argv[i];
            const size_t split = argument.find('=');
            if (split == std::string::npos) fail("argument " + argument + " has no value. Write NAME=VALUE.");
            values[argument.substr(0, split)] = argument.substr(split + 1);
        }
    }
    bool has(const std::string &name) const { return values.count(name); }
    std::string text(const std::string &name) const {
        if (!has(name)) fail("argument " + name + " is missing. Add " + name + "=VALUE.");
        return values.at(name);
    }
    double number(const std::string &name) const { return std::stod(text(name)); }
    [[noreturn]] static void fail(const std::string &message) {
        fprintf(stderr, "%s\n", message.c_str());
        exit(2);
    }

  private:
    std::map<std::string, std::string> values;
};

struct KeyEvent {
    uint32_t millis, code;
};

class Board {
  public:
    std::vector<uint8_t> memory = std::vector<uint8_t>(1 << 24);
    std::optional<int> exit_code;
    uint64_t frames = 0, first_frame = 0, last_frame = 0, slowest = 0, picture_hash = 14695981039346656037ull;

    explicit Board(const Options &options) : clock_ns(options.number("clock_ns")), frame_limit(options.number("frames")), mode(options.number("mode")) {
        load(options.text("image"), 0);
        if (options.has("wad")) load(options.text("wad"), address::ROM);
        if (options.has("pictures")) pictures = options.text("pictures");
        if (options.has("every")) picture_step = options.number("every");
        if (options.has("keys")) read_keys(options.text("keys"));
    }

    uint32_t input(uint32_t word, uint64_t cycle) const {
        const uint32_t millis = double(cycle) * clock_ns * 1e-6;
        if (word == address::MILLIS) return millis;
        if (word == address::KEY) return !keys.empty() && keys.front().millis <= millis ? keys.front().code : 0;
        return word == address::MODE ? mode : 0;
    }

    void output(uint32_t word, uint32_t value, uint64_t cycle) {
        switch (word) {
        case address::CONSOLE: putchar(value & 0xff); break;
        case address::EXIT: exit_code = value; break;
        case address::KEY: keys.pop_front(); break;
        case address::PALETTE: palette = value; break;
        case address::FRAME: show(value, cycle); break;
        default: Options::fail("the program wrote a register that the board does not have");
        }
    }

    bool finished() const { return exit_code || frames == frame_limit; }

    void report() const {
        if (frames < 3) return;
        const double cycles = double(last_frame - first_frame) / (frames - 1);
        fprintf(stderr, "%" PRIu64 " frames, %.0f cycles per frame, %.2f frames per second at %.3f ns, slowest %.1f ms, pictures %016" PRIx64 "\n",
                frames, cycles, 1e9 / (cycles * clock_ns), clock_ns, slowest * clock_ns * 1e-6, picture_hash);
    }

  private:
    static constexpr unsigned WIDTH = 320, HEIGHT = 200, COLOURS = 256;

    void load(const std::string &path, uint32_t at) {
        FILE *file = fopen(path.c_str(), "rb");
        if (!file || !fread(&memory[at], 1, address::IO - at, file)) Options::fail("cannot read " + path);
        fclose(file);
    }

    void read_keys(const std::string &path) {
        FILE *file = fopen(path.c_str(), "r");
        if (!file) Options::fail("cannot read " + path);
        for (KeyEvent event; fscanf(file, "%u %x", &event.millis, &event.code) == 2;) keys.push_back(event);
        fclose(file);
    }

    uint32_t word(uint32_t at) const { return memory[at] | memory[at + 1] << 8 | memory[at + 2] << 16 | uint32_t(memory[at + 3]) << 24; }
    void hash(uint32_t value) { picture_hash = (picture_hash ^ value) * 1099511628211ull; }

    void show(uint32_t pixels, uint64_t cycle) {
        for (unsigned i = 0; i < WIDTH * HEIGHT; i += 4) hash(word(pixels + i));
        for (unsigned i = 0; i < COLOURS; ++i) hash(word(palette + 4 * i));
        if (!pictures.empty() && frames % picture_step == 0) save(pixels);
        if (frames == 0) first_frame = cycle;
        else slowest = std::max(slowest, cycle - last_frame);
        last_frame = cycle;
        ++frames;
    }

    void save(uint32_t pixels) const {
        char name[32];
        snprintf(name, sizeof name, "/frame%05" PRIu64 ".ppm", frames);
        FILE *file = fopen((pictures + name).c_str(), "wb");
        if (!file) Options::fail("cannot write " + pictures + name);
        fprintf(file, "P6 %u %u 255\n", WIDTH, HEIGHT);
        for (unsigned i = 0; i < WIDTH * HEIGHT; ++i) {
            const uint32_t colour = word(palette + 4 * memory[pixels + i]);
            for (int shift = 16; shift >= 0; shift -= 8) fputc(colour >> shift & 0xff, file);
        }
        fclose(file);
    }

    double clock_ns;
    uint64_t frame_limit, picture_step = 1;
    uint32_t mode, palette = 0;
    std::string pictures;
    std::deque<KeyEvent> keys;
};
