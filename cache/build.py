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
    # The default palette indexes this legend directly. Review its mapping when upgrading.
    legend = source / "src/analysis/semantic/legend.rs"
    if hashlib.sha256(legend.read_bytes()).hexdigest() != "0a578a028b8077839b8e0c324e9006edf5c3556aa33df3dac7a8e1e28669f84a":
        raise RuntimeError("review semantic token legend before updating kakehashi")
    home = Path(os.environ.get("CARGO_HOME", Path.home()/".cargo"))
    host = subprocess.check_output(["rustc", "-vV"], text=True).split("host: ")[1].splitlines()[0]
    subprocess.run(["cargo", "fetch", "--locked", "--target", host], cwd=source, check=True)
    crate = next(f for f in (home / "registry/cache").glob(f"*/{CRATE}.crate")
                 if hashlib.sha256(f.read_bytes()).hexdigest() == DIGEST)
    with tarfile.open(crate) as tar:
        tar.extractall(stage, filter="data")
    (stage / CRATE).rename(tree)
    for name in ("native.rs", "preferences.rs", "filter.rs", "palette.rs", "view.rs", "pair.rs", "patch.rs"):
        shutil.copyfile(HERE/name, source/"src"/name)
    # Compile only detection metadata into the CLI and prefilter impossible
    # first-line matches. Preserve kakehashi's syntax priority and real regexes.
    with (source/"build.rs").open("a") as f:
        f.write((HERE/"metadata.rs").read_text())
    replace(source/"build.rs", "fn main() {", 'fn main() {\n'
            '    metadata(&PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("syntax.bin"));')
    # Reuse the engine's checkpoints without a watchdog thread. A native
    # grammar or blocking filesystem call can still overrun this deadline.
    cancel = source/"src/cancel.rs"
    replace(cancel, "pub(crate) struct CancelToken {",
            "pub(crate) struct CancelToken {\n    pub deadline: std::time::Instant,")
    replace(cancel, "inner: tokio_util::sync::CancellationToken::new(),",
            "deadline: std::time::Instant::now() + crate::BUDGET,\n"
            "            inner: tokio_util::sync::CancellationToken::new(),")
    replace(cancel, "self.inner.is_cancelled()",
            "self.inner.is_cancelled() || std::time::Instant::now() >= self.deadline")
    # A one-shot CLI pays Rayon startup on every invocation. Keep small
    # injections serial unless many regions or long lines justify the pool.
    replace(source/"src/analysis/semantic/parallel.rs",
            "miss_indices.len() >= PARALLEL_THRESHOLD {",
            "miss_indices.len() >= PARALLEL_THRESHOLD"
            " && (host_text.len() >= 2048 || miss_indices.len() >= 64) {")
    heuristic = source/"src/language/heuristic.rs"
    replace(heuristic, "use syntect::parsing::{Regex, SyntaxSet};",
            "use syntect::parsing::SyntaxSet;\nuse crate::filter::Regex;")
    scan = "    for pattern in first_line_patterns(first_line) {"
    replace(heuristic, scan, "    let line = &crate::filter::Line::new(line);\n" + scan)
    replace(heuristic, "LazyLock::new(two_face::syntax::extra_newlines)",
            'LazyLock::new(|| syntect::dumps::from_uncompressed_data('
            'include_bytes!(concat!(env!("OUT_DIR"), "/syntax.bin"))).expect("validated syntax metadata"))')
    # The upstream startup reader uses O_NONBLOCK, fstat and a size cap.
    # Apply the same ownership checks as for the palette to all TOML layers.
    settings = source/"src/lsp/settings.rs"
    replace(settings, "if !metadata.is_file() {", "if !crate::preferences::trusted(&metadata) {")
    replace(settings, "options.custom_flags(nix::libc::O_NONBLOCK);",
            "options.custom_flags(libc::O_NONBLOCK | libc::O_NOCTTY);")
    queries = source/"src/language/query_loader.rs"
    for arg in ("path", "&normalized_path"):
        replace(queries, f"fs::read_to_string({arg})", f"crate::preferences::read_query({arg})")
    loader = source/"src/language/loader.rs"
    # Both upstream caches require the canonical path. Resolve it once.
    replace(loader, "let library = immortal_library(&normalized_path)?;",
            "let library = immortal_library(&cache_key.1)?;")
    replace(loader, "let key = resolved_library_path(normalized_path);",
            "let key = normalized_path.to_path_buf();")
    replace(loader, "let normalized_path = path.clean();",
            """if !path.is_absolute() || !path.is_file() {
            return Err(ParserLoadError::CacheError("not a regular parser file".into()));
        }
        let normalized_path = path.clean();""")
    # Each document gets a fresh coordinator. Keep the upstream base map, query
    # merging and parser loading, but defer configured loads until requested.
    # Count parser attempts from both paths against the same budget.
    coordinator = source/"src/language/coordinator.rs"
    # Share only kakehashi's exact (grammar, resolved query text) memo.
    for declaration in ("type CompiledQueries = HashMap<",
                        "compiled_queries: Arc<Mutex<CompiledQueries>>,"):
        replace(coordinator, declaration, "pub(crate) " + declaration)
    replace(coordinator, "    language_registry: LanguageRegistry,",
            "    pub(crate) loads: std::sync::atomic::AtomicUsize,\n"
            "    configured: HashMap<String, LanguageSettings>,\n"
            "    language_registry: LanguageRegistry,")
    replace(coordinator, "            language_registry: LanguageRegistry::new(),",
            "            loads: Default::default(),\n"
            "            configured: Default::default(),\n"
            "            language_registry: LanguageRegistry::new(),")
    marker = "    /// Ensure a language parser is loaded, attempting dynamic load if needed."
    replace(coordinator, marker, """    pub(crate) fn configure_once(&mut self, settings: WorkspaceSettings) {
        self.config_store.update_from_settings(&settings);
        self.build_base_map(&settings.languages);
        self.configured = settings.languages;
    }

""" + marker)
    # Candidate-only LSP detection normally collapses aliases before loading.
    # Preserve derived parser/query overrides for files and projected sides.
    body = coordinator.read_text()
    start = body.index("    pub(crate) fn candidate_language_for_document(")
    end = body.index("    /// Possible document grammars", start)
    detect = body[start:end]
    replace(coordinator, detect, detect.replace("self.resolve_base(", "self.document_base(") + """
    pub(crate) fn raw_extension(&self, path: &str, id: &str) -> bool {
        Path::new(path).extension().and_then(|e| e.to_str()) == Some(id)
            && !self.configured.contains_key(id)
            && super::heuristic::detect_from_token(id).is_none()
    }

    fn document_base(&self, id: &str) -> Option<String> {
        if self.configured.get(id).is_some_and(|c| c.queries.is_some() || c.parser.is_some()) {
            return Some(id.to_owned());
        }
        self.grammar_base(id)
    }

    // Match load_derived_language_inner: a self-referencing, parserless
    // base supplies settings only. Its children use their own grammars.
    fn grammar_base(&self, id: &str) -> Option<String> {
        self.resolve_base(id).filter(|base| {
            self.configured.get(base).is_none_or(|c| should_eager_load_language(base, c))
        })
    }

    pub(crate) fn derives_from_diff(&self, id: &str) -> bool {
        let mut base = self.grammar_base(id);
        for _ in 0..crate::MAX_LOADS {
            let Some(name) = base else { return false; };
            if name == "diff" {
                return true;
            }
            base = self.grammar_base(&name);
        }
        false
    }

""")
    marker = "        if search_paths.is_empty() {"
    replace(coordinator, marker, """        if let Some(config) = self.configured.get(language_id)
            && should_eager_load_language(language_id, config)
        {
            return if config.base.is_some() {
                self.load_derived_language(language_id, config, &self.configured,
                    &search_paths, &mut HashSet::new())
            } else {
                self.load_single_language(language_id, config, &search_paths)
            };
        }
""" + marker)
    marker = "        visited.insert(lang_name.to_string());"
    replace(queries, marker, """        if visited.len() >= crate::MAX_LOADS {
            crate::preferences::fail();
            return Err(QueryLoadError::NotFound);
        }
""" + marker)
    marker = "        let inserted = visiting.insert(derived_name.to_string());"
    replace(coordinator, marker, """        if self.loads.fetch_add(1, std::sync::atomic::Ordering::Relaxed) >= crate::MAX_LOADS {
            return LanguageLoadResult::default();
        }
""" + marker)
    # The coordinator records configured failures as misses, potentially
    # discarding their events. Remember an actual broken library separately.
    marker = "                    if !matches!(lib_path.try_exists(), Ok(false)) {"
    replace(coordinator, marker, marker + "\n                        crate::preferences::fail();")
    marker = "        let library_path =\n            QueryLoader::resolve_library_path"
    replace(coordinator, marker, """        if self.loads.fetch_add(1, std::sync::atomic::Ordering::Relaxed) >= crate::MAX_LOADS {
            return Err(LanguageLoadResult::default());
        }
""" + marker)

    replace(source/"Cargo.toml", "[dependencies]\n",
            '[dependencies]\nfancy-regex = "=0.16.2"\nlibc = "0.2"\n' + VIEW_DEPS)
    lock = source/"Cargo.lock"
    replace(lock, ' "env_logger",\n "filetime",', ' "env_logger",\n "fancy-regex",\n "filetime",')
    replace(lock, ' "insta",\n "libloading",', ' "insta",\n "libc",\n "libloading",')
    replace(lock, ' "ulid",\n "ureq",', ' "ulid",\n "unicode-segmentation",\n "ureq",')
    with lock.open("a") as f:
        f.write(VIEW_LOCK)

    replace(source/"Cargo.toml", "[package]\n", "[package]\nautolib = false\n")
    with (source/"Cargo.toml").open("a") as f:
        f.write('\n[build-dependencies]\nfancy-regex = "=0.16.2"\n'
                'syntect = { version = "5", default-features = false, features = ["dump-create", "regex-fancy", "parsing"] }\n'
                'two-face = { version = "0.5", default-features = false, features = ["syntect-default-fancy"] }\n')
        f.write('\n[lib]\ncrate-type = ["staticlib"]\nname = "biro_tokens"\npath = "src/native.rs"\n')
        f.write('\n[patch.crates-io]\ntree-sitter = { path = "../tree-sitter" }\n')
    replace(source/"Cargo.lock", 'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
            f'checksum = "{DIGEST}"\n', "")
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
