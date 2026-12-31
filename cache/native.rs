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
        pub fn thread_count(&self) -> usize { 1 }
        pub async fn run<T>(&self, _: Option<crate::cancel::CancelToken>, work: impl FnOnce() -> T)
            -> Option<T> { Some(work()) }
    }
}
mod config;
mod deprecation;
mod document;
mod error;
mod filter;
mod install;
mod language;
#[path = "lsp/settings.rs"]
mod settings;
mod text;

use analysis::handle_semantic_tokens_full;
use language::{LanguageCoordinator, LanguageEvent, LanguageLogLevel};
use settings::{SettingsEventKind, SettingsSource, StartupFilePolicy};
use std::os::unix::ffi::OsStrExt;
use std::path::PathBuf;
use std::sync::Arc;
use tower_lsp_server::ls_types::SemanticTokensResult;

const BUDGET: std::time::Duration = std::time::Duration::from_secs(3);
const MAX_INPUT: u64 = 1 << 20;
type Result<T> = std::result::Result<T, ()>;

fn check_events(events: &[LanguageEvent]) -> Result<()> {
    if events.iter().any(|e| matches!(e, LanguageEvent::ShowMessage {
        level: LanguageLogLevel::Error, ..
    })) {
        return Err(());
    }
    Ok(())
}

fn configure(profile: PathBuf) -> Result<Arc<LanguageCoordinator>> {
    if !profile.is_absolute() || !profile.is_file() {
        return Err(());
    }
    // Upstream's explicit config override is process-global and write-once.
    config::set_config_file_override(vec![profile.clone()]);
    if config::expand::config_file_override() != Some(&[profile][..]) {
        return Err(());
    }
    let env = |key: &str| std::env::var(key).ok();
    // Validate the same fallback that expands the packaged profile. A
    // relative HOME can otherwise make the platform data root cwd-relative.
    let data = config::expand::with_kakehashi_defaults(env)("KAKEHASHI_DATA_DIR").ok_or(())?;
    if !std::path::Path::new(&data).is_absolute() { return Err(()); }
    let files = settings::load_explicit_config(StartupFilePolicy::Strict, None, env).ok_or(())?;
    if files.fatal_error.is_some() {
        return Err(());
    }
    // Never pass None for the file stack: that would enable user/cwd discovery.
    // This executable never builds an installer or an external-server bridge.
    let options = serde_json::json!({"languages":{"_":{"autoInstall":false}}});
    let layers = settings::load_settings(
        None, Some((SettingsSource::InitializationOptions, options)), None, env, Some(files),
    );
    if layers.events.iter().any(|e| e.kind == SettingsEventKind::Error) {
        return Err(());
    }
    let languages = Arc::new(LanguageCoordinator::new());
    let settings = layers.settings.map_err(|_| ())?;
    if settings.search_paths.iter().any(|path| !std::path::Path::new(path).is_absolute()) {
        return Err(());
    }
    check_events(&languages.load_settings(&settings).events)?;
    Ok(languages)
}

