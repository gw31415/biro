mod upstream {
    // include! resolves the pinned loader's use std::fs here alone. Keep
    // its merge logic intact without reopening paths after descriptor checks.
    use super::query_inputs as std;

    include!("../../upstream/src/language/query_loader.rs");

    pub(super) fn candidates<'a>(
        paths: &'a [PathBuf],
        language: &'a str,
    ) -> impl Iterator<Item = PathBuf> + 'a {
        paths.iter().flat_map(move |base| {
            PARSER_EXTENSIONS
                .iter()
                .map(move |ext| QueryLoader::parser_library_path(base, language, ext))
        })
    }

    pub(super) fn files(paths: &[PathBuf], lang: &str, file: &str) -> Vec<PathBuf> {
        QueryLoader::find_query_files(paths, lang, file)
    }

    pub(super) fn destination(base: &Path, lang: &str, file: &str) -> PathBuf {
        QueryLoader::query_file_path(base, lang, file)
    }
}

use super::query_modeline::parse_modeline;
use crate::error::{LspError, LspResult};
use crate::preferences;
use path_clean::PathClean;
use std::collections::{HashMap, HashSet};
use std::io::{self, ErrorKind};
use std::path::{Path, PathBuf};
pub(crate) use upstream::{
    ParseFailure, QueryLoadError, SkippedPattern, format_search_paths, is_single_path_component,
};
use upstream::{QueryLoader as Core, ResolvedQuery, append_file};

pub(crate) struct QueryLoader;

impl QueryLoader {
    pub(crate) fn resolve_library_path(
        library: Option<&str>,
        name: &str,
        paths: &[PathBuf],
    ) -> Option<PathBuf> {
        if !preferences::charge_load() {
            return None;
        }
        let choice = Core::resolve_library_path(library, name, paths);
        // exists() conflates a broken parser with an absent one. Only check
        // candidates actually skipped by the implicit search.
        if library.is_none() && is_single_path_component(name) {
            for path in upstream::candidates(paths, name) {
                if Some(&path) == choice.as_ref() {
                    break;
                }
                // An arbitrary injection token may exceed the filesystem's
                // name limit. No implicit parser can be installed at that path.
                if !matches!(path.symlink_metadata(), Err(e)
                    if e.kind() == ErrorKind::NotFound || e.raw_os_error() == Some(libc::ENAMETOOLONG))
                {
                    preferences::fail();
                    return None;
                }
            }
        }
        choice
    }

    pub(crate) fn parse_query(
        language: &tree_sitter::Language,
        source: &str,
        multi: bool,
    ) -> upstream::ParseResult {
        let parsed = Core::parse_query(language, source, multi);
        if parsed.failure_reason.is_some() {
            preferences::fail();
        }
        parsed
    }

    pub(crate) fn load_content_from_paths<P: AsRef<Path>>(paths: &[P]) -> LspResult<String> {
        let mut combined = String::new();
        for path in paths {
            let content = preferences::read_query(&path.as_ref().clean()).map_err(|e| {
                preferences::fail();
                LspError::query(e.to_string())
            })?;
            append_file(&mut combined, &content);
        }
        Ok(combined)
    }

    pub(crate) fn resolve_query(
        paths: &[PathBuf],
        name: &str,
        file: &str,
    ) -> Result<ResolvedQuery, QueryLoadError> {
        if file == crate::config::settings::QueryKind::Bindings.filename() {
            return Err(QueryLoadError::NotFound);
        }
        if !is_single_path_component(name) || !is_single_path_component(file) {
            return Err(QueryLoadError::RefusedLanguage(name.into()));
        }
        let Some(scope) = query_inputs::Scope::enter() else {
            preferences::fail();
            return Err(LspError::query("Recursive query load".to_owned()).into());
        };
        let mut inputs = Inputs::default();
        let result = inputs
            .collect(paths, name, file, 0)
            .map_err(|e| QueryLoadError::from(LspError::query(e.to_string())))
            .and_then(|single| match single {
                Some(content) => Ok(ResolvedQuery {
                    content,
                    file_count: 1,
                }),
                None if inputs.bases.is_empty() => Err(QueryLoadError::NotFound),
                None => {
                    scope.merge(inputs.snapshot);
                    Core::resolve_query(&inputs.bases, name, file)
                }
            });
        if matches!(result, Err(QueryLoadError::Other(_))) {
            preferences::fail();
        }
        result
    }
}

