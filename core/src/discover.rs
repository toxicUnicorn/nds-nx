//! The functions of a program, found from its entry: a descent through each one's code, the calls and
//! jumps it makes, the switches it goes through, the pointers its data holds. The rules are
//! ndskit/recomp/discover.py's, whose first lines tell them at length; both take everything in the
//! same order, so that what they find can be compared.
use crate::arm::{Arch, Exchange, Insn, Mode, Op, Shift, AL};
use crate::memory::{Loaded, Map, Marks, Memory, Set};
use std::sync::Arc;

/// An address and its state: true for Thumb.
pub type Place = (u32, bool);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    Return,
    Call,
    Jump,
    /// Its targets are in `Program::switches`.
    Switch,
}

/// What an instruction that writes pc from a value was taken for.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Site {
    pub kind: Kind,
    /// Where it goes when that is known, bit 0 for Thumb.
    pub target: Option<u32>,
    /// Where lr points, when it does: a call, or a switch that is one.
    pub back: Option<u32>,
}

#[derive(Clone, Debug, Default)]
pub struct Function {
    pub entry: u32,
    pub thumb: bool,
    /// The addresses of its instructions, in order.
    pub code: Vec<u32>,
    pub calls: Vec<Place>,
    pub tails: Vec<Place>,
    /// Its descent met data, an undefined instruction, or the end of the program.
    pub conflict: bool,
    pub sites: Map<u32, Site>,
}

impl Function {
    pub fn has(&self, a: u32) -> bool {
        self.code.binary_search(&a).is_ok()
    }

    pub fn key(&self) -> u32 {
        self.entry | self.thumb as u32
    }

    fn insns<'a>(&'a self, mem: &'a Memory) -> impl Iterator<Item = Insn> + 'a {
        self.code.iter().filter_map(|&a| mem.insn(a, self.thumb))
    }
}

/// A descent with all it asked and all it did, so that it can stand for the same descent later: it holds
/// while the answers would be the same.
struct Walk {
    f: Arc<Function>,
    /// Addresses met that were no entries, and entries it stopped at.
    met: Vec<u32>,
    cuts: Vec<u32>,
    /// Addresses asked whether they are data, and that were not.
    clean: Vec<u32>,
    /// Thumb `bl`s it took as long branches, and as calls.
    far: Vec<u32>,
    near: Vec<u32>,
    data: Vec<(u32, u32)>,
    literals: Vec<u32>,
    switches: Vec<(u32, Vec<u32>)>,
    missed: bool,
}

/// What a Thumb `bl` goes to (after_bl): where its caller goes on, a function, or neither to be told.
enum After {
    Goes,
    Function,
    Unknown,
}

/// What a descent gathers as it goes.
#[derive(Default)]
struct Trace {
    met: Set<u32>,
    cuts: Set<u32>,
    clean: Set<u32>,
    far: Set<u32>,
    near: Set<u32>,
    data: Vec<(u32, u32)>,
    literals: Set<u32>,
    switches: Map<u32, Vec<u32>>,
    /// It met data: what it found depends on more than is kept.
    hit: bool,
}

/// What is known of the registers along a straight line.
#[derive(Clone, Default)]
struct Regs {
    value: [Option<u32>; 16],
    /// A word read from the table at that address.
    word: [Option<u32>; 16],
    /// That table's address plus such a word.
    offset: [Option<u32>; 16],
    /// One of several code addresses (`addhs r4, pc, #a; addlo r4, pc, #b`).
    several: Vec<(u8, Vec<u32>)>,
    /// The word on top of the stack, when a register with a known value was pushed alone.
    top: Option<u32>,
}

impl Regs {
    fn get(&self, r: Option<u8>) -> Option<u32> {
        self.value[r? as usize]
    }
    fn several(&self, r: Option<u8>) -> Option<&Vec<u32>> {
        self.several.iter().find(|(q, _)| Some(*q) == r).map(|(_, v)| v)
    }
}

fn compares(i: &Insn) -> bool {
    i.op.is_compare()
}

/// The registers whose value an instruction destroys, a bit each.
fn clobbers(i: &Insn) -> u32 {
    let mut out = 0;
    if let Some(rd) = i.rd.filter(|_| !compares(i) && !i.op.is_store()) {
        out |= 1 << rd;
        if i.op == Op::Ldrd {
            out |= 2 << rd;
        }
    }
    if let (Op::Umull | Op::Umlal | Op::Smull | Op::Smlal, Some(r)) = (i.op, i.rd2) {
        out |= 1 << r;
    }
    if i.op == Op::Ldm {
        out |= i.reglist as u32;
    }
    if let (true, Some(rn)) = (i.writeback, i.rn) {
        out |= 1 << rn;
    }
    if i.is_call() {
        out |= 0x500F;
    }
    out
}

/// `push {..., lr}`; with `mem`, also a variadic function's `push {r0-r3}` before one.
fn is_prologue(i: Option<Insn>, mem: Option<&Memory>) -> bool {
    let Some(i) = i else { return false };
    if i.op != Op::Stm || i.rn != Some(13) || !i.writeback || i.mode != Mode::Db || i.cond != AL {
        return false;
    }
    if i.reglist & 0x4000 != 0 {
        return true;
    }
    match mem {
        Some(m) if i.reglist & !0xF == 0 => is_prologue(m.insn(i.pc + i.size as u32, i.thumb), mem),
        _ => false,
    }
}

/// `bx lr`, or a pop into pc.
fn is_return(i: &Insn) -> bool {
    i.cond == AL && (i.op == Op::Bx && i.rm == Some(14) || i.op == Op::Ldm && i.rn == Some(13) && i.reglist & 0x8000 != 0)
}

/// Code does not run on after it: a transfer with no condition that is not a call.
fn ends(i: &Insn) -> bool {
    i.cond == AL && !i.is_call() && i.writes_pc()
}

fn sorted<T: Ord + Copy>(s: &Set<T>) -> Vec<T> {
    let mut v: Vec<T> = s.iter().copied().collect();
    v.sort_unstable();
    v
}

// the marks on an address (Program::data): a byte of data; a byte of data in the halfword, in the word, that begins there
const BYTE: u8 = 1;
const HALF: u8 = 2;
const WORD: u8 = 4;

pub struct Program<'a> {
    pub mem: Memory,
    walks: Map<(u32, bool, bool), Arc<Walk>>,
    base: Option<&'a Program<'a>>,
    order: Vec<Arc<Function>>,
    funcs: Map<u32, usize>,
    /// The size of the instruction at each address.
    code: Marks,
    data: Marks,
    pub switches: Map<u32, Vec<u32>>,
    literal_loaded: Set<u32>,
    seeds: Vec<Place>,
    entries: Vec<Place>,
    /// 1 an ARM entry, 2 a Thumb one.
    entry_at: Marks,
    entry_index: Map<u32, usize>,
    /// Reached in an overlay from outside it.
    crossing: Set<Place>,
    /// The same, found by another overlay's run: taken by a stricter test.
    pub foreign: Set<Place>,
    /// Other overlays' areas, not loaded in this run.
    pub areas: Vec<(u32, u32)>,
    far_bl: Set<u32>,
    accepted: Set<u32>,
    bounded: Set<u32>,
    refused: Set<u32>,
    guessed: Set<u32>,
    pub returns_twice: Set<u32>,
    /// By the caller's entry: the return addresses of its calls to a function that returns twice.
    pub landings: Map<u32, Vec<u32>>,
}

