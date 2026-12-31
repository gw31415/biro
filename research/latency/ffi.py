"""Pair fresh child-based and FFI biro invocations, including pipes and process exit.

Run with two installed bin/biro paths and the same KAKEHASHI_DATA_DIR. JSON on
stdout includes all samples, in milliseconds. "new" refers only to the query
cache, not the OS page cache. Each row has an unmeasured pair before sampling.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import re
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "verification"))
from probe import PATCH

SGR = re.compile(rb"\x1b\[[0-9;]+m")
LET = b"\x1b[35mlet\x1b[0m"
DIFF = [LET, b"\x1b[31m-", b"\x1b[32m+"]
CASES = [
    ("plain", [], PATCH.encode(), []),
    ("rust", ["-l", "rust"], b"fn main() { let n = 1; }\n", [LET]),
    ("diff-auto", [], PATCH.encode(), DIFF),
    ("python", ["-l", "python"], b"def f(x):\n    return x + 1\n", [b"\x1b[35mdef\x1b[0m"]),
    ("diff-1000", ["-l", "diff"], b"--- x.rs\n+++ y.rs\n@@ -0,0 +1,1000 @@\n" +
     b"+let x = 2;\n" * 1000, [LET, b"\x1b[32m+"]),
    ("rust-comment", ["-l", "rust"], b"//" + b"x" * ((1 << 20) - 2), [b"\x1b[2m//"]),
]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def records(home):
    cache = home / "biro/queries-v1"
    result = {}
    for path in cache.iterdir():
        data = path.read_bytes()
        if not re.fullmatch("[0-9a-f]{64}", path.name) or len(data) <= 32 or (
                hashlib.sha256(bytes.fromhex(path.name) + data[32:]).digest() != data[:32]):
            raise RuntimeError(f"invalid cache record {path}")
        info = path.stat()
        result[path.name] = (info.st_ino, info.st_mtime_ns, data)
    if not result:
        raise RuntimeError(f"empty query cache {cache}")
    return result


def summary(samples):
    return {"median": median(samples), "p90": sorted(samples)[math.ceil(.9 * len(samples)) - 1]}


def measure(binaries, case, state, n, rng):
    label, flags, data, markers = case
    args = ["--color=always" if markers else "--color=never", *flags]
    expected = None
    primed = {}
    pairs = []
    # Counterbalance first-run order, with at most one extra of either order.
    orders = [list(binaries)[::(-1)**i] for i in range(n)]
    rng.shuffle(orders)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        for i, order in enumerate([list(binaries), *orders]):
            pair = {"first": order[0]}
            for variant in order:
                home = root / (variant if state == "hit" else f"{variant}-{i}")
                if state == "hit" and i:
                    if records(home) != primed[variant]:
                        raise RuntimeError(f"{variant}: primed cache changed")
                else:
                    home.mkdir(mode=0o700)
                env = dict(os.environ, XDG_CACHE_HOME=str(home))
                cmd = [binaries[variant], *args]
                start = perf_counter_ns()
                p = subprocess.run(cmd, input=data, capture_output=True, check=True,
                                   cwd=root, env=env, timeout=10)
                pair[variant] = (perf_counter_ns() - start) / 1e6
                if expected is None:
                    expected = p.stdout
                if (p.stderr or p.stdout != expected or SGR.sub(b"", p.stdout) != data or
                        any(token not in p.stdout for token in markers) or
                        (not markers and p.stdout != data)):
                    raise RuntimeError((label, state, variant, i, p.stderr[:200], p.stdout[:100]))
                if markers:
                    current = records(home)
                    if state == "hit" and current != primed.setdefault(variant, current):
                        raise RuntimeError(f"{variant}: rewrote the primed cache")
                elif any(home.iterdir()):
                    raise RuntimeError("plain output touched the cache")
            if i:
                pairs.append(pair)
    stats = {k: summary([p[k] for p in pairs]) for k in binaries}
    savings = [p["child"] - p["ffi"] for p in pairs]
    return dict(case=label, cache=state, args=args, size=len(data), input_sha256=digest(data),
                output_sha256=digest(expected), ms=stats, median_saved_ms=median(savings),
                ffi_wins=sum(x > 0 for x in savings), pairs_ms=pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("child", type=Path)
    parser.add_argument("ffi", type=Path)
    parser.add_argument("-n", type=int, default=31, help="pairs per workload and cache state")
    parser.add_argument("--case", action="append", choices=[case[0] for case in CASES],
                        help="benchmark only this case (repeatable)")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if args.n < 1 or not os.path.isabs(os.getenv("KAKEHASHI_DATA_DIR", "")):
        parser.error("need positive n and an absolute KAKEHASHI_DATA_DIR")
    bins = {k: getattr(args, k).resolve(strict=True) for k in ("child", "ffi")}
    share = {k: path.parents[1] / "share/biro" for k, path in bins.items()}
    helper = Path("libexec/biro-tokens")
    if not os.access(share["child"] / helper, os.X_OK) or (share["ffi"] / helper).exists():
        parser.error("expected the executable helper only in the child installation")
    for rel in ("kakehashi.toml", "queries/diff/injections.scm"):
        if (share["child"] / rel).read_bytes() != (share["ffi"] / rel).read_bytes():
            parser.error(f"different runtime files: {rel}")
    files = dict(bins, helper=share["child"] / helper)
    hashes = {k: digest(path.read_bytes()) for k, path in files.items()}
    if hashes["child"] == hashes["ffi"]:
        parser.error("expected two different binaries")
    rng = random.Random(args.seed)
    results = []
    for case in CASES:
        if args.case and case[0] not in args.case:
            continue
        for state in (["hit", "new"] if case[3] else ["off"]):
            row = measure(bins, case, state, args.n, rng)
            results.append(row)
            print(case[0], state, row["ms"], file=sys.stderr, flush=True)
    if hashes != {k: digest(path.read_bytes()) for k, path in files.items()}:
        raise RuntimeError("build changed while benchmarking")
    print(json.dumps(dict(platform=platform.platform(), python=platform.python_version(),
                          cpu_count=os.cpu_count(), sha256=hashes, seed=args.seed,
                          pairs_per_case=args.n, results=results), indent=2))


if __name__ == "__main__":
    main()
