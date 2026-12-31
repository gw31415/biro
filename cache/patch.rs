// Unified diff structure. The source is immutable. Only physical lines occupy
// memory; numbers in a header are used strictly for checked arithmetic.
use super::{Kind::*, Line};
use std::ops::Range;

pub(super) struct Hunk {
    pub rows: Range<usize>,
    pub file: usize,
}
pub(super) struct Patch {
    pub lines: Vec<Line>,
    pub files: Vec<usize>,
    pub hunks: Vec<Hunk>,
}

fn number(s: &str) -> Option<usize> {
    if !s.as_bytes().iter().all(u8::is_ascii_digit) {
        return None;
    }
    s.parse().ok()
}

fn interval(s: &str) -> Option<Range<usize>> {
    let (start, count) = s.split_once(',').unwrap_or((s, "1"));
    let n = number(count)?;
    let first = number(start)?.checked_sub(usize::from(n != 0))?;
    Some(first..first.checked_add(n)?)
}

fn header(s: &str) -> Option<[Range<usize>; 2]> {
    let (ranges, tail) = s.strip_prefix("@@ -")?.split_once(" @@")?;
    if !tail.is_empty() && !tail.starts_with([' ', '\t']) {
        return None;
    }
    let (a, b) = ranges.split_once(" +")?;
    Some([interval(a)?, interval(b)?])
}

// C-style quoting handles paths containing special characters, including UTF-8 bytes
// represented as octal escapes. A malformed name disables the hint only.
fn basename(field: &str) -> Result<String, ()> {
    let mut raw = Vec::new();
    if field.starts_with('"') {
        raw.try_reserve_exact(field.len()).map_err(|_| ())?
    }
    let leaf = decode(field, &mut raw).unwrap_or_default();
    let mut name = String::new();
    name.try_reserve_exact(leaf.len()).map_err(|_| ())?;
    name.push_str(leaf);
    Ok(name)
}

pub(super) fn names(source: &str, rows: &[Line]) -> Result<[String; 2], ()> {
    let field = |l: &Line| {
        let raw = &source[l.start..l.stop];
        let header = if l.start == 0 {
            raw.strip_prefix('\u{feff}').unwrap_or(raw)
        } else {
            raw
        };
        &header[4..]
    };
    Ok([basename(field(&rows[0]))?, basename(field(&rows[1]))?])
}

fn decode<'a>(field: &'a str, raw: &'a mut Vec<u8>) -> Option<&'a str> {
    let field = field.split('\t').next()?;
    let name = if let Some(quoted) = field.strip_prefix('"') {
        let mut bytes = quoted.strip_suffix('"')?.bytes();
        while let Some(b) = bytes.next() {
            raw.push(match b {
                b'"' => return None,
                b'\\' => match bytes.next()? {
                    c @ (b'"' | b'\\') => c,
                    a @ b'0'..=b'3' => {
                        let mut digit = || bytes.next()?.checked_sub(b'0').filter(|&v| v < 8);
                        (a - b'0') * 64 + digit()? * 8 + digit()?
                    }
                    _ => return None,
                },
                c => c,
            });
        }
        std::str::from_utf8(raw).ok()?
    } else {
        field
    };
    let leaf = name.rsplit('/').next()?;
    if name == "/dev/null"
        || matches!(leaf, "" | "." | "..")
        || leaf.len() > 255
        || leaf.contains('\\')
        || name.chars().any(char::is_control)
    {
        return None;
    }
    Some(leaf)
}

const NOTE: &str = "\\ No newline at end of file";

