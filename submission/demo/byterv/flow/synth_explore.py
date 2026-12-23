import os
import random
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LIMIT = 800
TOOLS = Path(__file__).resolve().parent
YOSYS = shutil.which("yosys")
RESYN = ["balance", "resub -K 6", "rewrite", "resub -K 6 -N 2", "refactor", "resub -K 8", "balance", "resub -K 8 -N 2",
         "rewrite", "resub -K 10", "rewrite -z", "resub -K 10 -N 2", "balance", "resub -K 12", "refactor -z",
         "resub -K 12 -N 2", "rewrite -z", "balance"]
OPT = ["dc2", "dc2", "dch -f", "ifraig", "; ".join(RESYN), "rewrite -l; refactor -l; balance -l",
       "rewrite -z -l; refactor -z -l; balance -l", "&get -n; &syn2; &put", "&get -n; &syn3; &syn3; &put",
       "&get -n; &deepsyn -T 4; &put", "&get -n; &synch2; &put", "&get -n; &st; &if -g -K 6; &put"]
AREA = ["if -K 4 -a", "if -K 4 -a -C 24", "if -K 4 -a -F 3 -A 4", "if -K 4 -C 16 -F 2 -A 5 -a"]
POST = ["mfs2 -a", "mfs2 -a -W 6 -F 60 -D 6 -L 200", "mfs2 -a -M 6 -W 4", "lutpack", "lutpack -L 4 -N 4"]
TIMED = ["mfs2 -e", "mfs2 -a -d", "mfs2", "lutpack", "speedup; if -K 4 -D {d}"]


def script(rng: random.Random) -> str:
    steps = ["strash", "ifraig", "scorr"]
    for _ in range(rng.randrange(1, 5)):
        steps += ["strash"] + [rng.choice(OPT) for _ in range(rng.randrange(1, 4))]
        steps += ["dch -f"] if rng.random() < 0.8 else ["strash"]
        steps += [rng.choice(AREA)] + [rng.choice(POST) for _ in range(rng.randrange(1, 3))]
    steps += ["strash"] + [rng.choice(OPT) for _ in range(rng.randrange(0, 3))] + ["strash", "dch"]
    steps += [f"if -K 4 -C {rng.choice([8, 16, 24])} -F {rng.choice([1, 2, 3])} -A {rng.choice([2, 4])}"]
    steps += [rng.choice(["mfs2 -a -L 100", "mfs2", "mfs2 -D 0 -a", "mfs2 -a -M 6"]) for _ in range(rng.randrange(1, 3))]
    return "\n".join(steps).replace("; ", "\n") + "\n"


def run(seed: int, tail: str) -> tuple[int, int]:
    folder = Path(f"build/x/{seed}")
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    (folder / "s.abc").write_text(script(rng))
    (folder / "s.ys").write_text(
        f"read_rtlil build/pre.il\nabc -lut 4 -exe {TOOLS}/abc_timed.py -script {folder}/s.abc\n" + tail.replace("build/synth.json", f"{folder}/o.json")
    )
    (folder / "o.json").unlink(missing_ok=True)
    period = rng.choice([4.2, 4.6, 5.0, 5.4, 5.8, 6.2])
    (folder / "period").write_text(f"{period}\n")
    timing = {"ABC_DESIGN": "build/pre.json", "ABC_EXE": f"{YOSYS}-abc", "ABC_PERIOD": str(period)}
    result = subprocess.run([YOSYS, "-q", "-s", str(folder / "s.ys")], capture_output=True, text=True, env=os.environ | timing, check=False)
    if result.returncode or not (folder / "o.json").exists():
        return 10**6, seed
    export = subprocess.run(
        [sys.executable, str(TOOLS / "export.py"), str(folder / "o.json"), str(folder / "n.txt"), "0"], capture_output=True, text=True, check=True
    )
    return int(export.stdout.split()[0]), seed


def sweep(paths: list[str], seeds: int, effort: float, settle: int) -> list[str]:
    command = ["build/pnr/release/pnr", f"sweep={','.join(paths)}", f"model={sys.argv[4]}", f"threads={sys.argv[3]}", "skew=1"]
    command += [f"seeds={seeds}", f"effort={effort}", "sharpness=8", "wire=30", "momentum=0", "growth=1", "heat=0.03", f"settle={settle}", "margin=0.93", f"masking={os.environ.get('M', '1')}"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.splitlines()


def main(start: int, end: int, threads: int) -> None:
    subprocess.run([YOSYS, "-q", "-s", "flow/synth.ys"], check=True)
    tail = "opt_lut\nopt_clean -purge\nwrite_json build/synth.json\nstat\n"
    with ThreadPoolExecutor(threads) as pool:
        results = sorted(pool.map(lambda seed: run(seed, tail), range(start, end)))
    fitting = [seed for count, seed in results if count <= LIMIT]
    failed = sum(count == 10**6 for count, _ in results)
    print(f"smallest {results[0]}, fitting {len(fitting)}, failed {failed}, of {len(results)}")
    if not fitting:
        print(results[:5])
        return
    ranked = sweep([f"build/x/{seed}/n.txt" for seed in fitting], seeds=2, effort=1, settle=0)
    ranked = sweep([line.split()[2] for line in ranked[:22]], seeds=4, effort=6, settle=300000)
    print("\n".join(ranked[:6]))
    best = Path(ranked[0].split()[2])
    print(f"recipe {best.parent / 's.abc'}")


main(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
