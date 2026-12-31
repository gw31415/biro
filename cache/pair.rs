// Two nested alignments. A token edit script scores a possible match;
// a maximum weight monotone alignment chooses which lines actually pair.
use super::{Kind::*, Line, Span, UNDERLINE};
use unicode_segmentation::UnicodeSegmentation;

const MAX_ROWS: usize = 64;
const MAX_BYTES: usize = 1024;
const MAX_TOKENS: usize = 128;
const WORK: usize = 8_000_000;

#[derive(PartialEq, Clone, Copy)]
enum Class {
    Word,
    Space,
    Punctuation,
}
#[derive(Clone, Copy)]
struct Token<'a> {
    text: &'a str,
    start: usize,
    class: Class,
}
fn tokens<'a>(source: &'a str, row: &Line) -> Result<Option<Vec<Token<'a>>>, ()> {
    let mut out: Vec<Token> = Vec::new();
    let body = row.body();
    let text = &source[body..row.stop];
    if text.len() > MAX_BYTES {
        return Ok(None);
    }
    for (offset, g) in text.grapheme_indices(true) {
        let c = g.chars().next().ok_or(())?;
        let class = if c.is_alphanumeric() || c == '_' {
            Class::Word
        } else if c.is_whitespace() {
            Class::Space
        } else {
            Class::Punctuation
        };
        if let Some(t) = out.last_mut()
            && class != Class::Punctuation
            && t.class == class
        {
            t.text = &source[t.start..body + offset + g.len()];
        } else {
            if out.len() >= MAX_TOKENS {
                return Ok(None);
            }
            out.try_reserve(1).map_err(|_| ())?;
            out.push(Token {
                text: g,
                start: body + offset,
                class,
            });
        }
    }
    Ok(Some(out))
}

// Never trim part of an extended grapheme. Restrict refinement to short
// words, where character-level edits are more useful than whole-token marks.
fn edges(a: Token, b: Token) -> (usize, usize) {
    if a.class != Class::Word || b.class != Class::Word || a.text.len().max(b.text.len()) > 128 {
        return (0, 0);
    }
    let prefix = a
        .text
        .graphemes(true)
        .zip(b.text.graphemes(true))
        .take_while(|(a, b)| a == b)
        .map(|(g, _)| g.len())
        .sum::<usize>();
    let suffix = a.text[prefix..]
        .graphemes(true)
        .rev()
        .zip(b.text[prefix..].graphemes(true).rev())
        .take_while(|(a, b)| a == b)
        .map(|(g, _)| g.len())
        .sum();
    (prefix, suffix)
}

fn mark(out: &mut Vec<Span>, t: Token, (p, s): (usize, usize)) {
    if p + s < t.text.len() {
        out.push(Span {
            start: t.start + p,
            end: t.start + t.text.len() - s,
            style: UNDERLINE,
        })
    }
}

fn zeros<T: Default + Clone>(n: usize) -> Result<Vec<T>, ()> {
    let mut v = Vec::new();
    v.try_reserve_exact(n).map_err(|_| ())?;
    v.resize(n, T::default());
    Ok(v)
}

fn compare(
    a: &[Token],
    b: &[Token],
    mut marks: Option<(&mut Vec<Span>, &mut Vec<Span>)>,
) -> Result<usize, ()> {
    let n = b.len() + 1;
    let mut d: Vec<u16> = zeros((a.len() + 1) * n)?;
    for (j, cell) in d[..n].iter_mut().enumerate() {
        *cell = j as u16
    }
    for (i, x) in a.iter().enumerate() {
        let base = (i + 1) * n;
        d[base] = (i + 1) as u16;
        for (j, y) in b.iter().enumerate() {
            let k = base + j + 1;
            d[k] = (d[k - n - 1] + u16::from(x.text != y.text)).min(1 + d[k - n].min(d[k - 1]));
        }
    }
    let (mut i, mut j) = (a.len(), b.len());
    let distance = d[i * n + j] as usize;
    let mut common = 0;
    let mut word = false;
    while i + j > 0 {
        let k = i * n + j;
        if i > 0 && j > 0 && d[k] == d[k - n - 1] + u16::from(a[i - 1].text != b[j - 1].text) {
            i -= 1;
            j -= 1;
            let (x, y) = (a[i], b[j]);
            if x.text == y.text {
                word |= x.class == Class::Word;
                if x.class != Class::Space {
                    common += x.text.len()
                }
            } else {
                let trim = edges(x, y);
                common += trim.0 + trim.1;
                word |= trim.0 + trim.1 >= 2;
                if let Some((old, new)) = &mut marks {
                    mark(old, x, trim);
                    mark(new, y, trim)
                }
            }
        } else if i > 0 && d[k] == 1 + d[k - n] {
            i -= 1;
            if let Some((old, _)) = &mut marks {
                mark(old, a[i], (0, 0))
            }
        } else {
            j -= 1;
            if let Some((_, new)) = &mut marks {
                mark(new, b[j], (0, 0))
            }
        }
    }
    if let Some((old, new)) = marks {
        old.reverse();
        new.reverse()
    }
    let size = |tokens: &[Token]| {
        tokens
            .iter()
            .filter(|x| x.class != Class::Space)
            .map(|x| x.text.len())
            .sum::<usize>()
    };
    let bytes = size(a).max(size(b)).max(1);
    let count = a.len().max(b.len()).max(1);
    if distance == 0 {
        return Ok(200);
    }
    if !word || (distance * 2 > count && common * 2 < bytes) {
        return Ok(0);
    }
    Ok(100 - distance * 100 / count + common * 100 / bytes)
}

