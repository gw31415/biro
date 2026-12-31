"""Compare two biro executables on warm fixtures, including process startup.

    python3 verification/speed.py BEFORE AFTER --quick
    python3 verification/speed.py BEFORE AFTER --cases ascii pipe dense -n 21
    python3 verification/speed.py BEFORE AFTER --cases captures -n 13
    python3 verification/speed.py BEFORE AFTER --cases rust-macros -n 5

The captures group additionally requires Markdown, Markdown inline, HTML and
JavaScript. Both binaries must color embedded code. AFTER must style markup.

Escaping workloads use --color=always to exercise the viewer on non-TTY output.
Color cases need installed Rust, Python and TOML assets. Inherit KAKEHASHI_DATA_DIR
and isolate configuration and query caches. Preflight writes to regular files,
timings to /dev/null. Optional pipe feeds stdin from Python. The outpipe
case reads a file and sends stdout through a pipe drained by Python.
Optional rare and sparse-files exercise one euro sign or ESC per 64 KiB.
ansi and short-sgr repeat SGR in long and short text. short-runs alternates
ESC and invalid bytes. small-out drains a 4 KiB file through a pipe.
"""
import argparse
import os
from pathlib import Path
import random
import re
import resource
import shutil
import statistics
import subprocess
import tempfile
import time

MIB = 1 << 20
PLAIN = ("small", "ascii", "japanese", "punctuation", "crlf", "sparse", "invalid", "runs",
         "utf8", "hostile", "dense", "binary", "files256")
COLOR = ("plain-text", "over-limit", "rust", "diff", "toml", "rust64", "mixed64", "diff32")
MARKDOWN = ("md", "md100", "md-html-js")
CAPTURES = ("rust-small", "diff-auto", "diff1000", "comment", "rust5000", *MARKDOWN)
CAPTURE_CASES = (*CAPTURES, "rust-macros")
OPTIONAL = ("pipe", "outpipe", "small-out", "rare", "sparse-files", "ansi",
            "short-sgr", "short-runs", "short-lines", "short-gaps", "short-unicode", "jp-crlf")
ASCII = b"0123456\t89abcde\n" * 4096
RUST = b"let x = 1;\n"
LET = b"\x1b[35mlet\x1b[0m"
DEF = b"\x1b[35mdef\x1b[0m"


def irregular(hostile):
    # Build a deterministic block with scalar boundaries drifting across reads.
    rng = random.Random(501)
    safe = "abc123\t\nあいうえおñ—√∞😀"
    attacks = [(b"\x1b[2J", b"\\x1B[2J"), (b"\xff\x80", b"\\xFF\\x80"),
               (b"\x00", b"\\x00"), ("\u2066".encode(), b"\\u{2066}"),
               ("\x9b".encode(), b"\\u{9B}"), (b"\xf0\x9f", b"\\xF0\\x9F")]
    raw, expected = bytearray(), bytearray()
    for i in range(1024):
        run = "".join(rng.choices(safe, k=rng.randrange(1, 64))).encode()
        raw.extend(run)
        expected.extend(run)
        if hostile:
            source, visible = attacks[i % len(attacks)]
            raw.extend(source)
            expected.extend(visible)
    return 8, bytes(raw), bytes(expected)


def patch(i):
    return (f"--- a.rs\n+++ b.rs\n@@ -1 +1 @@\n-let x{i} = 1;\n+let x{i} = 2;\n").encode()


