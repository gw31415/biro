"""Build a single-document kakehashi static library with a pinned Tree-sitter hook."""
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

# The standalone view tests and the static library use identical Unicode data.
UNICODE = {
    "unicode-segmentation": ("1.14.0", "8d309bcbf7a8c8c9b320728bfe9b8c49c0f177e26fd5bff47528db4cb7df8ddc"),
}
VIEW_DEPS = "".join(f'{name} = "={version}"\n' for name, (version, _) in UNICODE.items())
VIEW_LOCK = "".join(
    f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
    'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
    f'checksum = "{checksum}"\n\n'
    for name, (version, checksum) in UNICODE.items()
)


def test_view(stage):
    # Exercise just the display module without enabling kakehashi's tests or
    # fetching dev-dependencies. The regular build already fetched the crate.
    package = 'name = "biro-view-tests"\nversion = "0.0.0"\n'
    path = os.path.relpath(HERE/"view.rs", stage)
    (stage/"Cargo.toml").write_text(
        f'[package]\n{package}edition = "2024"\n[lib]\npath = "{path}"\n'
        f'[dependencies]\n{VIEW_DEPS}')
    (stage/"Cargo.lock").write_text(
        f'version = 4\n[[package]]\n{package}dependencies = {json.dumps(list(UNICODE))}\n{VIEW_LOCK}')
    subprocess.run(["cargo", "test", "--lib", "--locked", "--offline"], cwd=stage, check=True)


def replace(path, old, new):
    data = path.read_text()
    if data.count(old) != 1:
        raise RuntimeError(f"unexpected upstream code in {path}")
    path.write_text(data.replace(old, new))


def backport_recovery(parser):
    # Only these pinned hunks. Keep error recovery's symbol order while
    # avoiding one linear scan of a small state for every terminal.
    source = parser.read_bytes()
    if hashlib.sha256(source).hexdigest() != "450cb5196ffb74ffd8ba16fcb770b995f000348ac054542afb9f547bd86ab611":
        raise RuntimeError("unexpected Tree-sitter parser.c")
    for hunk in (HERE/"recovery.patch").read_bytes().split(b"\n@@ ")[1:]:
        lines = hunk.splitlines()[1:]
        old = b"\n".join(line[1:] for line in lines if not line.startswith(b"+"))
        new = b"\n".join(line[1:] for line in lines if not line.startswith(b"-"))
        source = source.replace(old + b"\n", new + b"\n", 1)
    if hashlib.sha256(source).hexdigest() != "de58ec70809090d59fd7ecb2159337e96fd456b9cf215601a57c2a4e9291236e":
        raise RuntimeError("unexpected Tree-sitter recovery backport")
    parser.write_bytes(source)


def prefilter_states(query):
    # Both AnalysisSubgraph initializers zero all unspecified fields. Populate
    # the filter after predecessor expansion, before any pattern walks. A clear
    # bit rules out every node with this state. Collisions still go through the
    # original ordered search and all child, alias and field checks.
    replace(query, "  Array(AnalysisSubgraphNode) nodes;\n} AnalysisSubgraph;",
            "  Array(AnalysisSubgraphNode) nodes;\n"
            "  uint64_t state_bits[16];\n} AnalysisSubgraph;")
    end = '  }\n\n  #ifdef DEBUG_ANALYZE_QUERY\n    printf("\\nSubgraphs:'
    replace(query, end, """    for (unsigned j = 0; j < subgraph->nodes.size; j++) {
      TSStateId state = array_get(&subgraph->nodes, j)->state;
      subgraph->state_bits[(state >> 6) & 15] |= UINT64_C(1) << (state & 63);
    }
""" + end)
    search = "        unsigned node_index;\n        array_search_sorted_with("
    replace(query, search, """        if (!(subgraph->state_bits[(successor.state >> 6) & 15] &
              (UINT64_C(1) << (successor.state & 63)))) continue;
""" + search)

    # Only the parent and non-rooted pattern loops consume the subgraphs.
    # Leave predicate analysis and cleanup in place even when both are empty.
    scan = "  for (TSStateId state = 1; state < (uint16_t)self->language->state_count; state++) {"
    replace(query, scan, scan + "\n"
            "    if (!parent_step_indices.size && !non_rooted_pattern_start_steps.size) break;")

    # Within one state these terminal actions never read the input symbol.
    # Reductions already record just the first node per state, and shifts
    # suppress duplicate predecessors. Nonterminals still need their aliases.
    actions = """    while (ts_lookahead_iterator__next(&lookahead_iterator)) {
      if (lookahead_iterator.action_count) {"""
    replace(query, actions, "    const TSParseAction *prev = NULL;\n" + actions + """
        if (prev == lookahead_iterator.actions) continue;
        prev = lookahead_iterator.actions;""")

    # In language.h small-state symbols in one group share the same actions.
    # Only skip rejected non-shifts. The next iterator call pre-increments
    # data before checking group_end, so leave it on the last group member.
    shift = """          if (action->type == TSParseActionTypeShift) {
            if (!action->shift.extra) {
              successor.state = action->shift.state;
              successor.child_index++;
            }
          } else {
"""
    reject = """            continue;
          }
        } else if (lookahead_iterator.next_state != 0) {"""
    replace(query, shift + reject, shift +
            "            if (lookahead_iterator.is_small_state) lookahead_iterator.data = lookahead_iterator.group_end - 1;\n"
            + reject)


