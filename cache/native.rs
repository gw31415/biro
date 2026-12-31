//! One-shot static library built alongside pristine kakehashi sources.
#![allow(dead_code, unused_imports)]
mod analysis {
    pub mod offset_calculator;
}
mod lsp {
    pub mod lsp_impl {
        pub mod kakehashi {
            mod node {
                pub(super) mod injection_stack;
                mod lookup;
            }

            pub(crate) fn walk(
                languages: &crate::LanguageCoordinator,
                id: &str,
                text: &str,
                tree: &tree_sitter::Tree,
                cancel: &crate::cancel::CancelToken,
                visit: &mut dyn FnMut(&str, &tree_sitter::Tree, usize),
            ) {
                // Incomplete walks include missing optional guests. Callers track
                // observable errors separately and retain successful layers.
                node::injection_stack::walk_document_layers(
                    languages,
                    id,
                    text,
                    tree,
                    None,
                    Some(cancel),
                    visit,
                );
            }
        }
    }
}
mod cancel;
mod capture;
mod config;
mod deprecation;
mod document;
mod error;
mod filter;
mod install;
mod language;
mod lookahead;
mod palette;
mod preferences;
mod settings;
mod text;
mod view;

use language::{DocumentParserPool, LanguageCoordinator, LanguageEvent, LanguageLogLevel};
use palette::Palette;
use std::{collections::HashMap, sync::Arc};
use view::Span;

const BUDGET: std::time::Duration = std::time::Duration::from_secs(3);
const MAX_INPUT: usize = 1 << 20;
const MAX_LOADS: usize = 32;
const MAX_LINES: usize = 65536;
type Result<T> = std::result::Result<T, ()>;

fn check_events(events: &[LanguageEvent]) -> Result<()> {
    if events.iter().any(|e| {
        matches!(
            e,
            LanguageEvent::ShowMessage {
                level: LanguageLogLevel::Error,
                ..
            }
        )
    }) {
        return Err(());
    }
    Ok(())
}

fn virtual_uri(name: &str) -> Result<url::Url> {
    let mut uri = url::Url::parse("file:///virtual").map_err(|_| ())?;
    uri.path_segments_mut().map_err(|_| ())?.push(name);
    Ok(uri)
}

struct Candidate {
    id: String,
    inferred: bool,
    load: Option<language::events::LanguageLoadResult>,
}

impl Candidate {
    fn new(id: String) -> Self {
        Self {
            id,
            inferred: false,
            load: None,
        }
    }
}

// Shortlist at most one grammar. Only the parser can confirm the suggestion.
fn content_hint(text: &str) -> Option<&'static str> {
    let prefix = &text[..text.floor_char_boundary(8192)];
    if let Some(body) = prefix.trim_start().strip_prefix('{') {
        return (body.trim_start().starts_with('"') && body.contains(':')).then_some("json");
    }
    let mut table = false;
    for line in prefix.lines().map(str::trim) {
        if line.starts_with('[') && line.contains(']') {
            table = true;
        } else if table && !line.starts_with('#') && line.contains('=') {
            return Some("toml");
        }
    }
    None
}

// Only the CLI thread passes this memo from one document to the next.
// Kakehashi stores weak references keyed by the grammar and complete query
// text. It replays skipped-pattern diagnostics on hits, using the current
// load's query label and multi-file status.
// Files are still resolved, read and charged against each document's limits.
#[derive(Default)]
struct Queries {
    index: Arc<std::sync::Mutex<language::coordinator::CompiledQueries>>,
    live: Vec<Arc<tree_sitter::Query>>,
}

thread_local! {
    static QUERIES: std::cell::Cell<Option<Queries>> = const { std::cell::Cell::new(None) };
}

impl Queries {
    fn retained_bytes(
        source: &String,
        skipped: &Vec<language::query_loader::SkippedPattern>,
    ) -> usize {
        let storage = skipped
            .capacity()
            .saturating_mul(size_of::<language::query_loader::SkippedPattern>());
        let mut bytes = source.capacity().saturating_add(storage);
        for pattern in skipped {
            bytes = bytes.saturating_add(pattern.text.capacity());
            bytes = bytes.saturating_add(pattern.error.capacity());
        }
        bytes
    }

