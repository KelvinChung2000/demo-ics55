"""Frame layout, block placement, delay-slot scheduling and assembly."""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace

from backend import INDIRECT, MB, MI, POINTER, SAVED, MFunc
from ir import Data, Sym
from isa import LOADS, LR, OPS, SP, STORES, Fmt, encode, is_branch, is_bus, words
from regalloc import live_in

NEAR = 120
FAR_EXTRA = 3.0
FAR_CHECK = 1.0
ARRANGE_TRIES = 1500


def adjust(n: int, k: int) -> MI:
    return MI("addi", n, 0, k) if -128 <= k < 128 else MI("addL", n, 0, k & 0xFFFF)


def frame(mf: MFunc) -> None:
    low = mf.out_words
    base = 2 * (low + mf.spills)
    at: list[int] = []
    for s in mf.slots:
        at.append(base)
        base += s
    for b in mf.blocks:
        out: list[MI] = []
        for i in b.insts:
            if i.op == "jmpr" and base:
                out.append(adjust(SP, base))
            if i.frame is None:
                out.append(i)
                continue
            kind, k = i.frame
            if kind in ("lea", "lea_arg"):
                off = (at[k] if kind == "lea" else base) + (i.imm if isinstance(i.imm, int) else 0)
                out.append(MI("mov", i.n, SP))
                out.append(adjust(i.n, off))
                continue
            off = 2 * k + {"out": 0, "spill": 2 * low, "arg": base}[kind]
            if off < 32:
                out.append(MI(i.op, i.n, SP, off, frame=i.frame))
            elif i.op == "ldw":
                out += [MI("mov", i.n, SP), adjust(i.n, off), MI("ldw", i.n, i.n, 0)]
            else:
                out += [adjust(SP, off), MI("stw", i.n, SP, 0), adjust(SP, -off)]
        b.insts = out
    if base:
        mf.blocks[0].insts.insert(0, adjust(SP, -base))


def skip_empty(mf: MFunc) -> None:
    for e in [
        b for b in mf.blocks[1:] if len(b.insts) == 1 and b.insts[0].op == "bra.kt" and b.succs and b.succs != [b]
    ]:
        s = e.succs[0]
        for b in mf.blocks:
            if e not in b.succs:
                continue
            b.succs = [s if x is e else x for x in b.succs]
            for i in b.insts:
                if i.target is e:
                    i.target = s
        mf.blocks.remove(e)


def place(mf: MFunc, rng: random.Random) -> None:
    """Join blocks into chains along their most frequent edges."""
    skip_empty(mf)
    chain = {b: [b] for b in mf.blocks}
    edges = sorted(
        ((b.freq * p, k, b, s) for k, b in enumerate(mf.blocks) for s, p in zip(b.succs, b.prob)),
        key=lambda t: (-t[0], t[1]),
    )
    for _, _, a, b in edges:
        x, y = chain[a], chain[b]
        if x is y or x[-1] is not a or y[0] is not b or b is mf.blocks[0]:
            continue
        x += y
        for c in y:
            chain[c] = x
    chains = list({id(c): c for c in [chain[b] for b in mf.blocks]}.values())
    order = [b for c in arrange(chains, rng) for b in c]
    for k, b in enumerate(order):
        nxt = order[k + 1] if k + 1 < len(order) else None
        t = b.insts
        if len(t) >= 2 and t[-1].op == "bra.kt" and t[-2].op in ("bt.kt", "bf.kt"):
            near, other = t[-2].target, t[-1].target
            assert isinstance(near, MB) and isinstance(other, MB)
            if nxt not in (near, other) and b.prob[b.succs.index(other)] > b.prob[b.succs.index(near)]:
                t[-2:] = [
                    MI("bf.kt" if t[-2].op == "bt.kt" else "bt.kt", target=t[-1].target),
                    MI("bra.kt", target=t[-2].target),
                ]
            if t[-2].target is nxt:
                t[-2] = MI("bf.kt" if t[-2].op == "bt.kt" else "bt.kt", target=t[-1].target)
                t.pop()
            elif t[-1].target is nxt:
                t.pop()
        elif t[-1].op == "bra.kt" and t[-1].target is nxt:
            t.pop()
    mf.blocks = order


