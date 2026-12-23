"""Rewrite clang assembly from stdin: fuse an add and a load into an indexed load, and shift left by 1 with an add."""

from __future__ import annotations

import re
import sys

LOADS = {"lb": 0, "lh": 1, "lw": 2, "lbu": 4, "lhu": 5}
REGISTER = re.compile(r"\b(?:zero|ra|sp|[ast]\d+)\b")
STRAIGHT = re.compile(r"\t(?:l[bhw]u?|s[bhw]|add|sub|and|or|xor|mv|li|lui|neg|not|s[lr][la]|slt|seqz|snez|mul)[iu]*\t")
WINDOW = 12


def fields(line: str) -> list[str]:
    return line.split("#")[0].replace(",", " ").split()


def fused_load(lines: list[str], at: int) -> int | None:
    _, target, left, right = fields(lines[at])
    if "zero" in (left, right):
        return None
    for index in range(at + 1, min(at + WINDOW, len(lines))):
        words = fields(lines[index])
        if len(words) == 3 and words[0] in LOADS and words[2] == f"0({target})":
            if words[1] != target:
                return None
            lines[index] = f"\t.insn r 0x0b, {LOADS[words[0]]}, 0, {target}, {left}, {right}\n"
            return index
        if not STRAIGHT.match(lines[index]) or target in REGISTER.findall(lines[index]) or words[1] in (left, right):
            return None
    return None


def fuse(lines: list[str]) -> list[str]:
    kept = []
    for at, line in enumerate(lines):
        words = fields(line)
        if words[:1] == ["add"] and len(words) == 4 and fused_load(lines, at) is not None:
            continue
        if words[:1] == ["slli"] and words[3] == "1":
            kept.append(f"\tadd\t{words[1]}, {words[2]}, {words[2]}\n")
            continue
        kept.append(line)
    return kept


if __name__ == "__main__":
    sys.stdout.writelines(fuse(sys.stdin.readlines()))
