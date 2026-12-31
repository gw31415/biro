// Blood emits source gaps verbatim and translates zero-length pipe events.
const PTX: u32 = 1 << 30;
const CVT: u32 = 1 << 31;

pub fn event_limit(source: &str) -> usize {
    source.len().min(65536)
}

#[path = "pair.rs"]
mod pair;
#[path = "patch.rs"]
mod patch;
use unicode_segmentation::UnicodeSegmentation;

const UNDERLINE: u32 = 1 << 29;

#[derive(Debug, Clone, Copy)]
pub struct Span {
    pub start: usize,
    pub end: usize,
    pub style: u32,
}

#[derive(Default, PartialEq, Eq, Clone, Copy)]
enum Kind {
    #[default]
    Full,
    Context,
    Delete,
    Add,
}
impl Kind {
    fn on(self, side: usize) -> bool {
        matches!(
            (self, side),
            (Self::Context, _) | (Self::Delete, 0) | (Self::Add, 1)
        )
    }
}
use Kind::*;
#[derive(Default)]
struct Line {
    start: usize,
    stop: usize,
    end: usize,
    kind: Kind,
    eof: bool,
    column_start: bool,
    column_end: bool,
    gap: u8,
    syntax: Vec<Span>,
    marks: Vec<Span>,
}
impl Line {
    fn body(&self) -> usize {
        if self.kind != Full && self.start < self.stop {
            self.start + 1
        } else {
            self.start
        }
    }
}

fn valid_style(s: u32) -> bool {
    s >> 31 == 0
        && match (s >> 24) & 3 {
            0 => s & 0xffffff == 0,
            1 => s & 0xffff00 == 0,
            2 => true,
            _ => false,
        }
}

// Associate projected byte positions with physical rows. A single pass
// through ordered spans also clips multiline tokens at each body boundary.
fn project(
    source: &str,
    rows: &mut [Line],
    key: usize,
    name: &str,
    analyze: &mut impl FnMut(usize, &str, &str) -> Result<Vec<Span>, ()>,
) -> Result<(), ()> {
    let side = key % 2;
    if name.is_empty() {
        return Ok(());
    }
    let mut text = String::new();
    let lines = rows.iter().filter(|l| l.kind.on(side));
    let size = lines
        .clone()
        .map(|l| l.end - l.body() - usize::from(l.eof))
        .sum();
    if size == 0 {
        return Ok(());
    }
    text.try_reserve_exact(size).map_err(|_| ())?;
    for l in lines {
        text.push_str(&source[l.body()..l.end - usize::from(l.eof)])
    }
    let spans = analyze(key, name, &text)?;
    validate(&text, &spans)?;
    let mut offset = 0;
    let mut rest = &spans[..];
    for l in rows.iter_mut().filter(|l| l.kind.on(side)) {
        let start = l.body();
        let stop = offset + l.stop - start;
        while let Some(s) = rest.first() {
            if s.start >= stop {
                break;
            }
            // Context helps parse both projections but displays new-side syntax.
            if (side == 1 || l.kind == Delete) && s.end > offset && stop > offset {
                l.syntax.try_reserve(1).map_err(|_| ())?;
                l.syntax.push(Span {
                    start: start + s.start.saturating_sub(offset),
                    end: start + (s.end.min(stop) - offset),
                    style: s.style,
                });
            }
            if s.end > stop {
                break;
            }
            rest = &rest[1..];
        }
        offset += l.end - start - usize::from(l.eof);
    }
    Ok(())
}

fn validate(text: &str, spans: &[Span]) -> Result<(), ()> {
    let mut prev = 0;
    for s in spans {
        if s.start < prev
            || s.start >= s.end
            || text.get(s.start..s.end).is_none()
            || !valid_style(s.style)
        {
            return Err(());
        }
        prev = s.end;
    }
    Ok(())
}

