#[path = "src/filter.rs"]
mod filter;
#[allow(dead_code)]
#[path = "upstream/src/language/heuristic.rs"]
mod original;

pub mod cancel {
    pub struct CancelToken;
    pub fn is_cancelled(_: Option<&CancelToken>) -> bool {
        false
    }
}

pub fn main() {
    let syntaxes = two_face::syntax::extra_newlines();
    let mut tokens = std::collections::BTreeMap::new();
    let mut patterns = Vec::new();
    for syntax in syntaxes.syntaxes().iter().rev() {
        // Syntect compares names and extensions with eq_ignore_ascii_case.
        // Ask kakehashi to settle all collisions and normalize every result.
        for key in syntax.file_extensions.iter().chain([&syntax.name]) {
            let id = original::detect_from_token(key).unwrap();
            tokens.insert(key.to_ascii_lowercase(), id);
        }
        if let Some(pattern) = &syntax.first_line_match {
            // A colliding token would make this shortcut invalid.
            assert_eq!(
                syntaxes.find_syntax_by_token(&syntax.name).unwrap().name,
                syntax.name
            );
            let id = original::detect_from_token(&syntax.name).unwrap();
            patterns.push((pattern.as_str(), id));
        }
    }
    let tokens: Vec<_> = tokens
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_str()))
        .collect();
    for syntax in syntaxes.syntaxes() {
        for key in syntax.file_extensions.iter().chain([&syntax.name]) {
            for token in [key.as_str(), &key.to_ascii_uppercase()] {
                assert_eq!(
                    filter::lookup(&tokens, token),
                    original::detect_from_token(token).as_deref()
                );
            }
        }
    }
    let patterns: Vec<_> = patterns.iter().map(|(re, id)| (*re, id.as_str())).collect();
    let lines = filter::FirstLines::new(&patterns);
    let long = "x".repeat(4096);
    for content in [
        &long[..],
        &format!("{long} -*- C++ -*-"),
        &format!("🍣{long} -*- C++ -*-"),
        &format!("# {long} -*- MaKeFiLe -*-"),
        "",
        "--- a.rs",
        "--- %",
        "--- a/textile",
        "diff --git a/b b/c",
        "#!/usr/bin/env python3",
        "#!/bin/baſh",
        "#!/bin/Ksh",
        "# -*- mode: ruby -*-",
        "HTTP/1.0 333 ",
        "<?xml ",
        "<!doctype html>",
        "FROM image",
        "arg arg",
        "pick abcdefa ",
        "gitdir:",
        "[core]",
        "42,43d9",
        "🍣",
        "\u{feff}#!/bin/bash\r\n#!/usr/bin/env node",
        "ordinary\n#!/bin/sh",
    ] {
        let first = content.lines().next().unwrap_or_default();
        assert_eq!(
            lines.scan(first, || false).unwrap(),
            original::detect_from_first_line(content).as_deref(),
            "{content:?}"
        );
    }
    let out = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap());
    std::fs::write(out.join("detection.rs"), format!(
        "const TOKENS: &[(&str, &str)] = &{tokens:?};\nconst PATTERNS: &[(&str, &str)] = &{patterns:?};\n"
    )).unwrap();
}
