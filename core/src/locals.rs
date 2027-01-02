//! Registers and flags in the C++ function's own variables, between the places where the whole state has to be in
//! ArmContext: calls, safe points, returns, a change of mode, the check that the code is still there. There the compiler
//! cannot keep a value in a register of the host's if every store of the game might be a store into ArmContext, and every
//! slow access might change it.
//!
//! The backend writes a function's text with marks where the state is wanted; here the text's own words say which register
//! each place reads and writes, and from that follow what a mark has to store (what may have been written since the last
//! time) and what has to be read again (what somebody still reads, or stores).
use std::collections::HashMap;

/// Everything written is stored: the state is whole from here on, and stays so until something is written.
pub const SAVE: char = '\u{1}';
/// The same on a way that ends here, or that is hardly ever taken: the text after it goes on as if it were not there.
pub const SAVE_ASIDE: char = '\u{2}';
/// The state was changed by others: what is needed of it is read again. On the way after `SAVE`...
pub const LOAD: char = '\u{4}';
/// ... and on the one after `SAVE_ASIDE`.
pub const LOAD_ASIDE: char = '\u{3}';
/// The state is looked at, not stored: what a `SAVE_ASIDE` here would store goes into a copy of ArmContext, `b_`.
pub const LOOK: char = '\u{5}';

const NAMES: [&str; 19] =
    ["r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12", "r13", "r14", "fn", "fz", "fc", "fv"];
const PLACES: [&str; 19] = [
    "c.r[0]", "c.r[1]", "c.r[2]", "c.r[3]", "c.r[4]", "c.r[5]", "c.r[6]", "c.r[7]", "c.r[8]", "c.r[9]", "c.r[10]", "c.r[11]", "c.r[12]",
    "c.r[13]", "c.r[14]", "c.n", "c.z", "c.c", "c.v",
];

/// One instruction's text, with marks.
pub struct Line {
    pub text: String,
    /// It may do nothing (a condition).
    pub maybe: bool,
    /// The next one can follow it.
    pub falls: bool,
}

#[derive(Debug)]
enum Item {
    Text(String, u32, u32),
    Mark(char, u32),
}

fn word(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_'
}

/// The same with the variables' names in the place of ArmContext's fields.
fn renamed(t: &str) -> String {
    let (s, mut o, mut at) = (t.as_bytes(), String::with_capacity(t.len()), 0);
    while let Some(k) = t[at..].find("c.") {
        let k = at + k;
        o.push_str(&t[at..k]);
        at = k + 2;
        if k > 0 && word(s[k - 1]) {
            o.push_str("c.");
            continue;
        }
        let rest = &t[at..];
        let end = |n: usize| !rest.as_bytes().get(n).is_some_and(|&c| word(c));
        if let Some(n) = rest.strip_prefix("r[").and_then(|r| r.split(']').next()).filter(|n| n.parse::<u8>().is_ok_and(|n| n < 15)) {
            o.push('r');
            o.push_str(n);
            at += n.len() + 3;
        } else if let Some(f) = rest.chars().next().filter(|f| "nzcv".contains(*f) && end(1)) {
            o.push('f');
            o.push(f);
            at += 1;
        } else {
            o.push_str("c.");
        }
    }
    o.push_str(&t[at..]);
    o
}

/// (the variables read, those written) by a text.
fn used(t: &str) -> (u32, u32) {
    let s = t.as_bytes();
    let (mut reads, mut writes, mut at) = (0, 0, 0);
    while at < s.len() {
        if !word(s[at]) {
            at += 1;
            continue;
        }
        let from = at;
        while at < s.len() && word(s[at]) {
            at += 1;
        }
        if let Some(k) = NAMES.iter().position(|n| *n == &t[from..at]) {
            let rest = t[at..].trim_start();
            if rest.starts_with('=') && !rest.starts_with("==") { writes |= 1 << k } else { reads |= 1 << k }
        }
    }
    (reads, writes)
}

fn labels(t: &str) -> impl Iterator<Item = u32> + '_ {
    t.split("goto L_").skip(1).filter_map(|r| u32::from_str_radix(r.get(..8)?, 16).ok())
}

