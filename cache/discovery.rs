use super::{content, language, offset, ranges};
use crate::{cancel::CancelToken, capture::check_injection_budget};
#[path = "../../../upstream/src/language/injection/discovery.rs"]
mod upstream;
pub(crate) use upstream::*;

pub(crate) fn collect_all_injections<'a>(
    root: &tree_sitter::Node<'a>,
    text: &str,
    query: Option<&tree_sitter::Query>,
) -> Option<impl Iterator<Item = InjectionRegionInfo<'a>> + use<'a>> {
    let query = query?;
    CancelToken::with_document(|cancel| {
        if check_injection_budget(*root, text, query, cancel).is_err() {
            crate::preferences::fail();
            return None;
        }
        let regions =
            upstream::collect_all_injections_cancellable(root, text, Some(query), Some(cancel))?;
        let root_walk =
            !cancel.is_cancelled() && crate::lookahead::discover(root.id(), regions.len());
        // The pinned walker intersects each region before taking the next.
        Some(regions.into_iter().inspect(move |region| {
            if root_walk {
                crate::lookahead::pending(region);
            }
        }))
    })
}
