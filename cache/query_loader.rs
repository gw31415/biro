// The upstream merge engine opens files by name. Give it only private copies
// of inputs already checked on their open descriptors. Leave its common
// single-file case in memory.
mod upstream {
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
use std::collections::HashSet;
use std::fs;
use std::io::{self, ErrorKind};
use std::os::unix::fs::{MetadataExt, PermissionsExt};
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
                None => Core::resolve_query(&inputs.bases, name, file),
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
    directory: Option<tempfile::TempDir>,
    bases: Vec<PathBuf>,
    seen: HashSet<String>,
    candidates: usize,
}

// The merge engine reopens by name. An untrusted TMPDIR owner could
// substitute a symlink even if the snapshot itself is mode 0700.
fn snapshot_dir() -> io::Result<tempfile::TempDir> {
    let base = if cfg!(target_os = "macos") {
        "/private/tmp"
    } else {
        "/tmp"
    };
    let meta = fs::symlink_metadata(base)?;
    if !meta.is_dir() || meta.uid() != 0 || meta.mode() & libc::S_ISVTX as u32 == 0 {
        return Err(ErrorKind::PermissionDenied.into());
    }
    tempfile::Builder::new()
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(base)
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
                let directory = match &mut self.directory {
                    Some(dir) => dir,
                    slot @ None => slot.insert(snapshot_dir()?),
                };
                self.bases.push(directory.path().join(index.to_string()));
            }
            let dest = upstream::destination(&self.bases[index], name, file);
            fs::create_dir_all(dest.parent().unwrap())?;
            fs::write(dest, text)?;
        }
        for parent in parents {
            self.collect(paths, &parent, file, depth + 1)?;
        }
        Ok(None)
    }
}