def capture_fixture(name):
    from probe import PATCH

    rust = b"fn main() { let n = 1; }\n"
    markdown = (b"# Heading\n\n**bold** and *italic* with [link](https://example.org) and `inline`.\n\n"
                b"> quoted\n\n```rust\nlet x = 42;\n```\n")
    flags = ["--color=always"]
    if name == "diff-auto":
        return PATCH.encode(), flags, {LET: 2}
    if name == "diff1000":
        data = b"--- x.rs\n+++ y.rs\n@@ -0,0 +1,1000 @@\n" + b"+let x = 2;\n"*1000
        return data, flags + ["-l", "diff"], {LET: 1000, b"\x1b[32m+": 1000}
    if name in MARKDOWN:
        flags += ["-l", "markdown"]
        if name == "md-html-js":
            data = b"# Heading\n\n> ```html\n> <script>const x=42;\n> alert(x)</script>\n> ```\n"
            return data, flags, {b"35mconst\x1b[0m": 1, b"34malert\x1b[0m": 1}
        n = 100 if name == "md100" else 1
        return markdown * n, flags, {LET: n}
    flags += ["-l", "rust"]
    if name == "rust-macros":
        line = b'fn main() { let n = 1; println!("{}", n); }\n'
        return line * 5000, flags, {LET: 5000, b"\x1b[35mfn": 5000, b'\x1b[33m"{}"': 5000}
    if name == "comment":
        return b"//" + b"x" * (MIB - 2), flags, {b"\x1b[2m//": 1}
    n = 5000 if name == "rust5000" else 1
    return rust * n, flags, {LET: n, b"\x1b[35mfn": n}


def fixture(name, root, size_mib=None):
    # Return input, expected visible bytes, file operands, flags and required SGR counts.
    if name in CAPTURE_CASES:
        data, flags, markers = capture_fixture(name)
        return data, data, [], flags, markers
    flags = ["--color=always" if name in COLOR else "--color=never"]
    files, markers = [], {}
    if name in ("files256", "rust64", "mixed64"):
        parts = []
        for i in range(256 if name == "files256" else 64):
            python = name == "mixed64" and i % 2
            path = root / (f"{i}.py" if python else f"{i}.rs")
            line = (f"def hi{i}(): pass\n" if python else f"let x{i} = 1;\n").encode()
            path.write_bytes(line)
            files.append(path)
            parts.append(line)
        data = b"".join(parts)
        if name in COLOR:
            markers = {LET: 64} if name == "rust64" else {LET: 32, DEF: 32}
    elif name == "sparse-files":
        flags = ["--color=always"]
        path = root / "sparse"
        block = b"\x1b" + b"x" * 65535
        path.write_bytes(block)
        return block * 512, (b"\\x1B" + block[1:]) * 512, [path] * 512, flags, markers
    elif name == "small-out":
        data = ASCII[:4096]
        path = root / "small"
        path.write_bytes(data)
        files.append(path)
    elif name in ("small", "plain-text"):
        data = b"ordinary text without a language\n"
        if name == "plain-text":
            flags.extend(["-l", "plaintext"])
    elif name == "rust":
        flags.extend(["-l", "rust"])
        data, markers = RUST, {LET: 1}
    elif name in ("diff", "diff32"):
        parts = [patch("")] if name == "diff" else [patch(i) for i in range(32)]
        if name == "diff32":
            for i, part in enumerate(parts):
                path = root / f"{i}.diff"
                path.write_bytes(part)
                files.append(path)
        data = b"".join(parts)
        markers = {LET: 2 * len(parts), b"\x1b[32m+": len(parts)}
    elif name == "toml":
        data = b'[package]\nname = "demo"\n'
        markers = {b'\x1b[33m"demo"': 1}
    else:
        # Each unit is self-contained, including UTF-8 and CRLF boundaries.
        ansi = b"\x1b[32m" + "日本語のログ abc ".encode() * 64 + b"\x1b[0m\n"
        sgr = b"\x1b[32mhello\x1b[0mworld"
        runs = b"".join(b"x" * n + stop for n in (8, 10, 15, 31) for stop in (b"\x1b", b"\xff"))
        lines = b"\x1b" + b"x\n" * 4096 + b"\x1b" + b"\n" * 8192 + b"\x1b" + b"\t\tA\r\n" * 1024
        gaps = b"".join(part + b"\x1b" for n in (8, 24, 64)
                        for part in (b"\n" * n, b"\t" * n, b"42\talpha\tOK\n"))
        sizes = {
            "short-gaps": (8, gaps, gaps.replace(b"\x1b", b"\\x1B")),
            "short-unicode": (4, "日本\0ああ\x1bあ\u202e€€\x1b".encode(),
                              r"日本\x00ああ\x1Bあ\u{202E}€€\x1B".encode()),
            "short-lines": (8, lines, lines.replace(b"\x1b", b"\\x1B")),
            "short-sgr": (8, sgr, sgr.replace(b"\x1b", b"\\x1B")),
            "short-runs": (8, runs, runs.replace(b"\x1b", b"\\x1B").replace(b"\xff", b"\\xFF")),
            "rare": (16, "€".encode() + b"x" * 65533, None),
            "ansi": (16, ansi, ansi.replace(b"\x1b", b"\\x1B")),
            "ascii": (64, ASCII, None),
            "pipe": (64, ASCII, None),
            "outpipe": (64, ASCII, None),
            "over-limit": (16, b"let x = 1;     \n", None),
            "punctuation": (16, "«日本語» — “café” • 21°C…\n".encode(), None),
            "japanese": (16, "日本語の文章です。\n".encode(), None),
            "crlf": (16, b"x" * 80 + b"\r\n", None),
            "sparse": (16, ASCII[:-2] + b"\x1b\n", ASCII[:-2] + b"\\x1B\n"),
            "invalid": (16, ASCII[:-2] + b"\xff\n", ASCII[:-2] + b"\\xFF\n"),
            "runs": (16, b"x" * 300 + b"\x1b", b"x" * 300 + b"\\x1B"),
            "dense": (4, b"\x00\x1b\x7f\r", b"\\x00\\x1B\\x7F\\x0D"),
            "binary": (4, b"\xff\x80\xc2\x85\xe2\x80\xaeX", b"\\xFF\\x80\\u{85}\\u{202E}X"),
        }
        if name == "jp-crlf":
            log = "".join(
                f"2026-04-01T09:42:{i % 60:02d}Z INFO /api/users/{i} status=200 "
                f"利用者の検索結果を取得しました latency={i % 250}ms\r\n"
                for i in range(1024)
            ).encode()
            sizes[name] = (16, log, None)
        size, unit, escaped = sizes[name] if name in sizes else irregular(name == "hostile")
        if escaped is not None:
            flags = ["--color=always"]
        count = (size_mib or size) * MIB // len(unit)
        data = unit * count
        if name != "pipe":
            path = root / ("large.rs" if name == "over-limit" else "large")
            path.write_bytes(data)
            files.append(path)
        return data, escaped * count if escaped else data, files, flags, markers
    return data, data, files, flags, markers


