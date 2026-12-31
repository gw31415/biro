"""Measure the installed command, including process startup, capturing stdout."""
from pathlib import Path
import argparse
import statistics
import subprocess
import sys
from time import perf_counter_ns as clock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "verification"))
from controls import plain_diff
from probe import PATCH

parser = argparse.ArgumentParser()
parser.add_argument("biro")
parser.add_argument("-n", type=int, default=15)
args = parser.parse_args()
rust = b"fn main() { let n = 1; }\n"
for label, flags, data in [
    ("plain", ["--color=never"], rust),
    ("rust", ["--color=always", "-l", "rust"], rust),
    ("diff", ["--color=always"], PATCH.encode()),
]:
    times = []
    for i in range(args.n + 1):
        start = clock()
        p = subprocess.run([args.biro, *flags], input=data, capture_output=True, check=True, timeout=6)
        times.append((clock() - start) / 1e6)
        if p.stderr or plain_diff(p.stdout) != data:
            raise RuntimeError(f"bad output in {label}")
        if label == "plain" and data != p.stdout:
            raise RuntimeError("unexpected color")
        if label != "plain" and b"\x1b[35mlet\x1b[0m" not in p.stdout:
            raise RuntimeError("missing keyword")
    print(label, "median ms", round(statistics.median(times[1:]), 3))