def arrange(chains: list[list[MB]], rng: random.Random) -> list[list[MB]]:
    """Reorder all chains but the first so that frequent jumps stay short."""
    size = {b: sum(words(i.op) for i in b.insts) for c in chains for b in c}
    jumps = [(b, s, p) for c in chains for b in c for s, p in zip(b.succs, b.prob, strict=True)]

    def cost(order: list[list[MB]]) -> float:
        at: dict[MB, int] = {}
        end: dict[MB, int] = {}
        word = 0
        for b in (b for c in order for b in c):
            at[b] = word
            word += size[b]
            end[b] = word
        total = 0.0
        for b, s, p in jumps:
            distance = abs(at[s] - end[b])
            total += b.freq * (p * distance / NEAR if distance < NEAR else FAR_EXTRA * p + FAR_CHECK)
        return total

    best, order = cost(chains), chains
    for _ in range(ARRANGE_TRIES if len(chains) > 2 else 0):
        trial = list(order)
        moved = trial.pop(rng.randrange(1, len(trial)))
        trial.insert(rng.randrange(1, len(trial) + 1), moved)
        if (now := cost(trial)) <= best:
            best, order = now, trial
    return order


def slot_ok(i: MI) -> bool:
    return not is_branch(i.op) and words(i.op) == 1 and i.op != "nop"


def deps(body: list[MI]) -> list[set[tuple[int, int]]]:
    """For each instruction, the earlier ones it must follow, with the distance."""
    out: list[set[tuple[int, int]]] = []
    ver: dict[int, int] = {}
    info: list[tuple[int, int, int, int]] = []
    for j, b in enumerate(body):
        o = OPS[b.op]
        need: set[tuple[int, int]] = set()
        r, w = set(b.reads()), set(b.writes())
        mem = (
            (b.m, ver.get(b.m, -1), b.imm if isinstance(b.imm, int) else 0, o.scale)
            if is_bus(b.op) and not is_branch(b.op)
            else (-1, 0, 0, 0)
        )
        info.append(mem)
        for i in range(j):
            a = body[i]
            p = OPS[a.op]
            ar, aw = set(a.reads()), set(a.writes())
            d = 0
            if aw & r:
                d = 1
            if aw & w:
                d = max(d, 1)
            if ar & w:
                d = max(d, 1)
            if p.p_out and (o.p_in or o.p_out) or p.p_in and o.p_out:
                d = max(d, 1)
            if a.op == "jsrL" or b.op == "jsrL":
                d = max(d, 1)
            if info[i][0] >= 0 and mem[0] >= 0 and (a.op in STORES or b.op in STORES):
                q = info[i]
                spill = (a.frame is not None and a.frame[0] == "spill") != (
                    b.frame is not None and b.frame[0] == "spill"
                )
                same = q[:2] == mem[:2]
                apart = same and (q[2] + q[3] <= mem[2] or mem[2] + mem[3] <= q[2])
                if not spill and not apart:
                    d = max(d, 1)
            if d:
                need.add((i, d))
        out.append(need)
        for x in w:
            ver[x] = j
    return out


def flag_order(body: list[MI], used_after: bool) -> tuple[list[tuple[int, int]], int | None]:
    """Edges that keep every other T writer out of each live T range, and the writer whose T outlives the body."""
    edges: list[tuple[int, int]] = []
    writers = [j for j, i in enumerate(body) if OPS[i.op].t_out]
    last: int | None = None
    tail: int | None = None
    readers: dict[int, list[int]] = {}
    for j, i in enumerate(body):
        if OPS[i.op].t_in:
            assert last is not None, f"{i} reads T before it is set"
            readers.setdefault(last, []).append(j)
        if OPS[i.op].t_out:
            last = j
    if used_after:
        assert last is not None, "the branch reads T before it is set"
        tail = last
        readers.setdefault(last, [])
    for w, rs in readers.items():
        edges += (
            [(w, r) for r in rs] + [(x, w) for x in writers if x < w] + [(r, x) for r in rs for x in writers if x > r]
        )
        assert w != tail or not any(x > w for x in writers)
    return edges, tail


def schedule(b: MB, rng: random.Random) -> None:
    """Randomised list scheduling: keep a load away from the instruction that reads its T, then fill the branch slot."""
    pieces: list[list[MI]] = [[]]
    for i in b.insts:
        pieces[-1].append(i)
        if i.op == "jsrL":
            pieces.append([])
    done: list[MI] = []
    for body in pieces:
        tail: list[MI] = []
        while body and is_branch(body[-1].op):
            tail.insert(0, body.pop())
        done += search(
            body,
            tail,
            1 if len(body) < 2 and not tail else min(300, 20 + 10 * len(body)) if b.freq >= 1 else 12,
            rng,
            b,
        )
    b.insts = done


