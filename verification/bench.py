"""Wall time including process startup. Validate output before timing each workload."""
import argparse
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time

from probe import PATCH

parser = argparse.ArgumentParser()
parser.add_argument("--bin", default=Path(__file__).resolve().parents[1] / "build/bin/biro")
parser.add_argument("-n", type=int, default=9)
args = parser.parse_args()
sgr = re.compile(rb"\x1b\[[0-9;]+m")


def run(label, data, flags, marker=None, path=None):
    cmd = [args.bin, *flags]
    source = data
    if path:
        cmd.append(path)
        source = None
    sample = subprocess.run(cmd, input=source, env=env, capture_output=True, check=True, timeout=6)
    if sample.stderr or sgr.sub(b"", sample.stdout) != data:
        raise RuntimeError((label, sample.stderr[:200]))
    if marker and marker not in sample.stdout:
        raise RuntimeError(f"missing highlight in {label}")
    times = []
    for _ in range(args.n):
        start = time.perf_counter_ns()
        result = subprocess.run(cmd, input=source, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, check=True, timeout=6)
        times.append((time.perf_counter_ns() - start) / 1e6)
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