def prepare(name, binaries, root, env, case):
    data, expected, files, flags, markers = case
    cmds = [[exe, *flags, *files] for exe in binaries]

    def run(i, target):
        start = time.perf_counter_ns()
        if name in ("outpipe", "small-out"):
            # Drain while the child runs. Separate stderr cannot fill the pipe.
            with tempfile.TemporaryFile(dir=root) as err, subprocess.Popen(
                cmds[i], stdout=subprocess.PIPE, stderr=err, env=env
            ) as proc:
                shutil.copyfileobj(proc.stdout, target, MIB)
                status = proc.wait()
                err.seek(0)
                if status or err.read(1):
                    raise RuntimeError(f"{name} {binaries[i]}: failed or emitted diagnostics")
            return (time.perf_counter_ns() - start) / 1e6
        result = subprocess.run(cmds[i], input=None if files else data,
                                stdin=subprocess.DEVNULL if files else None,
                                stdout=target, stderr=subprocess.PIPE, env=env, check=True)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if result.stderr:
            raise RuntimeError(f"{name} {binaries[i]}: {result.stderr[:500]!r}")
        return elapsed

    # Warm both binaries and verify all bytes before timing. Use a regular file
    # to match /dev/null's non-pipe decoration mode for diffs.
    reference = None
    for i in range(len(cmds)):
        with tempfile.TemporaryFile(dir=root) as out:
            run(i, out)
            out.seek(0)
            if markers:
                raw = out.read()
                if i and name in MARKDOWN:
                    markers = markers.copy()
                    count = 100 if name == "md100" else 1
                    markers[b"\x1b[1;34m# Heading"] = count
                    if name == "md-html-js":
                        markers[b"34m<script>\x1b[0m"] = 1
                    else:
                        markers[b"\x1b[1m**bold**"] = count
                        markers[b"\x1b[4;36m[link](https://example.org)"] = count
                for token, count in markers.items():
                    if raw.count(token) != count:
                        raise RuntimeError(f"{name} {binaries[i]}: expected {count} x {token!r}")
                if re.sub(rb"\x1b\[[0-9;]+m", b"", raw) != expected:
                    raise RuntimeError(f"{name} {binaries[i]}: changed source")
                if name == "rust-macros":
                    # Only the legacy semantic path uses keyword purple for this macro.
                    macro = b"\x1b[34mprintln!\x1b[0m"
                    if not i:
                        raw = raw.replace(b"\x1b[35mprintln!\x1b[0m", macro)
                    if raw.count(macro) != 5000:
                        raise RuntimeError(f"{name} {binaries[i]}: unexpected macro style")
                if i and name not in MARKDOWN and raw != reference:
                    raise RuntimeError(f"{name}: highlighting differs")
                reference = raw
            elif any(out.read(MIB) != expected[j:j+MIB] for j in range(0, len(expected), MIB)) or out.read(1):
                raise RuntimeError(f"{name} {binaries[i]}: unexpected output")

    return run


