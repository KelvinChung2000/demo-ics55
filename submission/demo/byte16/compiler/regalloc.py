"""Graph-colouring register allocation with conservative coalescing and spill-everywhere."""

from __future__ import annotations

from backend import CLOBBERED, MB, MI, SAVED, MFunc
from isa import OPS, SP, is_branch

COLOURS = [*range(15)]
K = len(COLOURS)


def liveness(mf: MFunc) -> dict[MB, set[int]]:
    use: dict[MB, set[int]] = {}
    dfn: dict[MB, set[int]] = {}
    for b in mf.blocks:
        u: set[int] = set()
        d: set[int] = set()
        for i in b.insts:
            u |= {r for r in i.reads() if r not in d}
            d |= set(i.writes())
        use[b], dfn[b] = u, d
    live_in = {b: set(use[b]) for b in mf.blocks}
    out: dict[MB, set[int]] = {b: set() for b in mf.blocks}
    changed = True
    while changed:
        changed = False
        for b in reversed(mf.blocks):
            o: set[int] = set().union(*(live_in[s] for s in b.succs)) if b.succs else set()
            n = use[b] | (o - dfn[b])
            if n != live_in[b] or o != out[b]:
                live_in[b] = n
                out[b] = o
                changed = True
    return out


def live_in(mf: MFunc) -> dict[MB, set[int]]:
    live = liveness(mf)
    for b, registers in live.items():
        for i in reversed(b.insts):
            registers -= set(i.writes())
            registers |= set(i.reads())
    return live


def drop_dead(mf: MFunc) -> None:
    changed = True
    while changed:
        changed = False
        out = liveness(mf)
        for b in mf.blocks:
            live = set(out[b])
            keep: list[MI] = []
            flag = False
            for i in reversed(b.insts):
                o = OPS[i.op]
                w = i.writes()
                if (
                    o.writes_n
                    and not i.defs
                    and i.n >= 16
                    and i.n not in live
                    and not (o.t_out and flag)
                    and not o.p_out
                ):
                    changed = True
                    continue
                live -= set(w)
                live |= set(i.reads())
                flag = o.t_in or flag and not o.t_out
                keep.append(i)
            b.insts = keep[::-1]