pub fn ordinary(text: &str, spans: &[Span]) -> Result<Vec<[u32; 3]>, ()> {
    let mut out = Vec::new();
    if spans.is_empty() {
        return Ok(out);
    }
    validate(text, spans)?;
    out.try_reserve_exact(spans.len()).map_err(|_| ())?;
    // Round each edge forward to the next grapheme boundary. This assigns
    // the entire cluster the style of its first scalar, even if multiple
    // token edges fall inside it. Adjacent ASCII scalars are safe here:
    // capture clipping never places an edge between CR and LF.
    let mut clusters = text.grapheme_indices(true);
    let mut boundary = 0;
    let mut align = |edge: usize| {
        if edge == 0
            || edge == text.len()
            || (text.as_bytes()[edge - 1].is_ascii() && text.as_bytes()[edge].is_ascii())
        {
            return edge;
        }
        while boundary < edge {
            let Some((start, cluster)) = clusters.next() else {
                return text.len();
            };
            boundary = start + cluster.len();
        }
        boundary
    };
    for span in spans {
        let start = align(span.start);
        let end = align(span.end);
        emit(&mut out, start, end, span.style)?;
    }
    Ok(out)
}

fn emit(out: &mut Vec<[u32; 3]>, start: usize, end: usize, style: u32) -> Result<(), ()> {
    if start == end || style == 0 {
        return Ok(());
    }
    let start = u32::try_from(start).map_err(|_| ())?;
    let end = u32::try_from(end).map_err(|_| ())?;
    if let Some(last) = out.last_mut()
        && last[2] == style
        && last[0] + last[1] == start
    {
        last[1] = end - last[0];
    } else {
        out.try_reserve(1).map_err(|_| ())?;
        out.push([start, end - start, style]);
    }
    Ok(())
}

fn style_at(spans: &mut &[Span], pos: usize) -> Option<u32> {
    while let Some(s) = spans.first() {
        if pos < s.start {
            return None;
        }
        if pos < s.end {
            return Some(s.style);
        }
        *spans = &spans[1..];
    }
    None
}

