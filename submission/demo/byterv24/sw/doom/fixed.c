#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include "m_fixed.h"

fixed_t FixedMul(fixed_t a, fixed_t b) {
    const int32_t a_high = a >> 16, b_high = b >> 16;
    const uint32_t a_low = a & 0xffff, b_low = b & 0xffff;
    return ((uint32_t)(a_high * b_high) << 16) + a_high * b_low + a_low * b_high + (a_low * b_low >> 16);
}

fixed_t FixedDiv(fixed_t a, fixed_t b) {
    uint32_t dividend = a < 0 ? -(uint32_t)a : a, divisor = b < 0 ? -(uint32_t)b : b;
    if (dividend >> 14 >= divisor) return (a ^ b) < 0 ? INT_MIN : INT_MAX;
    uint32_t quotient = 0, scaled = divisor, bit = 1u << 16;
    while (scaled <= dividend >> 1) { scaled <<= 1; bit <<= 1; }
    for (; bit > 1u << 16; bit >>= 1, scaled >>= 1) if (dividend >= scaled) { dividend -= scaled; quotient |= bit; }
    for (; bit && dividend; bit >>= 1, dividend <<= 1) if (dividend >= divisor) { dividend -= divisor; quotient |= bit; }
    return (a ^ b) < 0 ? -quotient : quotient;
}
