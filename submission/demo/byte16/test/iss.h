#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <vector>

struct Write {
    uint16_t addr;
    uint8_t data;
};

struct Iss {
    std::vector<uint8_t> mem;
    std::vector<Write> writes;
    uint16_t r[16] = {}, pc = 0;
    bool t = false;
    uint64_t cycles = 0, count = 0;
    explicit Iss(std::vector<uint8_t> image) : mem(std::move(image)) { mem.resize(65536); }

    [[noreturn]] void bad(const char *why) {
        fprintf(stderr, "pc %04x: %s\n", pc, why);
        exit(1);
    }
    void put(uint16_t a, uint8_t d) {
        mem[a] = d;
        writes.push_back({a, d});
        if (a == 0xfff2)
            returning = true;
        if (a == 0xfff3)
            jumps = 0;
    }
    static int16_t s(uint16_t x) { return int16_t(x); }

    bool in_slot = false, sign_a = false, sign_b = false, high_valid = false;
    uint16_t high = 0;
    bool jump = false;
    uint16_t target = 0;
    bool kill = false, loaded = false;

    std::deque<uint64_t> entries;
    uint64_t jumps = 0;
    uint16_t resume = 0;
    bool returning = false, landing = false;
    uint16_t land(uint16_t to) {
        ++jumps;
        if (returning) {
            returning = false;
            cycles += 9;
            ++jumps;
            to = resume;
        }
        if (entries.empty() || entries.front() != jumps)
            return to;
        entries.pop_front();
        cycles += 9;
        ++jumps;
        resume = to;
        return mem[0xfff0] | mem[0xfff1] << 8;
    }

