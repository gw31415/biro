"""Build a single-document kakehashi helper with a pinned Tree-sitter hook."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
WORK = HERE.parent / "build/cache"
BASE = WORK / "upstream"
REV = "6779bd5d362ad819315d0eac71042ceb931e1839"
CRATE = "tree-sitter-0.27.2"
DIGEST = "37b2bed8f39a73439f3b0b7ed8f452be5d2911b5e9da69d352ef113bb7448fb8"


def replace(path, old, new):
    data = path.read_text()
    if data.count(old) != 1:
        raise RuntimeError(f"unexpected upstream code in {path}")
    path.write_text(data.replace(old, new))


def prepare(stage):
    source = stage / "server"
    tree = stage / "tree-sitter"
    if not BASE.exists():
        subprocess.run(["git", "clone", "-q", "--branch", "v1.1.0", "--depth=1",
                        "https://github.com/atusy/kakehashi.git", BASE], check=True)
    sha = subprocess.check_output(["git", "-C", BASE, "rev-parse", "HEAD"], text=True).strip()
    if sha != REV:
        raise RuntimeError("kakehashi source revision mismatch")
    # Keep the checkout and Cargo's shared registry pristine.
    archive = stage / "source.tar"
    subprocess.run(["git", "-C", BASE, "archive", "-o", archive, REV], check=True)
    with tarfile.open(archive) as tar:
        tar.extractall(source, filter="data")
    archive.unlink()
    home = Path(os.environ.get("CARGO_HOME", Path.home()/".cargo"))
    host = subprocess.check_output(["rustc", "-vV"], text=True).split("host: ")[1].splitlines()[0]
    subprocess.run(["cargo", "fetch", "--locked", "--target", host], cwd=source, check=True)
    crate = next(f for f in (home / "registry/cache").glob(f"*/{CRATE}.crate")
                 if hashlib.sha256(f.read_bytes()).hexdigest() == DIGEST)
    with tarfile.open(crate) as tar:
        tar.extractall(stage, filter="data")
    (stage / CRATE).rename(tree)
    shutil.copyfile(HERE/"native.rs", source/"src/native.rs")
    replace(source/"Cargo.toml", "[package]\n", "[package]\nautolib = false\n")
    with (source/"Cargo.toml").open("a") as f:
        f.write('\n[[bin]]\nname = "biro-tokens"\npath = "src/native.rs"\n')
        f.write('\n[patch.crates-io]\ntree-sitter = { path = "../tree-sitter" }\n')
    replace(source/"Cargo.lock", 'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
            f'checksum = "{DIGEST}"\n', "")
    glue = hashlib.sha256(DIGEST.encode())
    for filename in ("cache.h", "storage.h", "analysis.h"):
        body = (HERE/filename).read_bytes()
        glue.update(body)
        (tree/"src"/filename).write_bytes(body)
    query = tree / "src/query.c"
    replace(query, "TSQuery *ts_query_new(", f'#define BIRO_FORMAT "{glue.hexdigest()}"\n'
            '#include "cache.h"\n\nTSQuery *ts_query_new(')
    replace(query, "if (!ts_query__analyze_patterns(self, error_offset))",
            "if (!biro_analyze(self, error_offset, source, source_len))")
    if sys.platform == "linux":
        replace(tree/"binding_rust/build.rs", '    let mut config = cc::Build::new();',
                '    let mut config = cc::Build::new();\n'
                '    config.define("_GNU_SOURCE", None);\n'
                '    config.define("OPENSSL_SUPPRESS_DEPRECATED", None);\n'
                '    println!("cargo:rustc-link-lib=crypto");')


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin"):
        sys.exit("cache build currently supports Linux and macOS")
    WORK.mkdir(parents=True, exist_ok=True)
    target = Path(os.environ.get("CARGO_TARGET_DIR", WORK/"target")).resolve()
    with tempfile.TemporaryDirectory(dir=WORK) as temp:
        stage = Path(temp)
        prepare(stage)
        build = subprocess.run(["cargo", "build", "--locked", "--release", "--bin", "biro-tokens",
                                "--message-format=json-render-diagnostics", "--target-dir", target],
                               check=True, cwd=stage/"server", stdout=subprocess.PIPE, text=True)
        # Cargo configuration may select a target-specific output directory.
        messages = (json.loads(line) for line in build.stdout.splitlines())
        artifact, = (m["executable"] for m in messages if m["reason"] == "compiler-artifact"
                     and m["target"]["name"] == "biro-tokens" and m.get("executable"))
        output = stage/"biro-tokens"
        shutil.copy2(artifact, output)
        output.replace(WORK/"biro-tokens")