fn align(
    source: &str,
    old: &mut [Line],
    new: &mut [Line],
    budget: &mut usize,
    events: &mut usize,
) -> Result<(), ()> {
    let (m, n) = (old.len(), new.len());
    if m == 0 || n == 0 || m.max(n) > MAX_ROWS {
        return Ok(());
    }
    let mut words = Vec::new();
    words.try_reserve_exact(m + n).map_err(|_| ())?;
    for row in old.iter().chain(new.iter()) {
        let Some(tokens) = tokens(source, row)? else {
            return Ok(());
        };
        words.push(tokens);
    }
    // Bound even repeated comparisons of long equal strings, and charge
    // twice for the second pass which produces selected edit scripts.
    let cost = |range: &[Vec<Token>]| {
        range
            .iter()
            .map(|w| 1 + w.iter().map(|t| 1 + t.text.len()).sum::<usize>())
            .sum::<usize>()
    };
    let work = (2 * cost(&words[..m])).saturating_mul(cost(&words[m..]));
    if work > *budget {
        *budget = 0;
        return Ok(());
    }
    *budget -= work;
    let mut dp: Vec<usize> = zeros((m + 1) * (n + 1))?;
    let mut paired: Vec<bool> = zeros(dp.len())?;
    for i in 0..m {
        for j in 0..n {
            let k = (i + 1) * (n + 1) + j + 1;
            let score = compare(&words[i], &words[m + j], None)?;
            let best = dp[k - 1].max(dp[k - n - 1]);
            let both = dp[k - n - 2] + score;
            paired[k] = score > 0 && both >= best;
            dp[k] = best.max(both);
        }
    }
    let (mut i, mut j) = (m, n);
    let layout = *events >= 3 && !old[m - 1].eof && !new[n - 1].eof;
    let mut matched = false;
    // Trace all the way to the origin. Each skip leaves a hole before
    // the next physical row on the opposite side. Trailing holes need no CVT.
    while i + j > 0 {
        let k = i * (n + 1) + j;
        if paired[k] {
            matched = true;
            i -= 1;
            j -= 1;
            old[i]
                .marks
                .try_reserve_exact(words[i].len())
                .map_err(|_| ())?;
            new[j]
                .marks
                .try_reserve_exact(words[m + j].len())
                .map_err(|_| ())?;
            compare(
                &words[i],
                &words[m + j],
                Some((&mut old[i].marks, &mut new[j].marks)),
            )?;
        } else if i == 0 || (j > 0 && dp[k - 1] >= dp[k - n - 1]) {
            j -= 1;
            if layout && i < m {
                old[i].gap += 1;
            }
        } else {
            i -= 1;
            if layout && j < n {
                new[j].gap += 1;
            }
        }
    }
    if layout {
        let needed = 3 + old.iter().chain(new.iter()).filter(|r| r.gap > 0).count();
        if matched && needed <= *events {
            *events -= needed;
            old[0].column_start = true;
            new[0].column_start = true;
            new[n - 1].column_end = true;
        } else {
            for row in old.iter_mut().chain(new) {
                row.gap = 0;
            }
        }
    }
    Ok(())
}

pub(super) fn runs(
    source: &str,
    rows: &mut [Line],
    mut events: usize,
    expired: &impl Fn() -> bool,
) -> Result<(), ()> {
    let mut work = WORK;
    let mut i = 0;
    while i < rows.len() && work > 0 {
        if expired() {
            return Err(());
        }
        if rows[i].kind != Delete {
            i += 1;
            continue;
        }
        let first = i;
        while i < rows.len() && rows[i].kind == Delete {
            i += 1
        }
        let end = i;
        // Only a validated EOF note can separate the runs. Never skip a
        // header or context line, even when the next hunk starts with +.
        i += usize::from(rows[end - 1].eof);
        let added = i;
        while i < rows.len() && rows[i].kind == Add {
            i += 1
        }
        let (before, after) = rows.split_at_mut(added);
        align(
            source,
            &mut before[first..end],
            &mut after[..i - added],
            &mut work,
            &mut events,
        )?;
    }
    Ok(())
}
