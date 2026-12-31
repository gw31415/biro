"""Compare cfb6acc, the current biro and system cat on byte-preserving output."""
import argparse
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "verification"))
from speed import MIB, fixture


def measure(name, sink, root, commands, rounds):
    data, visible, files, _, _ = fixture(name, root, 32 if name == "ascii" else None)
    target = root / "output"
    output = target if sink == "file" else os.devnull

    def run(label, dest, timeout=None):
        with open(dest, "wb") as out:
            start = time.perf_counter_ns()
            proc = subprocess.run([*commands[label], *files], input=None if files else data,
                                  stdin=subprocess.DEVNULL if files else None,
                                  stdout=out, stderr=subprocess.PIPE, timeout=timeout, check=True)
            elapsed = (time.perf_counter_ns() - start) / 1e6
        if proc.stderr:
            raise RuntimeError(f"{name} {label}: {proc.stderr[:500]!r}")
        return elapsed

    # Verify the legacy rendering too, but time only identical outputs.
    times = {}
    for label in commands:
        run(label, target, timeout=30)
        expected = visible if label.startswith("old") else data
        with target.open("rb") as f:
            for start in range(0, len(expected), MIB):
                if f.read(MIB) != expected[start:start+MIB]:
                    raise RuntimeError(f"{name} {label}: mismatch in block at {start}")
            if f.read(1):
                raise RuntimeError(f"{name} {label}: unexpected trailing output")
        if expected == data:
            times[label] = []
    labels = list(times)
    for r in range(-1, rounds):
        # Warm the actual destination once, then rotate the starting command.
        for j in range(len(labels)):
            label = labels[(j + r) % len(labels)]
            elapsed = run(label, output)
            if sink == "file" and target.stat().st_size != len(data):
                raise RuntimeError(f"{name} {label}: incorrect byte count")
            if r >= 0:
                times[label].append(elapsed)
    for label, samples in times.items():
        med = statistics.median(samples)
        p90 = sorted(samples)[(9 * rounds - 1) // 10]
        print(f"{name:<9} {sink:4} {len(data):9} {label:9} {med:8.3f} {p90:8.3f}"
              f" {len(data)*1000/MIB/med:9.2f}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("-n", type=int, default=15)
    args = parser.parse_args()
    cat = shutil.which("cat", path="/usr/bin:/bin")
    if not cat or args.n < 1:
        parser.error("system cat and positive round count required")
    commands = {f"{label}-{mode}": [exe.resolve(strict=True), f"--color={mode}"]
                for mode in ("auto", "never")
                for label, exe in (("old", args.before), ("new", args.after))}
    commands["cat"] = [cat]
    print(f"rounds={args.n}, median and nearest-rank p90 in ms. Binary skips old timings.")
    print("case      sink     bytes command     median      p90     MiB/s")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in ("small", "files256", "ascii", "japanese", "binary"):
            measure(name, "null", root, commands, args.n)
        measure("ascii", "file", root, commands, args.n)


if __name__ == "__main__":
    main()
