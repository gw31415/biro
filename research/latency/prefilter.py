"""Compare analysis bytes and error locations on installed grammars (Linux).
CC=clang python3 -B research/latency/prefilter.py rust cpp
Requires the pinned .crate already downloaded by the native build.
"""
import hashlib
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
CACHE = HERE.parents[1] / "cache"
sys.path.insert(0, str(CACHE))
import build

CASES = [
    "", "((identifier) @a (identifier) @b)", "(identifier (identifier))",
    "(ERROR (_))", "(_ (_) @a)", "(function_item (line_comment) @z)",
    "(source_file (identifier (identifier)))", "(block (function_item))",
    "((_) @a . (_) @b)+", '((identifier) @a (#eq? @a "a"))',
    '(source_file "fn")', "(nonexistent_node)", "(identifier",
]


def compile_pair(tmp):
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    crate = next(p for p in (home / "registry/cache").glob(f"*/{build.CRATE}.crate")
                 if hashlib.sha256(p.read_bytes()).hexdigest() == build.DIGEST)
    with tarfile.open(crate) as archive:
        archive.extractall(tmp, filter="data")
    tree = tmp / build.CRATE
    for exe in ("original", "filtered"):
        if exe == "filtered":
            build.prefilter_states(tree / "src/query.c")
        subprocess.run([os.environ.get("CC", "cc"), "-O3", "-DNDEBUG",
                        "-I", tree / "include", "-I", tree / "src", "-I", CACHE,
                        HERE / "prefilter.c", "-ldl", "-o", tmp / exe], check=True)


def check(tmp, root, lang):
    parser = root / "parser" / f"{lang}.so"
    inputs = {p.name: p.read_bytes() for p in (root / "queries" / lang).glob("*.scm")}
    if not inputs:
        raise ValueError(f"no queries for {lang}")
    timings = {"original": [], "filtered": []}
    expected = {}
    for i in range(9):
        cases = inputs.copy()
        if i == 0:
            cases.update({s: s.encode() for s in CASES})
        for exe in list(timings)[::1 if i % 2 == 0 else -1]:
            total = 0
            for name, src in cases.items():
                run = subprocess.run([tmp / exe, parser, f"tree_sitter_{lang}", str(len(src))],
                                     input=src, capture_output=True, check=True)
                if expected.setdefault(name, run.stdout) != run.stdout:
                    raise RuntimeError(f"analysis differs for {lang} {name!r}")
                if name in inputs:
                    total += float(run.stderr)
            timings[exe].append(total)
    print(lang, len(expected), *(round(median(v), 3) for v in timings.values()), flush=True)


if __name__ == "__main__":
    data = Path(os.environ["KAKEHASHI_DATA_DIR"])
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        compile_pair(tmp)
        print("language cases original_cpu_ms filtered_cpu_ms")
        for language in sys.argv[1:] or sorted(p.stem for p in (data / "parser").glob("*.so")):
            check(tmp, data, language)