def search(body: list[MI], tail: list[MI], tries: int, rng: random.Random, b: MB) -> list[MI]:
    branch = tail[0] if tail else None
    uses_t = bool(branch and OPS[branch.op].t_in)
    need = deps(body)
    n = len(body)
    height = [0] * n
    edges, setter = flag_order(body, uses_t)
    loose: set[tuple[int, int]] = set()
    for i, j in edges:
        if body[i].op in LOADS and OPS[body[j].op].t_in or not any(x == i for x, _ in need[j]):
            need[j].add((i, 2 if body[i].op in LOADS and OPS[body[j].op].t_in else 1))
            if j == setter and not OPS[body[j].op].t_in and not OPS[body[i].op].t_in:
                loose.add((i, j))
    for j in range(n - 1, -1, -1):
        for i, d in need[j]:
            height[i] = max(height[i], height[j] + d)
    succs: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    for j in range(n):
        for i, d in need[j]:
            succs[i].append((j, d))
    reads = {branch.n} if branch and branch.op == "jmpr" else set()
    can_fill = branch is not None and branch.op in ("bt.kt", "bf.kt", "bra.kt", "jmpr") and len(tail) == 1
    p_taken = (
        1.0
        if branch is None or branch.op in ("bra.kt", "jmpr", "jsrL")
        else (
            b.prob[b.succs.index(branch.target)] if isinstance(branch.target, MB) and branch.target in b.succs else 0.5
        )
    )
    fillers = [
        j
        for j in range(n)
        if can_fill
        and branch
        and all((j, k) in loose for k, _ in succs[j])
        and j != setter
        and slot_ok(body[j])
        and not (set(body[j].writes()) & reads)
    ]
    best: tuple[float, list[MI]] | None = None
    for t in range(tries):
        filler = rng.choice(fillers) if fillers and t % 4 else None
        left = {j: sum(i != filler for i, _ in need[j]) for j in range(n)}
        ready = [j for j in range(n) if not left[j]]
        early = dict.fromkeys(range(n), 0)
        time = 0
        order: list[MI] = []
        cost = 0.0
        pending = n - (filler is not None)
        while pending:
            opts = [j for j in ready if j != filler and early[j] <= time]
            if not opts:
                order.append(MI("nop"))
                cost += 1
                time += 1
                continue

            def rank(j: int, jitter: int = 3 if t else 0) -> float:
                return height[j] + (rng.random() * jitter if jitter else 0)

            j = max(opts, key=rank)
            ready.remove(j)
            pending -= 1
            order.append(body[j])
            for k, d in succs[j]:
                left[k] -= 1
                early[k] = max(early[k], time + d)
                if not left[k]:
                    ready.append(k)
            time += 1
        if tail:
            if uses_t and setter is not None and order[-1] is body[setter] and body[setter].op in LOADS:
                order.append(MI("nop"))
                cost += 1
                time += 1
            cost += 0 if filler is not None and early[filler] <= time + 1 else p_taken * 0.9
        if filler is not None and early[filler] > time + 1:
            continue
        if best is None or cost < best[0] - 1e-9:
            end = list(tail)
            if filler is not None and branch:
                end = [
                    replace(
                        branch, op={"bt.kt": "bt.al", "bf.kt": "bf.al", "bra.kt": "bra.al", "jmpr": "jmpr"}[branch.op]
                    ),
                    body[filler],
                ]
            best = (cost, order + end)
        if not cost:
            break
    assert best
    return best[1]


@dataclass
class Program:
    items: list[MI | str] = field(default_factory=list)
    data: list[Data] = field(default_factory=list)


def finish(mf: MFunc, rng: random.Random, prog: Program) -> None:
    frame(mf)
    place(mf, rng)
    for b, after in zip(mf.blocks, [*mf.blocks[1:], None], strict=True):
        schedule(b, rng)
        if after is not None:
            start_early(mf, b, after)
    split = copy_from_target(mf)
    lines: list[MI | str] = [mf.name]
    for b in mf.blocks:
        lines.append(b.name)
        if b.insts and b.insts[0] in split:
            lines += [b.insts[0], b.name + "+1"]
            lines += b.insts[1:]
        else:
            lines += b.insts
    prog.items += legalise(link_pointers(lines, mf.name))


