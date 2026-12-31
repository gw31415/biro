"""Compare installed biro CLIs with the same KAKEHASHI_DATA_DIR (Rust and Diff).

JSON on stdout. Each timed command starts a fresh process. "new" means an
empty query cache, with no attempt to clear OS caches. Peak RSS comes from
one separate checked run per variant using GNU time (Linux) or Darwin time.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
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

from ffi import CASES, PATCH, SGR, digest, records

MIB = 1 << 20
PATCH_BYTES = PATCH.encode()


def workloads():
    for label, flags, data, markers in CASES:
        if label not in ("plain", "rust", "diff-auto", "diff-1000"):
            continue
        yield label, flags, data, markers, data
        if label.startswith("diff"):
            header = data.splitlines(keepends=True)[:3]
            body = data.splitlines()[3:]
            if data == PATCH_BYTES:
                start, old, new, end = body
                rows = [(start, start), (old, new), (end, end)]
            else:
                rows = [(b"", line) for line in body]
            split = b"".join(header) + b"".join(a.ljust(59) + b"| " + b + b"\n" for a, b in rows)
            for tokens in ([], markers):
                yield label + "-split", ["-y", "-W120"], data, tokens, split
    for label, line in [("ascii", b"hello world\n"), ("jp", "日本語abcd\n".encode())]:
        data = line * (8 * MIB // len(line))
        data += b"x" * (8 * MIB - len(data))
        yield label, [], data, [], data


def peak(timer, cmd, source, env):
    # Linux wait4 in Python can include the parent's RSS even with posix_spawn.
    darwin = sys.platform == "darwin"
    prefix = [timer, "-l"] if darwin else [timer, "-f", "%M"]
    p = subprocess.run(prefix + cmd, input=source, env=env, capture_output=True,
                       check=True, timeout=20)
    if darwin:
        match = re.search(rb"(?m)^\s*(\d+)\s+maximum resident set size", p.stderr)
        if not match or not re.match(rb"\s*[\d.]+ real", p.stderr):
            raise RuntimeError(p.stderr[:200])
        kib = int(match[1]) / 1024
    else:
        kib = int(p.stderr)
    return p.stdout, kib


def feed(pipe, data):
    with pipe:
        pipe.write(data)


def launch(cmd, source, env, expected, writer, null):
    with tempfile.TemporaryFile() as err:
        start = perf_counter_ns()
        with subprocess.Popen(cmd, env=env, stderr=err,
                              stdin=subprocess.DEVNULL if source is None else subprocess.PIPE,
                              stdout=subprocess.DEVNULL if null else subprocess.PIPE) as p:
            if source is not None:
                future = writer.submit(feed, p.stdin, source)
            if not null:
                first = p.stdout.read(1)
                seen = perf_counter_ns()
                rest = p.stdout.read()
            status = p.wait()
            end = perf_counter_ns()
            if source is not None:
                future.result()
        if status or err.tell():
            err.seek(0)
            raise RuntimeError((status, err.read(200)))
    elapsed = (end - start) / 1e6
    if null:
        return dict(exit_ms=elapsed, mib_s=len(expected) / MIB * 1000 / elapsed)
    if first + rest != expected:
        raise RuntimeError("output changed")
    return dict(first_ms=(seen - start) / 1e6, exit_ms=elapsed)


def summary(samples):
    result = {}
    for key in samples[0]:
        values = sorted(s[key] for s in samples)
        result[key] = dict(median=median(values), p95=values[math.ceil(.95 * len(values)) - 1])
    return result


def measure(args, case, state, mode, rng, writer, root):
    label, flags, data, markers, plain = case
    split = "-y" in flags
    variants = ["current"] if split else ["old", "current"]
    if not markers and not split:
        variants.append("cat")
    flags = ["--color=always" if markers else "--color=never", *flags]
    source = data if mode == "stdin" else None
    suffix = "rs" if label == "rust" else "diff" if label.startswith("diff") else "txt"
    path = root / f"sample.{suffix}"
    path.write_bytes(data)
    expected, primed, rss = {}, {}, {}
    # Counterbalance the starting position in each block, then shuffle rounds.
    orders = [variants[i:] + variants[:i] for i in range(len(variants))]
    rounds = (orders * args.iterations)[:args.iterations]
    rng.shuffle(rounds)
    samples = []
    for i, order in enumerate([variants, *rounds]):
        group = {}
        for name in order:
            home = root / (name if state == "hit" else f"{name}-{i}")
            home.mkdir(mode=0o700, exist_ok=True)
            env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(home),
                       LC_ALL="C")
            cmd = [getattr(args, name), *([] if name == "cat" else flags)]
            if source is None:
                cmd.append(path)
            if not i:
                if state == "hit":
                    subprocess.run(cmd, input=source, capture_output=True, check=True, env=env, timeout=20)
                    primed[name] = records(home)
                out, rss[name] = peak(args.time, cmd, source, env)
                if ((SGR.sub(b"", out) if markers else out) != plain or
                        any(token not in out for token in markers)):
                    raise RuntimeError((label, state, name, out[:200]))
                expected[name] = out
            else:
                group[name] = launch(cmd, source, env, expected[name], writer, mode == "null")
            if state == "off":
                if any(home.iterdir()):
                    raise RuntimeError("unexpected cache")
            elif state == "hit" and records(home) != primed[name]:
                raise RuntimeError("primed cache changed")
            elif state == "new":
                records(home)
        if i:
            samples.append(group)
    stats = {name: summary([s[name] for s in samples]) for name in variants}
    print(label, state, mode, {k: round(v["exit_ms"]["median"], 3) for k, v in stats.items()},
          file=sys.stderr, flush=True)
    return dict(case=label, cache=state, input="stdin" if source else "file",
                output="null" if mode == "null" else "pipe", biro_args=flags,
                size=len(data), input_sha256=digest(data), pipe_peak_kib=rss,
                output_sha256={k: digest(v) for k, v in expected.items()},
                summary=stats, rounds=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("-n", "--iterations", type=int, default=21)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--time", type=Path, default=Path("/usr/bin/time"))
    args = parser.parse_args()
    if args.iterations < 1 or not os.path.isabs(os.getenv("KAKEHASHI_DATA_DIR", "")):
        parser.error("need positive iterations and an absolute KAKEHASHI_DATA_DIR")
    args.cat = Path("/bin/cat")
    files = {k: getattr(args, k) for k in ("old", "current", "time", "cat")}

    files["benchmark"] = Path(__file__)
    assets = Path(os.environ["KAKEHASHI_DATA_DIR"])
    for lang in ("diff", "rust"):
        for pattern in (f"parser/{lang}.*", f"queries/{lang}/*.scm"):
            for asset in assets.glob(pattern):
                if asset.is_file() and asset.suffix in (".scm", ".dylib", ".so"):
                    files[str(asset.relative_to(assets))] = asset

    def hashes():
        return {k: digest(v.read_bytes()) for k, v in files.items()}

    before = hashes()
    if before["old"] == before["current"]:
        parser.error("expected two different builds")
    rng = random.Random(args.seed)
    results = []
    with ThreadPoolExecutor(max_workers=1) as writer:
        writer.submit(bytes).result()  # Start the writer thread outside the first sample.
        for case in workloads():
            for state in (["hit", "new"] if case[3] else ["off"]):
                for mode in (["file", "stdin", "null"] if len(case[2]) >= MIB else ["file", "stdin"]):
                    with tempfile.TemporaryDirectory() as temp:
                        results.append(measure(args, case, state, mode, rng, writer, Path(temp).resolve()))
    if hashes() != before:
        raise RuntimeError("benchmark inputs changed during measurement")
    print(json.dumps(dict(system=platform.system(), release=platform.release(),
                          machine=platform.machine(), python=platform.python_version(),
                          sha256=before, seed=args.seed, iterations=args.iterations, results=results)))


if __name__ == "__main__":
    main()