fn tokens(languages: Arc<LanguageCoordinator>, lang: &str, name: &str, text: Arc<str>, cancel: cancel::CancelToken)
    -> Result<Option<SemanticTokensResult>>
{
    // Match didOpen's candidate load, then its parser-aware resolution. The
    // virtual path is a hint only. Neither it nor paths in a diff are opened.
    let mut uri = url::Url::parse("file:///virtual").map_err(|_| ())?;
    uri.path_segments_mut().map_err(|_| ())?.push(name);
    let path = uri.path();
    let candidate = if lang == "plaintext" {
        languages.candidate_language_for_document(path, &text)
    } else {
        Some(lang.to_owned())
    };
    let Some(candidate) = candidate else { return Ok(None) };
    let load = languages.ensure_language_loaded(&candidate);
    check_events(&load.events)?;
    // A missing dynamic parser is a warning (unsupported). A parser that
    // exists but cannot be loaded is reported as a log error.
    if !load.success && load.events.iter().any(|event| matches!(event,
        LanguageEvent::Log { level: LanguageLogLevel::Error, .. }
    )) {
        return Err(());
    }
    let Some(id) = languages.detect_language(path, &text, None, Some(lang)) else {
        return Ok(None);
    };
    let Some(query) = languages.highlight_query(&id) else {
        // A missing query is normal and silent. A broken installed query
        // produces a warning. Keep any usable partial recovery above.
        if load.success && load.events.iter().any(|event| matches!(event,
            LanguageEvent::Log { level: LanguageLogLevel::Warning | LanguageLogLevel::Error, .. }
        )) {
            return Err(());
        }
        return Ok(None);
    };
    let mut parser = languages.create_document_parser_pool().acquire(&id).ok_or(())?;
    let tree = language::injection::parse_with_deadline(
        &mut parser, &text, None, cancel.deadline,
    ).ok_or(())?;

    let result = futures::FutureExt::now_or_never(handle_semantic_tokens_full(
        &compute_pool::ComputePool, text, tree, query, Some(id),
        Some(languages.capture_mappings()), languages, false, None, Some(cancel),
    )).ok_or(())?;
    // The token engine also returns None for a valid, empty token stream.
    Ok(result)
}

/// Single-document entry point. Return the number of u32 words written,
/// zero for unsupported or unstyled text, and -1 on failure. Output is a
/// sequence of (line delta, column delta, UTF-16 length, type, modifiers).
///
/// # Safety
/// Input ranges must be readable and immutable for this call. Output must
/// be disjoint, aligned and writable for capacity_words u32s. No pointers
/// are retained. A failed call leaves the output unspecified.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn biro_tokens(
    profile: *const u8, plen: u64, lang: *const u8, llen: u64,
    name: *const u8, nlen: u64, source: *const u8, slen: u64,
    out: *mut u32, capacity_words: u64,
) -> i64 {
    // This CLI owns the process during this single call. The default hook
    // would print panic data (possibly document text) before catch_unwind.
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(|_| {}));
    let result = std::panic::catch_unwind(|| -> Result<i64> {
        let cancel = cancel::CancelToken::default();
        let bytes = |ptr: *const u8, len: u64| {
            if ptr.is_null() || len > MAX_INPUT { return Err(()); }
            // SAFETY: lengths are bounded and caller supplies valid input ranges.
            Ok(unsafe { std::slice::from_raw_parts(ptr, len as usize) })
        };
        let string = |ptr, len| std::str::from_utf8(bytes(ptr, len)?).map_err(|_| ());
        let profile = PathBuf::from(std::ffi::OsStr::from_bytes(bytes(profile, plen)?));
        let lang = string(lang, llen)?;
        let name = string(name, nlen)?;
        let source = string(source, slen)?;
        if matches!(lang, "" | "." | "..") || lang.contains(['/', '\\'])
            || lang.chars().any(char::is_control)
            || matches!(name, "" | "." | "..") || name.contains(['/', '\0']) {
            return Err(());
        }
        let result = tokens(configure(profile)?, lang, name, source.into(), cancel.clone())?;
        if cancel.is_cancelled() { return Err(()); }
        let Some(result) = result else {
            return Ok(0);
        };
        let SemanticTokensResult::Tokens(tokens) = result else { return Err(()) };
        let words = tokens.data.len().checked_mul(5).ok_or(())?;
        if words as u64 > capacity_words || out.is_null() || !out.is_aligned() {
            return Err(());
        }
        for (i, token) in tokens.data.iter().enumerate() {
            let record = [token.delta_line, token.delta_start, token.length,
                          token.token_type, token.token_modifiers_bitset];
            // SAFETY: the bounds check above covers every complete record.
            unsafe { out.add(i * 5).cast::<[u32; 5]>().write(record) };
        }
        Ok(words as i64)
    });
    std::panic::set_hook(previous);
    result.ok().and_then(Result::ok).unwrap_or(-1)
}