def start_early(mf: MFunc, b: MB, after: MB) -> None:
    """Replace the wait between a load and the branch on its T by an instruction of the next block, if that is safe."""
    wait = next((k for k, i in enumerate(b.insts) if i.op == "nop"), None)
    if wait is None or not is_branch(b.insts[wait + 1].op) or [p for p in mf.blocks if after in p.succs] != [b]:
        return
    if after not in b.succs or b.insts[-1].op not in ("bt.kt", "bf.kt"):
        return
    needed = set().union(*(live_in(mf)[s] for s in b.succs if s is not after))
    need = deps(after.insts)
    for k, i in enumerate(after.insts):
        o = OPS[i.op]
        plain = slot_ok(i) and not is_bus(i.op) and not (o.t_in or o.t_out or o.p_in or o.p_out)
        if plain and not need[k] and not needed & set(i.writes()):
            b.insts[wait] = after.insts.pop(k)
            return


def link_pointers(lines: list[MI | str], name: str) -> list[MI | str]:
    """Expand each call through a pointer: load the link register, then jump."""
    out: list[MI | str] = []
    for i in lines:
        if isinstance(i, MI) and i.op == "jsrL" and i.target == INDIRECT:
            back = f"{name}.back{len(out)}"
            out += [MI("movL", LR, imm=Sym(back)), MI("jmpr", POINTER), MI("nop"), back]
        else:
            out.append(i)
    return out


def copy_from_target(mf: MFunc) -> set[MI]:
    """Fill an empty slot with a copy of the target's first instruction and branch past the original."""
    split: set[MI] = set()
    for b in mf.blocks:
        if not b.insts:
            continue
        at = -2 if len(b.insts) > 1 and b.insts[-2].op in ("bt.kt", "bf.kt") else -1
        i = b.insts[at]
        if i.op not in ("bt.kt", "bf.kt", "bra.kt") or not isinstance(i.target, MB) or not i.target.insts:
            continue
        p = 1.0 if i.op == "bra.kt" else b.prob[b.succs.index(i.target)]
        first = i.target.insts[0]
        if first.op == "mul" or p < 0.6 or not slot_ok(first) or i.target is b and len(b.insts) < 2:
            continue
        split.add(first)
        jump = MI(i.op[:-2] + ("al" if i.op[:3] == "bra" else "kn"), target=i.target.name + "+1")
        b.insts[len(b.insts) + at : len(b.insts) + at + 1] = [jump, replace(first)]
    return split


def legalise(lines: list[MI | str]) -> list[MI | str]:
    """Insert the nops that the exposed slots still need once blocks are in their final order."""
    out: list[MI | str] = []
    prev: MI | None = None
    slotted = False
    for k, i in enumerate(lines):
        if isinstance(i, str):
            out.append(i)
            continue
        if (
            prev is not None
            and is_branch(prev.op)
            and words(prev.op) == 1
            and (is_branch(i.op) or words(i.op) > 1 or prev.op in ("bra.kt", "jmpr") and not slotted)
        ):
            out.append(MI("nop"))
        slotted = i.op == "jmpr" and k + 1 < len(lines) and isinstance(lines[k + 1], MI)
        out.append(i)
        prev = i
    if prev is not None and is_branch(prev.op) and words(prev.op) == 1:
        out.append(MI("nop"))
    return out


def name_of(i: MI) -> str:
    return i.target.name if isinstance(i.target, MB) else str(i.target)


