"""Optional Linux check after make. Run python3 verification/lanes.py.

Requires rustc, cc with GNU ld --wrap, Cargo's pinned Tree-sitter headers, and the
Markdown and Markdown inline assets. The CLI byte comparisons live in layers.py.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    if sys.platform != "linux":
        print("skip: Linux linker and CPU affinity required")
        return
    cpus = os.sched_getaffinity(0)
    if len(cpus) < 2:
        print("skip: at least two CPUs required to exercise guest workers")
        return
    cargo = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    header = next(cargo.glob("registry/src/*/tree-sitter-0.27.2/include/tree_sitter/api.h"), None)
    if not header:
        sys.exit("missing Tree-sitter 0.27.2 headers. Run make with this CARGO_HOME first.")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        # Affinity alone can overstate the CPU budget inside a cgroup.
        budget = root / "budget"
        source = b"""
        fn main() {
            let cpus = std::thread::available_parallelism();
            println!("{}", cpus.map_or(0, |n| n.get()));
        }
        """
        subprocess.run(["rustc", "--crate-name", "budget", "-", "-o", budget],
                       input=source, check=True)
        lanes = int(subprocess.check_output([budget]))
        if lanes < 2:
            print("skip: Rust available_parallelism returned", lanes or "an error")
            return

        probe = root / "lanes"
        subprocess.run(["cc", "-I", header.parents[1], ROOT / "verification/lanes.c",
                        ROOT / "build/cache/libbiro_tokens.a", "-Wl,--wrap=ts_parser_parse_with_options",
                        "-ldl", "-lm", "-pthread", "-o", probe], check=True)
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"))
        try:
            os.sched_setaffinity(0, {min(cpus)})
            serial = subprocess.check_output([probe, "serial"], env=env)
        finally:
            os.sched_setaffinity(0, cpus)
        if subprocess.check_output([probe, "parallel"], env=env) != serial:
            sys.exit("serial and parallel FFI output differ")
        print("ok: each of 256 three-range quotes parsed once, identical output")


if __name__ == "__main__":
    main()
