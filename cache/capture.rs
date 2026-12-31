//! Match on the original bytes, then paint overlapping captures across layers.
use crate::{
    LanguageCoordinator, MAX_INPUT, Palette, Result, Span,
    cancel::CancelToken,
    language::{query_directives::capture_range, query_predicates::check_match_predicates},
    lsp::lsp_impl::kakehashi,
    preferences,
};
use std::{
    cmp::Reverse,
    collections::{BinaryHeap, HashMap},
    ops::ControlFlow,
    sync::Arc,
};
use tree_sitter::{Query, QueryCursor, QueryCursorOptions, QueryProperty, StreamingIterator, Tree};

const WORK_LIMIT: usize = 8 * MAX_INPUT;

fn ancestor_predicate(operator: &str) -> bool {
    matches!(operator, "has-ancestor?" | "not-has-ancestor?")
}

const COLOR: u32 = (1 << 26) - 1;
const CHANNELS: [u32; 7] = [0, COLOR, 1 << 26, 1 << 27, 1 << 28, 1 << 29, 1 << 30];

#[derive(Default)]
pub struct Captures {
    styles: HashMap<usize, Vec<Option<u32>>>,
    worker_attempted: bool,
    budget: MatchBudget,
    pieces: usize,
}

#[derive(Default)]
struct MatchBudget {
    raw: usize,
    work: usize,
}

fn charge(used: &mut usize, n: usize, limit: usize) -> Result<()> {
    *used = used
        .checked_add(n)
        .filter(|total| *total <= limit)
        .ok_or(())?;
    Ok(())
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Rank {
    priority: i32,
    depth: u32,
    width: Reverse<u32>,
    pattern: u32,
    order: u32,
}
struct Paint {
    start: u32,
    end: u32,
    style: u32,
    rank: Rank,
}

fn priority(properties: &[QueryProperty], id: usize) -> i32 {
    let mut scoped = None;
    for property in properties.iter().rev() {
        if property.key.as_ref() != "priority" {
            continue;
        }
        let value = || property.value.as_deref()?.parse::<i32>().ok();
        match property.capture_id {
            None => return value().unwrap_or(100),
            Some(i) if i == id && scoped.is_none() => scoped = Some(value().unwrap_or(100)),
            _ => {}
        }
    }
    scoped.unwrap_or(100)
}

// Tree-sitter 0.27 restarts at the root for every parent(). Budget
// kakehashi's full ancestor walk in one descent, even for helper nodes.
fn charge_ancestors<'tree>(
    work: &mut usize,
    mut current: tree_sitter::Node<'tree>,
    node: tree_sitter::Node<'tree>,
    cancel: &CancelToken,
) -> Result<()> {
    let mut depth = 0;
    while current != node {
        charge(work, 2 * depth + 1, WORK_LIMIT)?;
        current = current.child_with_descendant(node).ok_or(())?;
        depth += 1;
        if depth.is_multiple_of(64) && cancel.is_cancelled() {
            return Err(());
        }
    }
    Ok(())
}

impl Captures {
    pub fn paint(
        &mut self,
        languages: &LanguageCoordinator,
        id: &str,
        text: &str,
        tree: &Tree,
        outer_diff: bool,
        palette: &Palette,
        cancel: &CancelToken,
    ) -> Result<Vec<Span>> {
        let mut paints = Vec::new();
        const MAX_LANES: usize = 4;
        let eligible = !outer_diff
            && !self.worker_attempted
            && text.len() >= 8192
            && tree.root_node().end_position().row >= 64
            && languages.injection_query(id).is_some();
        self.worker_attempted |= eligible;
        let lanes = if eligible {
            std::thread::available_parallelism().map_or(1, |n| n.get().min(MAX_LANES))
        } else {
            1
        };
        let batch = (lanes > 1).then(|| crate::lookahead::begin(languages, tree, lanes));
        let walk =
            |skip_host: bool, visit: &mut dyn FnMut(Arc<Query>, &Tree, usize) -> Result<()>| {
                kakehashi::walk(
                    languages,
                    id,
                    text,
                    tree,
                    cancel,
                    &mut |lang, layer, depth| {
                        if cancel.is_cancelled() || (depth == 0 && skip_host) {
                            return;
                        }
                        if let Some(query) = languages.highlight_query(lang)
                            && visit(query, layer, depth).is_err()
                        {
                            preferences::fail();
                        }
                    },
                );
            };
        let mut collect = |query: Arc<Query>, layer: &Tree, depth| {
            self.layer(&query, layer, text, depth, palette, cancel, &mut paints)
        };
        // Overlap host matching with the walk's injection discovery. Return
        // the same collector before the first guest so budgets and ties keep
        // their serial order. Only the host needs a separate tree handle.
        let started = batch.as_ref().is_some_and(|guard| {
            std::thread::scope(|scope| {
                let Some(query) = languages.highlight_query(id) else {
                    return false;
                };
                let host = tree.clone();
                let consume = &mut collect;
                let Ok(worker) = std::thread::Builder::new().spawn_scoped(scope, move || {
                    if consume(query, &host, 0).is_err() {
                        preferences::fail();
                    }
                    consume
                }) else {
                    return false;
                };
                guard.host_pending(true);
                let mut pending = Some(worker);
                let mut ready = None;
                walk(true, &mut |query, layer, depth| {
                    if let Some(worker) = pending.take() {
                        let joined = worker.join();
                        guard.host_pending(false);
                        ready = Some(joined.map_err(|_| ())?);
                    }
                    if cancel.is_cancelled() {
                        return Err(());
                    }
                    ready.as_mut().ok_or(())?(query, layer, depth)
                });
                // With no eligible guest the scope joins the worker itself.
                true
            })
        });
        if !started {
            walk(outer_diff, &mut collect);
        }
        if cancel.is_cancelled() {
            return Err(());
        }
        resolve(text, &mut paints, cancel)
    }