    fn save(mut self) {
        const MAX_QUERIES: usize = 24;
        let Ok(mut index) = self.index.lock() else {
            return;
        };
        // Filter individual entries first. The Rust binding stores a
        // quantifier per pattern/capture pair, and a small regex can expand
        // into a large automaton.
        index.retain(|(_, source), (query, skipped)| {
            if Self::retained_bytes(source, skipped) > 64 * 1024 {
                return false;
            }
            query.upgrade().is_some_and(|q| {
                q.pattern_count() <= 512
                    && q.pattern_count().saturating_mul(q.capture_names().len()) <= 32 * 1024
                    && !q.biro_has_regex()
            })
        });

        // Never let hash iteration order decide which queries survive.
        // On overflow release the previous pins and retry with just the
        // queries still held by this document's coordinator.
        for _ in 0..2 {
            let mut live = Vec::with_capacity(index.len().min(MAX_QUERIES));
            let (mut bytes, mut patterns, mut cells) = (0usize, 0, 0);
            index.retain(|(_, source), (query, skipped)| {
                let Some(q) = query.upgrade() else {
                    return false;
                };
                bytes = bytes.saturating_add(Self::retained_bytes(source, skipped));
                patterns += q.pattern_count();
                cells += q.pattern_count() * q.capture_names().len();
                if live.len() < MAX_QUERIES {
                    live.push(q);
                }
                true
            });
            if live.is_empty() {
                return;
            }
            if index.len() <= MAX_QUERIES
                && bytes <= 128 * 1024
                && patterns <= 2048
                && cells <= 64 * 1024
            {
                drop(index);
                self.live = live;
                QUERIES.set(Some(self));
                return;
            }
            self.live.clear();
        }
    }
}

struct Engine {
    pool: DocumentParserPool,
    languages: LanguageCoordinator,
    sides: HashMap<usize, url::Url>,
    captures: capture::Captures,
}

impl Engine {
    fn new(settings: config::WorkspaceSettings, queries: &Queries) -> Self {
        let mut languages = LanguageCoordinator::new();
        languages.configure_once(settings, queries.index.clone());
        Self {
            pool: languages.create_document_parser_pool(),
            languages,
            sides: HashMap::new(),
            captures: capture::Captures::default(),
        }
    }

    fn candidate(
        &mut self,
        key: usize,
        name: &str,
        text: &str,
        cancel: &cancel::CancelToken,
    ) -> Result<Option<Candidate>> {
        if !self.sides.contains_key(&key) {
            self.sides.try_reserve(1).map_err(|_| ())?;
            self.sides.insert(key, virtual_uri(name)?);
        }
        let path = self.sides[&key].path();
        if let Some(id) = self.languages.candidate_language_for_document(path, text) {
            // Unknown extensions double as custom parser IDs. Keep the first
            // load's diagnostics: cached lookups only return the verdict.
            if cancel.is_cancelled() {
                return Err(());
            }
            let load = self.languages.ensure_language_loaded(&id);
            if load.success || !self.languages.raw_extension(path, &id) {
                return Ok(Some(Candidate {
                    id,
                    inferred: false,
                    load: Some(load),
                }));
            }
            check_events(&load.events)?;
            if preferences::failed()
                || cancel.is_cancelled()
                || load.events.iter().any(|event| {
                    matches!(
                        event,
                        LanguageEvent::Log {
                            level: LanguageLogLevel::Error,
                            ..
                        }
                    )
                })
            {
                return Err(());
            }
            // Resume first-line detection before dispatching a possible diff.
            if let Some(first) = self.languages.candidate_language_for_document("", text) {
                return Ok((first != id).then(|| Candidate::new(first)));
            }
        }
        Ok(content_hint(text).map(|id| Candidate {
            id: id.to_owned(),
            inferred: true,
            load: None,
        }))
    }

    fn analyze(
        &mut self,
        Candidate { id, inferred, load }: Candidate,
        source: &str,
        outer_diff: bool,
        palette: &Palette,
        cancel: &cancel::CancelToken,
    ) -> Result<Vec<Span>> {
        if cancel.is_cancelled() {
            return Err(());
        }
        // A single coordinator caches both hits and misses. Don't fall through
        // to a different grammar left loaded by a previously visited hunk.
        let load = load.unwrap_or_else(|| self.languages.ensure_language_loaded(&id));
        check_events(&load.events)?;
        if preferences::failed() || cancel.is_cancelled() {
            return Err(());
        }
        if !load.success
            || ((outer_diff || self.languages.highlight_query(&id).is_none())
                && self.languages.injection_query(&id).is_none())
        {
            return Ok(Vec::new());
        }
        let mut parser = self.pool.acquire(&id).ok_or(())?;
        let tree =
            language::injection::parse_with_deadline(&mut parser, source, None, cancel.deadline)
                .ok_or(())?;
        self.pool.release(id.clone(), parser);
        if inferred {
            let root = tree.root_node();
            if root.has_error() || (id == "json" && root.named_child_count() != 1) {
                return Ok(Vec::new());
            }
        }
        self.captures.paint(
            &self.languages,
            &id,
            source,
            &tree,
            outer_diff,
            palette,
            cancel,
        )
    }
}

fn stdout_is_pipe() -> bool {
    let mut stat = std::mem::MaybeUninit::<libc::stat>::uninit();
    // SAFETY: fstat initializes the supplied storage on success.
    unsafe {
        libc::fstat(libc::STDOUT_FILENO, stat.as_mut_ptr()) == 0
            && stat.assume_init().st_mode & libc::S_IFMT == libc::S_IFIFO
    }
}

