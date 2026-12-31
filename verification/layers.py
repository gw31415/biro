"""Compare capture-based builds byte for byte, including ANSI and process startup.

    python3 verification/layers.py BEFORE AFTER -n 7 --cases inline nested macros files
    python3 verification/layers.py BEFORE AFTER --cases quote table prose
    python3 verification/layers.py BEFORE AFTER --mode cold -n 1 --user

Requires Markdown, Markdown inline, HTML, JavaScript, CSS and Rust assets.
Both arms use separate analysis caches. Cold starts each process with an empty
cache, leaving the OS file cache alone. Timings include draining the stdout pipe.
"""
import argparse
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile
import time

from speed import capture_fixture, child_ms

REPO = Path(__file__).resolve().parents[1]
DOCS = dict(readme="README.md", design="DESIGN.md", results="verification/RESULTS.md")
CASES = (*DOCS, "docs", "files", "md", "md100", "inline", "md-html-js", "nested",
         "quote", "table", "prose", "rust-macros", "macros", "empty")
SGR = re.compile(rb"\x1b\[[0-9;]+m")
STYLE = rb"\x1b\[[1-9][0-9;]*m"
RESET = rb"\x1b\[0m"


def styled_count(raw, token, *, css_class=False):
    # A theme may split a token across adjacent styled spans (println + !).
    # Match whole spans only, so a surrounding fence color cannot pass.
    boundary = rb"(?:" + RESET + STYLE + rb")?"
    body = boundary.join(re.escape(bytes([byte])) for byte in token)
    if css_class:
        # Some palettes group the leading dot with the class name.
        body = rb"\.?" + body
    return len(re.findall(STYLE + body + RESET, raw))


def fixture(name, root):
    if name == "empty":
        return ["--color=never"], b"", {}
    if name in DOCS or name == "docs":
        files = list(DOCS.values()) if name == "docs" else [DOCS[name]]
        return ["--color=always", *files], b"".join((REPO / f).read_bytes() for f in files), {}
    if name in ("inline", "files"):
        blocks = [(f"# Section {i}\n\n**bold** `value{i}` あ\n\n"
                   f"```rust\nlet n{i} = {i};\n```\n\n").encode() for i in range(160)]
        markers = {b"**bold**": len(blocks), b"let": len(blocks), b"# Section 0": 1}
        if name == "files":
            paths = []
            for i in range(0, len(blocks), 4):
                path = root / f"part{i}.md"
                path.write_bytes(b"".join(blocks[i:i + 4]))
                paths.append(str(path))
            return ["--color=always", *paths], b"".join(blocks), markers
        data = b"".join(blocks)
    elif name == "quote":
        data = "".join(f"> **Topic {i}**\n> Some extra *words*\n> soft break.\n\n"
                       for i in range(1229)).encode()
        markers = {b"*words*": 1229, b"**Topic 0**": 1, b"**Topic 1228**": 1}
    elif name == "table":
        header = "|id|title|label|value|\n|--|--|--|--|\n"
        rows = "".join(f"| {i} | **item{i}** | `x{i}` | value |\n" for i in range(1603))
        data = (header + rows).encode()
        markers = {b"**item0**": 1, b"`x801`": 1, b"**item1602**": 1}
    elif name == "prose":
        # A single inline region controls for document size without sibling fan-out.
        text = "The very first example contains several ordinary words with no markup "
        data = ("".join(f"{text}{i} " for i in range(2949)) + "**end**\n").encode()
        markers = {b"**end**": 1}
    elif name == "nested":
        data = "".join(f"# Section {i}\n\n> ```html\n> <style>.item{i} {{ color: red; }}</style>\n"
                       f"> <script>const x{i}={i};\n> alert(x{i})</script>\n> ```\n\n"
                       for i in range(80)).encode()
        markers = {b"# Section 0": 1, b"<script>": 80, b"const": 80, b"alert": 80,
                   **{f"item{i}".encode(): 1 for i in range(80)}}
    elif name == "macros":
        data = "".join(f'fn f{i}() {{ let n = {i}; println!("{{}}", n); }}\n'
                       for i in range(5000)).encode()
        markers = {b"println!": 5000, b'"{}"': 5000}
    else:
        data, flags, _ = capture_fixture(name)
        if name == "rust-macros":
            markers = {b"println!": 5000, b'"{}"': 5000}
        elif name == "md-html-js":
            markers = {b"<script>": 1, b"const": 1, b"alert": 1}
        else:
            count = 100 if name == "md100" else 1
            markers = {b"**bold**": count, b"let": count}
        return flags, data, markers
    return ["--color=always", "-l", "rust" if name == "macros" else "markdown"], data, markers


def compare(args, name, root, env):
    flags, data, markers = fixture(name, root)
    source = b"" if name in (*DOCS, "docs", "files") else data
    samples = [[], []]
    reference = None
    for pair in range(-1 if args.mode == "warm" else 0, args.n):
        for i in ((0, 1) if pair <= 0 or pair % 2 == 0 else (1, 0)):
            cache = root / str(i) / (str(pair) if args.mode == "cold" else "warm")
            cache.mkdir(parents=True, exist_ok=True)
            cmd = [args.binary[i], *flags]
            cpu = child_ms()
            start = time.perf_counter_ns()
            result = subprocess.run(cmd, input=source, capture_output=True, check=True,
                                    cwd=REPO, env=dict(env, XDG_CACHE_HOME=str(cache)), timeout=30)
            wall = (time.perf_counter_ns() - start) / 1e6
            if pair >= 0:
                samples[i].append((wall, child_ms() - cpu))
            raw = result.stdout
            if result.stderr:
                raise RuntimeError(f"{name} {cmd[0]}: {result.stderr[:300]!r}")
            if reference is None:
                if SGR.sub(b"", raw) != data or bool(raw) != bool(data) or (data and not SGR.search(raw)):
                    raise RuntimeError(f"{name}: source changed or missing ANSI")
                for token, count in markers.items():
                    css_class = name == "nested" and token.startswith(b"item")
                    found = styled_count(raw, token, css_class=css_class)
                    if found != count:
                        raise RuntimeError(f"{name}: expected {count} styled {token!r}, got {found}")
                reference = raw
            elif raw != reference:
                raise RuntimeError(f"{name} {cmd[0]}: stdout differs in pair {pair}")
    print(name, len(data), *(f"{median(column):.3f}" for arm in samples for column in zip(*arm)),
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", nargs=2, type=lambda s: str(Path(s).absolute()))
    parser.add_argument("-n", type=int, default=7)
    parser.add_argument("--user", action="store_true", help="inherit user configuration")
    parser.add_argument("--mode", choices=("warm", "cold"), default="warm")
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    args = parser.parse_args()
    if args.n < 1:
        parser.error("-n must be positive")
    print(args.mode, args.n, "pairs, medians in ms")
    print("case bytes before_wall before_cpu after_wall after_cpu")
    for name in args.cases:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = os.environ.copy()
            if not args.user:
                env["XDG_CONFIG_HOME"] = str(root / "config")
            compare(args, name, root, env)


if __name__ == "__main__":
    main()
