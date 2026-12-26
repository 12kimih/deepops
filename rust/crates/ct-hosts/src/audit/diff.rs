//! The difference of two texts as a unified diff, the lines and hunks Python's `difflib` gives.

use std::collections::HashMap;
use std::ops::Range;

/// Unchanged lines shown around a change.
const CONTEXT: usize = 3;
/// In a text of so many lines, a line that makes up more than a hundredth of it says nothing of
/// where a match is.
const POPULAR_FROM: usize = 200;

/// A run of equal lines: where it starts in each text, and how long it is.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Match {
    a: usize,
    b: usize,
    size: usize,
}

/// A stretch of both texts, and whether it is the same in them.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Stretch {
    same: bool,
    a: Range<usize>,
    b: Range<usize>,
}

struct Matcher<'t> {
    a: &'t [&'t str],
    b: &'t [&'t str],
    /// Where each line of `b` is, the popular ones left out.
    places: HashMap<&'t str, Vec<usize>>,
}

impl<'t> Matcher<'t> {
    fn new(a: &'t [&'t str], b: &'t [&'t str]) -> Self {
        let mut places: HashMap<&str, Vec<usize>> = HashMap::new();
        for (at, line) in b.iter().enumerate() {
            places.entry(line).or_default().push(at);
        }
        if b.len() >= POPULAR_FROM {
            let most = b.len().div_euclid(100) + 1;
            places.retain(|_, own| own.len() <= most);
        }
        Matcher { a, b, places }
    }

    /// The longest run of equal lines in a part of both texts, the first of equals.
    fn longest(&self, a: &Range<usize>, b: &Range<usize>) -> Match {
        let mut best = Match {
            a: a.start,
            b: b.start,
            size: 0,
        };
        // How long the run is that ends at each line of `b` and the last line of `a`.
        let mut runs: HashMap<usize, usize> = HashMap::new();
        for i in a.clone() {
            let mut next = HashMap::new();
            let places = self.a.get(i).and_then(|line| self.places.get(line));
            let within = places.into_iter().flatten().copied();
            for j in within.filter(|j| b.contains(j)) {
                let before = j.checked_sub(1).and_then(|before| runs.get(&before));
                let size = before.copied().unwrap_or(0) + 1;
                next.insert(j, size);
                if size > best.size {
                    best = Match {
                        a: i + 1 - size,
                        b: j + 1 - size,
                        size,
                    };
                }
            }
            runs = next;
        }
        // Popular lines beside the run belong to it.
        while best.a > a.start
            && best.b > b.start
            && self.a.get(best.a - 1) == self.b.get(best.b - 1)
        {
            best.a -= 1;
            best.b -= 1;
            best.size += 1;
        }
        while best.a + best.size < a.end
            && best.b + best.size < b.end
            && self.a.get(best.a + best.size) == self.b.get(best.b + best.size)
        {
            best.size += 1;
        }
        best
    }

    /// Every run of equal lines, neighbours joined, in order; the last is empty, at both ends.
    fn matches(&self) -> Vec<Match> {
        let mut left = vec![(0..self.a.len(), 0..self.b.len())];
        let mut found = Vec::new();
        while let Some((a, b)) = left.pop() {
            let own = self.longest(&a, &b);
            if own.size == 0 {
                continue;
            }
            found.push(own);
            if a.start < own.a && b.start < own.b {
                left.push((a.start..own.a, b.start..own.b));
            }
            let end = (own.a + own.size, own.b + own.size);
            if end.0 < a.end && end.1 < b.end {
                left.push((end.0..a.end, end.1..b.end));
            }
        }
        found.sort_unstable();
        let mut joined: Vec<Match> = Vec::new();
        for own in found {
            match joined.last_mut() {
                Some(last) if last.a + last.size == own.a && last.b + last.size == own.b => {
                    last.size += own.size;
                }
                _ => joined.push(own),
            }
        }
        joined.push(Match {
            a: self.a.len(),
            b: self.b.len(),
            size: 0,
        });
        joined
    }

    fn stretches(&self) -> Vec<Stretch> {
        let (mut a, mut b) = (0, 0);
        let mut found = Vec::new();
        for own in self.matches() {
            if a < own.a || b < own.b {
                found.push(Stretch {
                    same: false,
                    a: a..own.a,
                    b: b..own.b,
                });
            }
            (a, b) = (own.a + own.size, own.b + own.size);
            if own.size > 0 {
                found.push(Stretch {
                    same: true,
                    a: own.a..a,
                    b: own.b..b,
                });
            }
        }
        found
    }

    /// The changes with their context, those near each other together.
    fn hunks(&self) -> Vec<Vec<Stretch>> {
        let mut stretches = self.stretches();
        let shorten_start = |own: &mut Stretch| {
            own.a.start = own.a.start.max(own.a.end.saturating_sub(CONTEXT));
            own.b.start = own.b.start.max(own.b.end.saturating_sub(CONTEXT));
        };
        let shorten_end = |own: &mut Stretch| {
            own.a.end = own.a.end.min(own.a.start + CONTEXT);
            own.b.end = own.b.end.min(own.b.start + CONTEXT);
        };
        if let Some(first) = stretches.first_mut().filter(|own| own.same) {
            shorten_start(first);
        }
        if let Some(last) = stretches.last_mut().filter(|own| own.same) {
            shorten_end(last);
        }
        let mut hunks = Vec::new();
        let mut hunk: Vec<Stretch> = Vec::new();
        for mut own in stretches {
            if own.same && own.a.len() > 2 * CONTEXT {
                let mut end = own.clone();
                shorten_end(&mut end);
                hunk.push(end);
                hunks.push(std::mem::take(&mut hunk));
                shorten_start(&mut own);
            }
            hunk.push(own);
        }
        hunks.push(hunk);
        hunks.retain(|hunk| hunk.iter().any(|own| !own.same));
        hunks
    }
}

/// A hunk's lines of one text: "3,7", "3" for one line, "2,0" for none after line 2.
fn numbered(lines: &Range<usize>) -> String {
    match lines.len() {
        1 => (lines.start + 1).to_string(),
        0 => format!("{},0", lines.start),
        count => format!("{},{count}", lines.start + 1),
    }
}

/// The lines of the difference from a text to another; none where they are the same.
pub(super) fn unified(a: &[&str], b: &[&str], from: &str, to: &str) -> Vec<String> {
    let mut out = Vec::new();
    for hunk in Matcher::new(a, b).hunks() {
        let (Some(first), Some(last)) = (hunk.first(), hunk.last()) else {
            continue;
        };
        if out.is_empty() {
            out.extend([format!("--- {from}"), format!("+++ {to}")]);
        }
        let (of_a, of_b) = (first.a.start..last.a.end, first.b.start..last.b.end);
        out.push(format!("@@ -{} +{} @@", numbered(&of_a), numbered(&of_b)));
        for own in hunk {
            let (old, new) = (
                a.get(own.a).unwrap_or_default(),
                b.get(own.b).unwrap_or_default(),
            );
            if own.same {
                out.extend(old.iter().map(|line| format!(" {line}")));
            } else {
                out.extend(old.iter().map(|line| format!("-{line}")));
                out.extend(new.iter().map(|line| format!("+{line}")));
            }
        }
    }
    out
}
