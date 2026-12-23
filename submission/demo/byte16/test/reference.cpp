#include "iss.h"
#include <fstream>
#include <iterator>
int main(int, char **argv) {
    std::ifstream f(argv[1], std::ios::binary);
    std::vector<uint8_t> image((std::istreambuf_iterator<char>(f)), {});
    Iss a(image), b(image);
    for (int i = 0; i < 16; ++i)
        a.r[i] = 0x1111 * i, b.r[i] = ~(0x1111 * i);
    size_t seen = 0;
    FILE *out = fopen(argv[2], "w");
    for (;;) {
        while (a.writes.size() <= seen)
            a.step();
        while (b.writes.size() <= seen)
            b.step();
        for (; seen < a.writes.size() && seen < b.writes.size(); ++seen) {
            const Write x = a.writes[seen], y = b.writes[seen];
            if (x.addr != y.addr) {
                fprintf(stderr, "address depends on power-up state\n");
                return 1;
            }
            if (x.data == y.data)
                fprintf(out, "%04x %02x\n", x.addr, x.data);
            else
                fprintf(out, "%04x xx\n", x.addr);
            if (x.addr == 0xfffc) {
                fclose(out);
                return 0;
            }
        }
    }
}
