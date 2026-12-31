// Built as src/native.rs in kakehashi 1.1.0. Use its private modules directly so
// a one-document invocation needs no server, request dispatch or async runtime.
#![allow(dead_code, unused_imports)]
mod analysis;
mod cancel;
mod compute_pool;
mod config;
mod deprecation;
mod document;
mod error;
mod install;
mod language;
#[path = "lsp/settings.rs"]
mod settings;
mod text;

use analysis::{LEGEND_MODIFIERS, LEGEND_TYPES, handle_semantic_tokens_full};
use language::{LanguageCoordinator, LanguageEvent, LanguageLogLevel};
use settings::{SettingsEventKind, SettingsSource, StartupFilePolicy};
use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::sync::Arc;
use tower_lsp_server::ls_types::SemanticTokensResult;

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
    config::set_config_file_override(vec![profile]);
    let env = |key: &str| std::env::var(key).ok();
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
    check_events(&languages.load_settings(&settings).events)?;
    Ok(languages)
}

fn tokens(languages: Arc<LanguageCoordinator>, lang: &str, name: &str, text: Arc<str>)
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
    let Some(query) = languages.highlight_query(&id) else { return Ok(None) };
    let mut parser = languages.create_document_parser_pool().acquire(&id).ok_or(())?;
    let tree = parser.parse(text.as_bytes(), None).ok_or(())?;
    // No prior document snapshot. The token engine discovers and processes
    // injections itself on its Rayon pool. The caller waits on a oneshot.
    let result = futures::executor::block_on(handle_semantic_tokens_full(
        &compute_pool::ComputePool::new(), text, tree, query, Some(id),
        Some(languages.capture_mappings()), languages, false, None, None,
    ));
    // The token engine also returns None for a valid, empty token stream.
    Ok(result)
}

fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let profile = PathBuf::from(args.next().ok_or(())?);
    let lang = args.next().ok_or(())?.into_string().map_err(|_| ())?;
    let name = args.next().ok_or(())?.into_string().map_err(|_| ())?;
    if args.next().is_some() || matches!(lang.as_str(), "" | "." | "..")
        || lang.contains(['/', '\\']) || lang.chars().any(char::is_control)
        || matches!(name.as_str(), "" | "." | "..") || name.contains('/') {
        return Err(());
    }
    let mut source = String::new();
    io::stdin().take(MAX_INPUT + 1).read_to_string(&mut source).map_err(|_| ())?;
    if source.len() as u64 > MAX_INPUT { return Err(()); }
    let result = tokens(configure(profile)?, &lang, &name, source.into())?;
    let mut out = io::BufWriter::new(io::stdout().lock());
    serde_json::to_writer(&mut out, &(LEGEND_TYPES, LEGEND_MODIFIERS, result)).map_err(|_| ())?;
    out.flush().map_err(|_| ())
}

fn main() -> std::process::ExitCode {
    // The upstream compute pool catches worker panics and maps them to
    // None, also used for valid empty documents. Fail the isolated process
    // so the parent can distinguish these cases without exposing the text.
    std::panic::set_hook(Box::new(|_| std::process::exit(1)));
    match run() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(()) => std::process::ExitCode::FAILURE,
    }
}
