#[path = "src/filter.rs"]
mod filter;

use syntect::parsing::{SyntaxDefinition, SyntaxSetBuilder, SyntaxSet};

// Build a detection-only Syntect pack, retaining the original syntax
// order, names, extensions and first-line patterns. Tree-sitter alone
// highlights documents. Don't load the unused Sublime grammar contexts.
fn metadata(output: &std::path::Path) {
    let original = two_face::syntax::extra_newlines();
    let mut builder = SyntaxSetBuilder::new();
    for s in original.syntaxes() {
        builder.add(SyntaxDefinition {
            name: s.name.clone(),
            file_extensions: s.file_extensions.clone(),
            first_line_match: s.first_line_match.clone(),
            scope: s.scope,
            hidden: s.hidden,
            variables: Default::default(),
            contexts: Default::default(),
        });
    }
    syntect::dumps::dump_to_uncompressed_file(&builder.build(), output).unwrap();
    let slim: SyntaxSet = syntect::dumps::from_uncompressed_dump_file(output).unwrap();
    assert_eq!(original.syntaxes().len(), slim.syntaxes().len());
    let long = "x".repeat(4096);
    let late_mode = format!("{long} -*- C++ -*-");
    let late_unicode = format!("🍣{long} -*- C++ -*-");
    let late_case = format!("# {long} -*- MaKeFiLe -*-");
    for (before, after) in original.syntaxes().iter().zip(slim.syntaxes()) {
        assert_eq!(before.name, after.name);
        assert_eq!(before.hidden, after.hidden);
        assert_eq!(before.scope, after.scope);
        assert_eq!(before.first_line_match, after.first_line_match);
        assert_eq!(before.file_extensions, after.file_extensions);
        if let Some(pattern) = &before.first_line_match {
            let reference = syntect::parsing::Regex::new(pattern.clone());
            let filtered = filter::Regex::new(pattern.clone());
            for line in [
                &long[..], &late_mode, &late_unicode, &late_case,
                "", "--- a.rs", "--- %", "--- a/textile", "diff --git a/b b/c",
                "#!/usr/bin/env python3", "#!/bin/baſh", "#!/bin/Ksh", "# -*- mode: ruby -*-",
                "HTTP/1.0 333 ", "<?xml ", "<!doctype html>", "FROM image", "arg arg",
                "pick abcdefa ", "gitdir:", "[core]", "42,43d9", "🍣",
            ] {
                assert_eq!(reference.is_match(line), filtered.is_match(&filter::Line::new(line)),
                           "first-line prefilter changed {pattern:?} on {line:?}");
            }
        }
        for token in before.file_extensions.iter().chain([&before.name]) {
            assert_eq!(original.find_syntax_by_token(token).unwrap().name,
                       slim.find_syntax_by_token(token).unwrap().name);
        }
    }
}