pub(super) fn parse(source: &str) -> Result<Option<Patch>, ()> {
    let count = source.split_inclusive('\n').count();
    if count > 65536 {
        return Ok(None);
    }
    let mut lines = Vec::new();
    lines.try_reserve_exact(count).map_err(|_| ())?;
    let mut start = 0;
    for raw in source.split_inclusive('\n') {
        let text = raw
            .strip_suffix("\r\n")
            .or_else(|| raw.strip_suffix('\n'))
            .unwrap_or(raw);
        if text.contains('\r') {
            return Ok(None);
        }
        lines.push(Line {
            start,
            stop: start + text.len(),
            end: start + raw.len(),
            kind: Full,
            eof: false,
            ..Default::default()
        });
        start += raw.len();
    }
    let mut patch = Patch {
        lines,
        files: Vec::new(),
        hunks: Vec::new(),
    };
    patch
        .files
        .try_reserve_exact((count / 4 + 1).min(256))
        .map_err(|_| ())?;
    patch
        .hunks
        .try_reserve_exact((count / 2).min(1024))
        .map_err(|_| ())?;
    if structure(source, &mut patch).is_none() {
        return Ok(None);
    }
    Ok(Some(patch))
}

fn structure(source: &str, p: &mut Patch) -> Option<()> {
    let lines = &mut p.lines;
    let text = |row: &Line| {
        let raw = &source[row.start..row.stop];
        if row.start == 0 {
            raw.strip_prefix('\u{feff}').unwrap_or(raw)
        } else {
            raw
        }
    };
    let pair = |rows: &[Line]| {
        rows.len() >= 2 && text(&rows[0]).starts_with("--- ") && text(&rows[1]).starts_with("+++ ")
    };
    let mut i = 0;
    let mut previous = [0; 2];
    let mut closed = [false; 2];
    let mut active = false;
    while i < lines.len() {
        let s = text(&lines[i]);
        if s.starts_with("\\ ") {
            return None;
        }
        if pair(&lines[i..]) {
            if p.files.len() >= 256 || s.len() == 4 || text(&lines[i + 1]).len() == 4 {
                return None;
            }
            p.files.push(i);
            previous = [0; 2];
            closed = [false; 2];
            active = true;
            i += 2;
            if !text(lines.get(i)?).starts_with("@@") {
                return None;
            }
            continue;
        }
        if !s.starts_with("@@") {
            // After the declared body a further signed row would be an
            // overrun. Plain descriptive text may separate complete patches.
            if s.starts_with("--- ")
                || s.starts_with("+++ ")
                || (active && s.starts_with(['+', '-', ' ']))
            {
                return None;
            }
            if !s.is_empty() {
                active = false
            }
            i += 1;
            continue;
        }
        if !active || p.hunks.len() >= 1024 {
            return None;
        }
        let ranges = header(s)?;
        let gap = ranges[0].start.checked_sub(previous[0])?;
        if ranges[1].start.checked_sub(previous[1])? != gap || (gap > 0 && closed.contains(&true)) {
            return None;
        }
        previous = [ranges[0].end, ranges[1].end];
        let mut left = [ranges[0].len(), ranges[1].len()];
        i += 1;
        let first = i;
        let mut last = Full;
        while left != [0, 0] {
            let body = text(lines.get(i)?);
            if lines[i].end == lines[i].stop {
                return None;
            }
            if pair(&lines[i..]) && lines.get(i + 2).is_some_and(|l| text(l).starts_with("@@")) {
                return None;
            }
            let kind = match body.as_bytes().first() {
                Some(b'-') if last != Add => Delete,
                Some(b'+') => Add,
                Some(b' ') | None => Context,
                _ => return None,
            };
            let note = lines.get(i + 1).is_some_and(|l| text(l) == NOTE);
            if note && &source[lines[i].stop..lines[i].end] != "\n" {
                return None;
            }
            for side in 0..2 {
                if kind.on(side) {
                    if closed[side] {
                        return None;
                    }
                    left[side] = left[side].checked_sub(1)?;
                    closed[side] = note;
                }
            }
            lines[i].kind = kind;
            lines[i].eof = note;
            last = kind;
            i += 1 + usize::from(note);
        }
        if !lines[first..i]
            .iter()
            .any(|row| matches!(row.kind, Delete | Add))
        {
            return None;
        }
        p.hunks.push(Hunk {
            rows: first..i,
            file: p.files.len() - 1,
        });
    }
    (!p.hunks.is_empty()).then_some(())
}
