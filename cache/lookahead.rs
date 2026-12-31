//! Only the walker decides which regions to parse. Its synchronous hooks
//! don't carry a context parameter, so scope predictions to one host walk.
use crate::{
    LanguageCoordinator,
    cancel::CancelToken,
    language::{
        injection::{InjectionRegionInfo, parse_with_deadline_cancellable},
        parser_pool::ParserFactory,
        registry::LanguageRegistry,
    },
};
use std::{cell::RefCell, collections::BTreeMap, thread, time::Instant};
use tree_sitter::{Language, Parser, Range, Tree};

const MIN_JOBS: usize = 32;
const MIN_GROUP_BYTES: usize = 3 * 1024;
const MAX_REGIONS: usize = 8192;
const MAX_REGION_BYTES: usize = 4096;
const MAX_JOB_RANGES: usize = 8;
const MAX_PLAN_RANGES: usize = 8192;
const MAX_PLAN_BYTES: usize = 256 * 1024;
const MAX_BATCH_JOBS: usize = 512;
const MAX_BATCH_BYTES: usize = 32 * 1024;

thread_local! {
    static WALK: RefCell<Option<Walk>> = const { RefCell::new(None) };
}

struct Walk {
    registry: LanguageRegistry,
    root: Option<usize>,
    plan: Option<Plan>,
    groups: Vec<(String, Group)>,
    direct: Option<usize>,
    lanes: usize,
    host_pending: bool,
}

#[derive(Default)]
struct Plan {
    groups: BTreeMap<String, Group>,
    id: String,
    pending: Option<std::ops::Range<usize>>,
    remaining: usize,
    end: usize,
    bytes: usize,
    ranges: usize,
}

#[derive(Clone, Copy)]
struct Job {
    first: usize,
    count: usize,
    bytes: usize,
}

impl Job {
    fn ranges(self, all: &[Range]) -> &[Range] {
        &all[self.first..self.first + self.count]
    }
}

#[derive(Default)]
struct Group {
    bytes: usize,
    ranges: Vec<Range>,
    jobs: Vec<Job>,
    grammar: Option<Language>,
    ready: Vec<(Job, Option<Tree>)>,
}

impl Group {
    fn batch_size(&self) -> usize {
        let mut bytes = 0;
        self.jobs
            .iter()
            .rev()
            .take(MAX_BATCH_JOBS)
            .take_while(|r| {
                bytes += r.bytes;
                bytes <= MAX_BATCH_BYTES
            })
            .count()
    }
}

pub struct Guard;

impl Guard {
    pub fn host_pending(&self, pending: bool) {
        WALK.with_borrow_mut(|slot| {
            if let Some(walk) = slot {
                walk.host_pending = pending;
            }
        });
    }
}

impl Drop for Guard {
    fn drop(&mut self) {
        WALK.set(None);
    }
}

pub fn begin(languages: &LanguageCoordinator, tree: &Tree, lanes: usize) -> Guard {
    WALK.set(Some(Walk {
        registry: languages.language_registry_for_parallel(),
        root: Some(tree.root_node().id()),
        plan: None,
        groups: Vec::new(),
        direct: None,
        lanes,
        host_pending: false,
    }));
    Guard
}

pub fn discover(root: usize, count: usize) -> bool {
    WALK.with_borrow_mut(|slot| {
        let Some(walk) = slot else { return false };
        if walk.root.take() != Some(root) || count < MIN_JOBS {
            return false;
        }
        walk.plan = Some(Plan {
            remaining: MAX_REGIONS,
            ..Plan::default()
        });
        true
    })
}

pub fn pending(region: &InjectionRegionInfo<'_>) {
    WALK.with_borrow_mut(|slot| {
        let Some(plan) = slot.as_mut().and_then(|w| w.plan.as_mut()) else {
            return;
        };
        // Empty regions can skip intersection entirely.
        plan.pending = None;
        if plan.remaining == 0 {
            return;
        }
        plan.remaining -= 1;
        let raw = region.content_node.byte_range();
        if !region.combined
            && region.offset.is_none()
            && raw.start >= plan.end
            && (1..=MAX_REGION_BYTES).contains(&raw.len())
            && plan.bytes + raw.len() <= MAX_PLAN_BYTES
            && region.language.len() <= 128
        {
            plan.id.clone_from(&region.language);
            plan.pending = Some(raw);
        }
    });
}