def assemble(prog: Program) -> tuple[bytes, dict[str, int], list[MI | str]]:
    items = list(prog.items)
    far = {"bt": "btL", "bf": "bfL", "br": "braL"}
    while True:
        at: dict[str, int] = {}
        pc = 0
        pcs: list[int] = []
        for i in items:
            pcs.append(pc)
            if isinstance(i, str):
                assert i not in at, i
                at[i] = pc
            else:
                pc += 2 * words(i.op)
        grown: list[MI | str] = []
        k = 0
        changed = False
        while k < len(items):
            i = items[k]
            if isinstance(i, MI) and OPS[i.op].fmt is Fmt.BR and not -128 <= (at[name_of(i)] - pcs[k] - 2) // 2 < 128:
                changed = True
                kind = i.op[-2:]
                long = MI(far[i.op[:2]], target=i.target)
                slot = items[k + 1]
                if kind == "al" and isinstance(slot, MI) and OPS[slot.op].t_out and i.op[:3] != "bra":
                    over = f"far{pcs[k]:x}.{len(grown)}"
                    grown += [
                        MI(("bf" if i.op[:2] == "bt" else "bt") + ".al", target=over),
                        slot,
                        MI("braL", target=i.target),
                        over,
                    ]
                    k += 2
                    continue
                assert kind == "kt" or isinstance(slot, MI)
                if kind == "al":
                    grown += [slot, long]
                    k += 2
                    continue
                if kind == "kn":
                    grown.append(MI(long.op, target=name_of(i).removesuffix("+1")))
                    k += 2
                    continue
                grown.append(long)
            else:
                grown.append(i)
            k += 1
        items = grown
        if not changed:
            break
    code = bytearray()
    fix: list[tuple[int, Sym]] = []
    for i, pc in zip(items, pcs):
        if isinstance(i, str):
            continue
        imm: int = i.imm if isinstance(i.imm, int) else 0
        f = OPS[i.op].fmt
        if f is Fmt.BR:
            imm = (at[name_of(i)] - pc - 2) // 2
        if f is Fmt.BRL:
            imm = at[name_of(i)]
        if isinstance(i.imm, Sym):
            fix.append((pc + 2, i.imm))
        code += bytes(encode(i.op, i.n, i.m, imm))
    image = bytearray(code)
    for d in sorted(prog.data, key=lambda d: d.bss):
        if d.bss and "__bss_start" not in at:
            image += bytes(-len(image) % 2)
            at["__bss_start"] = len(image)
        image += bytes(-len(image) % d.align)
        at[d.name] = len(image)
        for k, s in d.relocs.items():
            fix.append((len(image) + k, s))
        image += d.data
    image += bytes(-len(image) % 2)
    at.setdefault("__bss_start", len(image))
    at["__bss_end"] = len(image)
    for pc, s in fix:
        image[pc : pc + 2] = ((at[s.name] + s.off) & 0xFFFF).to_bytes(2, "little")
    return bytes(image), at, items


INTERRUPT = "interrupt"
ENTRY = "_interrupt"
VECTOR, RETURN = 0xFFF0, 0xFFF2
ENABLE_VECTOR = [MI("movL", 0, imm=Sym(ENTRY)), MI("movL", 1, imm=VECTOR), MI("stw", 0, 1, 0)]


def leave(*, compare: str, frame_bytes: int) -> list[MI | str]:
    """Arm the return, restore r0, the stack and T, then give the latch a jump to replace."""
    return [
        MI("movL", 0, imm=RETURN),
        MI("stb", 0, 0, 0),
        MI("ldw", 0, SP, 0),
        MI("addi", SP, imm=frame_bytes),
        MI(compare, SP, SP),
        MI("bra.kt", target=ENTRY),
        MI("nop"),
    ]


def interrupt_entry() -> list[MI | str]:
    """Save what a C function may change and T, call `interrupt`, then resume the program."""
    saved = [*range(SAVED[0]), LR]
    flag = 2 * len(saved)
    size = flag + 2
    return [
        ENTRY,
        MI("addi", SP, imm=-size),
        *(MI("stw", register, SP, 2 * k) for k, register in enumerate(saved)),
        MI("movi", 0, imm=0),
        MI("addt", 0),
        MI("stw", 0, SP, flag),
        MI("jsrL", target=INTERRUPT),
        MI("ldw", 0, SP, flag),
        *(MI("ldw", register, SP, 2 * k) for k, register in enumerate(saved) if k),
        MI("ceqi", 0, imm=0),
        MI("bt.kt", target=ENTRY + ".clear"),
        MI("nop"),
        *leave(compare="ceq", frame_bytes=size),
        ENTRY + ".clear",
        *leave(compare="cltu", frame_bytes=size),
    ]


def crt0(*, interrupts: bool) -> list[MI | str]:
    return [
        "_start",
        MI("movL", SP, 0, 0xFFF0),
        MI("movL", 0, 0, Sym("__bss_start")),
        MI("movL", 1, 0, Sym("__bss_end")),
        MI("movi", 2, 0, 0),
        MI("bra.kt", target="_test"),
        MI("nop"),
        "_clear",
        MI("stw", 2, 0, 0),
        MI("addi", 0, 0, 2),
        "_test",
        MI("cltu", 0, 1),
        MI("bt.kt", target="_clear"),
        MI("nop"),
        *(ENABLE_VECTOR if interrupts else []),
        MI("jsrL", target="main"),
        MI("movi", 0, 0, 0),
        MI("movL", 1, 0, 0xFFFC),
        MI("stb", 0, 1, 0),
        "_halt",
        MI("bra.kt", target="_halt"),
        MI("nop"),
    ]