def colour(mf: MFunc, no_spill: set[int]) -> bool:
    """Colour every register, or rewrite the ones that need a frame slot and return False."""
    drop_dead(mf)
    out = liveness(mf)
    adj: dict[int, set[int]] = {r: set() for r in COLOURS}
    cost: dict[int, float] = {}
    moves: list[tuple[float, int, int]] = []

    def edge(a: int, b: int) -> None:
        if a != b and a != SP and b != SP:
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)

    for a in COLOURS:
        for b in COLOURS:
            edge(a, b)
    for b in mf.blocks:
        live = set(out[b])
        for i in reversed(b.insts):
            w = i.writes()
            r = i.reads()
            skip = i.m if i.op == "mov" else None
            for d in w:
                adj.setdefault(d, set())
                for x in live:
                    if x != skip or len(w) > 1:
                        edge(d, x)
                for e in w:
                    edge(d, e)
            if i.op == "mov" and i.m != SP and i.n != SP:
                moves.append((b.freq, i.n, i.m))
            for x in w:
                cost[x] = cost.get(x, 0) + b.freq * (0 if x in mf.remat else 7)
            for x in r:
                adj.setdefault(x, set())
                cost[x] = cost.get(x, 0) + b.freq * (
                    (4 if OPS[mf.remat[x].op].fmt.name == "LIT" else 2) if x in mf.remat else 7
                )
            live -= set(w)
            live |= set(r)
    alias: dict[int, int] = {}

    def find(x: int) -> int:
        while x in alias:
            x = alias[x]
        return x

    moves.sort(key=lambda t: -t[0])
    live_moves = list(moves)
    degree = {x: len(n) for x, n in adj.items()}
    work = {x for x in adj if x >= 16}
    stack: list[int] = []
    gone: set[int] = set()
    members: dict[int, set[int]] = {}
    related: dict[int, float] = {}

    def recount() -> None:
        related.clear()
        for w, a, b in live_moves:
            for x in (find(a), find(b)):
                related[x] = related.get(x, 0) + w

    def remove(x: int) -> None:
        work.discard(x)
        gone.add(x)
        stack.append(x)
        for t in adj[x]:
            degree[t] -= 1

    recount()
    dirty = True
    while work:
        low = [x for x in work if degree[x] < K]
        free_low = [x for x in low if x not in related]
        if free_low:
            for x in sorted(free_low):
                remove(x)
            dirty = True
            continue
        merged = False
        for k, (_, a, b) in enumerate(live_moves if dirty else []):
            a, b = find(a), find(b)
            if b < 16:
                a, b = b, a
            if a == b or b < 16 or b in adj[a] or a in gone or b in gone:
                live_moves[k] = (-1, -1, -1)
                continue
            na = {t for t in adj[a] if t not in gone}
            nb = {t for t in adj[b] if t not in gone}
            if a < 16:
                ok = all(t in na or t < 16 or degree[t] < K for t in nb)
            else:
                heavy = 0
                for t in na | nb:
                    if t < 16 or degree[t] - (t in na and t in nb) >= K:
                        heavy += 1
                        if heavy >= K:
                            break
                ok = heavy < K
            if not ok:
                continue
            alias[b] = a
            live_moves[k] = (-1, -1, -1)
            for t in adj.pop(b):
                adj[t].discard(b)
                if t in gone:
                    adj[t].add(a)
                    adj[a].add(t)
                    continue
                if t in adj[a]:
                    degree[t] -= 1
                else:
                    adj[t].add(a)
                    adj[a].add(t)
                    degree[a] += 1
            work.discard(b)
            if a >= 16:
                cost[a] = cost.get(a, 0) + cost.get(b, 0)
            members.setdefault(a, {a}).update(members.pop(b, {b}))
            merged = True
        live_moves = [m for m in live_moves if m[0] >= 0]
        recount()
        dirty = merged
        if merged:
            continue
        if low:
            x = min(low, key=lambda v: (related.get(v, -1.0), v))
            live_moves = [m for m in live_moves if find(m[1]) != x and find(m[2]) != x]
            recount()
            dirty = False
            continue
        x = min(work, key=lambda v: (1e18 if members.get(v, {v}) & no_spill else cost.get(v, 0) / max(degree[v], 1), v))
        live_moves = [m for m in live_moves if find(m[1]) != x and find(m[2]) != x]
        recount()
        remove(x)
        dirty = True
    colours = {r: r for r in COLOURS}
    colours[SP] = SP
    spilled: list[int] = []
    hint: dict[int, list[int]] = {}
    for _, a, b in moves:
        a, b = find(a), find(b)
        hint.setdefault(a, []).append(b)
        hint.setdefault(b, []).append(a)
    for x in reversed(stack):
        used = {colours[t] for t in adj[x] if t in colours}
        free = [c for c in COLOURS if c not in used]
        if not free:
            spilled.append(x)
            continue
        want = [colours[t] for t in hint.get(x, []) if t in colours and colours[t] in free]
        colours[x] = want[0] if want else next(c for c in (*CLOBBERED, *SAVED) if c in free)
    if not spilled:
        for b in mf.blocks:
            for i in b.insts:
                i.rename(lambda r: colours[find(r)])
            b.insts = [i for i in b.insts if not (i.op == "mov" and i.n == i.m)]
        return True
    legal = [x for x in spilled if not members.get(x, {x}) & no_spill]
    for x in legal or spilled:
        rewrite(mf, members.get(x, {x}), no_spill)
    return False


def allocate(mf: MFunc) -> None:
    no_spill: set[int] = set()
    for _ in range(60):
        if colour(mf, no_spill):
            forward_spills(mf)
            return
    raise RuntimeError(f"{mf.name}: register allocation did not converge")


def rewrite(mf: MFunc, group: set[int], no_spill: set[int]) -> None:
    """Keep the registers of `group` in one frame slot, or rebuild them where they are used."""
    remat = {x: mf.remat[x] for x in group if x in mf.remat}
    stored = group - set(remat)
    slot = mf.spills if stored else -1
    mf.spills += bool(stored)
    for b in mf.blocks:
        out: list[MI] = []
        for part in flag_ranges(b.insts):
            table: dict[int, int] = {}
            before: list[MI] = []
            middle: list[MI] = []
            written: list[int] = []
            for i in part:
                r = {x for x in i.reads() if x in group}
                w = {x for x in i.writes() if x in group}
                if i.op == "mov" and i.n in stored and i.m in stored and len(part) == 1:
                    continue
                if w and w <= set(remat) and i in mf.remat.values():
                    continue
                for x in sorted(r | w):
                    if x in table:
                        continue
                    table[x] = mf.next
                    no_spill.add(mf.next)
                    mf.next += 1
                    if x in r:
                        k = remat.get(x)
                        before.append(
                            MI(k.op, table[x], 0, k.imm, frame=k.frame)
                            if k
                            else MI("ldw", table[x], SP, 0, frame=("spill", slot))
                        )
                written += [x for x in w if x not in written]
                i.rename(lambda y, names=table: names.get(y, y))
                middle.append(i)
            end = next((k for k, i in enumerate(middle) if is_branch(i.op)), len(middle))
            out += (
                before
                + middle[:end]
                + [MI("stw", table[x], SP, 0, frame=("spill", slot)) for x in written]
                + middle[end:]
            )
        b.insts = out