fn plan(
    lang: &str,
    name: &str,
    text: &str,
    mode: u64,
    cancel: &cancel::CancelToken,
) -> Result<Vec<[u32; 3]>> {
    if mode > 1 {
        return Err(());
    }
    if text.is_empty() || (mode == 1 && lang == "plaintext") {
        return Ok(Vec::new());
    }
    if text.lines().take(MAX_LINES + 1).count() > MAX_LINES {
        return Err(());
    }
    let palette = Palette::load();
    let queries = QUERIES.take().unwrap_or_default();
    let mut engine = preferences::load().map(|settings| Engine::new(settings, &queries));
    let records = render(lang, name, text, mode, cancel, &palette, &mut engine)?;
    if !cancel.is_cancelled() && !preferences::failed() {
        queries.save();
    }
    Ok(records)
}

fn render(
    lang: &str,
    name: &str,
    text: &str,
    mode: u64,
    cancel: &cancel::CancelToken,
    palette: &Palette,
    engine: &mut Option<Engine>,
) -> Result<Vec<[u32; 3]>> {
    let candidate = if mode == 1 {
        Candidate::new(lang.to_owned())
    } else {
        let Some(candidate) =
            engine
                .as_mut()
                .ok_or(())?
                .candidate(usize::MAX, name, text, cancel)?
        else {
            return Ok(Vec::new());
        };
        candidate
    };
    // Keep the selected language for its own injection queries, even when
    // the grammar underneath it needs patch validation and side projection.
    let patch = candidate.id == "diff"
        || engine
            .as_ref()
            .is_some_and(|e| e.languages.derives_from_diff(&candidate.id));
    if !patch {
        let spans = engine
            .as_mut()
            .ok_or(())?
            .analyze(candidate, text, false, palette, cancel)?;
        return view::ordinary(text, &spans);
    }
    let host = match engine {
        Some(engine) => engine.analyze(candidate, text, true, palette, cancel)?,
        None => Vec::new(),
    };
    view::diff(
        text,
        stdout_is_pipe(),
        palette.signs,
        &host,
        |key, name, fragment| {
            let Some(engine) = engine else {
                return Ok(Vec::new());
            };
            if fragment.is_empty() || name.is_empty() {
                return Ok(Vec::new());
            }
            let Some(id) = engine.candidate(key, name, fragment, cancel)? else {
                return Ok(Vec::new());
            };
            engine.analyze(id, fragment, false, palette, cancel)
        },
        || cancel.is_cancelled(),
    )
}

/// Sorted, disjoint (source start, byte length, style) triples.
/// Zero-length records carry pipe layout events in the style word.
/// Returns words written, zero for plain input, or -1 for a failed document.
///
/// # Safety
/// Inputs must be readable and immutable for this synchronous call. Output
/// must be disjoint, aligned and writable for capacity_words u32s. This CLI
/// owns the process during the call (including its temporary panic hook).
#[unsafe(no_mangle)]
pub unsafe extern "C" fn biro_tokens(
    lang: *const u8,
    llen: u64,
    name: *const u8,
    nlen: u64,
    source: *const u8,
    slen: u64,
    out: *mut u32,
    capacity_words: u64,
    mode: u64,
) -> i64 {
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(|_| {}));
    let result = std::panic::catch_unwind(|| -> Result<i64> {
        let _document = preferences::begin();
        let cancel = cancel::CancelToken::begin();
        let string = |ptr: *const u8, len: u64| {
            if ptr.is_null() || len > MAX_INPUT as u64 {
                return Err(());
            }
            // SAFETY: lengths are bounded and caller supplies valid input ranges.
            let bytes = unsafe { std::slice::from_raw_parts(ptr, len as usize) };
            std::str::from_utf8(bytes).map_err(|_| ())
        };
        let lang = string(lang, llen)?;
        let name = string(name, nlen)?;
        let source = string(source, slen)?;
        if matches!(lang, "" | "." | "..")
            || lang.contains(['/', '\\'])
            || lang.chars().any(char::is_control)
            || matches!(name, "" | "." | "..")
            || name.contains(['/', '\0'])
        {
            return Err(());
        }
        let records = plan(lang, name, source, mode, &cancel)?;
        if cancel.is_cancelled() || records.len() > source.len() + view::event_limit(source) {
            return Err(());
        }
        if records.is_empty() {
            return Ok(0);
        }
        let words = records.len() * 3;
        if words as u64 > capacity_words || out.is_null() || !out.is_aligned() {
            return Err(());
        }
        // SAFETY: the capacity check covers all triples and arrays are contiguous.
        unsafe { std::ptr::copy_nonoverlapping(records.as_ptr().cast::<u32>(), out, words) };
        Ok(words as i64)
    });
    std::panic::set_hook(previous);
    result.ok().and_then(Result::ok).unwrap_or(-1)
}