    void logic(int n, uint16_t x) {
        r[n] = x;
        t = x == 0;
    }
    void sum(int n, uint32_t x, bool set) {
        r[n] = x;
        if (set)
            t = x >> 16 & 1;
    }
    void operate(int op, int n, uint16_t b) {
        const uint16_t a = r[n];
        switch (op) {
        case 0:
            r[n] = b;
            break;
        case 1:
            logic(n, a & b);
            break;
        case 2:
            logic(n, a | b);
            break;
        case 3:
            logic(n, a ^ b);
            break;
        case 4:
            if (t)
                r[n] = b;
            break;
        case 5:
            t = (a & b) == 0;
            break;
        case 7:
            t = a == b;
            break;
        case 8:
            sum(n, uint32_t(a) + b, false);
            break;
        case 9:
            sum(n, uint32_t(a) + b, true);
            break;
        case 10:
            sum(n, uint32_t(a) + b + t, true);
            break;
        case 12:
            t = a < b;
            break;
        case 13:
            t = s(a) < s(b);
            break;
        case 14:
            t = a < b || (a == b && t);
            break;
        case 15:
            t = s(a) < s(b) || (a == b && t);
            break;
        default:
            bad("reserved operation");
        }
    }
    void product(int n, uint32_t x) {
        r[n] = x;
        high = x >> 16;
    }
    void step() {
        if (landing)
            pc = land(pc);
        landing = false;
        const uint8_t b0 = mem[pc], b1 = mem[uint16_t(pc + 1)];
        const int m = b0 >> 4, n = b0 & 15, major = b1 >> 4, k = b1 & 15;
        const uint16_t literal = mem[uint16_t(pc + 2)] | mem[uint16_t(pc + 3)] << 8;
        const bool slot = in_slot, jumping = jump, killed = kill;
        const uint16_t to = target;
        in_slot = jump = kill = false;
        const bool reads_flag = major == 8 ? n < 8 || n == 12 || n == 13 : major == 1 ? k == 14 : major == 0 || (major == 2 && k != 11) ? k == 4 || k == 10 || k == 14 || k == 15 : major == 2;
        if (loaded && reads_flag && !killed)
            bad("the instruction after a load reads T");
        loaded = false;
        const bool branch = major == 8 || (major == 1 && k == 2),
                   wide = (major == 2 && k != 11) || (major == 8 && n >= 12);
        uint16_t next = pc + (wide ? 4 : 2);
        cycles += 2;
        ++count;
        if (slot && (branch || wide))
            bad("branch or two-word instruction in a branch slot");
        const uint16_t imm = (b0 & 0xf0) | k, simm = int16_t(int8_t(imm));
        auto word = [&] {
            const uint16_t a = r[n] + (k & 14) + 16 * (k & 1);
            if (a & 1)
                bad("misaligned word access");
            cycles += 5;
            return a;
        };
        auto byte = [&] {
            cycles += 4;
            return uint16_t(r[n] + k);
        };
        auto complement = [&](uint16_t b) { return uint16_t(k >= 12 ? ~b : b); };
        if (killed) {
        } else {
            if (wide)
                cycles += 2;
            switch (major) {
            case 0:
                operate(k, n, r[m]);
                break;
            case 1:
                switch (k) {
                case 0:
                    sign_a = r[n] >> 15;
                    sign_b = r[m] >> 15;
                    high_valid = true;
                    product(n, uint32_t(r[n]) * r[m]);
                    cycles += 2;
                    break;
                case 8:
                    if (!high_valid)
                        bad("no product");
                    r[n] = high;
                    break;
                case 2:
                    jump = true;
                    target = r[m];
                    cycles += 3;
                    break;
                case 12:
                    r[n] -= r[m];
                    break;
                case 13:
                    sum(n, uint32_t(r[n]) - r[m], true);
                    break;
                case 14:
                    sum(n, uint32_t(r[n]) - r[m] - t, true);
                    break;
                case 15:
                    if (!high_valid)
                        bad("no product");
                    if (sign_a)
                        r[n] -= r[m];
                    sign_a = sign_b;
                    break;
                default:
                    bad("reserved");
                }
                break;
            case 2:
                if (k == 11)
                    r[n] += t;
                else
                    operate(k, n, complement(literal));
                break;
            case 4: {
                const uint16_t a = word(), v = r[m];
                --cycles;
                put(a, v);
                put(a + 1, v >> 8);
                break;
            }
            case 5: {
                const uint16_t a = word();
                --cycles;
                loaded = true;
                logic(m, mem[a] | mem[uint16_t(a + 1)] << 8);
                break;
            }
            case 6:
                put(byte(), r[m]);
                --cycles;
                break;
            case 7:
                logic(m, mem[byte()]);
                loaded = true;
                break;
            case 9:
                r[n] += simm;
                break;
            case 10:
                sum(n, uint32_t(r[n]) + simm, true);
                break;
            case 11:
                r[n] = simm;
                break;
            case 12:
                logic(n, r[n] & imm);
                break;
            case 13:
                t = r[n] == simm;
                break;
            case 14:
                t = r[n] < uint16_t(~simm);
                break;
            case 15:
                r[n] = uint32_t(r[n]) * imm >> 8;
                high_valid = false;
                cycles += 2;
                break;
            case 8: {
                const uint16_t near = pc + 2 + (int16_t(int8_t(imm << 7 | imm >> 1)) << 1);
                const int kind = n;
                if (kind >= 12) {
                    const bool go = kind == 12 ? t : kind == 13 ? !t : true;
                    if (kind == 15)
                        r[14] = next;
                    if (go)
                        next = literal, landing = true, cycles += 5;
                    else
                        cycles += 1;
                } else {
                    const bool go = kind < 4 ? t : kind < 8 ? !t : true;
                    const int slot = kind & 3;
                    if (slot == 3 || kind > 9)
                        bad("reserved branch");
                    if (go)
                        jump = true, target = near, cycles += (near ^ (pc + 2)) >> 8 & 255 ? 3 : 2;
                    else
                        cycles += 1;
                    kill = go ? slot == 0 : slot == 2;
                }
                break;
            }
            default:
                bad("reserved major opcode");
            }
        }
        in_slot = branch && !wide;
        landing |= jumping;
        pc = jumping ? to : next;
    }
};
