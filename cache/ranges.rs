use super::content;
use tree_sitter::Range;
#[path = "../../../upstream/src/language/injection/ranges.rs"]
mod upstream;
pub(crate) use upstream::*;

pub(crate) fn intersect_included_ranges(parent: &[Range], own: &[Range]) -> Vec<Range> {
    let ranges = upstream::intersect_included_ranges(parent, own);
    crate::lookahead::observe(&ranges);
    ranges
}
