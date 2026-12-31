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
const COLOR: u64 = 1 << 16;
const EXPLICIT: u64 = 1 << 17;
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

// Use only the platform data directory or the user's absolute override.
// No settings discovery, environment expansion, installer, or server bridge.
fn data_directory() -> Option<String> {
    let dir = match std::env::var_os("KAKEHASHI_DATA_DIR") {
        Some(path) => std::path::PathBuf::from(path),
        None => install::default_data_dir()?,
    };
    if !dir.is_absolute() {
        return None;
    }
    dir.into_os_string().into_string().ok()
}

fn virtual_uri(name: &str) -> Result<url::Url> {
    let mut uri = url::Url::parse("file:///virtual").map_err(|_| ())?;
    uri.path_segments_mut().map_err(|_| ())?.push(name);
    Ok(uri)
}

struct Engine {
    pool: DocumentParserPool,
    languages: Arc<LanguageCoordinator>,
    sides: HashMap<usize, url::Url>,
    tokens_left: usize,
}

impl Engine {
    fn new(dir: String) -> Result<Self> {
        let settings = config::WorkspaceSettings {
            auto_install: false,
            search_paths: vec![dir],
            ..Default::default()
        };
        let languages = Arc::new(LanguageCoordinator::new());
        check_events(&languages.load_settings(&settings).events)?;
        Ok(Self {
            pool: languages.create_document_parser_pool(),
            languages,
            sides: HashMap::new(),
            tokens_left: MAX_INPUT,
        })
    }

    fn candidate(&mut self, key: usize, name: &str, text: &str) -> Result<Option<String>> {
        if !self.sides.contains_key(&key) {
            self.sides.try_reserve(1).map_err(|_| ())?;
            self.sides.insert(key, virtual_uri(name)?);
        }
        Ok(self
            .languages
            .candidate_language_for_document(self.sides[&key].path(), text))
    }

    fn analyze(
        &mut self,
        id: String,
        source: &str,
        palette: &Palette,
        cancel: &cancel::CancelToken,
    ) -> Result<Vec<Span>> {
        if cancel.is_cancelled() {
            return Err(());
        }
        // A single coordinator caches both hits and misses. Don't fall through
        // to a different grammar left loaded by a previously visited hunk.
        let load = self.languages.ensure_language_loaded(&id);
        check_events(&load.events)?;
        if self.exceeded() || cancel.is_cancelled() {
            return Err(());
        }
        // Missing parsers and queries are normal. Failed dynamic linking or
        // a wholly unusable installed query is an error. Retain partial queries.
        let Some(query) = load
            .success
            .then(|| self.languages.highlight_query(&id))
            .flatten()
        else {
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
        if self.exceeded() || cancel.is_cancelled() {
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

    fn exceeded(&self) -> bool {
        self.languages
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

fn columns(requested: u16) -> Result<usize> {
    let width = match requested {
        0..=4096 => requested,
        u16::MAX => {
            // SAFETY: TIOCGWINSZ writes a winsize to the supplied pointer.
            let mut size: libc::winsize = unsafe { std::mem::zeroed() };
            unsafe {
                if libc::isatty(1) == 1 && libc::ioctl(1, libc::TIOCGWINSZ, &mut size) == 0 {
                    size.ws_col.min(4096)
                } else {
                    0
                }
            }
        }
        _ => return Err(()),
    };
    Ok(if width < 20 { 0 } else { width as usize })
}

fn plan(
    lang: &str,
    name: &str,
    text: &str,
    mode: u64,
    cancel: &cancel::CancelToken,
) -> Result<Vec<[u32; 3]>> {
    let requested = mode as u16;
    let width = columns(requested)?;
    let color = mode & COLOR != 0;
    let explicit = mode & EXPLICIT != 0;
    if mode >> 18 != 0 || (requested != 0 && explicit && lang != "diff") {
        return Err(());
    }
    if (!color && width == 0) || text.is_empty() {
        return Ok(Vec::new());
    }
    if text.lines().take(MAX_LINES + 1).count() > MAX_LINES {
        return Err(());
    }
    if !color {
        return view::diff(
            text,
            width,
            false,
            [0; 2],
            |_, _, _| Err(()),
            || cancel.is_cancelled(),
        );
    }
    let palette = Palette::load();
    let mut engine = data_directory().map(Engine::new).transpose()?;
    if requested == 0 {
        let engine = engine.as_mut().ok_or(())?;
        let id = if explicit {
            if lang == "plaintext" {
                return Ok(Vec::new());
            }
            lang.to_owned()
        } else {
            let Some(id) = engine.candidate(usize::MAX, name, text)? else {
                return Ok(Vec::new());
            };
            id
        };
        if id != "diff" {
            let spans = engine.analyze(id, text, &palette, cancel)?;
            return view::ordinary(text, &spans);
        }
    }
    view::diff(
        text,
        width,
        true,
        palette.signs,
        |key, name, fragment| {
            let Some(engine) = &mut engine else {
                return Ok(Vec::new());
            };
            if fragment.is_empty() || name.is_empty() {
                return Ok(Vec::new());
            }
            let Some(id) = engine.candidate(key, name, fragment)? else {
                return Ok(Vec::new());
            };
            engine.analyze(id, fragment, &palette, cancel)
        },
        || cancel.is_cancelled(),
    )
}

/// A display plan of (source start, byte length, style) triples. The three
/// highest start values stand for spaces, LF, and '|', respectively. Returns
/// words written, zero for plain input, or -1 for a failed document.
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
        if cancel.is_cancelled() || records.len() > MAX_INPUT {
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