def flag_ranges(insts: list[MI]) -> list[list[MI]]:
    """Split a block so that a T writer stays in one part with the instructions up to its last reader."""
    parts: list[list[MI]] = []
    start: int | None = None
    for k, i in enumerate(insts):
        parts.append([i])
        if OPS[i.op].t_in and start is not None:
            parts[start:] = [[x for p in parts[start:] for x in p]]
        if OPS[i.op].t_out:
            start = len(parts) - 1
    return parts


def spill_slot(i: MI) -> int | None:
    return i.frame[1] if i.frame and i.frame[0] == "spill" else None


def forward_spills(mf: MFunc) -> None:
    """Take a reloaded value from a register that still holds it, then drop the stores that nothing reloads."""
    preds: dict[MB, list[MB]] = {b: [] for b in mf.blocks}
    for b in mf.blocks:
        for s in b.succs:
            preds[s].append(b)
    held_out: dict[MB, dict[int, set[int]]] = {}
    for b in mf.blocks:
        before = preds[b][0] if len(preds[b]) == 1 else b
        held = {slot: set(registers) for slot, registers in held_out.get(before, {}).items()}
        out: list[MI] = []
        for i in b.insts:
            slot = spill_slot(i)
            if i.op == "ldw" and slot is not None and held.get(slot):
                if i.n in held[slot]:
                    continue
                i = MI("mov", i.n, min(held[slot]))
            for registers in held.values():
                registers -= set(i.writes())
            if slot is not None:
                held[slot] = {i.n} if i.op == "stw" else held.get(slot, set()) | {i.n}
            out.append(i)
        b.insts = out
        held_out[b] = held
    live_out = slot_liveness(mf)
    for b in mf.blocks:
        live = set(live_out[b])
        keep: list[MI] = []
        for i in reversed(b.insts):
            slot = spill_slot(i)
            if slot is not None:
                if i.op == "stw" and slot not in live:
                    continue
                (live.discard if i.op == "stw" else live.add)(slot)
            keep.append(i)
        b.insts = keep[::-1]


def slot_liveness(mf: MFunc) -> dict[MB, set[int]]:
    """The spill slots that are live at the end of each block."""
    live_in: dict[MB, set[int]] = {b: set() for b in mf.blocks}
    live_out: dict[MB, set[int]] = {b: set() for b in mf.blocks}
    changed = True
    while changed:
        changed = False
        for b in reversed(mf.blocks):
            live_out[b] = set().union(*(live_in[s] for s in b.succs))
            live = set(live_out[b])
            for i in reversed(b.insts):
                slot = spill_slot(i)
                if slot is not None:
                    (live.discard if i.op == "stw" else live.add)(slot)
            if live != live_in[b]:
                live_in[b] = live
                changed = True
    return live_out


def share_slots(mf: MFunc) -> None:
    """Let spilled values that are never live together use one frame slot, with the busiest slot first."""
    adj: dict[int, set[int]] = {k: set() for k in range(mf.spills)}
    for b, live in slot_liveness(mf).items():
        for i in reversed(b.insts):
            slot = spill_slot(i)
            if slot is None:
                continue
            if i.op == "stw":
                live.discard(slot)
                for other in live:
                    adj[slot].add(other)
                    adj[other].add(slot)
            else:
                live.add(slot)
    colour: dict[int, int] = {}
    for s in range(mf.spills):
        colour[s] = next(c for c in range(mf.spills) if c not in {colour[t] for t in adj[s] if t in colour})
    use = dict.fromkeys(colour.values(), 0.0)
    for b in mf.blocks:
        for i in b.insts:
            if (slot := spill_slot(i)) is not None:
                use[colour[slot]] += b.freq
    order = {c: k for k, c in enumerate(sorted((c for c in use if use[c]), key=lambda c: -use[c]))}
    for b in mf.blocks:
        for i in b.insts:
            if (slot := spill_slot(i)) is not None:
                i.frame = ("spill", order[colour[slot]])
    mf.spills = len(order)