impl<'a> Program<'a> {
    /// `seeds`: entries, bit 0 for Thumb, the program's start first. `base`: the program's own run, whose
    /// descents are taken over where they hold: an overlay's run then descends little but the overlay.
    pub fn new(segs: &[Arc<Loaded>], arch: Arch, seeds: &[u32], base: Option<&'a Program<'a>>) -> Program<'a> {
        let mem = Memory::new(segs, arch);
        Program {
            code: Marks::new(&mem),
            data: Marks::new(&mem),
            entry_at: Marks::new(&mem),
            mem,
            walks: Map::default(),
            base,
            order: Vec::new(),
            funcs: Map::default(),
            switches: Map::default(),
            literal_loaded: Set::default(),
            seeds: seeds.iter().map(|&a| (a & !1, a & 1 != 0)).collect(),
            entries: Vec::new(),
            entry_index: Map::default(),
            crossing: Set::default(),
            foreign: Set::default(),
            areas: Vec::new(),
            far_bl: Set::default(),
            accepted: Set::default(),
            bounded: Set::default(),
            refused: Set::default(),
            guessed: Set::default(),
            returns_twice: Set::default(),
            landings: Map::default(),
        }
    }

    pub fn start(&self) -> Option<u32> {
        self.seeds.first().map(|s| s.0)
    }

    /// Every function found.
    pub fn functions(&self) -> &[Arc<Function>] {
        &self.order
    }

    // ---- marks -------------------------------------------------------------------------------
    fn mark(&mut self, lo: u32, n: u32) {
        for (step, bit) in [(1, BYTE), (2, HALF), (4, WORD)] {
            for a in (lo & !(step - 1)..lo + n).step_by(step as usize) {
                *self.data.of(&self.mem, a) |= bit;
            }
        }
    }

    fn is_data(&self, a: u32, bit: u8) -> bool {
        self.data.get(&self.mem, a) & bit != 0
    }

    fn size_at(&self, a: u32) -> u8 {
        self.code.get(&self.mem, a)
    }

    fn entry(&self, a: u32) -> Option<bool> {
        match self.entry_at.get(&self.mem, a) {
            0 => None,
            v => Some(v == 2),
        }
    }

    fn add_entry(&mut self, (a, thumb): Place) {
        *self.entry_at.of(&self.mem, a) = 1 + thumb as u8;
        match self.entry_index.get(&a) {
            Some(&i) => self.entries[i].1 = thumb,
            None => {
                self.entry_index.insert(a, self.entries.len());
                self.entries.push((a, thumb));
            }
        }
    }

    /// In another overlay's area, its code not loaded here.
    fn elsewhere(&self, a: u32) -> bool {
        !self.mem.inside(a, 1) && self.areas.iter().any(|&(lo, hi)| lo <= a && a < hi)
    }

    // ---- one function ------------------------------------------------------------------------
    fn step(&self, regs: &mut Regs, i: &Insn) {
        let always = i.cond == AL;
        let plain = always && i.shift == Shift::None && i.rs.is_none();
        let ahead = if i.thumb { 4 } else { 8 };
        let known = regs.get(i.rn);
        let (mut value, mut word, mut offset) = (None, None, None);
        match (i.op, i.rm, i.imm) {
            (Op::Ldr, ..) if i.rn == Some(15) && i.target.is_some() && always => {
                value = i.target.filter(|at| at & 3 == 0).and_then(|at| self.mem.u32(at));
            }
            (Op::Mov, None, Some(v)) if always => value = Some(v),
            (Op::Mvn, None, Some(v)) if always => value = Some(!v),
            (Op::Add | Op::Sub, ..) if i.rn == Some(15) && i.target.is_some() && always => value = i.target,
            (Op::Add, _, Some(v)) if always && known.is_some() => value = known.map(|k| k.wrapping_add(v)),
            (Op::Sub, _, Some(v)) if always && known.is_some() => value = known.map(|k| k.wrapping_sub(v)),
            (Op::Mov, Some(rm), None) if plain => {
                if rm == 15 {
                    value = Some(i.pc.wrapping_add(ahead));
                } else {
                    value = regs.value[rm as usize];
                    if value.is_none() {
                        offset = regs.offset[rm as usize];
                    }
                }
            }
            (Op::Ldr, Some(_), _)
                if i.pre && i.add && !i.writeback && always && matches!(i.shift, Shift::None | Shift::Lsl)
                    && matches!(i.shift_imm, 0 | 2) && known.is_some() =>
            {
                word = known;
            }
            (Op::Add, Some(rm), None) if plain && !i.s => {
                let rn = i.rn.unwrap_or(0);
                for (a, b) in [(rn, rm), (rm, rn)] {
                    let (base, other) = (regs.value[a as usize], regs.value[b as usize]);
                    if base.is_some() && regs.word[b as usize] == base {
                        offset = base;
                    } else if let (15, Some(k)) = (a, other) {
                        // an old linker's veneer: ldr ip, =k; add ip, pc, ip; bx ip
                        value = Some(i.pc.wrapping_add(ahead).wrapping_add(k));
                    }
                }
            }
            _ => {}
        }
        let alone = (i.reglist.count_ones() == 1).then(|| regs.value[i.reglist.trailing_zeros() as usize]).flatten();
        if i.op == Op::Stm && i.rn == Some(13) && i.writeback && i.mode == Mode::Db && always && alone.is_some() {
            regs.top = alone;
        } else if i.rd == Some(13) || i.rn == Some(13) && (i.writeback || matches!(i.op, Op::Ldm | Op::Stm)) {
            regs.top = None;
        }
        let mut several = None;
        if let (Op::Add | Op::Sub, Some(15), Some(t), false) = (i.op, i.rn, i.target, always) {
            let mut v = regs.several(i.rd).cloned().unwrap_or_default();
            if !v.contains(&t) {
                v.push(t);
            }
            several = Some(v);
        }
        let gone = clobbers(i);
        for r in 0..16 {
            if gone >> r & 1 != 0 {
                (regs.value[r], regs.word[r], regs.offset[r]) = (None, None, None);
            }
        }
        regs.several.retain(|(r, _)| gone >> r & 1 == 0);
        let Some(rd) = i.rd else { return };
        if let Some(v) = several {
            regs.several.retain(|(r, _)| *r != rd);
            regs.several.push((rd, v));
        }
        let rd = rd as usize;
        if value.is_some() {
            regs.value[rd] = value;
        } else if word.is_some() {
            regs.word[rd] = word;
        } else if offset.is_some() {
            regs.offset[rd] = offset;
        }
    }

    fn holds(&self, w: &Walk) -> bool {
        let (thumb, bit) = (w.f.thumb, if w.f.thumb { HALF } else { WORD });
        !self.is_data(w.f.entry, bit)
            && w.met.iter().all(|&a| self.entry(a) != Some(thumb) && !self.is_data(a, bit))
            && w.cuts.iter().all(|&a| self.entry(a) == Some(thumb))
            && w.clean.iter().all(|&a| !self.is_data(a, bit))
            && w.far.iter().all(|a| self.far_bl.contains(a))
            && w.near.iter().all(|a| !self.far_bl.contains(a))
    }

    fn redo(&mut self, w: &Walk) -> Arc<Function> {
        for &(lo, n) in &w.data {
            self.mark(lo, n);
        }
        self.literal_loaded.extend(&w.literals);
        self.switches.extend(w.switches.iter().cloned());
        w.f.clone()
    }

    /// One function: a descent already done where it still holds, else a new one. Only a descent of a known
    /// entry (`commit`) marks the literals it loads as data.
    fn walk(&mut self, entry: u32, thumb: bool, commit: bool) -> Arc<Function> {
        let key = (entry, thumb, commit);
        if let Some(w) = self.walks.get(&key).cloned().filter(|w| self.holds(w)) {
            return self.redo(&w);
        }
        let base = self.base.and_then(|b| b.walks.get(&key)).cloned();
        if let Some(w) = base.filter(|w| !w.missed && self.holds(w)) {
            self.walks.insert(key, w.clone());
            return self.redo(&w);
        }
        let before = self.mem.missed();
        self.mem.set_missed(false);
        let far = self.far_bl.len();
        let mut t = Trace::default();
        let f = Arc::new(self.descend(entry, thumb, commit, &mut t));
        self.literal_loaded.extend(&t.literals);
        self.switches.extend(t.switches.iter().map(|(k, v)| (*k, v.clone())));
        if !t.hit && self.far_bl.len() == far {
            t.met.remove(&entry);
            let list = |s: Set<u32>| s.into_iter().collect();
            let w = Walk {
                f: f.clone(),
                met: list(t.met),
                cuts: list(t.cuts),
                clean: list(t.clean),
                far: list(t.far),
                near: list(t.near),
                data: t.data,
                literals: list(t.literals),
                switches: t.switches.into_iter().collect(),
                missed: self.mem.missed(),
            };
            self.walks.insert(key, Arc::new(w));
        }
        self.mem.set_missed(self.mem.missed() || before);
        f
    }

    /// The rule of opposite conditions holds on a straight line only: where it ended a block across an address
    /// that something also jumps to, the descent is done again without it there. A Thumb `bl` whose
    /// fall-through runs into data is a long branch that does not come back: again, with it as one.
    fn descend(&mut self, entry: u32, thumb: bool, commit: bool, t: &mut Trace) -> Function {
        let mut joins = Set::default();
        loop {
            let far = self.far_bl.len();
            let (f, bad) = self.descend_once(entry, thumb, commit, &joins, t);
            if let (true, Some(&lo), Some(&hi)) = (thumb, f.code.first(), f.code.last()) {
                // a bl to where it goes on, or into the middle of it, is a long branch too; one to a function that lies
                // between its parts is a call, and so is one into an overlay from outside it (another may lie there)
                for &a in &f.code {
                    let i = self.mem.insn(a, true).unwrap();
                    if i.op == Op::Bl && i.target.is_some_and(|to| !self.mem.crosses(entry, to) && match self.after_bl(to) {
                        After::Goes => true,
                        After::Function => false,
                        After::Unknown => lo < to && to <= hi,
                    }) {
                        self.far_bl.insert(a);
                    }
                }
            }
            if bad.is_subset(&joins) && self.far_bl.len() == far {
                return f;
            }
            joins.extend(bad);
        }
    }

    fn descend_once(&mut self, entry: u32, thumb: bool, commit: bool, joins: &Set<u32>, t: &mut Trace) -> (Function, Set<u32>) {
        let mut f = Function { entry, thumb, ..Function::default() };
        let (mut calls, mut tails) = (Set::default(), Set::default());
        let mut todo = vec![(entry, Regs::default())];
        let mut seen: Set<u32> = Set::default();
        let mut targets: Set<u32> = [entry].into_iter().collect();
        let mut ruled: Vec<u32> = Vec::new();
        let mut own: Set<u32> = Set::default(); // the bytes this descent loads as literals
        let (bit, ahead) = if thumb { (HALF, 4) } else { (WORD, 8) };
        while let Some((mut pc, mut regs)) = todo.pop() {
            // the condition of the last conditional transfer while the flags hold, and the addresses passed since
            let mut ended: Option<u8> = None;
            let mut since: Vec<u32> = Vec::new();
            let mut after_bl: Option<u32> = None; // a Thumb bl whose fall-through this is
            loop {
                if seen.contains(&pc) {
                    break;
                }
                if let Some(bl) = after_bl {
                    if self.is_data_after_bl(pc, &own, t) {
                        self.far_bl.insert(bl);
                        break;
                    }
                }
                if pc != entry && self.entry(pc) == Some(thumb) {
                    t.cuts.insert(pc);
                    tails.insert((pc, thumb));
                    break;
                }
                t.met.insert(pc);
                if self.mem.crosses(entry, pc) {
                    tails.insert((pc, thumb)); // into an overlay: an entry there only if it walks clean
                    break;
                }
                let Some(i) = self.mem.insn(pc, thumb) else {
                    f.conflict = true;
                    break;
                };
                if matches!(i.op, Op::Undefined | Op::BlHi | Op::BlLo | Op::BlxLo) {
                    f.conflict = true;
                    break;
                }
                let long = thumb && i.size == 4;
                if long {
                    t.clean.insert(pc + 2);
                }
                if self.is_data(pc, bit) || long && self.is_data(pc + 2, bit) {
                    t.hit = true;
                    f.conflict = true;
                    break;
                }
                seen.insert(pc);
                if let (Some(n), Some(at)) = (i.literal_size(), i.target) {
                    own.extend(at..at + n);
                    if commit {
                        t.data.push((at, n));
                        self.mark(at, n);
                    }
                    if n == 4 && at & 3 == 0 {
                        t.literals.extend(self.mem.u32(at));
                    }
                }
                let mut src = regs.get(i.rm);
                let several = regs.several(i.rm).cloned();
                if i.rm == Some(15) && matches!(i.op, Op::Bx | Op::Blx) {
                    src = Some(i.pc + ahead); // bx pc: Thumb's veneer into ARM
                }
                let (lr_before, top_before) = (regs.value[14], regs.top);
                self.step(&mut regs, &i);
                let from_pc = i.op == Op::Mov && i.rm == Some(15) || matches!(i.op, Op::Add | Op::Sub) && i.rn == Some(15);
                if let (Some(14), false, AL, Some(lr), true) = (i.rd, thumb, i.cond, regs.value[14], from_pc) {
                    // a return address of its own: code that runs when a local subroutine returns
                    todo.push((lr, Regs::default()));
                    targets.insert(lr);
                }
                let next = pc.wrapping_add(i.size as u32);
                if joins.contains(&pc) {
                    ended = None; // met by another path too: its flags are not this path's
                }
                if ended.is_some() {
                    since.push(pc);
                }
                // a conditional transfer falls through, unless the one before it had the opposite condition on
                // the same flags (bxpl ...; popmi {..., pc})
                let go_on = i.cond != AL && ended.is_none_or(|e| i.cond != e ^ 1);
                if i.cond != AL && !go_on {
                    ruled.extend(&since);
                }
                // (anything that may change the flags: a call does, through its callee)
                let flags = matches!(i.op, Op::Bl | Op::Blx | Op::Swi) || i.op == Op::Msr && !i.spsr && i.mask & 8 != 0;
                if i.s || compares(&i) || flags {
                    ended = None;
                    since.clear();
                }
                let filler = i.op == Op::Mov && i.rd == Some(8) && i.rm == Some(8);
                if after_bl.is_some_and(|bl| !(filler && pc == bl + 4)) {
                    after_bl = None;
                }
                if let (Op::Bl | Op::Blx, Some(to)) = (i.op, i.target) {
                    let there = (to, if i.exchange == Exchange::No { thumb } else { i.exchange == Exchange::Thumb });
                    if self.far_bl.contains(&pc) {
                        // a long branch: as an unconditional b
                        t.far.insert(pc);
                        f.sites.insert(pc, Site { kind: Kind::Jump, target: Some(to | thumb as u32), back: None });
                        targets.insert(to);
                        if self.entry(to) == Some(thumb) && to != entry {
                            t.cuts.insert(to);
                            tails.insert(there);
                            break;
                        }
                        t.met.insert(to);
                        pc = to;
                        continue;
                    }
                    t.near.insert(pc);
                    calls.insert(there);
                    if thumb && i.op == Op::Bl {
                        after_bl = Some(pc);
                    }
                    pc = next;
                    continue;
                }
                if i.op == Op::Blx {
                    if let Some(s) = src {
                        calls.insert((s & !1, s & 1 != 0));
                    }
                    f.sites.insert(pc, Site { kind: Kind::Call, target: src, back: Some(next | thumb as u32) });
                    pc = next;
                    continue;
                }
                if let (Op::B, Some(to)) = (i.op, i.target) {
                    targets.insert(to);
                    if !go_on {
                        if self.entry(to) == Some(thumb) && to != entry {
                            t.cuts.insert(to);
                            tails.insert((to, thumb));
                            break;
                        }
                        t.met.insert(to);
                        pc = to;
                        continue;
                    }
                    todo.push((to, regs.clone()));
                    ended = Some(i.cond);
                    since.clear();
                    pc = next;
                    continue;
                }
                if !i.writes_pc() {
                    pc = next;
                    continue;
                }
                // everything else that writes pc
                if let Some(top) = top_before.filter(|top| {
                    i.op == Op::Ldm && i.rn == Some(13) && i.writeback && i.reglist == 0x8000 && !i.user
                        && self.mem.arch == Arch::V5TE && self.mem.inside(top & !1, 1)
                }) {
                    // a constant pushed, then popped into pc: a jump there (CodeWarrior's Thumb thunks into ARM
                    // code: `ldr r2, =f; push {r2}; mov r2, r12; pop {pc}`)
                    f.sites.insert(pc, Site { kind: Kind::Jump, target: Some(top), back: None });
                    tails.insert((top & !1, top & 1 != 0));
                } else if i.op == Op::Bx && i.rm == Some(14)
                    || i.op == Op::Mov && i.rm == Some(14) && i.imm.is_none()
                    || i.op == Op::Ldm
                    || i.op == Op::Ldr && i.rn == Some(13) && i.writeback
                    || self.popped_return(&i)
                {
                    f.sites.insert(pc, Site { kind: Kind::Return, target: None, back: None });
                } else if let Some(cases) = self.switch(thumb, &i, &regs, commit, t) {
                    let lr = self.lr_set(pc, thumb, AL);
                    f.sites.insert(pc, Site { kind: Kind::Switch, target: None, back: lr.map(|lr| lr | thumb as u32) });
                    todo.extend(cases.iter().map(|&c| (c, Regs::default())));
                    targets.extend(cases);
                    if go_on {
                        pc = next;
                        continue;
                    }
                    break;
                } else {
                    let through = matches!(i.op, Op::Bx | Op::Mov) && i.imm.is_none();
                    let target = match i.target {
                        _ if through => src,
                        Some(at) if i.op == Op::Ldr && i.rn == Some(15) && at & 3 == 0 => self.mem.u32(at),
                        _ => None,
                    };
                    let mut lr = self.lr_set(pc, thumb, i.cond);
                    if lr.is_none() {
                        lr = lr_before.filter(|lr| self.mem.inside(lr & !1, 1)); // set further back in the line
                    }
                    let kind = if lr.is_some() { Kind::Call } else { Kind::Jump };
                    f.sites.insert(pc, Site { kind, target, back: lr });
                    let goes = if lr.is_some() { &mut calls } else { &mut tails };
                    if let Some(to) = target {
                        goes.insert((to & !1, to & 1 != 0));
                    } else if let (true, Some(v)) = (through, several) {
                        goes.extend(v.iter().map(|&a| (a & !1, i.op == Op::Bx && a & 1 != 0))); // each an entry
                    }
                    if let Some(lr) = lr {
                        if lr & !1 != next {
                            todo.push((lr & !1, Regs::default()));
                            targets.insert(lr & !1);
                            if !go_on {
                                break;
                            }
                            ended = Some(i.cond);
                            since.clear();
                        }
                        pc = next;
                        continue;
                    }
                }
                if !go_on {
                    break;
                }
                ended = Some(i.cond);
                since.clear();
                pc = next;
            }
        }
        if !commit {
            // a trial descent marks no data, so its own literals are checked here: code that loads its own
            // instructions is data read as code (a string whose address is odd, taken for a Thumb entry)
            let n = if thumb { 2 } else { 4 };
            f.conflict |= seen.iter().any(|&c| (c..c + n).any(|b| own.contains(&b)));
        }
        f.code = sorted(&seen);
        f.calls = sorted(&calls);
        f.tails = sorted(&tails);
        ruled.retain(|a| targets.contains(a));
        (f, ruled.into_iter().collect())
    }

    /// Thumb's return through a register: `pop {rX}; [add sp, #k;] bx rX`.
    fn popped_return(&self, i: &Insn) -> bool {
        if !i.thumb || i.op != Op::Bx || i.cond != AL || matches!(i.rm, Some(13..=15)) {
            return false;
        }
        let before = |i: &Insn| self.mem.insn(i.pc.wrapping_sub(2), true);
        let mut p = before(i);
        if let Some(q) = p.filter(|p| p.op == Op::Add && p.rd == Some(13) && p.rn == Some(13) && p.imm.is_some()) {
            p = before(&q);
        }
        p.is_some_and(|p| p.op == Op::Ldm && p.rn == Some(13) && p.writeback && p.reglist == 1 << i.rm.unwrap_or(0))
    }

    /// Where a Thumb bl would come back is data: a literal pool.
    fn is_data_after_bl(&self, pc: u32, own: &Set<u32>, t: &mut Trace) -> bool {
        if own.contains(&pc) || own.contains(&(pc + 1)) {
            return true;
        }
        if self.is_data(pc, HALF) {
            t.hit = true;
            return true;
        }
        t.clean.insert(pc);
        false
    }

    /// The return address the instruction before pc put in lr (mov lr, pc; add lr, pc, #n), with no condition
    /// or the transfer's own.
    fn lr_set(&self, pc: u32, thumb: bool, cond: u8) -> Option<u32> {
        let p = self.mem.insn(pc.wrapping_sub(if thumb { 2 } else { 4 }), thumb)?;
        if p.rd != Some(14) || p.cond != AL && p.cond != cond {
            return None;
        }
        match p.op {
            Op::Mov if p.rm == Some(15) && p.imm.is_none() && p.shift_imm == 0 => Some(p.pc.wrapping_add(8)),
            Op::Add | Op::Sub if p.rn == Some(15) => p.target,
            _ => None,
        }
    }

    // ---- computed jumps ----------------------------------------------------------------------
    /// The targets of a recognised computed jump.
    fn switch(&mut self, thumb: bool, i: &Insn, regs: &Regs, commit: bool, t: &mut Trace) -> Option<Vec<u32>> {
        let targets = match self.half_table(i, commit, t) {
            Some(v) => v,
            None => self.arm_switch(thumb, i, regs, commit, t)?,
        };
        t.switches.insert(i.pc, targets.clone());
        Some(targets)
    }

    fn arm_switch(&mut self, thumb: bool, i: &Insn, regs: &Regs, commit: bool, t: &mut Trace) -> Option<Vec<u32>> {
        let rm = i.rm?;
        if thumb || i.rs.is_some() || i.imm.is_some() {
            return None;
        }
        let some = |v: Vec<u32>| (!v.is_empty()).then_some(v);
        let to_pc = i.rd == Some(15);
        let on_pc = to_pc && i.rn == Some(15);
        let shifted = |n| i.shift == Shift::Lsl && i.shift_imm == n;
        let (first, always) = (i.pc + 8, i.cond == AL);
        // a jump into unrolled code by steps of two or more instructions (`rsb r3, r2, #8; add pc, pc, r3, lsl
        // #3`): any of its instructions
        if i.op == Op::Add && on_pc && (shifted(3) || shifted(4)) && always {
            return some(self.run_from(first, t));
        }
        // the same with the count below zero (`subs r2, r2, #48; ...; sub pc, pc, r2`: Bowser's Inside Story)
        if i.op == Op::Sub && on_pc && i.shift == Shift::None && always {
            return some(self.run_from(first, t));
        }
        // the same into blocks of four instructions, one for each count of words left over, each with its own
        // return (`subs r2, r2, #44; ...; sub pc, pc, r2, lsl #2`)
        if i.op == Op::Sub && on_pc && shifted(2) && always {
            let (mut a, mut step) = (i.pc, 0);
            for _ in 0..8 {
                let Some(p) = self.previous(a, false) else { break };
                a = p.pc;
                if p.op == Op::Sub && p.s && p.rd == Some(rm) && p.rn == Some(rm) && p.imm.is_some_and(|v| v != 0) {
                    step = p.imm.unwrap_or(0);
                    break;
                }
            }
            if step == 0 || step & 3 != 0 || step > 256 {
                return None;
            }
            let targets: Vec<u32> = (0..step).step_by(4).map(|k| first + 4 * k).collect();
            let real = |&a: &u32| self.mem.insn(a, false).is_some_and(|i| i.op != Op::Undefined);
            return targets.iter().all(real).then_some(targets);
        }
        // unrolled code whose address was kept before it (`mov ip, pc; b end; <32 halfwords copied>; end: ...;
        // rsb r3, r3, #32; add pc, ip, r3, lsl #2`): any of its instructions
        if i.op == Op::Add && to_pc && i.rn != Some(15) && shifted(2) && always {
            for k in 1..72 {
                let p = self.mem.insn(i.pc.wrapping_sub(4 * k), false)?;
                if p.rd == i.rn && p.op == Op::Mov && p.rm == Some(15) && p.shift == Shift::None {
                    let targets = self.run_from(p.pc + 8, t);
                    return (targets.last() == Some(&i.pc)).then_some(targets);
                }
            }
            return None;
        }
        // CodeWarrior: [cmp rI, #N] addls pc, pc, rI, lsl #2; b default; N + 1 entries
        if i.op == Op::Add && on_pc && shifted(2) {
            let branch = |a: u32| self.mem.insn(a, false).filter(|i| i.op == Op::B);
            let mut targets: Vec<u32>;
            if let Some(n) = self.bound(i.pc, rm, false, i.cond == 10).filter(|&n| n < 0x10000) {
                targets = (0..=n).map(|k| first.wrapping_add(4 * k)).collect();
            } else if branch(first).is_some() {
                // no bound found: the table's branches
                let entries = (0..256).map(|k| first + 4 * k);
                targets = entries.take_while(|&a| branch(a).is_some_and(|b| b.cond == AL)).collect();
            } else if always {
                targets = self.run_from(first, t); // a jump into unrolled code
            } else {
                return None;
            }
            if !always {
                targets.insert(0, i.pc + 4);
            }
            return Some(targets);
        }
        // a table of offsets from its own address: ldr rX, [rT, rI{, lsl #2}], add pc, rT, rX; or add rY, rT, rX,
        // ..., mov pc, rY (bx rY), the registers followed through the straight line
        if i.shift != Shift::None {
            return None;
        }
        let table = match i.op {
            Op::Add => {
                let rn = i.rn.unwrap_or(0);
                let of = |a: u8, b: u8| regs.value[a as usize].filter(|&k| regs.word[b as usize] == Some(k));
                of(rm, rn).or(of(rn, rm))?
            }
            Op::Mov | Op::Bx => regs.offset[rm as usize]?,
            _ => return None,
        };
        let mut targets = some(self.offset_table(table))?;
        if commit {
            let n = 4 * targets.len() as u32;
            t.data.push((table, n));
            self.mark(table, n);
        }
        targets.extend(self.lr_set(i.pc, false, AL));
        Some(targets)
    }

    /// A switch through a table of halfword offsets. CodeWarrior's Thumb: [cmp rI, #N; bhi default] adds rI, rI,
    /// rI; add rI, pc; ldrh rI, [rI, #k]; lsls rI, rI, #16; asrs rI, rI, #16; add pc, rI. A newer SDK's ARM:
    /// [cmp rI, #N; bhi default] add rT, pc, rI, lsl #1; ldrh rT, [rT, #k]; add pc, pc, rT. Thumb in two steps
    /// (Mario Kart DS, Sonic Rush): ... add rI, pc; bx rI, the offsets odd and counted from the add + 4.
    fn half_table(&mut self, i: &Insn, commit: bool, trace: &mut Trace) -> Option<Vec<u32>> {
        let thumb = i.thumb;
        let step = if thumb { 2 } else { 4 };
        let before = |i: &Insn| self.mem.insn(i.pc.wrapping_sub(step), thumb);
        let r = i.rm;
        let (mut last, mut odd) = (*i, false);
        if thumb && i.op == Op::Bx && i.cond == AL && r.is_some_and(|r| r < 13) {
            (last, odd) = (before(i)?, true);
            if last.op != Op::Add || last.rd != r || last.rn != r || last.rm != Some(15) || last.shift != Shift::None {
                return None;
            }
        } else if i.op != Op::Add || i.rd != Some(15) || i.rn != Some(15) || r.is_none() || i.shift != Shift::None || i.cond != AL {
            return None;
        }
        let mut p = before(&last)?;
        let shift = |p: &Insn, kind| p.op == Op::Mov && p.shift == kind && p.shift_imm == 16 && p.rd == r && p.rm == r;
        let signed = thumb && shift(&p, Shift::Asr);
        if signed {
            let q = before(&p).filter(|q| shift(q, Shift::Lsl))?;
            p = before(&q)?;
        }
        let near = p.rm.is_none() && p.pre && p.add && !p.writeback && p.cond == AL;
        if p.op != Op::Ldrh || p.rd != r || !near {
            return None;
        }
        let (rb, k) = (p.rn, p.imm?);
        let a = before(&p).filter(|a| a.op == Op::Add && a.rd == rb && a.cond == AL)?;
        let (from, index, guard);
        if thumb {
            // add rB, pc; before it rB = 2 x rI
            if a.rn != rb || a.rm != Some(15) || a.shift != Shift::None {
                return None;
            }
            let d = before(&a).filter(|d| d.rd == rb)?;
            index = match d.op {
                Op::Add if d.rm.is_some() && d.rn == d.rm && d.shift == Shift::None => d.rn,
                Op::Mov if d.shift == Shift::Lsl && d.shift_imm == 1 => d.rm,
                _ => return None,
            };
            (from, guard) = (a.pc + 4, d.pc);
        } else {
            // add rB, pc, rI, lsl #1
            if a.rn != Some(15) || a.rm.is_none() || a.shift != Shift::Lsl || a.shift_imm != 1 {
                return None;
            }
            (from, index, guard) = (a.pc + 8, a.rm, a.pc);
        }
        let n = self.bound(guard, index?, thumb, false).filter(|&n| n <= 1024)?;
        let (table, base) = (from.wrapping_add(k), last.pc + if thumb { 4 } else { 8 });
        let mut targets = Vec::new();
        for i in 0..=n {
            let h = self.mem.u16(table.wrapping_add(2 * i))?;
            let mut to = base.wrapping_add(if signed { h as i16 as u32 } else { h as u32 });
            if odd {
                if to & 1 == 0 {
                    return None;
                }
                to -= 1;
            }
            let aligned = to & 1 == 0 && (thumb || to & 3 == 0);
            if !aligned || !self.mem.inside(to, step) || table <= to && to < table + 2 * (n + 1) {
                return None;
            }
            targets.push(to);
        }
        if commit {
            trace.data.push((table, 2 * (n + 1)));
            self.mark(table, 2 * (n + 1));
        }
        Some(targets)
    }

    /// Words that are offsets from the table to ARM code, read while each one lands on an instruction outside the
    /// table and before the first target that follows it. An offset of 0 is a hole (a code with no case),
    /// skipped while a target follows: four in a row end the table.
    fn offset_table(&self, table: u32) -> Vec<u32> {
        let (mut targets, mut limit, mut holes) = (Vec::new(), u32::MAX, 0);
        for k in 0..1024 {
            let at = table.wrapping_add(4 * k);
            if at >= limit {
                break;
            }
            let Some(off) = self.mem.u32(at) else { break };
            if off == 0 && !targets.is_empty() {
                holes += 1;
                if holes == 4 {
                    break;
                }
                continue;
            }
            holes = 0;
            let to = table.wrapping_add(off);
            if !self.mem.inside(to, 4) || to & 3 != 0 || table <= to && to < at + 4 {
                break;
            }
            if self.mem.insn(to, false).is_none_or(|i| i.op == Op::Undefined) {
                break;
            }
            targets.push(to);
            if to > table {
                limit = limit.min(to);
            }
        }
        targets
    }

    /// The ARM instructions from `first` to the first that does not run on, that one included.
    fn run_from(&self, first: u32, t: &mut Trace) -> Vec<u32> {
        let mut out = Vec::new();
        for a in (first..).step_by(4).take(1024) {
            let Some(i) = self.mem.insn(a, false).filter(|i| i.op != Op::Undefined) else { break };
            if self.is_data(a, WORD) {
                t.hit = true;
                break;
            }
            t.clean.insert(a);
            out.push(a);
            if ends(&i) {
                break;
            }
        }
        out
    }

    /// N from the `cmp reg, #N` that guards a switch, back through a straight line (conditional branches out of it
    /// included); through `subs reg, rX, #k` after a `cmp rX, #N` (a range of cases from k): N - k.
    fn bound(&self, at: u32, mut reg: u8, thumb: bool, signed: bool) -> Option<u32> {
        let (mut k, mut a) = (0u32, at);
        for _ in 1..10 {
            let p = self.previous(a, thumb)?;
            a = p.pc;
            if let (Op::Cmp, Some(n)) = (p.op, p.imm.filter(|_| p.rn == Some(reg))) {
                if signed && n == 0 && k == 0 {
                    continue; // `addge` after `cmp rI, #0`: the lower bound; the upper is further back
                }
                return n.checked_sub(k);
            }
            if p.op == Op::Sub && p.s && p.rd == Some(reg) && p.imm.is_some() && p.rn != Some(reg) && p.cond == AL {
                reg = p.rn?;
                k = k.checked_add(p.imm?)?;
                continue;
            }
            if matches!(p.op, Op::B | Op::Bl) && p.cond == AL {
                // Thumb: `bls ok; b default` (or a long `bl default`)
                let q = self.previous(p.pc, thumb);
                if q.is_some_and(|q| q.op == Op::B && q.cond != AL && q.target == Some(p.pc + p.size as u32)) {
                    continue;
                }
            }
            if clobbers(&p) >> reg & 1 != 0 || p.writes_pc() && (p.cond == AL || p.is_call()) {
                return None;
            }
        }
        None
    }

    /// What the Thumb code a `bl` goes to is. Code that gives back stack it did not take (`add sp, #n` or a pop before
    /// any push or `sub sp`), on some path from there, is its caller's own continuation, out of line, which the
    /// `bl` reaches as a branch (a function longer than `b`'s 2 KB: Star Fox Command, Okamiden): it returns for
    /// that caller. Else, code that takes stack or returns to lr is a function. A path ends where it takes stack or
    /// leaves; a call on it comes back.
    fn after_bl(&self, a: u32) -> After {
        const MOST: usize = 2048; // instructions looked at: past them, not known to be one
        let sp = |r: Option<u8>| r == Some(13);
        let (mut todo, mut seen, mut gives) = (vec![a], Set::<u32>::default(), Vec::new());
        let mut function = false;
        let mut own: Set<u32> = Set::default(); // the bytes loaded as literals: no code, though they may read as a pop
        while let Some(mut pc) = todo.pop() {
            while seen.len() < MOST && !own.contains(&pc) && seen.insert(pc) {
                let Some(i) = self.mem.insn(pc, true) else { break };
                if let (Some(n), Some(at)) = (i.literal_size(), i.target) {
                    own.extend(at..at + n);
                }
                match i.op {
                    Op::Undefined | Op::BlHi | Op::BlLo | Op::BlxLo => break,
                    Op::Add | Op::Sub if sp(i.rd) && i.imm == Some(0) => {} // (sp as it was: says nothing)
                    Op::Stm | Op::Sub if sp(if i.op == Op::Stm { i.rn } else { i.rd }) => {
                        function = true;
                        break;
                    }
                    Op::Add if sp(i.rd) && sp(i.rn) && i.imm.is_some() => {
                        gives.push(pc);
                        break;
                    }
                    Op::Ldm if sp(i.rn) && i.writeback => {
                        gives.push(pc);
                        break;
                    }
                    Op::B => {
                        let Some(to) = i.target else { break };
                        if i.cond == AL {
                            pc = to;
                            continue;
                        }
                        todo.push(to);
                    }
                    _ if i.writes_pc() && !i.is_call() => {
                        function |= i.op == Op::Bx && i.rm == Some(14);
                        break;
                    }
                    _ => {}
                }
                pc = pc.wrapping_add(i.size as u32);
            }
        }
        match (gives.iter().any(|pc| !own.contains(pc)), function) {
            (true, _) => After::Goes,
            (_, true) => After::Function,
            _ => After::Unknown,
        }
    }

    /// The instruction before a: in Thumb a `bl` (two halfwords) when one ends there.
    fn previous(&self, a: u32, thumb: bool) -> Option<Insn> {
        let four = self.mem.insn(a.wrapping_sub(4), thumb);
        if !thumb || four.is_some_and(|i| i.size == 4) {
            return four;
        }
        self.mem.insn(a.wrapping_sub(2), true)
    }

    // ---- the whole program -------------------------------------------------------------------
    fn descend_all(&mut self) {
        self.order.clear();
        self.funcs.clear();
        let mut work = self.entries.clone();
        while let Some((a, thumb)) = work.pop() {
            if self.funcs.contains_key(&a) {
                continue;
            }
            let f = self.walk(a, thumb, true);
            self.funcs.insert(a, self.order.len());
            self.order.push(f.clone());
            let mut goes: Vec<Place> = f.calls.iter().chain(&f.tails).copied().collect();
            goes.sort_unstable();
            goes.dedup();
            for to in goes {
                if self.mem.crosses(a, to.0) {
                    self.crossing.insert(to);
                } else if self.mem.inside(to.0, 1) && self.entry(to.0).is_none() {
                    self.add_entry(to);
                    work.push(to);
                }
            }
        }
    }

    /// To a fixed point. An entry guessed (from a pointer in data, a prologue, a call into an overlay from outside
    /// it) whose descent meets data once the rest is known was not one: most often another overlay's function,
    /// loaded at the same addresses. It is refused and the discovery done again without it.
    pub fn run(mut self) -> Program<'a> {
        const TRIES: usize = 5;
        for n in 1..=TRIES {
            self.guessed.clear();
            self.rounds();
            let wrong = |a: &u32| self.funcs.get(a).is_some_and(|&i| self.order[i].conflict);
            let bad: Vec<u32> = self.guessed.iter().copied().filter(wrong).collect();
            if bad.is_empty() || n == TRIES {
                break;
            }
            self.refused.extend(bad);
            self.entries.clear();
            self.entry_index.clear();
            self.entry_at.clear();
            self.crossing.clear();
            self.switches.clear();
            self.literal_loaded.clear();
            self.order.clear();
            self.funcs.clear();
            self.code.clear();
            self.data.clear();
        }
        self.returns_twice = self.order.iter().filter(|f| self.saves_itself(f)).map(|f| f.entry).collect();
        for f in &self.order {
            let calls = f.insns(&self.mem).filter(|i| matches!(i.op, Op::Bl | Op::Blx));
            let mut backs: Vec<u32> = calls
                .filter(|i| i.target.is_some_and(|to| self.returns_twice.contains(&to)))
                .map(|i| i.pc + i.size as u32)
                .collect();
            if !backs.is_empty() {
                backs.sort_unstable();
                self.landings.insert(f.entry, backs);
            }
        }
        self
    }

    fn rounds(&mut self) {
        for s in self.seeds.clone() {
            self.add_entry(s);
        }
        let mut last = usize::MAX;
        for _ in 0..12 {
            // calls and tails grow the set of entries: until it is stable
            loop {
                let n = self.entries.len();
                self.data.clear();
                self.descend_all();
                if self.entries.len() == n {
                    break;
                }
            }
            self.code.clear();
            for f in &self.order {
                for &a in &f.code {
                    *self.code.of(&self.mem, a) = if f.thumb { 2 } else { 4 };
                }
            }
            let mut new = self.pointer_seeds();
            new.extend(self.prologue_seeds());
            new.extend(self.crossing_seeds());
            new.retain(|p| self.entry(p.0).is_none() && !self.refused.contains(&p.0));
            self.guessed.extend(new.iter().map(|p| p.0));
            if new.is_empty() || self.entries.len() == last {
                break;
            }
            last = self.entries.len();
            for p in sorted(&new) {
                self.add_entry(p);
            }
        }
    }

    /// It stores an address of its own code to memory: a context save (NitroSDK's OS_SaveContext), which returns
    /// once now and again when the context is loaded, at the stored address.
    fn saves_itself(&self, f: &Function) -> bool {
        let Some(hi) = f.code.last().map(|a| a + 0x20).filter(|_| !f.thumb) else {
            return false;
        };
        f.insns(&self.mem).any(|i| {
            let address = matches!(i.op, Op::Add | Op::Sub) && i.rn == Some(15) && !matches!(i.rd, Some(14 | 15));
            if !address || i.target.is_none_or(|to| to < f.entry || to >= hi) {
                return false;
            }
            for b in (i.pc + 4..i.pc + 20).step_by(4) {
                let Some(j) = self.mem.insn(b, false).filter(|_| f.has(b)) else { return false };
                if j.op == Op::Str && j.rd == i.rd {
                    return true;
                }
                if clobbers(&j) >> i.rd.unwrap_or(0) & 1 != 0 || j.writes_pc() {
                    return false;
                }
            }
            false
        })
    }

    fn clean_descent(&mut self, a: u32, thumb: bool, minimum: usize) -> bool {
        let f = self.walk(a, thumb, false);
        !f.conflict && f.code.len() >= minimum && f.code.iter().all(|&c| self.size_at(c) == 0)
    }

    /// Calls and jumps into an overlay from outside it: an entry when its descent there is clean; otherwise they are
    /// meant for another overlay loaded at the same address.
    fn crossing_seeds(&mut self) -> Vec<Place> {
        let mut out = Vec::new();
        for (a, thumb) in sorted(&self.crossing.union(&self.foreign).copied().collect()) {
            if self.entry(a).is_some() || self.refused.contains(&a) {
                continue;
            }
            let Some(i) = self.mem.insn(a, thumb).filter(|i| i.cond == AL) else { continue };
            if !self.crossing.contains(&(a, thumb)) && !(is_prologue(Some(i), Some(&self.mem)) || self.boundary(a, thumb)) {
                continue; // from another overlay's run: it must also start where a function would
            }
            if self.clean_descent(a, thumb, 1) {
                out.push((a, thumb));
            }
        }
        out
    }

    /// A short clean descent that ends in a jump to a known entry: an interrupt table's stubs.
    fn veneer(&mut self, a: u32, thumb: bool) -> bool {
        let f = self.walk(a, thumb, false);
        !f.conflict
            && f.code.len() >= 2
            && f.code.iter().all(|&c| self.size_at(c) == 0)
            && f.tails.iter().any(|&(t, _)| self.entry(t).is_some() || self.elsewhere(t))
    }

    fn pointer_seeds(&mut self) -> Set<Place> {
        // in the order the pointers lie in memory
        let mut candidates: Vec<(Place, Vec<u32>)> = Vec::new();
        let mut inner: Vec<(Place, Vec<u32>)> = Vec::new();
        let (mut at, mut inner_at): (Map<Place, usize>, Map<Place, usize>) = Default::default();
        for s in self.mem.segs.clone() {
            for &(a, v) in s.words() {
                if self.size_at(a) != 0 || self.size_at(a.wrapping_add(2)) != 0 {
                    continue;
                }
                let (t, thumb) = (v & !1, v & 1 != 0);
                if !self.mem.inside(t, 2) || !thumb && t & 3 != 0 || self.entry(t).is_some() {
                    continue;
                }
                let size = self.size_at(t);
                let (list, index) = if size == if thumb { 2 } else { 4 } {
                    (&mut inner, &mut inner_at)
                } else if size != 0 || self.is_data(t, BYTE) {
                    continue;
                } else {
                    (&mut candidates, &mut at)
                };
                let k = *index.entry((t, thumb)).or_insert_with(|| {
                    list.push(((t, thumb), Vec::new()));
                    list.len() - 1
                });
                list[k].1.push(a);
            }
        }
        self.accepted.clear();
        // Candidates that start where a function would and descend clean: as a table's neighbour each counts for the
        // others, so a table of tiny methods none of which is known yet still stands.
        self.bounded.clear();
        let mut memo: Map<(u32, bool, u8), bool> = Map::default();
        for &((t, thumb), _) in &candidates {
            let starts = self.mem.insn(t, thumb).is_some_and(|i| i.cond == AL) && self.boundary(t, thumb);
            if starts && self.once(&mut memo, t, thumb, 1) {
                self.bounded.insert(t);
            }
        }
        // A pointer counts as in a table when a neighbour points at a function, one accepted in this pass included.
        let mut out = Set::default();
        loop {
            let before = out.len();
            candidates.retain(|((t, thumb), places)| {
                let (t, thumb) = (*t, *thumb);
                let Some(i) = self.mem.insn(t, thumb).filter(|i| i.cond == AL) else {
                    return false; // no function opens with a condition
                };
                let in_table = places.iter().any(|&p| self.pointer_neighbour(p));
                let literal = self.literal_loaded.contains(&(t | thumb as u32));
                let bound = self.boundary(t, thumb);
                let gap = bound && self.fills_gap(t, thumb);
                let marks = literal as u8 + in_table as u8 + bound as u8 + gap as u8;
                let ok = if is_prologue(Some(i), Some(&self.mem)) || marks >= 2 {
                    self.once(&mut memo, t, thumb, 1) // two of them: even `bx lr` alone
                } else if marks == 1 {
                    self.once(&mut memo, t, thumb, 4) || in_table && self.once(&mut memo, t, thumb, 0)
                } else {
                    false
                };
                if ok {
                    out.insert((t, thumb));
                    self.accepted.insert(t);
                }
                !ok
            });
            if out.len() == before {
                break;
            }
        }
        // Code already walked as part of another function (a thunk that adjusts `this` and branches into the method,
        // both in vtables): an entry too, when a table or a literal points at it and it starts after a function's end.
        for ((t, thumb), places) in inner {
            let pointed = self.literal_loaded.contains(&(t | thumb as u32)) || places.iter().any(|&p| self.pointer_neighbour(p));
            if pointed && self.boundary(t, thumb) {
                out.insert((t, thumb));
            }
        }
        out
    }

    /// A clean descent of `minimum` instructions (0: a veneer), asked once in a pass.
    fn once(&mut self, memo: &mut Map<(u32, bool, u8), bool>, t: u32, thumb: bool, minimum: u8) -> bool {
        if let Some(&v) = memo.get(&(t, thumb, minimum)) {
            return v;
        }
        let v = if minimum == 0 { self.veneer(t, thumb) } else { self.clean_descent(t, thumb, minimum as usize) };
        memo.insert((t, thumb, minimum), v);
        v
    }

    /// a follows data, or code that does not run on; or, unclassified, a return or the literal pool of such code: the
    /// end of an unreached function (tiny virtual methods sit in a row).
    fn boundary(&self, a: u32, thumb: bool) -> bool {
        let prev = a.wrapping_sub(if thumb { 2 } else { 4 });
        // a Thumb function's padding to a word (0000 or a nop) before it
        if thumb && a & 3 == 0 && self.size_at(prev) == 0 && !self.is_data(prev, BYTE) && matches!(self.mem.u16(prev), Some(0x0000 | 0x46C0)) {
            return self.boundary(prev, thumb);
        }
        if self.is_data(prev, BYTE) {
            return true;
        }
        let i = self.mem.insn(prev, thumb);
        if self.size_at(prev) != 0 {
            return i.is_some_and(|i| ends(&i));
        }
        i.is_some_and(|i| is_return(&i)) || !thumb && self.after_pool(a)
    }

    /// a follows a literal pool of a few words, each loaded by the code just before it, that follows a function's end.
    fn after_pool(&self, a: u32) -> bool {
        (1..=4).any(|n| {
            let pool = a.wrapping_sub(4 * n);
            let last = pool.wrapping_sub(4);
            let end = self.mem.insn(last, false);
            if self.size_at(last) != 0 || !end.is_some_and(|i| ends(&i)) {
                return false;
            }
            let before = (1..=16).filter_map(|k| self.mem.insn(pool.wrapping_sub(4 * k), false));
            let loaded: Vec<u32> = before.filter(|i| i.pc != last && i.literal_size() == Some(4)).filter_map(|i| i.target).collect();
            (0..n).all(|k| loaded.contains(&(pool + 4 * k)))
        })
    }

    /// A few straight-line instructions from a that end in a return, right after which (past a literal pool of a word
    /// or two) known code or a prologue begins: a tiny function that exactly fills the gap between two others.
    fn fills_gap(&self, a: u32, thumb: bool) -> bool {
        let step = if thumb { 2 } else { 4 };
        for b in (a..).step_by(step as usize).take(4) {
            let Some(i) = self.mem.insn(b, thumb).filter(|i| i.cond == AL) else { return false };
            if self.size_at(b) != 0 || self.is_data(b, BYTE) {
                return false;
            }
            if i.writes_pc() {
                return is_return(&i)
                    && [b + step, b + step + 4, b + step + 8].iter().any(|&n| {
                        self.size_at(n) != 0 || self.entry(n).is_some() || is_prologue(self.mem.insn(n, thumb), None)
                    });
            }
        }
        false
    }

    fn pointer_neighbour(&self, p: u32) -> bool {
        // C++ pointers to member functions sit in tables of records of two or three words, the function and small
        // adjustments: the neighbour is 8 or 12 bytes away past small words
        let small = |a: u32| self.mem.u32(a).is_some_and(|m| !(0x1000..=0xFFFF_F000).contains(&m));
        let mut near = vec![p.wrapping_sub(4), p.wrapping_add(4)];
        for step in [8u32, 12] {
            for sign in [u32::MAX, 1] {
                if (4..step).step_by(4).all(|k| small(p.wrapping_add(sign.wrapping_mul(k)))) {
                    near.push(p.wrapping_add(sign.wrapping_mul(step)));
                }
            }
        }
        near.into_iter().any(|q| {
            let Some(v) = self.mem.u32(q).filter(|v| v & 1 != 0 || v & 3 == 0) else { return false };
            let (to, thumb) = (v & !1, v & 1 != 0);
            if self.elsewhere(to) {
                return true; // a method inherited from another overlay's class (a vtable)
            }
            if !self.mem.inside(to, 2) {
                return false;
            }
            let i = self.mem.insn(to, thumb);
            i.is_some()
                && (is_prologue(i, None)
                    || self.entry(to).is_some()
                    || self.accepted.contains(&to)
                    || self.bounded.contains(&to)
                    || self.veneer_shape(to, thumb))
        })
    }

    /// `ldr rX, [pc, #k]`, then `bx rX` within the next two instructions.
    fn veneer_shape(&self, a: u32, thumb: bool) -> bool {
        let Some(i) = self.mem.insn(a, thumb) else { return false };
        if thumb || i.op != Op::Ldr || i.rn != Some(15) || i.cond != AL || matches!(i.rd, Some(13..=15)) {
            return false;
        }
        for b in [a + 4, a + 8] {
            let Some(j) = self.mem.insn(b, false) else { return false };
            if j.op == Op::Bx && j.rm == i.rd && j.cond == AL {
                return true;
            }
            if clobbers(&j) >> i.rd.unwrap_or(0) & 1 != 0 || j.writes_pc() {
                return false;
            }
        }
        false
    }

    fn prologue_seeds(&mut self) -> Vec<Place> {
        let mut out = Vec::new();
        for s in self.mem.segs.clone() {
            for &a in s.pushes() {
                if self.size_at(a) != 0 || self.entry(a).is_some() {
                    continue;
                }
                let prev = a.wrapping_sub(4);
                if self.size_at(prev) != 0 {
                    if !self.mem.insn(prev, false).is_some_and(|i| ends(&i)) {
                        continue;
                    }
                } else if !self.is_data(prev, BYTE) && !self.after_pool(a) {
                    continue; // after data, the end of code, or an end's literal pool
                }
                if is_prologue(self.mem.insn(a, false), Some(&self.mem)) && self.clean_descent(a, false, 1) {
                    out.push((a, false));
                }
            }
        }
        out
    }

    /// The literal-pool slots that some literal points at: data the code may write, so their loads read memory
    /// instead of folding the constant.
    pub fn volatile_literals(&self) -> Set<u32> {
        let (mut pools, mut values) = (Map::default(), Set::default());
        for f in &self.order {
            for i in f.insns(&self.mem) {
                if let (Some(n), Some(at)) = (i.literal_size(), i.target) {
                    pools.insert(at, n);
                    if n == 4 {
                        values.extend(self.mem.u32(at));
                    }
                }
            }
        }
        let mut out = Set::default();
        for &v in &values {
            out.extend([v, v & !1, v & !3].into_iter().filter(|t| pools.get(t).is_some_and(|n| v < t + n)));
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rom::Segment;

    fn run(words: &[u32]) -> Program<'static> {
        let data = words.iter().flat_map(|w| w.to_le_bytes()).collect();
        let seg = Loaded::new(Segment { base: 0x0200_0000, data, overlay: None });
        Program::new(&[seg], Arch::V5TE, &[0x0200_0000], None).run()
    }

    fn found(p: &Program) -> Vec<(u32, Vec<u32>)> {
        let mut out: Vec<_> = p.functions().iter().map(|f| (f.entry & 0xFFF, f.code.iter().map(|a| a & 0xFFF).collect())).collect();
        out.sort();
        out
    }

    #[test]
    fn calls_are_followed_and_literals_are_not_code() {
        let p = run(&[
            0xE92D_4000, 0xEB00_0002, 0xE8BD_8000, // push {lr}; bl 0x14; pop {pc}
            0xE1A0_0000, 0xE1A0_0000, // between functions
            0xE59F_0000, 0xE12F_FF1E, 0xE1A0_0000, // ldr r0, [pc]; bx lr; its literal, which reads as code
        ]);
        assert_eq!(found(&p), [(0, vec![0, 4, 8]), (0x14, vec![0x14, 0x18])]);
        assert!(p.functions().iter().all(|f| !f.conflict));
    }

    #[test]
    fn a_switch_is_bounded_by_its_compare() {
        // cmp r0, #1; addls pc, pc, r0, lsl #2; b default; b one; b two; three returns
        let p = run(&[0xE350_0001, 0x908F_F100, 0xEA00_0001, 0xEA00_0001, 0xEA00_0001, 0xE12F_FF1E, 0xE12F_FF1E, 0xE12F_FF1E]);
        assert_eq!(p.switches.get(&0x0200_0004), Some(&vec![0x0200_0008, 0x0200_000C, 0x0200_0010]));
        assert_eq!(found(&p), [(0, (0..8).map(|k| 4 * k).collect())]);
    }

    /// The words of these Thumb halfwords after `blx` to them from ARM (0x00: blx 8; 0x04: bx lr; 0x08: they start).
    fn thumb(halves: &[u16]) -> Vec<u32> {
        let mut words = vec![0xFA00_0000, 0xE12F_FF1E];
        words.extend(halves.chunks(2).map(|h| h[0] as u32 | (*h.get(1).unwrap_or(&0x46C0) as u32) << 16));
        words
    }

    /// `bl` from halfword `at` to halfword `to` (of the same list).
    fn bl(at: usize, to: usize) -> [u16; 2] {
        let off = (to as i32 - at as i32 - 2) * 2;
        [0xF000 | (off >> 12 & 0x7FF) as u16, 0xF800 | (off >> 1 & 0x7FF) as u16]
    }

    #[test]
    fn a_bl_to_its_callers_own_tail_is_a_branch() {
        // push {r4, lr}; sub sp, #8; cmp r0, #0; bne +2; bl tail; add sp, #8; pop {r4, pc}; then a leaf, then
        // the tail: a call, a branch over more than a few instructions, and only then the frame given back
        let (leaf, tail) = (10, 14);
        let mut h = vec![0xB510, 0xB082, 0x2800, 0xD101, 0, 0, 0xB002, 0xBD10, 0x46C0, 0x46C0];
        h[4..6].copy_from_slice(&bl(4, tail));
        h.extend([0x3001, 0x4770, 0x46C0, 0x46C0]); // the leaf: adds r0, #1; bx lr
        h.extend(bl(tail, leaf));
        h.extend([0x2800, 0xD01D]); // cmp r0, #0; beq over the next 30
        h.extend([0x3001; 30]);
        h.extend([0xB002, 0xBD10]);
        let p = run(&thumb(&h));
        let f = p.functions().iter().find(|f| f.entry == 0x0200_0008).unwrap();
        assert!(f.sites.get(&0x0200_0010).is_some_and(|s| s.kind == Kind::Jump), "the bl to the tail is a branch");
        assert!(f.has(0x0200_0008 + 2 * tail as u32) && !p.functions().iter().any(|f| f.entry == 0x0200_0008 + 2 * tail as u32));
        // the bl to the leaf, in the tail, stays a call
        assert!(!f.sites.contains_key(&(0x0200_0008 + 2 * tail as u32)));
        assert!(p.functions().iter().any(|f| f.entry == 0x0200_0008 + 2 * leaf as u32 && f.thumb));
    }

    #[test]
    fn a_bl_into_an_overlay_is_a_call_whatever_lies_there() {
        // push {lr}; bl overlay; pop {pc}; what this overlay has there gives back stack: another one's function is meant
        let mut h = vec![0xB500, 0, 0, 0xBD00];
        h[1..3].copy_from_slice(&bl(1, 0x7C));
        let bytes = |w: Vec<u32>| w.iter().flat_map(|w| w.to_le_bytes()).collect::<Vec<u8>>();
        let main = Loaded::new(Segment { base: 0x0200_0000, data: bytes(thumb(&h)), overlay: None });
        let over = Loaded::new(Segment { base: 0x0200_0100, data: bytes(vec![0xBD10_B002]), overlay: Some(0) });
        let p = Program::new(&[main, over], Arch::V5TE, &[0x0200_0000], None).run();
        let f = p.functions().iter().find(|f| f.entry == 0x0200_0008).unwrap();
        assert!(!f.sites.contains_key(&0x0200_000A) && f.has(0x0200_000E));
    }

    #[test]
    fn a_bl_to_a_function_is_a_call_whatever_its_shape() {
        // each callee returns to its caller: a leaf with branches, one that takes its frame on one path only, one
        // with a literal that reads as a pop, one that adds nothing to sp
        let callees: [&[u16]; 4] = [
            &[0x2800, 0xD001, 0x3001, 0x4770, 0x3801, 0x4770],
            &[0x2800, 0xD001, 0xB510, 0xBD10, 0x4770, 0x46C0],
            &[0x4800, 0x4770, 0xBD10, 0xB002],
            &[0xB000, 0x3001, 0x4770, 0x46C0],
        ];
        for body in callees {
            let mut h = vec![0xB510, 0, 0, 0xBD10, 0x46C0, 0x46C0];
            h[1..3].copy_from_slice(&bl(1, 6));
            h.extend(body);
            let p = run(&thumb(&h));
            let f = p.functions().iter().find(|f| f.entry == 0x0200_0008).unwrap();
            assert!(!f.sites.contains_key(&0x0200_000A), "{body:04X?}");
            assert!(p.functions().iter().any(|f| f.entry == 0x0200_0014 && f.thumb), "{body:04X?}: {:?}", found(&p));
        }
    }

    #[test]
    fn a_pointer_across_words_is_none() {
        // ldr r1, [pc, #2]; bx r1: the word is read at 0x0A and rotated, no address to go to
        let p = run(&[0xE59F_1002, 0xE12F_FF11, 0x0200_0000, 0x0000_0200, 0xE12F_FF1E]);
        assert_eq!(p.functions()[0].sites[&0x0200_0004].target, None);
    }

    #[test]
    fn a_pool_word_someone_points_at_is_volatile() {
        // ldr r1, =slot; ldr r0, slot; str r0, [r1]; bx lr
        let p = run(&[0xE59F_1008, 0xE59F_0008, 0xE581_0000, 0xE12F_FF1E, 0x0200_0014, 7]);
        let v = p.volatile_literals();
        assert!(v.contains(&0x0200_0014) && !v.contains(&0x0200_0010));
    }

    #[test]
    fn tiny_thumb_methods_after_padding_are_functions() {
        // bx lr; Thumb: bx lr, 0000 (padding to a word); movs r0, #0; bx lr; bx lr, 0000; a table of the three
        let p = run(&[0xE12F_FF1E, 0x0000_4770, 0x4770_2000, 0x0000_4770, 0x0200_0005, 0x0200_0009, 0x0200_000D]);
        assert!(p.functions().iter().any(|f| f.entry == 0x0200_0008 && f.thumb), "{:?}", found(&p));
    }
}
