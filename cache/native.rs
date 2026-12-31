// Built as src/native.rs in kakehashi 1.1.0. Use its private modules directly so
// a one-document invocation needs no server, request dispatch or async runtime.
#![allow(dead_code, unused_imports)]
mod analysis;
mod cancel;
// The CLI is synchronous. Run the engine's single work unit inline, so
// worker panics reach the FFI boundary and no executor threads are started.
// Upstream still parallelizes sufficiently large injection batches via Rayon.
mod compute_pool {
    pub struct ComputePool;
    impl ComputePool {
        pub fn thread_count(&self) -> usize {
            1
        }
        pub async fn run<T>(
            &self,
            _: Option<crate::cancel::CancelToken>,
            work: impl FnOnce() -> T,
        ) -> Option<T> {
            Some(work())
        }
    }
}
mod config;
mod deprecation;
mod document;
mod error;
mod filter;
mod install;
mod language;
mod palette;
mod preferences;
#[path = "lsp/settings.rs"]
mod settings;
mod text;
mod view;

use language::{DocumentParserPool, LanguageCoordinator, LanguageEvent, LanguageLogLevel};
use palette::Palette;
use std::{collections::HashMap, sync::Arc};
use tower_lsp_server::ls_types::{SemanticToken, SemanticTokensResult};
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
// text. Retain only fully compiled queries so partial loads are diagnosed anew.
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
    fn save(mut self) {
        const MAX_QUERIES: usize = 24;
        let Ok(mut index) = self.index.lock() else {
            return;
        };
        // Filter individual entries first. The Rust binding stores a
        // quantifier per pattern/capture pair, and a small regex can expand
        // into a large automaton.
        index.retain(|(_, source), (query, skipped)| {
            if source.capacity() > 64 * 1024 || !skipped.is_empty() {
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
            let (mut bytes, mut patterns, mut cells) = (0, 0, 0);
            index.retain(|(_, source), (query, _)| {
                let Some(q) = query.upgrade() else {
                    return false;
                };
                bytes += source.capacity();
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
    languages: Arc<LanguageCoordinator>,
    sides: HashMap<usize, url::Url>,
    tokens_left: usize,
}

impl Engine {
    fn new(settings: config::WorkspaceSettings, queries: &Queries) -> Self {
        let mut languages = LanguageCoordinator::new();
        languages.compiled_queries = queries.index.clone();
        languages.configure_once(settings);
        Self {
            pool: languages.create_document_parser_pool(),
            languages: Arc::new(languages),
            sides: HashMap::new(),
            tokens_left: MAX_INPUT,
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
            if self.failed()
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
        if self.failed() || cancel.is_cancelled() {
            return Err(());
        }
        // Missing parsers and queries are normal. Failed dynamic linking or
        // a wholly unusable installed query is an error. Retain partial queries.
        // The outer diff already has its own marker styles. Run only its injection
        // queries. An injection-only host also works without highlights.scm.
        let highlight = self.languages.highlight_query(&id).filter(|_| !outer_diff);
        let query = if let Some(query) = highlight {
            query
        } else if load.success && self.languages.injection_query(&id).is_some() {
            let language = self
                .languages
                .language_registry_for_parallel()
                .get(&id)
                .ok_or(())?;
            Arc::new(tree_sitter::Query::new(&language, "").map_err(|_| ())?)
        } else {
            if outer_diff {
                return Ok(Vec::new());
            }
            for event in &load.events {
                if let LanguageEvent::Log { level, .. } = event {
                    match level {
                        LanguageLogLevel::Error => return Err(()),
                        LanguageLogLevel::Warning if load.success => return Err(()),
                        _ => {}
                    }
                }
            }
            return Ok(Vec::new());
        };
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
        let result = futures::FutureExt::now_or_never(analysis::handle_semantic_tokens_full(
            &compute_pool::ComputePool,
            source.into(),
            tree,
            query,
            Some(id),
            Some(self.languages.capture_mappings()),
            self.languages.clone(),
            false,
            None,
            Some(cancel.clone()),
        ))
        .ok_or(())?;
        if self.failed() || cancel.is_cancelled() {
            return Err(());
        }
        // The engine also returns None for a valid empty token stream.
        let Some(result) = result else {
            return Ok(Vec::new());
        };
        let SemanticTokensResult::Tokens(tokens) = result else {
            return Err(());
        };
        self.tokens_left = self.tokens_left.checked_sub(tokens.data.len()).ok_or(())?;
        decode(source, &tokens.data, palette)
    }

    fn failed(&self) -> bool {
        preferences::failed()
            || self
                .languages
                .loads
                .load(std::sync::atomic::Ordering::Relaxed)
                > MAX_LOADS
    }
}

fn advance(text: &str, mut at: usize, mut units: u32) -> Result<usize> {
    for c in text[at..].chars() {
        if units == 0 {
            break;
        }
        if matches!(c, '\r' | '\n') {
            return Err(());
        }
        units = units.checked_sub(c.len_utf16() as u32).ok_or(())?;
        at += c.len_utf8();
    }
    (units == 0).then_some(at).ok_or(())
}

// Decode monotonically, validating even unstyled tokens. Deltas on the same
// line are relative to the previous start, but our cursor is already at its end.
fn decode(text: &str, tokens: &[SemanticToken], palette: &Palette) -> Result<Vec<Span>> {
    if tokens.len() > text.len() {
        return Err(());
    }
    let mut spans = Vec::new();
    spans.try_reserve_exact(tokens.len()).map_err(|_| ())?;
    let mut cursor = 0;
    let mut previous = 0;
    for t in tokens {
        if t.length == 0 || t.token_modifiers_bitset >> analysis::LEGEND_MODIFIERS.len() != 0 {
            return Err(());
        }
        let style = *palette.semantic.get(t.token_type as usize).ok_or(())?;
        let gap = if t.delta_line == 0 {
            t.delta_start.checked_sub(previous).ok_or(())?
        } else {
            for _ in 0..t.delta_line {
                cursor += text[cursor..].find('\n').ok_or(())? + 1;
            }
            t.delta_start
        };
        let start = advance(text, cursor, gap)?;
        let end = advance(text, start, t.length)?;
        if style != 0 {
            spans.push(Span { start, end, style });
        }
        previous = t.length;
        cursor = end;
    }
    Ok(spans)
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
        preferences::begin();
        let cancel = cancel::CancelToken::default();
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
