"""Time yes | head -c BYTES | FILTER | wc -c, optionally file -> FILTER | wc -c."""
import argparse
import math
import os
from pathlib import Path
import shutil
import signal
import statistics
import subprocess as sp
import tempfile
import time


def utility(name):
    path = shutil.which(name, path="/usr/bin:/bin")
    if not path:
        raise RuntimeError(f"missing {name}")
    return path


def pipeline(commands, size, timeout):
    def expired(*_):
        raise sp.TimeoutExpired(commands, timeout)

    children = []
    source = sp.DEVNULL
    env = dict(os.environ, LC_ALL="C")
    with tempfile.TemporaryFile() as errors:
        previous = signal.signal(signal.SIGALRM, expired)
        try:
            start = time.perf_counter()
            deadline = start + timeout
            for cmd in commands:
                proc = sp.Popen(cmd, stdin=source, stdout=sp.PIPE, stderr=errors, env=env)
                children.append(proc)
                if source != sp.DEVNULL:
                    source.close()
                source = proc.stdout
            # Arm only after every child is registered for cleanup. A single
            # POSIX timer lets waitpid block without CPython's polling sleeps.
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                expired()
            signal.setitimer(signal.ITIMER_REAL, remaining)
            output, _ = proc.communicate()
            for child in reversed(children[:-1]):
                child.wait()
            elapsed = time.perf_counter() - start
            codes = [p.returncode for p in children]
            errors.seek(0)
            diagnostics = errors.read(1024)
            # Closing head's input after reaching the requested count stops yes.
            allowed = [-signal.SIGPIPE, 0, 0, 0] if len(commands) == 4 else [0, 0]
            if codes != allowed or diagnostics or output.strip() != str(size).encode():
                raise RuntimeError((commands, codes, diagnostics, output))
            return elapsed * 1000
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            for child in children:
                child.stdout.close()
                if child.poll() is None:
                    child.kill()
            for child in children:
                child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("-n", type=int, default=9)
    parser.add_argument("--mib", type=int, default=64)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--file", action="store_true", help="also measure a regular file")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or min(args.n, args.mib, args.timeout) <= 0:
        parser.error("positive sizes, rounds and timeout required")
    size = args.mib << 20
    producer = [[utility("yes")], [utility("head"), "-c", str(size)]]
    filters = [[str(p.resolve(strict=True)), "--color=never"] for p in (args.before, args.after)]
    filters.append([utility("cat")])
    sink = [utility("wc"), "-c"]
    print(f"{args.mib} MiB, {args.n} rounds, end-to-end median/p90 (ms), input MiB/s")
    with tempfile.TemporaryDirectory() as tmp:
        for mode in (["yes", "file"] if args.file else ["yes"]):
            if mode == "file":
                path = Path(tmp) / "lines"
                block = b"y\n" * (1 << 19)
                with path.open("wb") as f:
                    for _ in range(args.mib):
                        f.write(block)
                runs = [[[*cmd, str(path)], sink] for cmd in filters]
            else:
                runs = [[*producer, cmd, sink] for cmd in filters]
            times = [[], [], []]
            for r in range(-1, args.n):
                for j in range(3):
                    i = (j + r) % 3
                    ms = pipeline(runs[i], size, args.timeout)
                    if r >= 0:
                        times[i].append(ms)
            for cmd, samples in zip(filters, times):
                med = statistics.median(samples)
                p90 = sorted(samples)[(9 * args.n - 1) // 10]
                print(f"{mode:4} {med:8.2f} {p90:8.2f} {1000*args.mib/med:8.1f} {cmd[0]}", flush=True)


if __name__ == "__main__":
    main()
