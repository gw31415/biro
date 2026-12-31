// Everything here operates on a validated in-memory document. There is no
// terminal or filesystem access. Blood renders only a complete, valid plan.
#[path = "pair.rs"]
mod pair;
#[path = "patch.rs"]
mod patch;
use std::iter::Peekable;
use unicode_segmentation::{GraphemeIndices, UnicodeSegmentation};
use unicode_width::UnicodeWidthStr;

const UNDERLINE: u32 = 1 << 29;
const SPACE: u32 = u32::MAX;
const LF: u32 = SPACE - 1;
const BAR: u32 = SPACE - 2;
const MAX_RECORDS: usize = 1 << 20;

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
    syntax: [Vec<Span>; 2],
    marks: Vec<Span>,
    partner: Option<usize>,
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
    s >> 30 == 0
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
    remaining: &mut usize,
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
    if spans.len() > *remaining {
        return Err(());
    }
    let mut prev = 0;
    for s in &spans {
        if s.start < prev
            || s.start >= s.end
            || text.get(s.start..s.end).is_none()
            || !valid_style(s.style)
        {
            return Err(());
        }
        prev = s.end;
    }
    let mut offset = 0;
    let mut rest = &spans[..];
    for l in rows.iter_mut().filter(|l| l.kind.on(side)) {
        let start = l.body();
        let stop = offset + l.stop - start;
        while let Some(s) = rest.first() {
            if s.start >= stop {
                break;
            }
            if s.end > offset && stop > offset {
                *remaining = remaining.checked_sub(1).ok_or(())?;
                l.syntax[side].try_reserve(1).map_err(|_| ())?;
                l.syntax[side].push(Span {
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

pub fn ordinary(text: &str, spans: &[Span]) -> Result<Vec<[u32; 3]>, ()> {
    let mut out = Vec::new();
    if spans.is_empty() {
        return Ok(out);
    }
    // Each nonempty record consumes at least one original byte.
    out.try_reserve_exact(text.len().min(2 * spans.len() + 1))
        .map_err(|_| ())?;
    // Round each edge forward to the next grapheme boundary. This assigns
    // the entire cluster the style of its first scalar, even if multiple
    // token edges fall inside it. Adjacent ASCII scalars are safe here:
    // decode never places an edge between CR and LF.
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
    let mut at = 0;
    for span in spans {
        let start = align(span.start);
        let end = align(span.end);
        if at < start {
            out.push([at as u32, (start - at) as u32, 0]);
        }
        if start < end {
            out.push([start as u32, (end - start) as u32, span.style]);
        }
        at = end;
    }
    if at < text.len() {
        out.push([at as u32, (text.len() - at) as u32, 0]);
    }
    Ok(out)
}

struct Plan {
    records: Vec<[u32; 3]>,
    remaining: usize,
    limit: usize,
}
impl Plan {
    fn emit(&mut self, start: u32, len: usize, style: u32) -> Result<(), ()> {
        if len == 0 {
            return Ok(());
        }
        self.remaining = self.remaining.checked_sub(len).ok_or(())?;
        if let Some(last) = self.records.last_mut()
            && last[2] == style
            && ((start < BAR && last[0] < BAR && last[0] + last[1] == start)
                || (start == SPACE && last[0] == SPACE))
        {
            last[1] += len as u32;
            return Ok(());
        }
        if self.records.len() >= self.limit {
            return Err(());
        }
        self.records.try_reserve(1).map_err(|_| ())?;
        self.records.push([start, len as u32, style]);
        Ok(())
    }
}

fn style_at(spans: &mut &[Span], pos: usize) -> u32 {
    while let Some(s) = spans.first() {
        if pos < s.start {
            return 0;
        }
        if pos < s.end {
            return s.style;
        }
        *spans = &spans[1..];
    }
    0
}

// One forward-only cursor per visible cell. Even a tab wider than a
// continuation's available space makes progress across physical rows.
struct Cell<'a> {
    clusters: Peekable<GraphemeIndices<'a>>,
    syntax: &'a [Span],
    marks: &'a [Span],
    base: usize,
    prefix: bool,
    sign: u32,
    first: bool,
    tab: usize,
    tab_style: u32,
    column: usize,
}
impl<'a> Cell<'a> {
    fn new(source: &'a str, l: &'a Line, side: usize, signs: [u32; 2]) -> Self {
        Self {
            base: l.start,
            clusters: source[l.start..l.stop].grapheme_indices(true).peekable(),
            syntax: &l.syntax[side],
            marks: &l.marks,
            prefix: l.kind != Full,
            sign: if matches!(l.kind, Delete | Add) {
                signs[side]
            } else {
                0
            },
            first: true,
            tab: 0,
            tab_style: 0,
            column: 0,
        }
    }
    fn pending(&mut self) -> bool {
        self.first || self.tab != 0 || self.clusters.peek().is_some()
    }
    fn write(&mut self, out: &mut Plan, width: usize) -> Result<usize, ()> {
        let mut used = 0;
        if width != 0 && self.prefix && (!self.first || self.clusters.peek().is_none()) {
            out.emit(SPACE, 1, 0)?;
            used = 1;
        }
        self.first = false;
        loop {
            if self.tab > 0 {
                let spaces = self.tab.min(width - used);
                out.emit(SPACE, spaces, self.tab_style)?;
                self.tab -= spaces;
                used += spaces;
                if self.tab > 0 {
                    break;
                }
            }
            let Some(&(at, g)) = self.clusters.peek() else {
                break;
            };
            let sign = self.prefix && at == 0;
            if width != 0 && g == "\t" {
                let pos = self.base + at;
                self.tab_style = style_at(&mut self.syntax, pos) | style_at(&mut self.marks, pos);
                self.tab = 8 - self.column % 8;
                self.column += self.tab;
                self.clusters.next();
                continue;
            }
            let w = if width == 0 { 0 } else { g.width() };
            if used + w > width {
                if w > width - usize::from(self.prefix) {
                    return Err(());
                }
                break;
            }
            let pos = self.base + at;
            let style = if sign {
                self.sign
            } else {
                style_at(&mut self.syntax, pos) | style_at(&mut self.marks, pos)
            };
            out.emit(pos as u32, g.len(), style)?;
            used += w;
            if !sign {
                self.column += w
            }
            self.clusters.next();
        }
        Ok(used)
    }
}

fn split(
    source: &str,
    old: Option<&Line>,
    new: Option<&Line>,
    width: usize,
    signs: [u32; 2],
    out: &mut Plan,
) -> Result<(), ()> {
    let left = (width - 3) / 2;
    let mut a = old.map(|l| Cell::new(source, l, 0, signs));
    let mut b = new.map(|l| Cell::new(source, l, 1, signs));
    while a.as_mut().is_some_and(Cell::pending) || b.as_mut().is_some_and(Cell::pending) {
        let used = match &mut a {
            Some(cell) => {
                if cell.pending() {
                    cell.write(out, left)?
                } else {
                    0
                }
            }
            _ => 0,
        };
        out.emit(SPACE, left - used + 1, 0)?;
        out.emit(BAR, 1, 0)?;
        if let Some(cell) = &mut b
            && cell.pending()
        {
            out.emit(SPACE, 1, 0)?;
            cell.write(out, left)?;
        }
        out.emit(LF, 1, 0)?;
    }
    Ok(())
}

pub fn diff(
    source: &str,
    width: usize,
    color: bool,
    signs: [u32; 2],
    mut analyze: impl FnMut(usize, &str, &str) -> Result<Vec<Span>, ()>,
    expired: impl Fn() -> bool,
) -> Result<Vec<[u32; 3]>, ()> {
    if source.len() > 1 << 20
        || !(width == 0 || (20..=4096).contains(&width))
        || (!color && width == 0)
    {
        return Ok(vec![]);
    }
    let Some(mut patch) = patch::parse(source)? else {
        return Ok(vec![]);
    };
    let lines = &mut patch.lines;
    let signs = if color { signs } else { [0; 2] };
    if !signs.into_iter().all(valid_style) {
        return Err(());
    }
    if color {
        let mut remaining = MAX_RECORDS;
        let mut file = None;
        let mut names = [String::new(), String::new()];
        for h in patch.hunks {
            if file != Some(h.file) {
                names = patch::names(source, &lines[patch.files[h.file]..])?;
                file = Some(h.file);
            }
            for side in 0..2 {
                if expired() {
                    return Err(());
                }
                project(
                    source,
                    &mut lines[h.rows.clone()],
                    2 * h.file + side,
                    &names[side],
                    &mut analyze,
                    &mut remaining,
                )?;
            }
        }
    }
    pair::runs(source, lines, color, &expired)?;
    let mut out = Plan {
        records: vec![],
        remaining: 16 << 20,
        limit: MAX_RECORDS.min(source.len() * if width == 0 { 1 } else { 4 } + 64),
    };
    let mut i = 0;
    while i < lines.len() {
        if expired() {
            return Err(());
        }
        let l = &lines[i];
        // A plain, unwrapped context or metadata line has no interior
        // style boundary and needs no grapheme traversal.
        if width == 0 && matches!(l.kind, Full | Context) && l.syntax[1].is_empty() {
            out.emit(l.start as u32, l.end - l.start, 0)?;
            i += 1;
        } else if width == 0 || l.kind == Full {
            let mut cell = Cell::new(source, l, usize::from(l.kind != Delete), signs);
            while cell.pending() {
                cell.write(&mut out, width)?;
                if width == 0 {
                    out.emit(l.stop as u32, l.end - l.stop, 0)?
                } else {
                    out.emit(LF, 1, 0)?
                }
            }
            i += 1;
        } else if l.kind == Delete {
            let first = i;
            while i < lines.len() && lines[i].kind == Delete {
                i += 1
            }
            let mut next = i;
            for old in &lines[first..i] {
                if let Some(index) = old.partner {
                    for new in &lines[next..i + index] {
                        split(source, None, Some(new), width, signs, &mut out)?
                    }
                    next = i + index + 1;
                    split(
                        source,
                        Some(old),
                        Some(&lines[next - 1]),
                        width,
                        signs,
                        &mut out,
                    )?;
                } else {
                    split(source, Some(old), None, width, signs, &mut out)?
                }
            }
            i = next;
        } else {
            split(
                source,
                (l.kind == Context).then_some(l),
                Some(l),
                width,
                signs,
                &mut out,
            )?;
            i += 1;
        }
    }
    if expired() {
        return Err(());
    }
    Ok(out.records)
}

#[cfg(test)]
mod tests {
    use super::*;
    const HEADER: &str = "--- old.rs\n+++ new.py\n";
    const NOTE: &str = "\\ No newline at end of file\n";
    const RED: u32 = 0x1000001;
    const GREEN: u32 = 0x1000002;
    fn plan(s: &str, width: usize) -> Vec<[u32; 3]> {
        diff(
            s,
            width,
            false,
            [RED, GREEN],
            |_, _, _| panic!("analysis with color off"),
            || false,
        )
        .unwrap()
    }
    fn render(s: &str, plan: &[[u32; 3]]) -> String {
        let mut out = String::new();
        for &[at, len, style] in plan {
            assert!(len > 0 && valid_style(style));
            match at {
                SPACE => out.push_str(&" ".repeat(len as usize)),
                LF => out.push('\n'),
                BAR => out.push('|'),
                _ => out.push_str(&s[at as usize..(at + len) as usize]),
            }
        }
        out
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
            [
                [0, end as u32, RED],
                [end as u32, 1, 0],
                [(end + 1) as u32, 3, RED],
                [(end + 4) as u32, 1, 0],
            ]
        );
    }
    #[test]
    fn expanded_tab_retains_style_on_continuation() {
        let s = format!("{HEADER}@@ -1 +1 @@\n-\tlet x = 1;\n+        let x = 1;\n");
        let out = diff(
            &s,
            20,
            true,
            [RED, GREEN],
            |_, _, _| {
                Ok(vec![Span {
                    start: 0,
                    end: 1,
                    style: RED,
                }])
            },
            || false,
        )
        .unwrap();
        let spaces: Vec<_> = out
            .iter()
            .filter(|r| r[0] == SPACE && r[2] != 0)
            .copied()
            .collect();
        assert_eq!(
            spaces,
            [[SPACE, 7, RED | UNDERLINE], [SPACE, 1, RED | UNDERLINE]]
        );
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
                diff(&s, 40, true, [0; 2], |_, _, _| panic!("{body}"), || false)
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
            assert!(plan(&format!("{HEADER}{body}"), 40).is_empty())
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
            0,
            true,
            [RED, GREEN],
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
        assert_eq!(render(&s, &out), s);
        assert_eq!(
            seen,
            [
                (1, "test.py".into(), "x\n".into()),
                (0, "a b.rs".into(), "\n\nend\r\nold".into()),
                (1, "test.py".into(), "\n\nend\r\nnew".into()),
                (2, "old.rs".into(), "gone\n".into())
            ]
        );
        let split = render(&s, &plan(&s, 60));
        assert!(!split.contains('\r'));
        assert!(split.contains(&format!("|\n{NOTE}")));
        assert!(split.contains(&format!("+new\n{NOTE}after\n")));
    }
    #[test]
    fn two_context_styles_and_grapheme_marks() {
        let s = format!("{HEADER}@@ -1,2 +1,2 @@\n context\n-let abcXéz\n+let abcYéz\n");
        for width in [0, 40] {
            let out = diff(
                &s,
                width,
                true,
                [RED, GREEN],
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
            if width == 0 {
                assert_eq!(colors, [GREEN]);
                assert_eq!(render(&s, &out), s)
            } else {
                assert_eq!(colors, [RED, GREEN])
            }
        }
    }
    #[test]
    fn wrapping_and_monotone_pairing() {
        let s = format!(
            "intro\t日本\n{HEADER}@@ -1,3 +1,3 @@\n-obsolete\n-let a = 1;\n+let a = 2;\n+fresh\n １２３👩‍💻é\tfinish\nend"
        );
        let wide = render(&s, &plan(&s, 50));
        assert_eq!(wide.lines().filter(|l| l.contains('|')).count(), 4);
        assert!(
            wide.lines()
                .any(|l| l.contains("-let") && l.contains("+let"))
        );
        for width in 20..=55 {
            let out = plan(&s, width);
            assert!(out.iter().all(|r| r[2] == 0));
            let text = render(&s, &out);
            assert!(!text.contains('\t') && text.ends_with("end\n"));
            assert!(text.lines().all(|line| line.width() <= width));
            for g in ["👩‍💻", "é"] {
                assert_eq!(text.matches(g).count(), 2)
            }
        }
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
            assert!(diff(&s, 40, true, [0; 2], |_, _, _| Ok(vec![span]), || false).is_err())
        }
        assert!(diff(&s, 40, false, [0; 2], |_, _, _| unreachable!(), || true).is_err());
        let s = format!("{HEADER}@@ -1,65 +1 @@\n{}+same\n", "-same\n".repeat(65));
        assert_eq!(render(&s, &plan(&s, 40)).matches('|').count(), 66);
        let s = format!("{HEADER}@@ -0,0 +1,9000 @@\n{}", "+x\n".repeat(9000));
        assert!(diff(&s, 4096, false, [0; 2], |_, _, _| unreachable!(), || false).is_err());
    }

    #[test]
    fn reconstruct_each_side_across_wraps() {
        // Independent oracle of source offsets: discard generated characters
        // and inspect actual source references on either side of each bar.
        let chunks = [
            (" １２３👩‍💻", 3),
            ("-first value = 1;", 1),
            ("-discard", 1),
            ("-last value = 2;", 1),
            ("+first value = 3;", 2),
            ("+insert", 2),
            ("+last value = 4;", 2),
            (" こんにちは世界", 3),
            ("-again", 1),
            ("-extra", 1),
            ("+again", 2),
        ];
        let mut s = format!("intro\n{HEADER}@@ -1,7 +1,6 @@\n");
        let mut expected = [vec![], vec![]];
        for (line, mask) in chunks {
            for (side, bytes) in expected.iter_mut().enumerate() {
                if mask & (1 << side) != 0 {
                    bytes.extend(s.len()..s.len() + line.len())
                }
            }
            s.push_str(line);
            s.push('\n');
        }
        let note = s.len();
        s.push_str(NOTE);
        for width in 20..=80 {
            let records = plan(&s, width);
            assert!(!records.is_empty());
            let mut actual = [vec![], vec![]];
            let mut side = 0;
            let mut last = None;
            for [at, len, _] in records {
                match at {
                    BAR => side = 1,
                    LF => side = 0,
                    SPACE => {}
                    _ => {
                        let pos = at as usize;
                        if pos >= expected[0][0] && pos < note {
                            actual[side].extend(pos..pos + len as usize);
                            last = Some(pos + len as usize);
                        }
                        if pos == note {
                            assert_eq!(last, Some(note - 1))
                        }
                    }
                }
            }
            assert_eq!(actual, expected, "width {width}");
        }
    }

    #[test]
    fn context_wraps_at_the_same_cluster() {
        let body = "     println!(\"やあ、{color}！\");";
        let s = format!("{HEADER}@@ -1,2 +1,2 @@\n{body}\n-x\n+y\n");
        let text = render(&s, &plan(&s, 62));
        for row in text.lines().skip(3).take(2) {
            let (a, b) = row.split_once(" | ").unwrap();
            assert_eq!(a.trim_end(), b.trim_end());
        }
    }

    #[test]
    fn aggregate_work_and_row_limits() {
        let row = "x".repeat(1000);
        let s =
            format!("{HEADER}@@ -1,3 +1,3 @@\n-{row}\n-{row}\n-{row}\n+{row}\n+{row}\n+{row}\n");
        assert_eq!(render(&s, &plan(&s, 4096)).matches('|').count(), 6);
        let s = format!("{HEADER}@@ -0,0 +1,65534 @@\n{}", "+\n".repeat(65534));
        assert!(plan(&s, 40).is_empty());
    }
}
