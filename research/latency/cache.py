"""Compare fresh processes, including CLI startup, rendering and exit."""
import argparse
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "verification"))
from probe import PATCH

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("stock", type=Path, help="biro using official kakehashi 1.1.0")
parser.add_argument("native", type=Path, help="biro with private biro-tokens")
parser.add_argument("--cached-lsp", type=Path, help="optional comparison build of biro using cached LSP")
parser.add_argument("-n", type=int, default=15)
args = parser.parse_args()
if args.n < 1:
    parser.error("need at least one iteration")
rng = random.Random(42)
variants = {"stock": args.stock, "miss": args.native, "hit": args.native}
if args.cached_lsp:
    variants["lsp-hit"] = args.cached_lsp
for case, flags, data in [
    ("rust", ["-l", "rust"], b"fn main() { let n = 1; }\n"),
    ("diff", [], PATCH.encode()),
]:
    times = {v: [] for v in variants}
    reference = None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for i in range(-1, args.n):
            for v in rng.sample(list(variants), len(variants)):
                home = root / (f"empty-{i}" if v == "miss" else v)
                home.mkdir(mode=0o700, exist_ok=True)
                env = dict(os.environ, XDG_CACHE_HOME=str(home))
                start = perf_counter_ns()
                p = subprocess.run([variants[v], "--color=always", *flags], env=env,
                                   input=data, capture_output=True, check=True, timeout=6)
                elapsed = (perf_counter_ns() - start) / 1e6
                if reference is None:
                    reference = p.stdout
                if p.stdout != reference or p.stderr or b"\x1b[35mlet\x1b[0m" not in p.stdout:
                    raise RuntimeError(f"{case} {v} output mismatch")
                if v != "stock" and not any((home / "biro/queries-v1").glob("?" * 64)):
                    raise RuntimeError(f"{case} {v} did not populate cache")
                if i >= 0:
                    times[v].append(elapsed)
    for v, values in times.items():
        print(case, v, "median ms", round(statistics.median(values), 3), flush=True)
