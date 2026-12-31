#[path = "../../../upstream/src/language/injection/content.rs"]
mod upstream;
use tree_sitter::{Parser, Tree};
pub(crate) use upstream::*;

// Forward this module-private helper for the unmodified discovery module.
pub(super) fn compute_line_column_offsets(
    text: &str,
    bytes: std::ops::Range<usize>,
    column: u32,
    ranges: Option<&[tree_sitter::Range]>,
) -> Vec<u32> {
    upstream::compute_line_column_offsets(text, bytes, column, ranges)
}

pub(crate) fn parse_with_deadline(
    parser: &mut Parser,
    text: &str,
    old_tree: Option<&Tree>,
    deadline: std::time::Instant,
) -> Option<Tree> {
    let tree = crate::cancel::CancelToken::with_document(|cancel| {
        upstream::parse_with_deadline_cancellable(
            parser,
            text,
            old_tree,
            deadline.min(cancel.deadline),
            Some(cancel),
        )
    });
    // The walker otherwise treats native failures like missing guests.
    if tree.is_none() {
        crate::preferences::fail();
    }
    tree
}