def child_ms():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (usage.ru_utime + usage.ru_stime) * 1000


def benchmark(name, binaries, root, env, pairs, sink):
    case = fixture(name, root)
    size = len(case[0])
    run = prepare(name, binaries, root, env, case)
    times, cpu = [[], []], [[], []]
    for pair in range(pairs):
        for i in (pair % 2, 1 - pair % 2):
            start = child_ms()
            times[i].append(run(i, sink))
            cpu[i].append(child_ms() - start)
    med = list(map(statistics.median, times))
    print(f"{name:<12} {size:>9}", end="")
    for samples, ms in zip(times, med):
        p90 = sorted(samples)[(9 * pairs - 1) // 10]
        print(f"  {ms:8.3f} {p90:8.3f} {size*1000/MIB/ms:9.3f}", end="")
    before, after = map(statistics.median, cpu)
    print(f"  {med[0]/med[1]:6.2f}x  {before:8.3f} {after:8.3f}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--quick", action="store_true", help="3 pairs instead of 9")
    parser.add_argument("-n", type=int, help="override pair count")
    groups = {"plain": PLAIN, "color": COLOR, "captures": CAPTURES}
    parser.add_argument("--cases", nargs="+", choices=(*groups, *CAPTURE_CASES, *OPTIONAL, *PLAIN, *COLOR),
                        default=["plain", "color"])
    args = parser.parse_args()
    pairs = args.n if args.n is not None else (3 if args.quick else 9)
    if pairs < 1:
        parser.error("-n must be positive")
    binaries = [path.resolve(strict=True) for path in (args.before, args.after)]
    cases = dict.fromkeys(name for group in args.cases
                          for name in groups.get(group, (group,)))
    print(f"pairs={pairs}, warm alternating runs, wall median and nearest-rank p90 in ms, "
          "input MiB/s, child CPU median in ms")
    if set(CAPTURE_CASES).intersection(cases):
        print("captures: stdin pipe → /dev/null, --color=always, including process startup")
    print("case             bytes    before      p90     MiB/s     after      p90     MiB/s  speedup  cpu-prev cpu-next")
    with tempfile.TemporaryDirectory() as tmp, open(os.devnull, "wb") as sink:
        root = Path(tmp).resolve()
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"))
        for name in cases:
            benchmark(name, binaries, root, env, pairs, sink)


if __name__ == "__main__":
    main()