pub fn diff(
    source: &str,
    pipe: bool,
    signs: [u32; 2],
    mut host: &[Span],
    mut analyze: impl FnMut(usize, &str, &str) -> Result<Vec<Span>, ()>,
    expired: impl Fn() -> bool,
) -> Result<Vec<[u32; 3]>, ()> {
    // Each stored projection and style record covers at least one
    // distinct source byte, so this limit also bounds both record counts.
    if source.len() > 1 << 20 {
        return Ok(vec![]);
    }
    let Some(mut patch) = patch::parse(source)? else {
        return Ok(vec![]);
    };
    let lines = &mut patch.lines;
    validate(source, host)?;
    if !signs.into_iter().all(valid_style) {
        return Err(());
    }
    let mut file = None;
    let mut names = [String::new(), String::new()];
    for h in patch.hunks {
        if file != Some(h.file) {
            names = patch::names(source, &lines[patch.files[h.file]..])?;
            file = Some(h.file);
        }
        for (side, name) in names.iter().enumerate() {
            if expired() {
                return Err(());
            }
            project(
                source,
                &mut lines[h.rows.clone()],
                2 * h.file + side,
                name,
                &mut analyze,
            )?;
        }
    }
    let events = if pipe { event_limit(source) } else { 0 };
    pair::runs(source, lines, events, &expired)?;
    let mut out = Vec::new();
    // All three cursors move forward. A cluster takes its first scalar's
    // style, including when a combining mark follows a patch prefix.
    for line in lines {
        if expired() {
            return Err(());
        }
        if matches!(line.kind, Full | Context)
            && line.syntax.is_empty()
            && host.first().is_none_or(|s| s.start >= line.stop)
        {
            continue;
        }
        if line.column_start {
            out.try_reserve(1).map_err(|_| ())?;
            out.push([
                line.start as u32,
                0,
                PTX + if line.kind == Delete { 1 } else { 2 },
            ]);
        }
        if line.gap > 0 {
            out.try_reserve(1).map_err(|_| ())?;
            out.push([line.start as u32, 0, CVT + u32::from(line.gap)]);
        }
        let mut syntax = line.syntax.as_slice();
        let mut marks = line.marks.as_slice();
        for (offset, cluster) in source[line.start..line.stop].grapheme_indices(true) {
            let pos = line.start + offset;
            let style = if offset == 0 && matches!(line.kind, Delete | Add) {
                signs[usize::from(line.kind == Add)]
            } else {
                // A clear in the host masks syntax, never a changed grapheme.
                let token = style_at(&mut host, pos)
                    .or_else(|| style_at(&mut syntax, pos))
                    .unwrap_or(0);
                token | style_at(&mut marks, pos).unwrap_or(0)
            };
            emit(&mut out, pos, pos + cluster.len(), style)?;
        }
        if line.column_end {
            out.try_reserve(1).map_err(|_| ())?;
            out.push([line.stop as u32, 0, PTX]);
        }
    }
    if expired() {
        return Err(());
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    const HEADER: &str = "--- old.rs\n+++ new.py\n";
    const NOTE: &str = "\\ No newline at end of file\n";
    const RED: u32 = 0x1000001;
    const GREEN: u32 = 0x1000002;
    fn annotations(s: &str) -> Vec<[u32; 3]> {
        diff(s, false, [RED, GREEN], &[], |_, _, _| Ok(vec![]), || false).unwrap()
    }
    fn piped(s: &str) -> Vec<[u32; 3]> {
        diff(s, true, [RED, GREEN], &[], |_, _, _| Ok(vec![]), || false).unwrap()
    }

    #[test]
    fn pipe_gaps_follow_traceback_even_without_underlines() {
        let s = format!("{HEADER}@@ -1,4 +1,4 @@\n-x\n-foo\n-y\n-bar\n+foo\n+w\n+z\n+bar\r\n");
        let (events, styles): (Vec<_>, Vec<_>) = piped(&s).into_iter().partition(|r| r[1] == 0);
        let at = |row: &str| s.find(row).unwrap() as u32;
        assert_eq!(styles, annotations(&s));
        assert_eq!(
            events,
            [
                [at("-x"), 0, PTX + 1],
                [at("-bar"), 0, CVT + 2],
                [at("+foo"), 0, PTX + 2],
                [at("+foo"), 0, CVT + 1],
                [at("+w"), 0, CVT + 1],
                [at("\r"), 0, PTX],
            ]
        );
        let mut patch = patch::parse(&s).unwrap().unwrap();
        pair::runs(&s, &mut patch.lines, events.len() - 1, &|| false).unwrap();
        assert!(
            patch
                .lines
                .iter()
                .all(|l| !l.column_start && !l.column_end && l.gap == 0)
        );
    }

    #[test]
    fn pipe_skips_unrelated_and_unbounded_runs() {
        for body in [
            "-x\n+y\n".to_string(),
            format!("-{0}\n+{0}\n", "a".repeat(1025)),
        ] {
            let s = format!("{HEADER}@@ -1 +1 @@\n{body}");
            assert_eq!(piped(&s), annotations(&s));
        }
    }

    fn check(s: &str, records: &[[u32; 3]]) {
        let mut prev = 0;
        for &[at, len, style] in records {
            assert!(at >= prev && len > 0 && style != 0 && valid_style(style));
            prev = at + len;
            assert!(s.get(at as usize..prev as usize).is_some());
        }
    }
    #[test]
    fn ordinary_clusters_follow_the_first_scalar() {
        let text = "1️⃣;\u{600}X!";
        let end = "1️⃣".len();
        let spans = [
            Span {
                start: 0,
                end: 1,
                style: RED,
            },
            Span {
                start: 1,
                end,
                style: GREEN,
            },
            Span {
                start: end + 1,
                end: end + 3,
                style: RED,
            },
        ];
        assert_eq!(
            ordinary(text, &spans).unwrap(),
            [[0, end as u32, RED], [(end + 1) as u32, 3, RED],]
        );
    }
    #[test]
    fn host_clear_masks_projection_but_not_marks() {
        let s = format!("{HEADER}@@ -1 +1 @@\n-let x = 1;\n+let x = 2;\n");
        let start = s.find("+let").unwrap() + 1;
        let out = diff(
            &s,
            false,
            [0; 2],
            &[Span {
                start,
                end: start + 10,
                style: 0,
            }],
            |_, _, text| {
                Ok(vec![Span {
                    start: 0,
                    end: text.len(),
                    style: GREEN,
                }])
            },
            || false,
        )
        .unwrap();
        assert_eq!(
            out.iter()
                .filter(|r| r[0] >= start as u32)
                .copied()
                .collect::<Vec<_>>(),
            [[start as u32 + 8, 1, UNDERLINE]]
        );
    }
    #[test]
    fn host_overrides_projection_but_keeps_signs_and_marks() {
        let s = format!("{HEADER}@@ -1 +1 @@\n-\tlet x = 1;\n+\tlet x = 2;\n");
        let old = s.find("-\t").unwrap();
        let new = s.find("+\t").unwrap();
        let host = [
            Span {
                start: 0,
                end: 3,
                style: GREEN,
            },
            Span {
                start: old,
                end: old + 2,
                style: GREEN,
            },
            Span {
                start: new + 10,
                end: new + 11,
                style: GREEN,
            },
        ];
        let out = diff(
            &s,
            false,
            [RED, GREEN],
            &host,
            |_, _, text| {
                Ok(vec![Span {
                    start: 0,
                    end: text.len(),
                    style: RED,
                }])
            },
            || false,
        )
        .unwrap();
        check(&s, &out);
        let old = old as u32;
        let new = new as u32;
        assert_eq!(
            out,
            [
                [0, 3, GREEN],
                [old, 1, RED],
                [old + 1, 1, GREEN],
                [old + 2, 8, RED],
                [old + 10, 1, RED | UNDERLINE],
                [old + 11, 1, RED],
                [new, 1, GREEN],
                [new + 1, 9, RED],
                [new + 10, 1, GREEN | UNDERLINE],
                [new + 11, 1, RED]
            ]
        );
    }
    #[test]
    fn missing_newline_notes_do_not_break_pairing() {
        for (old, new) in [(NOTE, ""), ("", NOTE), (NOTE, NOTE)] {
            let s = format!("{HEADER}@@ -1 +1 @@\n-let x = 1;\n{old}+let x = 2;\n{new}");
            let out = annotations(&s);
            assert_eq!(piped(&s), out);
            check(&s, &out);
            let marked: Vec<_> = out
                .iter()
                .filter(|r| r[2] & UNDERLINE != 0)
                .map(|&[start, n, _]| &s[start as usize..(start + n) as usize])
                .collect();
            assert_eq!(marked, ["1", "2"]);
        }
        let s = format!("{HEADER}@@ -1 +0,0 @@\n-let x = 1;\n{NOTE}@@ -1,0 +1 @@\n+let x = 2;\n");
        assert_eq!(annotations(&s).len(), 2);
    }
    #[test]
    fn atomic_rejection() {
        for body in [
            "@@ -0 +1 @@\n-x\n+y\n",
            "@@ -1 +2 @@\n-x\n+y\n",
            "@@ -1 +1 @@\n-x\n+y",
            "@@ -1 +1 @@\n-x\n+y\n+extra\n",
            "@@ -1 +1 @@\n+x\n-y\n",
            "@@@ -1 -1 +1 @@@\n-x\n+y\n",
            "@@ -18446744073709551615,2 +1 @@\n-x\n+y\n",
            "@@ -1 +1 @@\n-x\n+y\n@@ -1 +1 @@\n-x\n+y\n",
            "@@ -1 +1 @@\n-x\n+y\n@@ -3 +4 @@\n-x\n+y\n",
            "@@ -1 +1 @@\n--- x\n+++ y\n@@ -2 +2 @@\n-a\n+b\n",
            "@@ -1 +1 @@\n-x\n+y\n--- broken\n",
            "@@ -1 +1 @@\n x\n",
            "@@ -0,0 +0,0 @@\n",
        ] {
            let s = format!("{HEADER}{body}");
            assert!(
                diff(&s, false, [0; 2], &[], |_, _, _| panic!("{body}"), || false)
                    .unwrap()
                    .is_empty(),
                "{body}"
            );
        }
        for body in [
            format!("{NOTE}@@ -1 +1 @@\n-x\n+y\n"),
            format!("@@ -1 +1 @@\n-x\r\n{NOTE}+y\n"),
            format!("@@ -1 +1 @@\n-x\n{NOTE}{NOTE}+y\n"),
            format!("@@ -1,2 +1 @@\n-x\n{NOTE}-x\n+y\n"),
            format!("@@ -1 +1 @@\n-x\n{NOTE}+y\n@@ -2,0 +3 @@\n+y\n"),
        ] {
            assert!(annotations(&format!("{HEADER}{body}")).is_empty())
        }
    }
    #[test]
    fn projects_reusing_file_sides() {
        let s = format!(
            "\u{feff}--- \"dir/a b.rs\"\t2024-01-02\n+++ b/test.py\tstamp\n@@ -0,0 +1 @@\n+x\n@@ -2,4 +3,4 @@ fn\n\n \n end\r\n-old\n{NOTE}+new\n{NOTE}after\n{HEADER}@@ -1 +0,0 @@\n-gone\n"
        );
        let mut seen = Vec::new();
        let out = diff(
            &s,
            false,
            [RED, GREEN],
            &[],
            |key, name, text| {
                seen.push((key, name.to_owned(), text.to_owned()));
                Ok(vec![Span {
                    start: 0,
                    end: text.len(),
                    style: if key % 2 == 0 { RED } else { GREEN },
                }])
            },
            || false,
        )
        .unwrap();
        check(&s, &out);
        assert_eq!(
            seen,
            [
                (1, "test.py".into(), "x\n".into()),
                (0, "a b.rs".into(), "\n\nend\r\nold".into()),
                (1, "test.py".into(), "\n\nend\r\nnew".into()),
                (2, "old.rs".into(), "gone\n".into())
            ]
        );
    }
    #[test]
    fn new_context_style_and_grapheme_marks() {
        let s = format!("{HEADER}@@ -1,2 +1,2 @@\n context\n-let abcXéz\n+let abcYéz\n");
        let out = diff(
            &s,
            false,
            [RED, GREEN],
            &[],
            |key, _, text| {
                Ok(vec![Span {
                    start: 0,
                    end: text.len(),
                    style: [RED, GREEN][key],
                }])
            },
            || false,
        )
        .unwrap();
        let marked: Vec<_> = out
            .iter()
            .filter(|r| r[2] & UNDERLINE != 0)
            .map(|&[at, n, _]| &s[at as usize..(at + n) as usize])
            .collect();
        assert_eq!(marked, ["X", "Y"]);
        let colors: Vec<_> = out
            .iter()
            .filter(|r| r[0] as usize == s.find("context").unwrap())
            .map(|r| r[2])
            .collect();
        assert_eq!(colors, [GREEN]);
        check(&s, &out);
    }
    #[test]
    fn budgets_and_failed_analysis() {
        let s = format!("{HEADER}@@ -1 +1 @@\n-日\n+本\n");
        for span in [
            Span {
                start: 0,
                end: 1,
                style: 0,
            },
            Span {
                start: 0,
                end: 3,
                style: u32::MAX,
            },
            Span {
                start: 0,
                end: 50,
                style: 0,
            },
        ] {
            assert!(diff(&s, false, [0; 2], &[], |_, _, _| Ok(vec![span]), || false).is_err())
        }
        assert!(diff(&s, false, [0; 2], &[], |_, _, _| unreachable!(), || true).is_err());
        let s = format!("{HEADER}@@ -1,65 +1 @@\n{}+same2\n", "-same1\n".repeat(65));
        let out = annotations(&s);
        assert_eq!(out.len(), 66);
        assert!(out.iter().all(|r| r[1] == 1 && r[2] & UNDERLINE == 0));
    }

    #[test]
    fn reject_invalid_host_and_ordinary_ranges() {
        let s = format!("{HEADER}@@ -1 +1 @@\n-日\n+本\n");
        let span = Span {
            start: 0,
            end: 3,
            style: RED,
        };
        for bad in [
            vec![span, span],
            vec![Span {
                end: s.len() + 1,
                ..span
            }],
            vec![Span {
                end: s.find('日').unwrap() + 1,
                ..span
            }],
        ] {
            assert!(ordinary(&s, &bad).is_err());
            assert!(
                diff(
                    &s,
                    false,
                    [RED, GREEN],
                    &bad,
                    |_, _, _| unreachable!(),
                    || false
                )
                .is_err()
            );
        }
    }

    #[test]
    fn aggregate_work_and_row_limits() {
        let row = format!("{} let x = ", "x".repeat(990));
        let s = format!(
            "{HEADER}@@ -1,3 +1,3 @@\n-{row}1\n-{row}1\n-{row}1\n+{row}2\n+{row}2\n+{row}2\n"
        );
        assert_eq!(annotations(&s).len(), 6);
        let s = format!("{HEADER}@@ -0,0 +1,65534 @@\n{}", "+\n".repeat(65534));
        assert!(annotations(&s).is_empty());
    }
}
