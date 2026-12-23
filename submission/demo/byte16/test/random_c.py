"""Random C programs with explicit widths, which a 32-bit host and byte16 must run alike."""

from __future__ import annotations

import random
from dataclasses import dataclass, field

BITS = {"u8": 8, "s8": 8, "u16": 16, "s16": 16, "u32": 32, "s32": 32}
TYPES = tuple(BITS)
EDGES = (
    0,
    1,
    2,
    3,
    5,
    7,
    8,
    15,
    16,
    31,
    100,
    127,
    128,
    255,
    256,
    1000,
    32767,
    32768,
    65535,
    0x7FFFFFFF,
    0x80000000,
    0xFFFFFFFF,
)
HEADER = """#include <stdint.h>
typedef uint8_t u8; typedef int8_t s8; typedef uint16_t u16; typedef int16_t s16; typedef uint32_t u32; typedef int32_t s32;
#ifdef HOST
#include <stdio.h>
static void hex(u32 v) { printf("%08x\\n", (unsigned)v); }
#else
#include "runtime.h"
static void hex(u32 v) {
    for (int i = 28; i >= 0; i -= 4) { u8 d = (v >> i) & 15; *CONSOLE = d < 10 ? 48 + d : 87 + d; }
    *CONSOLE = 10;
}
#endif
"""


@dataclass(frozen=True)
class Array:
    name: str
    type: str
    length: int


@dataclass(frozen=True)
class Function:
    name: str
    parameters: tuple[str, ...]
    result: str
    iterations: bool = False