    #[allow(clippy::too_many_arguments)]
    fn layer(
        &mut self,
        query: &Arc<Query>,
        tree: &Tree,
        text: &str,
        depth: usize,
        palette: &Palette,
        cancel: &CancelToken,
        paints: &mut Vec<Paint>,
    ) -> Result<()> {
        // The coordinator holds each compiled query for this whole document.
        let styles = self
            .styles
            .entry(Arc::as_ptr(query) as usize)
            .or_insert_with(|| {
                query
                    .capture_names()
                    .iter()
                    .map(|name| palette.capture(name))
                    .collect()
            });
        let ranges = (depth > 0).then(|| tree.included_ranges());
        let mut polls = 0;
        self.budget
            .scan(query, tree.root_node(), text, cancel, Some(styles), |m| {
                let predicates = query.general_predicates(m.pattern_index);
                let properties = query.property_settings(m.pattern_index);
                if !check_match_predicates(query, m, text) {
                    return Ok(());
                }
                for capture in m.captures() {
                    if crate::cancel::is_cancelled_periodically(Some(cancel), &mut polls) {
                        return Err(());
                    }
                    let id = capture.index as usize;
                    let Some(style) = styles[id] else { continue };
                    let node = capture.node;
                    let width = node.end_byte() - node.start_byte();
                    // #offset! can expand even a zero-width MISSING node.
                    let (start, end) = if predicates.is_empty() {
                        (node.start_byte(), node.end_byte())
                    } else {
                        let r = capture_range(query, m, capture.index, node, text);
                        (r.start_byte, r.end_byte)
                    };
                    if start >= end || text.get(start..end).is_none() {
                        continue;
                    }
                    let rank = Rank {
                        priority: priority(properties, id),
                        depth: depth as u32,
                        width: Reverse(width as u32),
                        pattern: m.pattern_index as u32,
                        order: paints.len() as u32,
                    };
                    let mut push = |start: usize, end: usize| -> Result<()> {
                        charge(&mut self.pieces, 1, MAX_INPUT)?;
                        if start < end && text.get(start..end).is_some() {
                            paints.try_reserve(1).map_err(|_| ())?;
                            paints.push(Paint {
                                start: start as u32,
                                end: end as u32,
                                style,
                                rank,
                            });
                        }
                        Ok(())
                    };
                    if let Some(ranges) = &ranges {
                        let first = ranges.partition_point(|r| r.end_byte <= start);
                        for r in &ranges[first..] {
                            if r.start_byte >= end {
                                break;
                            }
                            if crate::cancel::is_cancelled_periodically(Some(cancel), &mut polls) {
                                return Err(());
                            }
                            push(start.max(r.start_byte), end.min(r.end_byte))?;
                        }
                    } else {
                        push(start, end)?;
                    }
                }
                Ok(())
            })
    }
}

// Injection discovery calls kakehashi predicates internally. Preflight only
// queries with ancestor searches, counting every possible argument (including
// helpers) without evaluating any kakehashi predicate or resolving a guest.
pub(crate) fn check_injection_budget(
    root: tree_sitter::Node,
    text: &str,
    query: &Query,
    cancel: &CancelToken,
) -> Result<()> {
    if !(0..query.pattern_count()).any(|i| {
        query
            .general_predicates(i)
            .iter()
            .any(|p| ancestor_predicate(&p.operator))
    }) {
        return Ok(());
    }
    MatchBudget::default().scan(query, root, text, cancel, None, |_| Ok(()))
}