pub fn observe(ranges: &[Range]) {
    WALK.with_borrow_mut(|slot| {
        let Some(plan) = slot.as_mut().and_then(|w| w.plan.as_mut()) else {
            return;
        };
        let Some(raw) = plan.pending.take() else {
            return;
        };
        if !(1..=MAX_JOB_RANGES).contains(&ranges.len())
            || plan.ranges + ranges.len() > MAX_PLAN_RANGES
        {
            return;
        }
        let mut end = raw.start;
        for r in ranges {
            if r.start_byte < end || r.start_byte >= r.end_byte || r.end_byte > raw.end {
                return;
            }
            end = r.end_byte;
        }
        if !plan.groups.contains_key(&plan.id) {
            if plan.groups.len() >= 128 {
                return;
            }
            plan.groups.insert(plan.id.clone(), Group::default());
        }
        let group = plan.groups.get_mut(&plan.id).unwrap();
        plan.end = raw.end;
        plan.bytes += raw.len();
        plan.ranges += ranges.len();
        group.bytes += raw.len();
        group.jobs.push(Job {
            first: group.ranges.len(),
            count: ranges.len(),
            bytes: raw.len(),
        });
        group.ranges.extend_from_slice(ranges);
    });
}

pub fn resolved(id: &str, actual: Option<&str>) {
    WALK.with_borrow_mut(|slot| {
        let Some(walk) = slot else { return };
        // All intersections precede resolution. Close the plan before recursion.
        if let Some(plan) = walk.plan.take() {
            for (id, mut group) in plan.groups {
                if group.jobs.len() >= MIN_JOBS && group.bytes >= MIN_GROUP_BYTES {
                    group.jobs.reverse();
                    walk.groups.push((id, group));
                }
            }
        }
        walk.direct = None;
        if Some(id) == actual
            && let Ok(index) = walk
                .groups
                .binary_search_by(|(name, _)| name.as_str().cmp(id))
        {
            let group = &walk.groups[index].1;
            if group.jobs.len() >= MIN_JOBS || !group.ready.is_empty() {
                walk.direct = Some(index);
            }
        }
    });
}

// Outer None falls through to the ordinary parse. An inner None is a
// matched native failure and must follow the owner's existing failure path.
pub fn parse(
    parser: &Parser,
    text: &str,
    deadline: Instant,
    cancel: &CancelToken,
) -> Option<Option<Tree>> {
    WALK.with_borrow_mut(|slot| {
        let walk = slot.as_mut()?;
        let (name, group) = &mut walk.groups[walk.direct.take()?];
        let id = name.as_str();
        let actual = parser.included_ranges();
        let all = &group.ranges;
        if cancel.is_cancelled() || Instant::now() >= deadline {
            return Some(None);
        }
        if group.jobs.last().is_some_and(|j| j.ranges(all) == actual)
            && group.jobs.len() >= MIN_JOBS
        {
            let grammar = walk.registry.get(id)?;
            if *parser.language()? != grammar {
                return None;
            }
            let lanes = walk.lanes - usize::from(walk.host_pending);
            if lanes == 1 {
                // Parse this job normally so the first guest can join the host.
                group.jobs.pop();
                return None;
            }
            group.grammar = Some(grammar);
            let count = group.batch_size();
            if count == 0 {
                return None;
            }
            group.ready.clear();
            let factory = ParserFactory::new(walk.registry.clone());
            let start = group.jobs.len() - count;
            let ranges = &group.jobs[start..];
            let run = |chunk: &[Job]| run_chunk(&factory, id, text, all, chunk, deadline, cancel);
            thread::scope(|scope| {
                let mut chunks = ranges.chunks(count.div_ceil(lanes));
                let first = chunks.next().unwrap();
                let workers: Vec<_> = chunks
                    .filter_map(|chunk| {
                        thread::Builder::new()
                            .spawn_scoped(scope, move || run(chunk))
                            .ok()
                    })
                    .collect();
                group.ready.extend(run(first));
                for worker in workers {
                    if let Ok(results) = worker.join() {
                        group.ready.extend(results);
                    }
                }
            });
            group.jobs.truncate(start);
        }
        if group.ready.last()?.0.ranges(all) != actual
            || *parser.language()? != *group.grammar.as_ref()?
        {
            return None;
        }
        let (_, result) = group.ready.pop()?;
        Some(result.filter(|_| !cancel.is_cancelled() && Instant::now() < deadline))
    })
}

fn run_chunk(
    factory: &ParserFactory,
    id: &str,
    text: &str,
    all: &[Range],
    chunk: &[Job],
    deadline: Instant,
    cancel: &CancelToken,
) -> Vec<(Job, Option<Tree>)> {
    let stopped = || cancel.is_cancelled() || Instant::now() >= deadline;
    if stopped() {
        return Vec::new();
    }
    // Successful parses reset scanner and stack. Keep the subtree
    // pool local to this chunk and never resume a failed parse.
    let Some(mut parser) = factory.create_parser(id) else {
        return Vec::new();
    };
    let mut results = Vec::with_capacity(chunk.len());
    for &job in chunk {
        if stopped() || parser.set_included_ranges(job.ranges(all)).is_err() {
            break;
        }
        let tree = parse_with_deadline_cancellable(&mut parser, text, None, deadline, Some(cancel));
        let failed = tree.is_none();
        results.push((job, tree));
        if failed {
            break;
        }
    }
    results
}
