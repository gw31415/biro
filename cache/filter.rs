// For long lines, share one byte-presence table across all patterns.
// A missing byte disproves a literal. Presence alone never proves a match.
pub struct Line<'a> {
    text: &'a str,
    bytes: Option<[bool; 256]>,
}

impl<'a> Line<'a> {
    pub fn new(text: &'a str) -> Self {
        let bytes = (text.len() > 4096).then(|| {
            let mut seen = [false; 256];
            for b in text.bytes() {
                seen[b as usize] = true;
            }
            seen
        });
        Self { text, bytes }
    }

    fn possible_literal(&self, value: &str, casei: bool) -> bool {
        if let Some(seen) = &self.bytes {
            if casei && (!value.is_ascii() || seen[128..].contains(&true)) {
                return true;
            }
            return value.bytes().all(|b| {
                seen[b as usize]
                    || (casei
                        && (seen[b.to_ascii_lowercase() as usize]
                            || seen[b.to_ascii_uppercase() as usize]))
            });
        }
        if !casei {
            return self.text.contains(value);
        }
        value.is_empty()
            || !value.is_ascii()
            || !self.text.is_ascii()
            || self
                .text
                .as_bytes()
                .windows(value.len())
                .any(|w| w.eq_ignore_ascii_case(value.as_bytes()))
    }
}

// Test only necessary conditions for a match. An unsupported expression,
// including assertions and optional repetitions, never rejects a line.
// Case-insensitive literals are only checked on all-ASCII input.
fn possible(expr: &fancy_regex::Expr, line: &Line<'_>) -> bool {
    use fancy_regex::Expr::*;
    match expr {
        Literal { val, casei } => line.possible_literal(val, *casei),
        Concat(parts) => parts.iter().all(|part| possible(part, line)),
        Alt(parts) => parts.iter().any(|part| possible(part, line)),
        Group(child) | Repeat { child, lo: 1.., .. } => possible(child, line),
        _ => true,
    }
}

// Syntect uses fancy-regex in Oniguruma mode. In the pinned version only
// escaped angle brackets differ: the default parser treats them as assertions,
// for which possible() returns true unconditionally.
pub struct Regex {
    inner: syntect::parsing::Regex,
    expr: Option<fancy_regex::Expr>,
}

impl Regex {
    pub fn new(source: String) -> Self {
        Self {
            expr: fancy_regex::Expr::parse_tree(&source).ok().map(|t| t.expr),
            inner: syntect::parsing::Regex::new(source),
        }
    }

    pub fn is_match(&self, line: &Line<'_>) -> bool {
        if self.expr.as_ref().is_some_and(|e| !possible(e, line)) {
            return false;
        }
        self.inner.is_match(line.text)
    }
}

pub struct FirstLines<'a>(Vec<(Regex, &'a str)>);

impl<'a> FirstLines<'a> {
    pub fn new(patterns: &[(&str, &'a str)]) -> Self {
        Self(
            patterns
                .iter()
                .map(|&(re, id)| (Regex::new(re.to_owned()), id))
                .collect(),
        )
    }

    pub fn scan(&self, first: &str, cancelled: impl Fn() -> bool) -> Option<Option<&'a str>> {
        let line = Line::new(first.strip_prefix('\u{feff}').unwrap_or(first));
        for (pattern, id) in &self.0 {
            if cancelled() {
                return None;
            }
            if pattern.is_match(&line) {
                return Some(Some(id));
            }
        }
        Some(None)
    }
}

pub fn lookup<'a>(tokens: &[(&str, &'a str)], token: &str) -> Option<&'a str> {
    let lower;
    let key = if token.bytes().any(|b| b.is_ascii_uppercase()) {
        lower = token.to_ascii_lowercase();
        lower.as_str()
    } else {
        token
    };
    tokens
        .binary_search_by_key(&key, |&(token, _)| token)
        .ok()
        .map(|i| tokens[i].1)
}