// Bound both the linear search-path fan-out and the upstream modeline
// parser's pairwise deduplication before it allocates any parent names.
#[derive(Default)]
struct Inputs {
    snapshot: Snapshot,
    bases: Vec<PathBuf>,
    seen: HashSet<String>,
    candidates: usize,
}

type Snapshot = HashMap<PathBuf, Option<String>>;

mod query_inputs {
    pub(super) use std::{collections, fmt, io, path};

    use super::Snapshot;
    use std::cell::RefCell;

    enum Phase {
        Idle,
        Collect,
        Merge(Snapshot),
    }

    thread_local! {
        static PHASE: RefCell<Phase> = const { RefCell::new(Phase::Idle) };
    }

    pub(super) struct Scope(());

    impl Scope {
        pub(super) fn enter() -> Option<Self> {
            PHASE.with_borrow_mut(|phase| {
                if !matches!(phase, Phase::Idle) {
                    return None;
                }
                *phase = Phase::Collect;
                Some(Self(()))
            })
        }

        pub(super) fn merge(&self, snapshot: Snapshot) {
            PHASE.set(Phase::Merge(snapshot));
        }
    }

    impl Drop for Scope {
        fn drop(&mut self) {
            PHASE.set(Phase::Idle);
        }
    }

    pub(super) mod fs {
        use super::{PHASE, Phase};
        use std::io::{self, ErrorKind};
        use std::path::Path;

        pub fn symlink_metadata(path: &Path) -> io::Result<()> {
            PHASE.with_borrow(|phase| match phase {
                Phase::Collect => std::fs::symlink_metadata(path).map(drop),
                Phase::Merge(files) if files.contains_key(path) => Ok(()),
                _ => Err(ErrorKind::NotFound.into()),
            })
        }

        // The pinned resolver deduplicates paths and shared ancestors.
        // Keep presence stable while transferring each checked string once.
        pub fn read_to_string(path: &Path) -> io::Result<String> {
            PHASE.with_borrow_mut(|phase| {
                let Phase::Merge(files) = phase else {
                    return Err(ErrorKind::PermissionDenied.into());
                };
                files
                    .get_mut(path)
                    .and_then(Option::take)
                    .ok_or_else(|| ErrorKind::NotFound.into())
            })
        }
    }
}

// Bound only possible list operands before upstream allocates parent names.
// ASCII \s includes Lua's vertical tab. Leave entry validation, optional
// parents and deduplication to parse_modeline.
fn inheritance_candidates(line: &str) -> usize {
    static LIST: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"(?-u)^;+\s*inherits\s*:?\s*[a-z0-9_,()]+\s*$").unwrap()
    });
    if line.contains("inherits") && LIST.is_match(line) {
        line.split(',').count()
    } else {
        0
    }
}

impl Inputs {
    fn collect(
        &mut self,
        paths: &[PathBuf],
        name: &str,
        file: &str,
        depth: usize,
    ) -> io::Result<Option<String>> {
        if self.seen.contains(name) {
            return Ok(None);
        }
        if depth >= crate::MAX_LOADS
            || self.seen.len() >= 256
            || (self.seen.len() + 1) * paths.len() > 4096
            || !is_single_path_component(name)
        {
            return Err(ErrorKind::InvalidData.into());
        }
        self.seen.insert(name.to_owned());
        let files = upstream::files(paths, name, file);
        let mut parents = Vec::new();
        for (index, path) in files.iter().enumerate() {
            let text = preferences::read_query(path)?;
            for line in text.lines().take_while(|s| s.starts_with(';')) {
                self.candidates += inheritance_candidates(line);
                if self.candidates > 1024 {
                    return Err(ErrorKind::InvalidData.into());
                }
            }
            for parent in parse_modeline(&text).inherits {
                if (depth == 0 || !parent.optional) && parent.name != name {
                    parents.push(parent.name);
                }
            }
            if depth == 0 && files.len() == 1 && parents.is_empty() {
                let mut content = String::with_capacity(text.len() + 1);
                append_file(&mut content, &text);
                return Ok(Some(content));
            }
            if index == self.bases.len() {
                self.bases.push(PathBuf::from(index.to_string()));
            }
            let dest = upstream::destination(&self.bases[index], name, file);
            self.snapshot.insert(dest, Some(text));
        }
        for parent in parents {
            self.collect(paths, &parent, file, depth + 1)?;
        }
        Ok(None)
    }
}