@dataclass
class RandomC:
    seed: int
    arrays: int = 4
    functions: int = 3
    rings: int = 3
    out: list[str] = field(default_factory=lambda: [HEADER])
    memory: list[Array] = field(default_factory=list)
    callable: list[Function] = field(default_factory=list)
    serial: int = 0

    def __post_init__(self) -> None:
        self.random = random.Random(self.seed)

    def source(self) -> str:
        """The whole program; it prints its variables and every array."""
        for index in range(self.arrays):
            self.array(index)
        for index in range(self.rings):
            self.ring(index)
        for index in range(self.functions):
            self.function(index)
        self.main()
        return "\n".join(self.out) + "\n"

    def fresh(self) -> int:
        self.serial += 1
        return self.serial

    def array(self, index: int) -> None:
        kind = self.random.choice(TYPES)
        array = Array(f"g{index}", kind, self.random.choice([8, 16, 32]))
        offset = 1 << (BITS[kind] - 1) if kind[0] == "s" else 0
        values = (str(self.random.randrange(1 << BITS[kind]) - offset) for _ in range(array.length))
        self.out.append(f"{kind} {array.name}[{array.length}] = {{{', '.join(values)}}};")
        self.memory.append(array)

    def ring(self, index: int) -> None:
        """A loop that passes values from variable to variable, which the compiler unrolls."""
        size = self.random.randrange(2, 5)
        mixed = self.random.random() < 0.3
        kinds = (
            self.random.choices(["u16", "s16", "u32", "u8"], k=size)
            if mixed
            else [self.random.choice(["u16", "s16", "u32"])] * size
        )
        names = [f"r{index}_{k}" for k in range(size)]
        array = self.random.choice(self.memory)
        parameters = ", ".join(f"{kind} {name}" for kind, name in zip(kinds, names, strict=True))
        body = [f"{kinds[-1]} next = {self.expression(names, 2, kinds[-1])};"]
        if self.random.random() < 0.4:
            body.append(f"{array.name}[i & {array.length - 1}] ^= ({array.type}){names[0]};")
        body += [f"{names[k]} = ({kinds[k]}){names[k + 1]};" for k in range(size - 1)] + [f"{names[-1]} = next;"]
        digest = " ^ ".join(f"(u32){name} * {2 * k + 1}u" for k, name in enumerate(names))
        self.out.append(
            f"__attribute__((noinline)) {kinds[-1]} ring{index}({parameters}, u16 n) {{\n  u16 i = 0;\n  do {{ {' '.join(body)} }} while (++i < n);"
        )
        self.out.append(f"  return ({kinds[-1]})({digest});\n}}")
        self.callable.append(Function(f"ring{index}", tuple(kinds), kinds[-1], iterations=True))

    def function(self, index: int) -> None:
        kinds = [self.random.choice(TYPES) for _ in range(self.random.randrange(1, 6))]
        result = self.random.choice(TYPES)
        names = [f"p{index}_{k}" for k in range(len(kinds))]
        parameters = ", ".join(f"{kind} {name}" for kind, name in zip(kinds, names, strict=True))
        self.out.append(
            f"{self.random.choice(['static', '__attribute__((noinline))'])} {result} f{index}({parameters}) {{"
        )
        self.out += self.block(names, nesting=2, room=40)
        self.out.append(f"  return {self.expression(names, 2, result)};\n}}")
        self.callable.append(Function(f"f{index}", tuple(kinds), result))

    def main(self) -> None:
        self.out.append("int main(void) {\n  s32 a = 1; u32 b = 77777; s16 c = -5; u8 e = 200;")
        self.out += self.block(["a", "b", "c", "e"], nesting=3, room=60)
        for ring in (function for function in self.callable if function.iterations):
            arguments = ", ".join(self.literal(kind) for kind in ring.parameters)
            self.out.append(f"  for (u16 n = 0; n < 8; n++) hex((u32){ring.name}({arguments}, n));")
        self.out += [f"  hex({name});" for name in ("a", "b", "(u32)c", "e")]
        self.out += [f"  for (u16 i = 0; i < {array.length}; i++) hex((u32){array.name}[i]);" for array in self.memory]
        self.out.append("  return 0;\n}")

    def literal(self, kind: str) -> str:
        value = self.random.choice([*EDGES, self.random.randrange(1 << BITS[kind])]) & ((1 << BITS[kind]) - 1)
        return f"(({kind}){value}{'u' if BITS[kind] < 32 else 'ul'})"

    def leaf(self, names: list[str], kind: str) -> str:
        draw = self.random.random()
        if draw < 0.65 and names:
            return f"(({kind}){self.random.choice(names)})"
        if draw < 0.8:
            array = self.random.choice(self.memory)
            return f"(({kind}){array.name}[(u16)({self.leaf(names, 'u16')}) & {array.length - 1}])"
        return self.literal(kind)

    def shift(self, kind: str, left: str, right: str, operator: str) -> str:
        amount = str(self.random.randrange(BITS[kind])) if self.random.random() < 0.8 else f"((u8){right} & 15)"
        wide = "s32" if operator == ">>" and kind[0] == "s" else "u32"
        return f"(({kind})(({wide}){left} {operator} ({amount})))"

    def expression(self, names: list[str], depth: int, kind: str) -> str:
        if depth == 0 or self.random.random() < 0.15:
            return self.leaf(names, kind)
        operator = self.random.choice(
            ["+", "-", "*", "&", "|", "^", "+", "-", "&", "<<", ">>", "?", "compare", "logic", "negate", "/", "cast"]
        )
        left, right = self.expression(names, depth - 1, kind), self.expression(names, depth - 1, kind)
        match operator:
            case "<<" | ">>":
                return self.shift(kind, left, right, operator)
            case "?":
                return f"({self.condition(names, depth - 1)} ? {left} : {right})"
            case "compare":
                return f"(({kind})({self.condition(names, depth - 1)}))"
            case "logic":
                link = self.random.choice(["&&", "||"])
                return f"(({kind})({self.condition(names, depth - 1)} {link} {self.condition(names, depth - 1)}))"
            case "negate":
                return f"(({kind})(-(u32){left}))"
            case "/":
                return (
                    f"(({kind})((u32){left} {self.random.choice('/%')} ((u32){right} | 1)))"
                    if self.random.random() < 0.3
                    else left
                )
            case "cast":
                return f"(({kind}){self.expression(names, depth - 1, self.random.choice(TYPES))})"
            case _:
                return f"(({kind})((u32){left} {operator} (u32){right}))"

    def condition(self, names: list[str], depth: int) -> str:
        kind = self.random.choice(TYPES)
        operator = self.random.choice(["<", ">", "<=", ">=", "==", "!="])
        return f"({self.expression(names, depth, kind)} {operator} {self.expression(names, depth, kind)})"

    def loop(self, names: list[str], nesting: int, room: int) -> list[str]:
        kind, index = self.random.choice(["u16", "s16", "u32", "u8"]), f"i{self.fresh()}"
        array = self.random.choice(self.memory)
        fixed = self.random.random() < 0.5 or not names
        bound = str(self.random.randrange(1, 12)) if fixed else f"(({kind})(({self.random.choice(names)}) & 7))"
        place = f"{array.name}[({index} * {self.random.choice([1, 1, 2, 3])}u) & {array.length - 1}]"
        value = self.expression([*names, f"(u16){index}"], 1, array.type)
        lines = [f"  for ({kind} {index} = 0; {index} < {bound}; {index}++) {{"]
        lines.append(f"    {place} {self.random.choice(['+=', '^=', '='])} {value};")
        return [*lines, *self.block(names, nesting=nesting - 1, room=room // 4), "  }"]

    def call(self, names: list[str], function: Function) -> str:
        arguments = [self.expression(names, 1, kind) for kind in function.parameters]
        arguments += [str(self.random.randrange(12))] if function.iterations else []
        return f"{function.name}({', '.join(arguments)})"

    def block(self, visible: list[str], *, nesting: int, room: int) -> list[str]:
        """Two to five statements; `room` limits how often calls run inside loops."""
        lines: list[str] = []
        names = list(visible)
        for _ in range(self.random.randrange(2, 6)):
            draw = self.random.random()
            if draw < 0.35:
                kind, name = self.random.choice(TYPES), f"v{self.fresh()}"
                lines.append(f"  {kind} {name} = {self.expression(names, 2, kind)};")
                names.append(name)
            elif draw < 0.55:
                lines.append(f"  {self.random.choice(names)} = {self.expression(names, 3, self.random.choice(TYPES))};")
            elif draw < 0.7:
                array = self.random.choice(self.memory)
                at = self.expression(names, 1, "u16")
                lines.append(
                    f"  {array.name}[(u16)({at}) & {array.length - 1}] = {self.expression(names, 2, array.type)};"
                )
            elif draw < 0.82 and nesting:
                lines += [f"  if ({self.condition(names, 1)}) {{", *self.block(names, nesting=nesting - 1, room=room)]
                lines += ["  } else {", *self.block(names, nesting=nesting - 1, room=room), "  }"]
            elif draw < 0.95 and nesting and room > 1:
                lines += self.loop(names, nesting, room)
            elif self.callable and room > 8:
                function, name = self.random.choice(self.callable), f"v{self.fresh()}"
                lines.append(f"  {function.result} {name} = {self.call(names, function)};")
                names.append(name)
        return lines