/// What was written and not stored, put into the copy `b_`.
fn look(set: u32) -> String {
    (0..NAMES.len()).filter(|k| set >> k & 1 != 0).map(|k| format!("b_.{} = {}; ", &PLACES[k][2..], NAMES[k])).collect()
}

fn copies(set: u32, store: bool) -> String {
    let one = |k: usize| if store { format!("{} = {}; ", PLACES[k], NAMES[k]) } else { format!("{} = {}; ", NAMES[k], PLACES[k]) };
    (0..NAMES.len()).filter(|k| set >> k & 1 != 0).map(one).collect()
}

/// The declarations, and each line's text without its marks. `at`: each line's address; `entry`: where it begins.
pub fn place(lines: Vec<Line>, at: &[u32], entry: u32) -> (String, Vec<String>) {
    let of: HashMap<u32, usize> = at.iter().enumerate().map(|(k, a)| (*a, k)).collect();
    let mut items: Vec<Vec<Item>> = Vec::with_capacity(lines.len());
    let mut next: Vec<Vec<usize>> = Vec::with_capacity(lines.len());
    for (k, l) in lines.iter().enumerate() {
        let mut v = Vec::new();
        let mut rest = l.text.as_str();
        loop {
            let end = rest.find([SAVE, SAVE_ASIDE, LOAD, LOAD_ASIDE, LOOK]);
            let t = renamed(&rest[..end.unwrap_or(rest.len())]);
            let (r, w) = used(&t);
            v.push(Item::Text(t, r, w));
            let Some(e) = end else { break };
            v.push(Item::Mark(rest[e..].chars().next().unwrap(), 0));
            rest = &rest[e + 1..];
        }
        items.push(v);
        let mut to: Vec<usize> = labels(&l.text).filter_map(|a| of.get(&a).copied()).collect();
        if l.falls && k + 1 < lines.len() {
            to.push(k + 1);
        }
        next.push(to);
    }
    let first = of[&entry];
    // what may have been written and not stored, forwards
    let mut before = vec![0u32; items.len()];
    let mut seen = vec![false; items.len()];
    let mut todo = vec![first];
    seen[first] = true;
    while let Some(k) = todo.pop() {
        let mut d = before[k];
        for i in &mut items[k] {
            match i {
                Item::Text(_, _, w) => d |= *w,
                Item::Mark(SAVE, set) => {
                    *set = d;
                    if !lines[k].maybe {
                        d = 0;
                    }
                }
                Item::Mark(SAVE_ASIDE | LOOK, set) => *set = d,
                Item::Mark(..) => {}
            }
        }
        for &n in &next[k] {
            if !seen[n] || d & !before[n] != 0 {
                seen[n] = true;
                before[n] |= d;
                todo.push(n);
            }
        }
    }
    // what is still read, or stored, backwards
    let mut live = vec![0u32; items.len()];
    loop {
        let mut changed = false;
        for k in (0..items.len()).rev() {
            let mut l = next[k].iter().fold(0, |l, &n| l | live[n]);
            for i in items[k].iter_mut().rev() {
                match i {
                    Item::Text(_, r, w) => l = if lines[k].maybe { l | *r } else { l & !*w | *r },
                    Item::Mark(SAVE | SAVE_ASIDE | LOOK, set) => l |= *set,
                    Item::Mark(how, set) => {
                        *set = l;
                        if *how == LOAD && !lines[k].maybe {
                            l = 0;
                        }
                    }
                }
            }
            changed |= l != live[k];
            live[k] = l;
        }
        if !changed {
            break;
        }
    }
    let all = items.iter().flatten().fold(0, |a, i| if let Item::Text(_, r, w) = i { a | r | w } else { a });
    let mut head = String::new();
    for k in (0..NAMES.len()).filter(|k| all >> k & 1 != 0) {
        head.push_str(if head.is_empty() { "    uint32_t " } else { ", " });
        head.push_str(NAMES[k]);
        if live[first] >> k & 1 != 0 {
            head.push_str(" = ");
            head.push_str(PLACES[k]);
        }
    }
    if !head.is_empty() {
        head.push_str(";\n");
    }
    let text = |v: Vec<Item>| {
        v.into_iter().map(|i| match i {
            Item::Text(t, ..) => t,
            Item::Mark(LOOK, set) => look(set),
            Item::Mark(how, set) => copies(set, how == SAVE || how == SAVE_ASIDE),
        }).collect()
    };
    (head, items.into_iter().map(text).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(text: &str) -> Line {
        Line { text: text.into(), maybe: text.starts_with("if ("), falls: !text.contains("return;") || text.starts_with("if (") }
    }

    fn placed(lines: &[&str]) -> (String, Vec<String>) {
        let at: Vec<u32> = (0..lines.len() as u32).map(|k| 0x100 + 4 * k).collect();
        place(lines.iter().map(|l| line(l)).collect(), &at, 0x100)
    }

    #[test]
    fn names_and_what_is_no_register() {
        assert_eq!(renamed("c.r[1] = c.r[14] + c.c; c.pc = x; arc.n; c.q = 1; c.budget; if (!c.z) c.r[15]"),
                   "r1 = r14 + fc; c.pc = x; arc.n; c.q = 1; c.budget; if (!fz) c.r[15]");
        assert_eq!(used("r1 = r2; fz = r == 0; if (r3 == r4)"), (1 << 2 | 1 << 3 | 1 << 4, 1 << 1 | 1 << 16));
    }

    #[test]
    fn a_call_stores_what_was_written_and_reads_what_is_wanted() {
        let (head, t) = placed(&["c.r[4] = c.r[0];", "c.r[14] = 1; \u{1}f(c); \u{4}", "c.r[0] = c.r[0] + c.r[4];", "c.pc = c.r[14]; \u{2}return;"]);
        assert_eq!(head, "    uint32_t r0 = c.r[0], r4, r14;\n");
        assert_eq!(t[1], "r14 = 1; c.r[4] = r4; c.r[14] = r14; f(c); r0 = c.r[0]; r4 = c.r[4]; r14 = c.r[14]; ");
        assert_eq!(t[3], "c.pc = r14; c.r[0] = r0; return;");      // (r4 and r14 are as the call left them)
    }

    #[test]
    fn a_call_that_may_not_be_made_leaves_the_rest_to_be_stored() {
        let (_, t) = placed(&["c.r[1] = 5;", "if (c.z) { \u{1}f(c); \u{4} }", "\u{2}return;"]);
        assert_eq!(t[1], "if (fz) { c.r[1] = r1; f(c); r1 = c.r[1];  }");    // (stored again below: it has to be right on both ways)
        assert_eq!(t[2], "c.r[1] = r1; return;");
    }

    #[test]
    fn a_register_stored_after_a_join_is_right_on_every_way() {
        // r2 is written on one way alone, after a call on the other: there it has to be read back before it is stored
        let (head, t) = placed(&["if (c.z) { goto L_0000010C; }", "\u{1}f(c); \u{4}", "goto L_00000110;", "c.r[2] = 1;", "\u{2}return;"]);
        assert_eq!(t[1], "f(c); r2 = c.r[2]; ");
        assert_eq!((head.as_str(), t[4].as_str()), ("    uint32_t r2, fz = c.z;\n", "c.r[2] = r2; return;"));
    }

    #[test]
    fn a_loop_keeps_its_registers_but_at_a_safe_point_that_is_taken() {
        let poll = "if (!c.z) { if (--c.budget < 0) { \u{2}arm_poll(c); \u{3}} goto L_00000100; }";
        let (_, t) = placed(&["c.r[0] = c.r[0] - 1; c.z = c.r[0] == 0;", poll, "\u{2}return;"]);
        assert!(t[1].contains("{ c.r[0] = r0; c.z = fz; arm_poll(c); r0 = c.r[0]; fz = c.z; } goto"), "{}", t[1]);
        assert_eq!(t[2], "c.r[0] = r0; c.z = fz; return;");
    }
}
