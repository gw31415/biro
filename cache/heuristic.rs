use crate::cancel::{CancelToken, is_cancelled};
use crate::filter;
use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

#[path = "../../upstream/src/language/heuristic.rs"]
mod original;

pub(crate) use original::extract_token_from_path;

include!(concat!(env!("OUT_DIR"), "/detection.rs"));

pub(crate) fn detect_from_token(token: &str) -> Option<String> {
    filter::lookup(TOKENS, token).map(str::to_owned)
}

static LINES: LazyLock<filter::FirstLines<'static>> =
    LazyLock::new(|| filter::FirstLines::new(PATTERNS));

// The primer and the walker can ask about the same region. Keep the
// upstream size bounds on retained identifiers from untrusted input.
static MEMO: LazyLock<Mutex<HashMap<String, Option<&'static str>>>> =
    LazyLock::new(Default::default);

pub(crate) fn detect_from_first_line(content: &str) -> Option<String> {
    detect_from_first_line_cancellable(content, None).flatten()
}

pub(crate) fn detect_from_first_line_cancellable(
    content: &str,
    cancel: Option<&CancelToken>,
) -> Option<Option<String>> {
    let Some(first) = content.lines().next() else {
        return Some(None);
    };
    let cache = first.len() <= 512;
    if cache && let Some(hit) = MEMO.lock().unwrap().get(first) {
        return Some(hit.map(str::to_owned));
    }
    let hit = LINES.scan(first, || is_cancelled(cancel))?;
    if cache {
        let mut memo = MEMO.lock().unwrap();
        if memo.len() >= 4096 {
            memo.clear();
        }
        memo.insert(first.to_owned(), hit);
    }
    Some(hit.map(str::to_owned))
}