def assemble(source):
    # Preserve the upstream module layout (including private submodules).
    # Only the separate staticlib crate sees the CLI's boundary adapters.
    upstream = source / "upstream"
    src = source / "src"
    language = src / "language"
    for path in HERE.glob("*.rs"):
        if path.stem in ("build", "metadata"):
            folder = source
        elif path.stem in ("coordinator", "heuristic", "loader", "query_loader"):
            folder = language
        elif path.stem in ("content", "discovery", "ranges"):
            folder = language / "injection"
        else:
            folder = src
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, folder / path.name)
    original = upstream / "src"
    for path in original.rglob("*.rs"):
        dest = src / path.relative_to(original)
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(path)

    # include! resolves the coordinator's nested mod next to the included file.
    core = language / "core"
    core.mkdir()
    (core / "coordinator.rs").symlink_to(original / "language/coordinator.rs")
    (core / "install_reload.rs").symlink_to(original / "language/coordinator/install_reload.rs")

    # Reuse the locked graph and package version, with no bins or benches.
    manifest = (upstream/"Cargo.toml").read_text()
    deps = manifest[manifest.index("[dependencies]"):manifest.index("[[bench]]")]
    (source/"Cargo.toml").write_text(
        manifest[:manifest.index("default-run")].replace('name = "kakehashi"', 'name = "biro-tokens"')
        + '[lib]\ncrate-type = ["staticlib"]\nname = "biro_tokens"\npath = "src/native.rs"\n'
        + '[build-dependencies]\ndashmap = "6"\nfancy-regex = "=0.16.2"\n'
        + 'syntect = { version = "5", default-features = false, features = ["dump-create", "regex-fancy", "parsing"] }\n'
        + 'two-face = { version = "0.5", default-features = false, features = ["syntect-default-fancy"] }\n'
        + '[patch.crates-io]\ntree-sitter = { path = "../tree-sitter" }\n'
        + deps.replace("[dependencies]\n", '[dependencies]\nfancy-regex = "=0.16.2"\nlibc = "0.2"\n' + VIEW_DEPS))
    lock = source/"Cargo.lock"
    shutil.copyfile(upstream/"Cargo.lock", lock)
    replace(lock, 'name = "kakehashi"', 'name = "biro-tokens"')
    replace(lock, ' "env_logger",\n "filetime",', ' "env_logger",\n "fancy-regex",\n "filetime",')
    replace(lock, ' "insta",\n "libloading",', ' "insta",\n "libc",\n "libloading",')
    replace(lock, ' "ulid",\n "ureq",', ' "ulid",\n "unicode-segmentation",\n "ureq",')
    with lock.open("a") as f:
        f.write(VIEW_LOCK)

    replace(source/"Cargo.lock", 'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
            f'checksum = "{DIGEST}"\n', "")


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
        tar.extractall(source/"upstream", filter="data")
    archive.unlink()
    home = Path(os.environ.get("CARGO_HOME", Path.home()/".cargo"))
    host = subprocess.check_output(["rustc", "-vV"], text=True).split("host: ")[1].splitlines()[0]
    subprocess.run(["cargo", "fetch", "--locked", "--target", host], cwd=source/"upstream", check=True)
    crate = next(f for f in (home / "registry/cache").glob(f"*/{CRATE}.crate")
                 if hashlib.sha256(f.read_bytes()).hexdigest() == DIGEST)
    with tarfile.open(crate) as tar:
        tar.extractall(stage, filter="data")
    (stage / CRATE).rename(tree)
    assemble(source)
    backport_recovery(tree/"src/parser.c")
    # A short regex can expand into a large automaton. Check actual compiled
    # text predicates, including negated and any-match variants.
    replace(tree/"binding_rust/lib.rs", "impl Query {", """impl Query {
    #[doc(hidden)]
    pub fn biro_has_regex(&self) -> bool {
        self.text_predicates.iter().flatten()
            .any(|p| matches!(p, TextPredicateCapture::MatchString(..)))
    }
""")
    glue = hashlib.sha256(DIGEST.encode())
    for filename in ("cache.h", "storage.h", "analysis.h"):
        body = (HERE/filename).read_bytes()
        glue.update(body)
        (tree/"src"/filename).write_bytes(body)
    query = tree / "src/query.c"
    prefilter_states(query)
    glue.update(query.read_bytes())
    replace(query, "TSQuery *ts_query_new(", f'#define BIRO_FORMAT "{glue.hexdigest()}"\n'
            '#include "cache.h"\n\nTSQuery *ts_query_new(')
    replace(query, "if (!ts_query__analyze_patterns(self, error_offset))",
            "if (!biro_analyze(self, error_offset, source, source_len))")
    if sys.platform == "linux":
        replace(tree/"binding_rust/build.rs", '    let mut config = cc::Build::new();',
                '    let mut config = cc::Build::new();\n'
                '    config.define("_GNU_SOURCE", None);\n'
                '    config.define("OPENSSL_SUPPRESS_DEPRECATED", None);\n'
                # Use the static OpenSSL archive from this C toolchain.
                # The final linker will pull only the required SHA objects.
                """    let archive = config.get_compiler().to_command()
        .arg("-print-file-name=libcrypto.a").output().ok()
        .filter(|out| out.status.success())
        .and_then(|out| String::from_utf8(out.stdout).ok())
        .map(|name| PathBuf::from(name.trim()))
        .filter(|path| path.is_absolute() && path.is_file())
        .expect("Linux requires static OpenSSL libcrypto.a. Install libssl-dev on Debian/Ubuntu or openssl-static on Fedora and check cc -print-file-name=libcrypto.a");
    println!("cargo:rustc-link-search=native={}", archive.parent().unwrap().display());
    println!("cargo:rustc-link-lib=static=crypto");""")


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin"):
        sys.exit("cache build currently supports Linux and macOS")
    WORK.mkdir(parents=True, exist_ok=True)
    target = Path(os.environ.get("CARGO_TARGET_DIR", WORK/"target")).resolve()
    with tempfile.TemporaryDirectory(dir=WORK) as temp:
        stage = Path(temp)
        if sys.argv[1:] == ["--test"]:
            test_view(stage)
            sys.exit(0)
        prepare(stage)
        build = subprocess.run(["cargo", "build", "--locked", "--release", "--lib",
                                "--message-format=json-render-diagnostics", "--target-dir", target],
                               check=True, cwd=stage/"server", stdout=subprocess.PIPE, text=True)
        # Cargo configuration may select a target-specific output directory.
        messages = (json.loads(line) for line in build.stdout.splitlines())
        artifact, = (m["filenames"][0] for m in messages if m["reason"] == "compiler-artifact"
                     and m["target"]["name"] == "biro_tokens" and "staticlib" in m["target"]["kind"])
        output = stage/"libbiro_tokens.a"
        shutil.copy2(artifact, output)
        output.replace(WORK/"libbiro_tokens.a")
