"""C programs for the features that the random programs do not use, and an interrupt handler."""

FEATURES = {
    "function_table": """
u32 add(u32 x) { return x + 1; }
u32 triple(u32 x) { return x * 3; }
u32 flip(u32 x) { return x ^ 0xffff; }
u32 (*const table[])(u32) = {add, triple, flip};
volatile u16 count = 3;
int main(void) {
    for (u16 i = 0; i < count; i++) hex(table[i](100000ul * i + 7));
    return 0;
}
""",
    "callback_with_stack_arguments": """
typedef u32 (*callback)(u16, u16, u16, u16, u16, u16, u16, u32);
static u32 weigh(u16 a, u16 b, u16 c, u16 d, u16 e, u16 f, u16 g, u32 h) {
    return a + 2 * b + 3 * c + 5 * d + 7 * e + 11 * f + 13 * g + h;
}
static u32 mix(u16 a, u16 b, u16 c, u16 d, u16 e, u16 f, u16 g, u32 h) { return a ^ b ^ c ^ d ^ e ^ f ^ g ^ h; }
__attribute__((noinline)) u32 use(callback f, u16 s) {
    return f(s, s + 1, s + 2, s + 3, s + 4, s + 5, s + 6, 70000ul) + f(1, 2, 3, 4, 5, 6, 7, s);
}
callback volatile chosen = weigh;
int main(void) {
    hex(use(chosen, 9));
    chosen = mix;
    hex(use(chosen, 100));
    return 0;
}
""",
    "struct_by_value": """
struct wide { u16 x, y, z; u32 w; };
struct pair { u8 a, b; };
__attribute__((noinline)) struct wide scale(struct wide s, u16 k) {
    s.x += k; s.w *= k; s.z ^= s.y;
    return s;
}
__attribute__((noinline)) struct pair swap(struct pair p) {
    struct pair r = {p.b, p.a};
    return r;
}
volatile u16 seven = 7;
int main(void) {
    struct wide q = {seven, 2, 3, 70000ul}, r = scale(q, 3);
    hex(r.x); hex(r.y); hex(r.z); hex(r.w); hex(q.x); hex(q.w);
    struct pair p = {(u8)seven, 9};
    p = swap(p);
    hex(p.a); hex(p.b);
    return 0;
}
""",
    "recursion_through_a_pointer": """
typedef u16 (*visit)(u16, void *);
__attribute__((noinline)) u16 walk(u16 n, visit f, void *c) { return n ? f(n, c) + walk(n - 1, f, c) : 0; }
static u16 scale(u16 a, void *c) { return a * *(u16 *)c; }
static u16 gather(u16 a, void *c) { *(u16 *)c += a; return *(u16 *)c; }
volatile u16 nine = 9;
int main(void) {
    u16 s = nine;
    hex(walk(20, scale, &s)); hex(walk(20, gather, &s)); hex(s);
    return 0;
}
""",
    "state_machine": """
struct machine { u16 state; struct machine *(*step)(struct machine *, u8); };
static struct machine *even(struct machine *, u8);
static struct machine *odd(struct machine *m, u8 c) { m->state = m->state * 3 + c; m->step = even; return m; }
static struct machine *even(struct machine *m, u8 c) { m->state ^= c << 4; m->step = c & 1 ? odd : even; return m; }
int main(void) {
    struct machine first = {1, even}, *m = &first;
    for (u8 i = 0; i < 40; i++) m = m->step(m, i * 7);
    hex(m->state);
    return 0;
}
""",
}

LIVE_CARRY = """
volatile u16 seed = 12345, rounds = 2000;
int main(void) {
    u16 x = seed;
    u32 total = seed;
    for (u16 i = rounds; i; i--) {
        total += 125;
        x = (x >> 1) ^ (u16)(total >> 3) ^ i;
    }
    hex(x); hex(total);
    for (u16 i = rounds; i; i--) {
        total -= 125;
        x = (x >> 1) ^ (u16)(total >> 3) ^ i;
    }
    hex(x); hex(total);
    return 0;
}
"""

HANDLER = """
#define ENABLE (*(volatile u8 *)0xfff3)
#define ACKNOWLEDGE (*(volatile u8 *)0xfff6)
volatile u16 ticks;
volatile u32 mixed = 1;
void interrupt(void) {
    ACKNOWLEDGE = 1;
    ticks++;
    mixed = mixed * (ticks | 1) + (mixed >> 3);
}
"""


def interrupted(source: str) -> str:
    """Add a handler that changes every caller-saved register and enable it at the start of `main`."""
    before, separator, body = source.rpartition("int main(void) {")
    assert separator
    return f"{before}{HANDLER}{separator} ENABLE = 1; {body}"
