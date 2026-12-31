"""Wall time including process startup. Validate output before timing each workload."""
import argparse
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from controls import END, NEW, OLD, SGR, plain_diff
from probe import PATCH

parser = argparse.ArgumentParser()
parser.add_argument("--bin", default=Path(__file__).resolve().parents[1] / "build/bin/biro")
parser.add_argument("-n", type=int, default=9)
args = parser.parse_args()


def run(label, data, flags, marker=None, path=None, *, pipe_expected=None):
    cmd = [args.bin, *flags]
    source = data
    if path:
        cmd.append(path)
        source = None
    sample = subprocess.run(cmd, input=source, env=env, capture_output=True, check=True, timeout=6)
    if sample.stderr or (plain_diff(sample.stdout) if marker else sample.stdout) != data:
        raise RuntimeError((label, sample.stderr[:200]))
    if marker and marker not in sample.stdout:
        raise RuntimeError(f"missing highlight in {label}")
    if pipe_expected is not None and SGR.sub(b"", sample.stdout) != pipe_expected:
        raise RuntimeError(f"unexpected PTX/CVT in {label}")
    target = subprocess.PIPE if pipe_expected is not None else subprocess.DEVNULL
    times = []
    for _ in range(args.n):
        start = time.perf_counter_ns()
        result = subprocess.run(cmd, input=source, env=env, stdout=target,
                                stderr=subprocess.PIPE, check=True, timeout=6)
        times.append((time.perf_counter_ns() - start) / 1e6)
        if pipe_expected is not None and result.stdout != sample.stdout:
            raise RuntimeError(f"pipe bytes changed in {label}")
        if result.stderr:
            raise RuntimeError(result.stderr[:200])
    print(f"{label:<25} {len(data):>9} B   {statistics.median(times):8.2f} ms median  "
          f"{min(times):8.2f} ms min   {max(times):8.2f} ms max", flush=True)


with tempfile.TemporaryDirectory() as config:
    env = dict(os.environ, XDG_CONFIG_HOME=str(Path(config).resolve()))
    run("plain small", PATCH.encode(), ["--color=never"])
    large = b"0123456789abcde\n" * (1 << 20)
    run("plain 16 MiB pipe", large, ["--color=never"])
    with tempfile.NamedTemporaryFile() as f:
        f.write(large)
        f.flush()
        run("plain 16 MiB file", large, ["--color=never"], path=f.name)
    run("over limit", b"x" * ((1 << 20)+1), ["--color=always"])
    run("rust small", b"fn main() { let n = 1; }\n", ["--color=always", "-l", "rust"], b"\x1b[35mfn")
    run("diff auto", PATCH.encode(), ["--color=always"], b"\x1b[35mlet")
    run("diff 1000 additions", b"--- x.rs\n+++ y.rs\n@@ -0,0 +1,1000 @@\n" + b"+let x = 2;\n"*1000,
        ["--color=always", "-l", "diff"], b"\x1b[35mlet")
    run("rust 1 MiB comment", b"//" + b"x" * ((1 << 20)-2), ["--color=always", "-l", "rust"], b"\x1b[2m//")

    header = b"--- a.rs\n+++ b.rs\n@@ -1,2 +1,3 @@\n"
    first, second = b"-let red = 1;\n", b"-let blue = 2;\n"
    added = b"+let red = 3;\n+log();\n+let blue = 4;"
    run("rust diff stdout pipe", header + first + second + added + b"\n",
        ["--color=always"], b"\x1b[4;36m1",
        pipe_expected=header + OLD + first + b"\x1b[1Y" + second + NEW + added + END + b"\n")