impl MatchBudget {
    fn scan(
        &mut self,
        query: &Query,
        root: tree_sitter::Node,
        text: &str,
        cancel: &CancelToken,
        styles: Option<&[Option<u32>]>,
        mut visit: impl FnMut(&tree_sitter::QueryMatch) -> Result<()>,
    ) -> Result<()> {
        if cancel.is_cancelled() {
            return Err(());
        }
        // Resetting a reused cursor scans the largest capture pool ever
        // allocated on it, even for a tiny injected layer.
        let mut cursor = QueryCursor::new();
        let mut progress = |_: &tree_sitter::QueryCursorState| {
            if cancel.is_cancelled() {
                ControlFlow::Break(())
            } else {
                ControlFlow::Continue(())
            }
        };
        let options = QueryCursorOptions::new().progress_callback(&mut progress);
        let mut matches = cursor.matches_with_options(query, root, text.as_bytes(), options);
        let mut polls = 0;
        while let Some(m) = matches.next() {
            if crate::cancel::is_cancelled_periodically(Some(cancel), &mut polls) {
                return Err(());
            }
            let count = m.captures().len();
            charge(&mut self.raw, count.max(1), MAX_INPUT)?;
            // Most ignored matches have one capture. Keep the full envelope
            // (including helper predicates) whenever a sibling can be styled.
            if let Some(styles) = styles
                && let [capture] = m.captures()
                && styles[capture.index as usize].is_none()
            {
                continue;
            }
            let predicates = query.general_predicates(m.pattern_index);
            let properties = query.property_settings(m.pattern_index);
            // Predicate and property loops scan per capture. #trim! also
            // checks uniqueness by scanning the other captures in this match.
            let scans = predicates.len() * 2 + properties.len();
            charge(
                &mut self.work,
                scans.saturating_mul(count.max(1)),
                WORK_LIMIT,
            )?;
            let mut trim = false;
            for predicate in predicates {
                match predicate.operator.as_ref() {
                    "trim!" => trim = true,
                    op if ancestor_predicate(op) => {
                        let Some(tree_sitter::QueryPredicateArg::Capture(id)) =
                            predicate.args.first()
                        else {
                            continue;
                        };
                        for capture in m.captures().iter().filter(|c| c.index == *id) {
                            if crate::cancel::is_cancelled_periodically(Some(cancel), &mut polls) {
                                return Err(());
                            }
                            charge_ancestors(&mut self.work, root, capture.node, cancel)?;
                        }
                    }
                    _ => {}
                }
            }
            if trim {
                charge(&mut self.work, count.saturating_mul(count), WORK_LIMIT)?;
            }
            visit(m)?;
        }
        drop(matches);
        if cursor.did_exceed_match_limit() || cancel.is_cancelled() {
            return Err(());
        }
        Ok(())
    }
}

// Only the current winner of each channel can change the visible style
// before the next start. Expire covered entries lazily as they surface.
fn resolve(text: &str, paints: &mut [Paint], cancel: &CancelToken) -> Result<Vec<Span>> {
    if !paints.is_sorted_by_key(|p| p.start) {
        paints.sort_unstable_by_key(|p| p.start);
    }
    let mut heaps: [BinaryHeap<(Rank, u32)>; 7] = Default::default();
    let mut out = Vec::new();
    let mut index = 0;
    let mut pos = 0;
    let mut polls = 0;
    loop {
        if crate::cancel::is_cancelled_periodically(Some(cancel), &mut polls) {
            return Err(());
        }
        if heaps.iter().all(BinaryHeap::is_empty) {
            let Some(p) = paints.get(index) else { break };
            pos = p.start;
            if paints.get(index + 1).is_none_or(|next| p.end <= next.start) {
                emit(text, &mut out, pos, p.end, p.style)?;
                index += 1;
                continue;
            }
        }
        while let Some(p) = paints.get(index).filter(|p| p.start == pos) {
            if crate::cancel::is_cancelled_periodically(Some(cancel), &mut polls) {
                return Err(());
            }
            for (heap, mask) in heaps.iter_mut().zip(CHANNELS) {
                if p.style & mask != 0 || (p.style == 0 && mask == 0) {
                    heap.try_reserve(1).map_err(|_| ())?;
                    heap.push((p.rank, index as u32));
                }
            }
            index += 1;
        }
        let mut next = paints.get(index).map_or(u32::MAX, |p| p.start);
        let mut clear = None;
        let mut style = 0;
        let mut active = false;
        for (heap, mask) in heaps.iter_mut().zip(CHANNELS) {
            while heap
                .peek()
                .is_some_and(|&(_, i)| paints[i as usize].end <= pos)
            {
                if crate::cancel::is_cancelled_periodically(Some(cancel), &mut polls) {
                    return Err(());
                }
                heap.pop();
            }
            if let Some(&(rank, i)) = heap.peek() {
                let i = i as usize;
                next = next.min(paints[i].end);
                active = true;
                if mask == 0 {
                    clear = Some(rank);
                } else if clear.is_none_or(|r| rank > r) {
                    style |= paints[i].style & mask;
                }
            }
        }
        if active {
            emit(text, &mut out, pos, next, style)?;
        }
        pos = next;
    }
    Ok(out)
}

// Split after resolving so nested multiline captures scan each byte once.
fn emit(text: &str, out: &mut Vec<Span>, start: u32, end: u32, style: u32) -> Result<()> {
    let mut at = start as usize;
    for part in text[at..end as usize].split(['\r', '\n']) {
        let stop = at + part.len();
        if at < stop {
            if let Some(prev) = out.last_mut().filter(|s| s.end == at && s.style == style) {
                prev.end = stop;
            } else {
                out.try_reserve(1).map_err(|_| ())?;
                out.push(Span {
                    start: at,
                    end: stop,
                    style,
                });
            }
        }
        at = stop + 1;
    }
    Ok(())
}
