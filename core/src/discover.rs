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

/// What a function does that changes from one of the game's own tasks (coroutines) to another.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Coroutines {
    /// The store that keeps the one left: its address, the register with its block, and where in that sp goes. None: the one
    /// left is over.
    pub kept: Option<(u32, u8, u8)>,
}

/// A game's own change of coroutines, all of it in one function: r4-r11, sp and lr go to one block of memory and come from
/// another, and it returns to where the other one was, or begins it (`stmia r0!, {r4-r11, sp, lr}; ldmia r1!, {r4-r11, sp,
/// lr}; bx lr`; or pc is kept too, a place in the function itself, and loaded with the rest); or nothing is kept, where one
/// ends. Each such task gets a host stack of its own in the runtime (arm_exchange), as the SDK's threads do. Without it the
/// one gone back to was found nowhere on the stack, or ran inside of the one it was left for, deeper with each change. (The C library's longjmp looks as an end does; the runtime knows a
/// coroutine by its sp and lr, and a place setjmp kept is none.)
pub fn exchange(mem: &Memory, f: &Function) -> Option<Coroutines> {
    const KEPT: u16 = 0x6FF0;
    let i: Vec<Insn> = f.insns(mem).take(13).collect();
    let (last, body) = i.split_last()?;
    let inner = |i: &Insn| i.op == Op::B && i.cond == AL && i.target.is_some_and(|to| f.has(to));
    if f.thumb || i.len() > 12 || i.iter().any(|i| i.is_call()) || last.cond != AL || !last.writes_pc() || body.iter().any(|i| i.writes_pc() && !inner(i)) {
        return None;
    }
    let block = |i: &Insn, op: Op| i.op == op && i.cond == AL && i.mode == Mode::Ia && !i.user && i.rn != Some(13) && i.reglist & KEPT == KEPT;
    let load = i.iter().position(|i| block(i, Op::Ldm))?;
    let by_lr = matches!(last.op, Op::Bx | Op::Mov) && last.rm == Some(14);
    let goes = if load + 1 == i.len() { last.reglist & 1 << 15 != 0 } else { by_lr && !i[load + 1..].iter().any(|i| clobbers(i) & KEPT as u32 != 0) };
    if !goes {
        return None;
    }
    let Some(save) = i.iter().position(|i| block(i, Op::Stm)) else {
        return (!i.iter().any(|i| i.op.is_store() || i.op == Op::Stm && i.rn == Some(13))).then_some(Coroutines { kept: None });
    };
    // (what is kept is what the function was called with, and another block is loaded)
    let to = i[save].rn?;
    let moved = i[load].rn != Some(to) || i[save + 1..load.max(save + 1)].iter().any(|i| i.rd == Some(to) && !i.op.is_store());
    if save > load || !moved || i[save].reglist & 1 << 15 != 0 || i[..save].iter().any(|i| clobbers(i) & KEPT as u32 != 0) {
        return None;
    }
    Some(Coroutines { kept: Some((i[save].pc, to, 4 * (i[save].reglist & 0x1FFF).count_ones() as u8)) })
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
    /// Entries of others that its code runs on into, with no jump: nothing a compiler writes. After a call, the
    /// function called: one that does not come back may stand last.
    run_into: Vec<(u32, Option<u32>)>,
    /// Where its conditional branches go.
    branches: Vec<u32>,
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
#[derive(Clone, Copy, Debug, PartialEq)]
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
    /// The registers of these bits: nothing is known of them now.
    fn forget(&mut self, gone: u32) {
        for r in (0..16).filter(|r| gone >> r & 1 != 0) {
            (self.value[r], self.word[r], self.offset[r]) = (None, None, None);
        }
        self.several.retain(|(r, _)| gone >> r & 1 == 0);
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
        Some(m) if i.reglist & !0xF == 0 => is_prologue(m.insn(i.pc.wrapping_add(i.size as u32), i.thumb), mem),
        _ => false,
    }
}

/// `bx lr`, or a pop into pc.
fn is_return(i: &Insn) -> bool {
    i.cond == AL && (i.op == Op::Bx && i.rm == Some(14) || i.op == Op::Ldm && i.rn == Some(13) && i.reglist & 0x8000 != 0)
}

/// ARM's `ldr pc, [rT, rI, lsl #2]`: a jump through a table of addresses.
fn through_table(i: &Insn) -> bool {
    !i.thumb && i.op == Op::Ldr && i.rd == Some(15) && i.rm.is_some() && i.rs.is_none() && i.imm.is_none()
        && i.shift == Shift::Lsl && i.shift_imm == 2 && i.pre && i.add && !i.writeback
}

/// Code does not run on after it: a transfer with no condition that is not a call.
fn ends(i: &Insn) -> bool {
    i.cond == AL && !i.is_call() && i.writes_pc()
}

/// The addresses of n bytes from a; those past the last address of all are none.
fn bytes(a: u32, n: u32) -> std::ops::RangeInclusive<u32> {
    debug_assert!(n > 0);
    a..=a.saturating_add(n - 1)
}

/// What comes after the ARM instruction at a, where it goes on always; nothing comes after the last address of all.
fn after_end(mem: &Memory, a: u32) -> Option<u32> {
    a.checked_add(4).filter(|_| mem.u32(a).is_some_and(|v| v >> 28 == AL as u32))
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
    /// The same, called or jumped to where no other overlay lies: this one is meant.
    pub called: Set<Place>,
    /// Other overlays' areas, not loaded in this run.
    pub areas: Vec<(u32, u32)>,
    far_bl: Set<u32>,
    /// after_bl()'s answers, and whether each asked for something outside the memory.
    bl_to: Map<u32, (After, bool)>,
    accepted: Set<u32>,
    bounded: Set<u32>,
    refused: Set<u32>,
    guessed: Set<u32>,
    pub returns_twice: Set<u32>,
    /// By the caller's entry: the return addresses of its calls to a function that returns twice.
    pub landings: Map<u32, Vec<u32>>,
    /// Those of them where a thread's context was saved, not where a longjmp comes.
    pub saves: Set<u32>,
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
            called: Set::default(),
            areas: Vec::new(),
            far_bl: Set::default(),
            bl_to: Map::default(),
            accepted: Set::default(),
            bounded: Set::default(),
            refused: Set::default(),
            guessed: Set::default(),
            returns_twice: Set::default(),
            landings: Map::default(),
            saves: Set::default(),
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
            for a in (lo & !(step - 1)..=*bytes(lo, n).end()).step_by(step as usize) {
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

    /// Whether a function was found here.
    pub fn has(&self, a: u32) -> bool {
        self.funcs.contains_key(&a)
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
        regs.forget(clobbers(i));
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
        let (mut calls, mut tails, mut run_into) = (Set::default(), Set::default(), Set::default());
        let mut todo = vec![(entry, Regs::default())];
        let mut seen: Set<u32> = Set::default();
        let mut targets: Set<u32> = [entry].into_iter().collect();
        let mut ruled: Vec<u32> = Vec::new();
        let mut own: Set<u32> = Set::default(); // the bytes this descent loads as literals
        let mut through_reg: Vec<(u32, bool)> = Vec::new(); // jumps through a register, and whether they come back
        let (bit, ahead) = if thumb { (HALF, 4) } else { (WORD, 8) };
        while let Some((mut pc, mut regs)) = todo.pop() {
            // the condition of the last conditional transfer while the flags hold, and the addresses passed since
            let mut ended: Option<u8> = None;
            let mut since: Vec<u32> = Vec::new();
            let mut after_bl: Option<u32> = None; // a Thumb bl whose fall-through this is
            let mut runs_on: Option<(u32, Option<u32>)> = None; // where the last instruction goes on, and what it called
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
                    if let Some(on) = runs_on.filter(|on| on.0 == pc) {
                        run_into.insert(on);
                    }
                    t.cuts.insert(pc);
                    tails.insert((pc, thumb));
                    break;
                }
                t.met.insert(pc);
                if self.mem.crosses(entry, pc) {
                    tails.insert((pc, thumb)); // into an overlay: an entry there only if it walks clean
                    break;
                }
                if !thumb && runs_on.is_none() && self.elsewhere(pc) {
                    // a branch into another overlay, not loaded here: looked for there (Thumb's b goes 2 KB at most:
                    // one that leaves the overlay is something else read as Thumb)
                    tails.insert((pc, thumb));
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
                    t.clean.insert(pc.wrapping_add(2));
                }
                if self.is_data(pc, bit) || long && self.is_data(pc.wrapping_add(2), bit) {
                    t.hit = true;
                    f.conflict = true;
                    break;
                }
                seen.insert(pc);
                if let (Some(n), Some(at)) = (i.literal_size(), i.target) {
                    own.extend(bytes(at, n));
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
                    src = Some(i.pc.wrapping_add(ahead)); // bx pc: Thumb's veneer into ARM
                }
                let (lr_before, top_before) = (regs.value[14], regs.top);
                self.step(&mut regs, &i);
                let from_pc = i.op == Op::Mov && i.rm == Some(15) || matches!(i.op, Op::Add | Op::Sub) && i.rn == Some(15);
                // (not the address of a table that the next one jumps through)
                let table = || self.mem.insn(pc.wrapping_add(4), thumb).is_some_and(|n| through_table(&n) && n.rn == Some(14));
                if let (Some(14), false, AL, Some(lr), true) = (i.rd, thumb, i.cond, regs.value[14], from_pc && !table()) {
                    // a return address of its own: code that runs when a local subroutine returns
                    todo.push((lr, Regs::default()));
                    targets.insert(lr);
                }
                let next = pc.wrapping_add(i.size as u32);
                runs_on = match i.is_call() {
                    true => i.target.map(|to| (next, Some(to))), // (through a register: who knows whether it comes back)
                    false => (i.cond != AL || !i.writes_pc()).then_some((next, None)),
                };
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
                if after_bl.is_some_and(|bl| !(filler && pc == bl.wrapping_add(4))) {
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
                    f.branches.push(to);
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
                    let lr = self.lr_set(pc, thumb, AL).filter(|_| !(through_table(&i) && i.rn == Some(14)));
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
                    if through_table(&i) && i.rn == Some(14) {
                        lr = None; // a table's address, one whose words say nothing here
                    }
                    let kind = if lr.is_some() { Kind::Call } else { Kind::Jump };
                    f.sites.insert(pc, Site { kind, target, back: lr });
                    if through {
                        through_reg.push((pc, lr.is_some()));
                    }
                    let goes = if lr.is_some() { &mut calls } else { &mut tails };
                    if let Some(to) = target {
                        goes.insert((to & !1, to & 1 != 0));
                    } else if let (true, Some(v)) = (through, several) {
                        goes.extend(v.iter().map(|&a| (a & !1, i.op == Op::Bx && a & 1 != 0))); // each an entry
                    }
                    if let Some(lr) = lr {
                        if lr & !1 == next {
                            // it comes back here as from a bl: what the callee may destroy is not known any more, lr
                            // before all (kept, it would make the function's own return, `bx r8`, a call to here)
                            regs.forget(0x500F);
                        } else {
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
        for (at, entry) in self.met_from_several(&through_reg, thumb, &seen) {
            if at { &mut calls } else { &mut tails }.insert(entry);
        }
        if !commit {
            // a trial descent marks no data, so its own literals are checked here: code that loads its own
            // instructions is data read as code (a string whose address is odd, taken for a Thumb entry)
            let n = if thumb { 2 } else { 4 };
            f.conflict |= seen.iter().any(|&c| bytes(c, n).any(|b| own.contains(&b)));
        }
        f.code = sorted(&seen);
        f.calls = sorted(&calls);
        f.tails = sorted(&tails);
        f.run_into = sorted(&run_into);
        ruled.retain(|a| targets.contains(a));
        (f, ruled.into_iter().collect())
    }

    /// Where the jumps through a register go by every path that leads to them: a path follows its own registers only,
    /// and where two meet the second stops, so that the address it brought was lost (`adr r3, a; cmp r0, #0; beq go;
    /// adr r3, b; go: adds r3, #1; bx r3`). Each is looked for backwards, through copies and constants added, to
    /// where the register got an address known here; where it got another value, that path says nothing.
    fn met_from_several(&self, jumps: &[(u32, bool)], thumb: bool, seen: &Set<u32>) -> Vec<(bool, Place)> {
        const MOST: usize = 512; // places looked at for one jump
        let mut out = Vec::new();
        if jumps.is_empty() {
            return out;
        }
        let mut before: Map<u32, Vec<u32>> = Map::default();
        for a in sorted(seen) {
            let Some(i) = self.mem.insn(a, thumb) else { continue };
            let long = self.far_bl.contains(&a);
            if let (true, Some(to)) = (i.op == Op::B || long, i.target) {
                before.entry(to).or_default().push(a);
            }
            if !long && (i.cond != AL || i.is_call() || !i.writes_pc()) {
                before.entry(a.wrapping_add(i.size as u32)).or_default().push(a);
            }
        }
        for &(jump, back) in jumps {
            let Some((i, rm)) = self.mem.insn(jump, thumb).and_then(|i| Some((i, i.rm?))) else { continue };
            // (the last: the condition of an assignment the path went by without it; one with the opposite condition
            // before it was then made, if the flags were the same)
            let mut todo = vec![(jump, rm, 0u32, AL)];
            let mut met: Set<(u32, u8, u32, u8)> = Set::default();
            while let Some(state) = todo.pop() {
                if met.len() >= MOST {
                    break;
                }
                if !met.insert(state) {
                    continue;
                }
                let (at, reg, more, without) = state;
                for p in before.get(&at).into_iter().flatten().filter_map(|&a| self.mem.insn(a, thumb)) {
                    let flags = p.s || compares(&p) || p.is_call() || matches!(p.op, Op::Msr | Op::Swi);
                    let without = if flags { AL } else { without };
                    if clobbers(&p) >> reg & 1 == 0 {
                        todo.push((p.pc, reg, more, without));
                        continue;
                    }
                    if p.cond != AL && (without == AL || p.cond != without ^ 1) {
                        todo.push((p.pc, reg, more, p.cond));
                    }
                    if p.rd != Some(reg) || p.writeback {
                        continue;
                    }
                    let plain = p.shift == Shift::None && p.rs.is_none();
                    let value = match (p.op, p.rn, p.rm, p.imm) {
                        (Op::Ldr, Some(15), ..) => p.target.filter(|at| at & 3 == 0).and_then(|at| self.mem.u32(at)),
                        (Op::Add | Op::Sub, Some(15), ..) => p.target,
                        (Op::Add, Some(rn), None, Some(v)) => {
                            todo.push((p.pc, rn, more.wrapping_add(v), without));
                            None
                        }
                        (Op::Sub, Some(rn), None, Some(v)) => {
                            todo.push((p.pc, rn, more.wrapping_sub(v), without));
                            None
                        }
                        (Op::Mov, _, Some(rm), None) if plain && rm != 15 => {
                            todo.push((p.pc, rm, more, without));
                            None
                        }
                        _ => None,
                    };
                    let Some(to) = value.map(|v| v.wrapping_add(more)) else { continue };
                    let place = (to & !1, if i.op == Op::Bx { to & 1 != 0 } else { thumb });
                    let holds = place.1 || to & 3 == 0; // (an ARM address)
                    if holds && (self.mem.inside(place.0, 1) || self.elsewhere(place.0)) {
                        out.push((back, place));
                    }
                }
            }
        }
        out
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
        if own.contains(&pc) || own.contains(&(pc | 1)) {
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
        // a table of addresses: add rT, pc, #n (or its address loaded); ldr pc, [rT, rI, lsl #2]; or the table right
        // behind (ldrls pc, [pc, rI, lsl #2]; b default)
        if through_table(i) {
            let table = if i.rn == Some(15) { i.pc.wrapping_add(8) } else { regs.get(i.rn)? };
            let most = self.bound(i.pc, rm, false, i.cond == 10).map_or(1024, |n| n.saturating_add(1).min(1024));
            let targets = some(self.address_table(table, most))?;
            if commit {
                let n = 4 * targets.len() as u32;
                t.data.push((table, n));
                self.mark(table, n);
            }
            return Some(targets);
        }
        let to_pc = i.rd == Some(15);
        let on_pc = to_pc && i.rn == Some(15);
        let shifted = |n| i.shift == Shift::Lsl && i.shift_imm == n;
        let (first, always) = (i.pc.wrapping_add(8), i.cond == AL);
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
            let targets: Vec<u32> = (0..step).step_by(4).map(|k| first.wrapping_add(4 * k)).collect();
            let real = |&a: &u32| self.mem.insn(a, false).is_some_and(|i| i.op != Op::Undefined);
            return targets.iter().all(real).then_some(targets);
        }
        // unrolled code whose address was kept before it (`mov ip, pc; b end; <32 halfwords copied>; end: ...;
        // rsb r3, r3, #32; add pc, ip, r3, lsl #2`): any of its instructions
        if i.op == Op::Add && to_pc && i.rn != Some(15) && shifted(2) && always {
            for k in 1..72 {
                let p = self.mem.insn(i.pc.wrapping_sub(4 * k), false)?;
                if p.rd == i.rn && p.op == Op::Mov && p.rm == Some(15) && p.shift == Shift::None {
                    let targets = self.run_from(p.pc.wrapping_add(8), t);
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
                let entries = (0..256).map(|k| first.wrapping_add(4 * k));
                targets = entries.take_while(|&a| branch(a).is_some_and(|b| b.cond == AL)).collect();
            } else if always {
                targets = self.run_from(first, t); // a jump into unrolled code
            } else {
                return None;
            }
            if !always {
                targets.insert(0, i.pc.wrapping_add(4));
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
        let (targets, words) = self.offset_table(table);
        let mut targets = some(targets)?;
        if commit {
            let n = 4 * words;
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
            (from, guard) = (a.pc.wrapping_add(4), d.pc);
        } else {
            // add rB, pc, rI, lsl #1
            if a.rn != Some(15) || a.rm.is_none() || a.shift != Shift::Lsl || a.shift_imm != 1 {
                return None;
            }
            (from, index, guard) = (a.pc.wrapping_add(8), a.rm, a.pc);
        }
        let n = self.bound(guard, index?, thumb, false).filter(|&n| n <= 1024)?;
        let (table, base) = (from.wrapping_add(k), last.pc.wrapping_add(if thumb { 4 } else { 8 }));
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
            if !aligned || !self.mem.inside(to, step) || table <= to && to - table < 2 * (n + 1) {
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
    fn offset_table(&self, table: u32) -> (Vec<u32>, u32) {
        let (mut targets, mut limit, mut holes, mut words) = (Vec::new(), u32::MAX, 0, 0);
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
            if !self.mem.inside(to, 4) || to & 3 != 0 || table <= to && to - table < 4 * (k + 1) {
                break;
            }
            if self.mem.insn(to, false).is_none_or(|i| i.op == Op::Undefined) {
                break;
            }
            targets.push(to);
            words = k + 1;
            if to > table {
                limit = limit.min(to);
            }
        }
        (targets, words)
    }

    /// Up to `most` words that are addresses of ARM code outside the table, read while each is one and before the first
    /// target that follows the table.
    fn address_table(&self, table: u32, most: u32) -> Vec<u32> {
        let (mut targets, mut limit) = (Vec::new(), u32::MAX);
        for k in 0..most {
            let at = table.wrapping_add(4 * k);
            if at >= limit || at & 3 != 0 {
                break;
            }
            let Some(to) = self.mem.u32(at) else { break };
            if to & 3 != 0 || !self.mem.inside(to, 4) || self.mem.crosses(table, to) || table <= to && to - table < 4 * (k + 1) {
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
        for a in (0..1024).map(|k| first.wrapping_add(4 * k)) {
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
                if q.is_some_and(|q| q.op == Op::B && q.cond != AL && q.target == Some(p.pc.wrapping_add(p.size as u32))) {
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
    ///
    /// Asked once of each place: the answer is the memory's alone (and whether something outside it was asked for).
    fn after_bl(&mut self, a: u32) -> After {
        if let Some(&(answer, missed)) = self.bl_to.get(&a) {
            if missed {
                self.mem.set_missed(true);
            }
            return answer;
        }
        let before = self.mem.missed();
        self.mem.set_missed(false);
        let answer = self.look_after_bl(a);
        self.bl_to.insert(a, (answer, self.mem.missed()));
        if before {
            self.mem.set_missed(true);
        }
        answer
    }

    fn look_after_bl(&self, a: u32) -> After {
        // instructions looked at, 128 KB of them: far more than any function has, and an end to a walk through what is no
        // code. (It was 2048: a longer tail was taken for a function.)
        const MOST: usize = 1 << 16;
        let sp = |r: Option<u8>| r == Some(13);
        let (mut todo, mut seen, mut gives) = (vec![a], Set::<u32>::default(), Vec::new());
        let mut function = false;
        let mut own: Set<u32> = Set::default(); // the bytes loaded as literals: no code, though they may read as a pop
        while let Some(mut pc) = todo.pop() {
            while seen.len() < MOST && !own.contains(&pc) && seen.insert(pc) {
                let Some(i) = self.mem.insn(pc, true) else { break };
                if let (Some(n), Some(at)) = (i.literal_size(), i.target) {
                    own.extend(bytes(at, n));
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
                        function |= matches!(i.op, Op::Bx | Op::Mov) && i.rm == Some(14) && i.imm.is_none();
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
    /// it) whose descent meets data once the rest is known was not one, nor was one that the code before it runs on
    /// into: most often another overlay's function, loaded at the same addresses. It is refused and the discovery
    /// done again without it.
    pub fn run(mut self) -> Program<'a> {
        const TRIES: usize = 12;
        for n in 1..=TRIES {
            self.guessed.clear();
            self.rounds();
            let wrong = |a: &u32| self.funcs.get(a).is_some_and(|&i| self.order[i].conflict);
            let mut bad: Set<u32> = self.guessed.iter().copied().filter(wrong).collect();
            bad.extend(self.not_starts());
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
        self.returns_twice = self.order.iter().filter(|f| self.saves_itself(f) && exchange(&self.mem, f).is_none()).map(|f| f.entry).collect();
        let leaves: Set<u32> = self.order.iter().filter(|f| self.is_setjmp(f) || self.changes_stacks(f)).map(|f| f.entry).collect();
        for f in &self.order {
            let calls = f.insns(&self.mem).filter(|i| matches!(i.op, Op::Bl | Op::Blx));
            let mut backs: Vec<u32> = Vec::new();
            for i in calls {
                let (Some(to), back) = (i.target, i.pc.wrapping_add(i.size as u32)) else { continue };
                if self.returns_twice.contains(&to) {
                    self.saves.insert(back);
                } else if !leaves.contains(&to) {
                    continue;
                }
                backs.push(back);
            }
            if !backs.is_empty() {
                backs.sort_unstable();
                self.landings.insert(f.entry, backs);
            }
        }
        self
    }

    /// Guessed entries that are in the middle of a function: its code runs on into them, or branches to them on a
    /// condition from right before. The function must be known, or start with a prologue or where one would (a leaf has
    /// no prologue). Where it is a guess with no prologue, and what it runs into has one, it is the function that was
    /// none: data read as code. (A function that ends in a conditional jump to the next one, with no prologue there, looks
    /// the same as a label: the next one, called from elsewhere alone, is then left to the interpreter.)
    fn not_starts(&self) -> Vec<u32> {
        let opens = |f: &Function| is_prologue(self.mem.insn(f.entry, f.thumb), Some(&self.mem));
        let at = |a: u32| self.funcs.get(&a).map(|&i| &self.order[i]);
        let comes_back = |a: u32| at(a).is_some_and(|f| f.sites.values().any(|s| s.kind == Kind::Return));
        let mut out = Vec::new();
        for f in self.order.iter().filter(|f| !f.conflict) {
            let known = !self.guessed.contains(&f.entry) || opens(f);
            let sure = known || self.boundary(f.entry, f.thumb);
            let run_into = f.run_into.iter().filter(|(_, called)| called.is_none_or(comes_back)).map(|x| x.0);
            let step = if f.thumb { 2 } else { 4 };
            let branches = f.branches.iter().copied().filter(|&to| to > f.entry && f.has(to.wrapping_sub(step)));
            for (to, runs_on) in run_into.map(|to| (to, true)).chain(branches.map(|to| (to, false))) {
                let Some(g) = at(to).filter(|g| g.entry != f.entry) else { continue };
                match opens(g) {
                    false if sure && self.guessed.contains(&to) => out.push(to),
                    true if runs_on && !known => out.push(f.entry),
                    _ => {}
                }
            }
        }
        out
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
            new.extend(self.thread_seeds());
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
        let Some(&last) = f.code.last().filter(|_| !f.thumb) else {
            return false;
        };
        f.insns(&self.mem).any(|i| {
            let address = matches!(i.op, Op::Add | Op::Sub) && i.rn == Some(15) && !matches!(i.rd, Some(14 | 15));
            if !address || i.target.is_none_or(|to| to < f.entry || to.saturating_sub(last) >= 0x20) {
                return false;
            }
            for b in (1..5).map(|k| i.pc.wrapping_add(4 * k)) {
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

    /// The C library's setjmp: stmia r0, {r4-r11, sp, lr}; mov r0, #0; bx lr. A longjmp comes back to where it was called,
    /// from anywhere below: no thread's context, so the runtime is told of nothing, but its calls are waited for. Without
    /// that each longjmp left the calls it jumps out of on the host's stack (a game with a scheduler of its own does it for
    /// every task of every frame).
    fn is_setjmp(&self, f: &Function) -> bool {
        const KEPT: u16 = 0x6FF0;
        let i: Vec<Insn> = f.insns(&self.mem).collect();
        let [save, zero, back] = &i[..] else { return false };
        !f.thumb
            && i.iter().all(|i| i.cond == AL)
            && (save.op, save.rn, save.mode, save.user) == (Op::Stm, Some(0), Mode::Ia, false)
            && save.reglist & KEPT == KEPT
            && save.reglist & 1 << 15 == 0
            && (zero.op, zero.rd, zero.imm) == (Op::Mov, Some(0), Some(0))
            && (back.op, back.rm) == (Op::Bx, Some(14))
    }

    /// A game's own change from one of its tasks to another: it keeps r4-r11 and lr on the stack and sp in memory, takes another
    /// sp, the registers from there, and goes where that one was. What it was called by goes on when another change comes back:
    /// so its calls are waited for as setjmp's are. Without that the one gone back to ran inside of the task it was left for, and
    /// that inside of the one before (the host's stack grew with each task that came and went). (One that keeps lr elsewhere is
    /// a task's way back alone: what called it is gone with the task's calls, and nothing waits there.)
    fn changes_stacks(&self, f: &Function) -> bool {
        const KEPT: u16 = 0x0FF0;
        let i: Vec<Insn> = f.insns(&self.mem).take(40).collect();
        let Some((last, body)) = i.split_last() else { return false };
        if f.thumb || i.len() == 40 || !last.writes_pc() || body.iter().any(|i| i.writes_pc()) || i.iter().any(|i| i.cond != AL) {
            return false;
        }
        let taken = |i: &Insn| (i.op, i.rd) == (Op::Str, Some(13)) && i.rn != Some(13);
        let pushes_lr = |i: &&Insn| i.rn == Some(13) && i.writeback && (i.op == Op::Stm && i.reglist & 1 << 14 != 0 || (i.op, i.rd) == (Op::Str, Some(14)));
        if !body.iter().take_while(|i| !taken(i)).any(|i| pushes_lr(&i)) {
            return false;
        }
        // (a register that has had this function's own sp: no other's)
        let own = |r: u8| body.iter().any(|i| i.rd == Some(r) && (i.rn == Some(13) || i.rm == Some(13)) && i.op.is_data());
        let mut steps = i.iter();
        steps.any(|i| (i.op, i.rn) == (Op::Stm, Some(13)) && i.writeback && i.reglist & KEPT == KEPT)
            && steps.any(taken)
            && steps.any(|i| match i.op {
                Op::Ldr => i.rd == Some(13) && i.rn != Some(13),
                Op::Mov => i.rd == Some(13) && i.rm.is_some_and(|r| r != 13 && !own(r)),
                _ => false,
            })
            && steps.any(|i| (i.op, i.rn) == (Op::Ldm, Some(13)) && i.writeback && i.reglist & KEPT == KEPT)
    }

    fn clean_descent(&mut self, a: u32, thumb: bool, minimum: usize) -> bool {
        let f = self.walk(a, thumb, false);
        !f.conflict && f.code.len() >= minimum && f.code.iter().all(|&c| self.size_at(c) == 0)
    }

    /// Calls and jumps into an overlay from outside it: an entry when its descent there is clean; otherwise they are
    /// meant for another overlay loaded at the same address.
    fn crossing_seeds(&mut self) -> Vec<Place> {
        let mut out = Vec::new();
        let reached = self.crossing.iter().chain(&self.foreign).chain(&self.called).copied().collect();
        for (a, thumb) in sorted(&reached) {
            if self.entry(a).is_some() || self.refused.contains(&a) {
                continue;
            }
            let Some(i) = self.mem.insn(a, thumb).filter(|i| !Self::opens_none(i)) else { continue };
            let meant = self.crossing.contains(&(a, thumb)) || self.called.contains(&(a, thumb));
            if !meant && !(is_prologue(Some(i), Some(&self.mem)) || self.boundary(a, thumb)) {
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
            let starts = self.mem.insn(t, thumb).is_some_and(|i| !Self::opens_none(&i)) && self.boundary(t, thumb);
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
                let Some(i) = self.mem.insn(t, thumb).filter(|i| !Self::opens_none(i)) else {
                    return false;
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
        // both in vtables): an entry too, when a table or a literal points at it and it starts after a function's end. Or
        // after words of zeros, which do nothing if run (andeq r0, r0, r0) and no compiler writes: room left at the start of the ITCM,
        // which the program's start calls before it puts something else there; the interrupts' handler comes next.
        for ((t, thumb), places) in inner {
            let pointed = self.literal_loaded.contains(&(t | thumb as u32)) || places.iter().any(|&p| self.pointer_neighbour(p));
            if pointed && (self.boundary(t, thumb) || !thumb && self.after_zeros(t)) {
                out.insert((t, thumb));
            }
        }
        out
    }

    /// Code at a, taken for ARM code like the word of zeros right before it.
    fn after_zeros(&self, a: u32) -> bool {
        let prev = a.wrapping_sub(4);
        self.size_at(prev) == 4 && self.mem.u32(prev) == Some(0) && self.mem.u32(a) != Some(0)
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

    /// What no function opens with: a condition, or in Thumb a halfword of zeros (data that reads as movs r0, r0).
    fn opens_none(i: &Insn) -> bool {
        i.cond != AL || i.thumb && i.raw == 0
    }

    /// a follows data, or code that does not run on; or, unclassified, a return or the literal pool of such code: the
    /// end of an unreached function (tiny virtual methods sit in a row).
    fn boundary(&self, a: u32, thumb: bool) -> bool {
        let prev = a.wrapping_sub(if thumb { 2 } else { 4 });
        // code already found right before it says itself whether it ends, in its own state: a Thumb function may lie
        // before an ARM one, and may be padded to a word (0000 or a nop)
        let ended = |at: u32, thumb: bool| self.mem.insn(at, thumb).is_some_and(|i| ends(&i));
        let padding = |at: u32| self.size_at(at) == 0 && !self.is_data(at, BYTE) && matches!(self.mem.u16(at), Some(0x0000 | 0x46C0));
        let (two, four) = (a.wrapping_sub(2), a.wrapping_sub(4));
        if self.mem.seg(a).is_some_and(|s| s.seg.base == a) {
            return true; // nothing is before it: an overlay's first function
        }
        if !thumb && self.size_at(two) == 2 {
            return ended(two, true);
        }
        if !thumb && padding(two) && self.size_at(four) == 2 {
            return ended(four, true);
        }
        if thumb && self.size_at(two) == 0 && self.size_at(four) == 4 && ended(four, false) {
            return true;
        }
        // a Thumb function's padding before a Thumb one
        if thumb && a & 3 == 0 && padding(prev) {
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
            (0..n).all(|k| loaded.contains(&pool.wrapping_add(4 * k)))
        })
    }

    /// A few straight-line instructions from a that end in a return, right after which (past a literal pool of a word
    /// or two) known code or a prologue begins: a tiny function that exactly fills the gap between two others.
    fn fills_gap(&self, a: u32, thumb: bool) -> bool {
        let step = if thumb { 2 } else { 4 };
        for b in (0..4).map(|k| a.wrapping_add(step * k)) {
            let Some(i) = self.mem.insn(b, thumb).filter(|i| i.cond == AL) else { return false };
            if self.size_at(b) != 0 || self.is_data(b, BYTE) {
                return false;
            }
            if i.writes_pc() {
                return is_return(&i)
                    && [0, 4, 8].map(|k| b.wrapping_add(step + k)).iter().any(|&n| {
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
        for b in [a.wrapping_add(4), a.wrapping_add(8)] {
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

    /// The routines of threaded code. Each ends by going on to the next along a list that is not the stack (`ldm lr!, {r8-r10,
    /// pc}`, `ldr pc, [rL], #4`), or by a table of them (`ldr pc, [rT, rI, lsl #2]`: an emulator's, one for each instruction.
    /// Where the table is known it is a switch, and its function none of these; a switch whose table came in a register looks
    /// the same, and is code as well):
    /// nothing calls them, and what points at them is often made as the game runs. They are looked for
    /// where a literal leads, and after such an end, its literals and zeros; and taken when the descent there meets no data
    /// and has such an end itself. (The way out of the thread they may share with a function known.)
    fn thread_seeds(&mut self) -> Vec<Place> {
        /// No routine is longer, in bytes, up to the first place where it can go on to the next.
        const NEAR: u32 = 0x800;
        // (what another segment lies over is not there)
        let seen_of = |s: &Arc<Loaded>, a: &u32| self.mem.seg(*a).is_some_and(|t| std::ptr::eq(&**t, &**s));
        let mut threads: Vec<u32> = self.mem.segs.iter().flat_map(|s| s.threads().iter().copied().filter(move |a| seen_of(s, a))).collect();
        threads.sort_unstable();
        if threads.is_empty() {
            return Vec::new();
        }
        let known = threads.iter().filter(|a| self.size_at(**a) == 4 && !self.switches.contains_key(a)).filter_map(|&a| after_end(&self.mem, a));
        let mut work: Vec<u32> = known.chain(self.literal_loaded.iter().copied().filter(|a| a & 3 == 0)).collect();
        work.sort_unstable();
        work.dedup();
        let loaded = self.literal_loaded.clone(); // (what one not taken loads says nothing)
        let (mut out, mut seen, mut pool) = (Vec::new(), Set::default(), Set::default());
        while let Some(from) = work.pop() {
            let skipped = |a: &u32| self.size_at(*a) == 0 && (pool.contains(a) || self.is_data(*a, WORD) || self.mem.u32(*a) == Some(0));
            let Some(a) = (from..=from.saturating_add(0x100)).step_by(4).find(|a| !skipped(a)) else { continue };
            let near = threads.get(threads.partition_point(|&t| t < a)).is_some_and(|&t| t - a < NEAR);
            if !near || !self.mem.inside(from, 4) || self.mem.crosses(from, a) || self.size_at(a) != 0 || self.entry(a).is_some() {
                continue;
            }
            if !seen.insert(a) || self.refused.contains(&a) || self.mem.insn(a, false).is_none_or(|i| Self::opens_none(&i)) {
                continue;
            }
            let f = self.walk(a, false, false);
            // (data would have Thumb code in the middle of it, a literal in code, a call into the middle of a function)
            let literals: Vec<u32> = f.insns(&self.mem)
                .filter_map(|i| i.literal_size().zip(i.target))
                .flat_map(|(n, a)| (a & !3..=*bytes(a, n).end()).step_by(4))
                .collect();
            let long = |a: u32| self.size_at(a) == 2 && self.mem.insn(a, true).is_some_and(|i| i.size == 4); // (Thumb's bl)
            let free = |a: u32| self.size_at(a) == 0 && self.size_at(a.wrapping_add(2)) == 0 && !long(a.wrapping_sub(2));
            let goes = f.calls.iter().chain(&f.tails).all(|&(to, _)| self.entry(to).is_some() || free(to & !3));
            let whole = !f.conflict && goes && f.code.iter().all(|&c| self.size_at(c) == 4 || free(c)) && literals.iter().all(|&a| free(a));
            let switch = |c: &u32| self.switches.contains_key(c) || f.sites.get(c).is_some_and(|s| s.kind == Kind::Switch);
            let ends: Vec<u32> = f.code.iter().copied().filter(|c| threads.binary_search(c).is_ok() && !switch(c)).collect();
            if whole && !ends.is_empty() {
                out.push((a, false));
                pool.extend(literals);
                work.extend(ends.into_iter().filter_map(|a| after_end(&self.mem, a)));
            }
        }
        self.literal_loaded = loaded;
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
            out.extend([v, v & !1, v & !3].into_iter().filter(|t| pools.get(t).is_some_and(|n| v - t < *n)));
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
    fn calls_to_a_change_of_stacks_are_waited_for() {
        // push {lr}; bl 0x10; pop {pc}; between functions; then the callee
        let of = |callee: &[u32]| run(&[&[0xE92D_4000, 0xEB00_0001, 0xE8BD_8000, 0xE1A0_0000][..], callee].concat()).landings;
        // push {lr}; push {r4-r11}; str sp, [r3]; mov sp, r2; pop {r4-r11}; bx r1
        let to = [0xE52D_E004, 0xE92D_0FF0, 0xE583_D000, 0xE1A0_D002, 0xE8BD_0FF0, 0xE12F_FF11];
        // push {r4-r11, lr}; str sp, [r3]; ldr sp, [r2]; pop {r4-r11, pc}
        let either = [0xE92D_4FF0, 0xE583_D000, 0xE592_D000, 0xE8BD_8FF0];
        for callee in [&to[..], &either[..]] {
            assert_eq!(of(callee).get(&0x0200_0000), Some(&vec![0x0200_0008]));
        }
        let with = |k: usize, insn: u32| { let mut c = to; c[k] = insn; c };
        for (what, callee) in [
            ("r11 not kept", with(1, 0xE92D_07F0)),
            ("lr kept elsewhere: a task's way back", with(0, 0xE584_E000)),
            ("sp not kept", with(2, 0xE583_4000)),
            ("sp kept on itself", with(2, 0xE58D_D000)),
            ("its own sp", with(3, 0xE1A0_D00D)),
            ("no other sp", with(3, 0xE1A0_4002)),
            ("the registers not from there", with(4, 0xE8B0_0FF0)),
            ("on a condition", with(3, 0x01A0_D002)),
            ("the registers taken before the other sp", [to[0], to[1], to[2], to[4], to[3], to[5]]),
            ("the registers left there", with(4, 0xE89D_0FF0)),
        ] {
            assert!(of(&callee).is_empty(), "{what}");
        }
        // push {r4-r11, lr}; mov r11, sp; str sp, [r0]; mov sp, r11; pop {r4-r11, pc}
        assert!(of(&[0xE92D_4FF0, 0xE1A0_B00D, 0xE580_D000, 0xE1A0_D00B, 0xE8BD_8FF0]).is_empty(), "its own sp again");
    }

    #[test]
    fn a_change_of_coroutines_is_known() {
        let of = |words: &[u32]| { let p = run(words); exchange(&p.mem, &p.functions()[0]) };
        let kept = |at: u32, reg, sp| Some(Coroutines { kept: Some((0x0200_0000 + at, reg, sp)) });
        // ldr r12, [pc, #16]; str r0, [r12]; stmia r0!, {r4-r11, sp, lr}; ldmia r1!, {r4-r11, sp, lr}; bx lr
        let plain = [0xE59F_C010, 0xE58C_0000, 0xE8A0_6FF0, 0xE8B1_6FF0, 0xE12F_FF1E, 0xE1A0_0000, 0xE1A0_0000];
        // stmia r1, {r4-r11, sp, lr}; add r3, pc, #4; str r3, [r1, #40]; ldmia r2, {r4-r11, sp, lr, pc}; bx lr
        let with_pc = [0xE881_6FF0, 0xE28F_3004, 0xE581_3028, 0xE892_EFF0, 0xE12F_FF1E];
        // ldr r1, [r12, #4]; stmia r1!, {r4-r11, sp, lr}; ldr r1, [r12]; ldmia r1!, {r4-r11, sp, lr}; mov pc, lr
        let back = [0xE59C_1004, 0xE8A1_6FF0, 0xE59C_1000, 0xE8B1_6FF0, 0xE1A0_F00E];
        // mov r0, #0; b over the next; ...; ldr r1, [r12]; ldmia r1!, {r4-r11, sp, lr}; bx lr
        let end = [0xE3A0_0000, 0xEA00_0000, 0xE1A0_0000, 0xE59C_1000, 0xE8B1_6FF0, 0xE12F_FF1E];
        assert_eq!([of(&plain), of(&with_pc), of(&back), of(&end)], [kept(8, 0, 32), kept(0, 1, 32), kept(4, 1, 32), Some(Coroutines { kept: None })]);
        let p = run(&[&[0xE92D_4000, 0xEB00_0001, 0xE8BD_8000, 0xE1A0_0000][..], &with_pc].concat());
        assert!(p.landings.is_empty() && p.returns_twice.is_empty() && p.saves.is_empty(), "it is no context save of the SDK's");
        assert_eq!(of(&[plain[0], plain[1], 0xE8A0_7FF0, 0xE8B1_7FF0, plain[4], plain[5], plain[6]]), kept(8, 0, 36), "r12 too");
        let with = |k: usize, insn: u32| { let mut c = plain; c[k] = insn; c };
        for (what, words) in [
            ("sp not kept", with(2, 0xE8A0_4FF0)),
            ("lr not kept", with(2, 0xE8A0_2FF0)),
            ("r4 not taken", with(3, 0xE8B1_6FE0)),
            ("from where they went", with(3, 0xE890_6FF0)),
            ("on a condition", with(3, 0x08B1_6FF0)),
            ("r4 changed before it is kept", with(1, 0xE1A0_4001)),
            ("taken before they are kept", [plain[0], plain[1], plain[3], plain[2], plain[4], plain[5], plain[6]]),
            ("it goes elsewhere", with(4, 0xE12F_FF12)),
        ] {
            assert_eq!(of(&words), None, "{what}");
        }
        assert_eq!(of(&[0xE8BD_6FF0, 0xE12F_FF1E]), None, "off its own stack: a return");
    }

    #[test]
    fn calls_to_setjmp_are_waited_for() {
        // push {lr}; bl 0x10; pop {pc}; between functions; then the callee's three
        let of = |callee: [u32; 3]| run(&[&[0xE92D_4000, 0xEB00_0001, 0xE8BD_8000, 0xE1A0_0000][..], &callee].concat());
        let p = of([0xE8A0_6FF0, 0xE3A0_0000, 0xE12F_FF1E]);
        assert_eq!(p.landings.get(&0x0200_0000), Some(&vec![0x0200_0008]));
        assert!(p.returns_twice.is_empty() && p.saves.is_empty(), "it is no thread's context");
        assert_eq!(of([0xE880_7FF0, 0xE3A0_0000, 0xE12F_FF1E]).landings.len(), 1, "no writeback, r12 too");
        for (what, callee) in [
            ("not lr", [0xE8A0_2FF0, 0xE3A0_0000, 0xE12F_FF1E]),
            ("not r4", [0xE8A0_6FE0, 0xE3A0_0000, 0xE12F_FF1E]),
            ("by r1", [0xE8A1_6FF0, 0xE3A0_0000, 0xE12F_FF1E]),
            ("a load", [0xE8B0_6FF0, 0xE3A0_0000, 0xE12F_FF1E]),
            ("returns 1", [0xE8A0_6FF0, 0xE3A0_0001, 0xE12F_FF1E]),
        ] {
            assert!(of(callee).landings.is_empty(), "{what}");
        }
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
        let callees: [&[u16]; 5] = [
            &[0x2800, 0xD001, 0x3001, 0x4770, 0x3801, 0x4770],
            &[0x2800, 0xD001, 0xB510, 0xBD10, 0x4770, 0x46C0],
            &[0x4800, 0x4770, 0xBD10, 0xB002],
            &[0xB000, 0x3001, 0x4770, 0x46C0],
            &[0x2800, 0xD001, 0x3001, 0x46F7, 0x3801, 0x46F7], // (mov pc, lr)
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
    fn a_jump_goes_where_each_path_to_it_says() {
        // 08: adr r3, one (1C); cmp r0, #0; beq go; adr r3, two (20); cmp r0, #9; beq go; adr r3, three (24);
        // 16: go: adds r3, #1; bx r3; 1A: nop; the three: movs r0, #n; bx lr
        let h = [0xA304, 0x2800, 0xD003, 0xA304, 0x2809, 0xD000, 0xA303, 0x3301, 0x4718, 0x46C0,
                 0x2001, 0x4770, 0x2002, 0x4770, 0x2003, 0x4770];
        let entries = |h: &[u16]| -> Vec<u32> {
            let p = run(&thumb(h));
            let mut v: Vec<u32> = p.functions().iter().filter(|f| f.thumb && f.entry >= 0x0200_001C).map(|f| f.entry & 0xFF).collect();
            v.sort();
            v
        };
        assert_eq!(entries(&h), [0x1C, 0x20, 0x24]);
        // on one path the register comes from memory: the two others are still known
        let mut one = h;
        one[3] = 0x680B; // ldr r3, [r1]
        assert_eq!(entries(&one), [0x1C, 0x24]);
        // ldr r3, [r1] where they meet: none of them is where it goes
        let mut none = h;
        none[7] = 0x680B;
        assert_eq!(entries(&none), [0u32; 0]);
        // ARM: adr r3, 18; cmp r0, #0; adreq r3, 20; adrne r3, 28; bx r3; nop; three functions: the first address is
        // always written over
        let p = run(&[0xE28F_3010, 0xE350_0000, 0x028F_3010, 0x128F_3014, 0xE12F_FF13, NOP,
                      mov(0, 1), BX_LR, mov(0, 2), BX_LR, mov(0, 3), BX_LR]);
        let mut v: Vec<u32> = p.functions().iter().map(|f| f.entry & 0xFF).collect();
        v.sort();
        assert_eq!(v, [0, 0x20, 0x28]);
        // the same with cmp r1, #0 between the two: the first address may stay
        let p = run(&[0xE28F_3014, 0xE350_0000, 0x028F_3014, 0xE351_0000, 0x128F_3014, 0xE12F_FF13, NOP,
                      mov(0, 1), BX_LR, mov(0, 2), BX_LR, mov(0, 3), BX_LR]);
        let mut v: Vec<u32> = p.functions().iter().map(|f| f.entry & 0xFF).collect();
        v.sort();
        assert_eq!(v, [0, 0x1C, 0x24, 0x2C]);
        // through a copy: mov r3, r2 where they meet, and the addresses in r2
        let mut copy = h;
        (copy[0], copy[3], copy[6], copy[7]) = (0xA204, 0xA204, 0xA203, 0x1C53); // adr r2...; adds r3, r2, #1
        assert_eq!(entries(&copy), [0x1C, 0x20, 0x24]);
    }

    #[test]
    fn a_table_of_addresses_is_a_switch() {
        // 00: push {lr}; add rT, pc, #0; ldr pc, [rT, r0, lsl #2]; 0C: three addresses; 18: mov r0, #1; pop {pc};
        // mov r0, #2; pop {pc}; mov r0, #3; pop {pc}
        let of = |rt: u32| vec![
            PUSH, 0xE28F_0000 | rt << 12, 0xE790_F100 | rt << 16, AT + 0x18, AT + 0x20, AT + 0x28,
            mov(0, 1), POP, mov(0, 2), POP, mov(0, 3), POP,
        ];
        for rt in [2, 7, 14] {
            let p = run(&of(rt)); // (r14: the table's address is no return address)
            assert_eq!(targets(&p, 8), Some(vec![0x18, 0x20, 0x28]), "r{rt}");
            assert_eq!(site(&p, 0, 8).map(|s| (s.kind, s.back)), Some((Kind::Switch, None)), "r{rt}");
            same(&p, &[(0, &[(0, 0x0C), (0x18, 0x30)])]);
        }
        // its address loaded: 04: ldr lr, [pc, #0x24] (the word at 30)
        let mut w = of(14);
        w[1] = 0xE59F_E024;
        w.push(AT + 0x0C);
        let p = run(&w);
        assert_eq!(targets(&p, 8), Some(vec![0x18, 0x20, 0x28]));
        assert_eq!(site(&p, 0, 8).map(|s| (s.kind, s.back)), Some((Kind::Switch, None)));
        // its first word is Thumb's: no switch, and no call that comes back to the table either
        let mut w = of(14);
        w[3] |= 1;
        assert_eq!(site(&run(&w), 0, 8).map(|s| (s.kind, s.back)), Some((Kind::Jump, None)));
        // the table's address not known: no switch
        let mut w = of(2);
        w[1] = 0xE591_2000; // ldr r2, [r1]
        assert_eq!(targets(&run(&w), 8), None);
        // cmp r0, #1; ldrls pc, [pc, r0, lsl #2]; b 1C; two addresses, and a third word that reads as one; four returns
        let w = [0xE350_0001, 0x979F_F100, go(B, 8, 0x1C), AT + 0x18, AT + 0x1C, AT + 0x20, BX_LR, BX_LR, BX_LR];
        assert_eq!(targets(&run(&w), 4), Some(vec![0x18, 0x1C]), "as many as the compare says");
    }

    #[test]
    fn a_function_pointed_at_begins_after_zeros() {
        // 00: push {lr}; bl 18; ldr r1, [pc, #4] (14); str r1, [r0]; pop {pc}; 14: where the function is; 18: two words that
        // are called, and run on into it; 20: the function
        let of = |before: u32, to: u32, opens: u32| [PUSH, go(BL, 4, 0x18), 0xE59F_1004, 0xE580_1000, POP, AT + to, before, before, opens, POP];
        let entries = |w: &[u32]| found(&run(w)).iter().map(|f| f.0).collect::<Vec<_>>();
        assert_eq!(entries(&of(0, 0x20, PUSH)), [0, 0x18, 0x20]);
        assert_eq!(entries(&of(mov(0, 2), 0x20, PUSH)), [0, 0x18]); // code runs on into it
        assert_eq!(entries(&of(0, 0x20, mov(0, 1))), [0, 0x18]); // it does not open as a function does (not_starts)
        assert_eq!(entries(&of(0, 0x1C, PUSH)), [0, 0x18]); // the zeros themselves are none
    }

    #[test]
    fn the_routines_of_threaded_code_are_found() {
        const NEXT: u32 = 0xE8BE_8700; // ldm lr!, {r8-r10, pc}
        // 00: push {lr}; ldr r2, [pc, #0xC] (18); str r2, [r0]; mov lr, r1; ldm lr!, {r8-r10, pc}; 14: bx lr; 18: where the
        // routines are: 1C: two zeros; 24: one with a literal; 30: the literal; 34: another; 3C: no routine, a function that
        // returns, unless something calls it
        let of = |next: u32| vec![
            PUSH, 0xE59F_200C, 0xE580_2000, 0xE1A0_E001, NEXT, BX_LR, AT + 0x1C,
            0, 0, 0xE59F_3004, mov(0, 1), next, 0xE1A0_0000, mov(0, 2), next, mov(0, 3), BX_LR, mov(0, 4), BX_LR,
        ];
        let entries = |w: &[u32]| found(&run(w)).iter().map(|f| f.0).collect::<Vec<_>>();
        for next in [NEXT, 0xE494_F004, 0xE799_F10B] {
            assert_eq!(entries(&of(next)), [0, 0x24, 0x34], "{next:08X}"); // (the others: ldr pc, [r4], #4; ldr pc, [r9, r11, lsl #2])
        }
        // a table's own ldr, a list on the stack (by both), a list not gone on along, one of other steps: no threads
        for other in [0xE594_F004, 0xE8BD_8700, 0xE49D_F004, 0xE89E_8700, 0xE494_F008] {
            assert!(!entries(&of(other)).contains(&0x24), "{other:08X}");
        }
        // a function with a switch of its own there: 24: add r2, pc, #0; ldr pc, [r2, r0, lsl #2]; two addresses; 34: a return
        let mut w = of(NEXT);
        w[9..15].copy_from_slice(&[0xE28F_2000, 0xE792_F100, AT + 0x34, AT + 0x34, mov(0, 2), BX_LR]);
        assert_eq!(entries(&w), [0]);
        // code that goes into another function's switch past where its table is named: 0C: add r3, pc, #0; ldr pc, [r3, r0,
        // lsl #2]; two addresses; 1C: a return; where the other is; 24: mov; beq 10; bx lr; 30: what
        // reads as the end of a routine
        let w = [
            PUSH, 0xE59F_2014, 0xE580_2000, 0xE28F_3000, 0xE793_F100, AT + 0x1C, AT + 0x1C, BX_LR, AT + 0x24, mov(0, 1), go(0x0A00_0000, 0x28, 0x10), BX_LR, NEXT,
        ];
        assert_eq!(entries(&w), [0]);
        // one that meets an undefined instruction is data; what comes after it is not looked at
        let mut w = of(NEXT);
        w[10] = 0xFFFF_FFFF;
        assert_eq!(entries(&w), [0]);
        // one whose literal is an instruction of the function that goes in: 04 there
        let mut w = of(NEXT);
        w[9] = 0xE51F_3028; // ldr r3, [pc, #-0x28]
        assert_eq!(entries(&w), [0]);
        // one that calls the middle of that function, or whose second word of a literal is its last instruction
        let mut w = of(NEXT);
        w[10] = go(0xEB00_0000, 0x28, 4);
        assert_eq!(entries(&w), [0]);
        let mut w = of(NEXT);
        (w[9], w[5]) = (0xE14F_21DC, NEXT); // ldrd r2, [pc, #-0x1C]: 10 and 14
        (w[4], w[3]) = (BX_LR, go(B, 0x0C, 0x14));
        assert_eq!(entries(&w), [0]);
        // one with a Thumb function in the middle of an instruction: 0C: blx 2A, which is bx lr
        let mut w = of(NEXT);
        (w[3], w[10]) = (0xFB00_0005, 0x4770_1001);
        assert_eq!(entries(&w), [0, 0x2A]);
        // one that calls a word with a Thumb function in its second half: 0C: blx 16
        let mut w = of(NEXT);
        (w[3], w[5], w[10]) = (0xFB00_0000, 0x4770_0000, go(0xEB00_0000, 0x28, 0x14));
        assert_eq!(entries(&w), [0, 0x16]);
        // an overlay over the routines, with a function that returns where the program goes on to the next
        let bytes = |w: &[u32]| w.iter().flat_map(|w| w.to_le_bytes()).collect::<Vec<u8>>();
        let segs = [
            Loaded::new(Segment { base: AT, data: bytes(&of(NEXT)), overlay: None }),
            Loaded::new(Segment { base: AT + 0x1C, data: bytes(&[0, 0, mov(0, 1), mov(0, 2), BX_LR, 0]), overlay: Some(0) }),
        ];
        let p = Program::new(&segs, Arch::V5TE, &[AT], None).run();
        assert!(!found(&p).iter().any(|f| f.0 == 0x24));
        // a way out shared with the function that goes in: 00: push {lr}; ldr r2, [pc, #8] (14); mov lr, r1; 0C: pop {pc};
        // 10: a word; 14: the address; 18: cmp r0, #0; ldmlt lr!, {r8-r10, pc}; b 0C
        let w = [PUSH, 0xE59F_2008, 0xE1A0_E001, POP, 0xFFFF_FFFF, AT + 0x18, 0xE350_0000, 0xB8BE_8700, go(B, 0x20, 0x0C)];
        assert_eq!(found(&run(&w)), [(0, vec![0, 4, 8, 0xC]), (0x18, vec![0xC, 0x18, 0x1C, 0x20])]);
    }

    #[test]
    fn the_last_addresses_of_all_are_looked_at_like_others() {
        // 00: push {lr}; ldr r2, [pc, #8] (14); str r2, [r0]; mov lr, r1; 10: what follows; 14: where the routine is
        let head = |base: u32| [PUSH, 0xE59F_2008, 0xE580_2000, 0xE1A0_E001, BX_LR, base + 0x18];
        const NEXT: u32 = 0xE8BE_8700; // ldm lr!, {r8-r10, pc}
        let entries = |tail: &[u32], base: u32| {
            let words = [&head(base)[..], tail].concat();
            let data = words.iter().flat_map(|w| w.to_le_bytes()).collect();
            let p = Program::new(&[Loaded::new(Segment { base, data, overlay: None })], Arch::V5TE, &[base], None).run();
            let mut out: Vec<(u32, Vec<u32>)> = p.functions().iter().map(|f| (f.entry - base, f.code.iter().map(|a| a - base).collect())).collect();
            out.sort();
            (out, p.volatile_literals().len())
        };
        for (what, tail) in [
            ("a routine's end is the last word", vec![mov(0, 1), NEXT]),
            ("a literal is the last word", vec![0xE59F_3000, NEXT, 7]),
            ("a literal of 8 bytes is the last", vec![0xE1CF_20D0, NEXT, 7, 7]),
            ("the first half of one is, the rest past the end", vec![0xE1CF_20D0, NEXT, 7]),
        ] {
            let size = 4 * (6 + tail.len() as u32);
            let (here, top) = (entries(&tail, AT), entries(&tail, 0u32.wrapping_sub(size)));
            assert_eq!(here.0.iter().map(|f| f.0).collect::<Vec<_>>(), [0, 0x18], "{what}");
            assert_eq!(top, here, "{what}");
        }
        // ends of every kind, in any order, as the last words: nothing counts past the last address
        let ends = [
            NEXT, PUSH, POP, BX_LR, mov(0, 1), 7, 0, 0xE59F_3000, 0xE1CF_20D0, 0x979F_F100, 0xE79F_F100, 0x908F_F100, 0xE08F_F180, 0xE04F_F000,
            0xE350_0001, 0xE28F_1004, 0xE580_1000, 0xE59F_C000, 0xE12F_FF1C, 0xEB00_0000, 0xFA00_0000, 0x4770_B500, 0xF800_F000, 0x4700_4778,
        ];
        let mut k = 1u32;
        for _ in 0..4000 {
            let tail: Vec<u32> = (0..6).map(|_| { k = k.wrapping_mul(1_664_525).wrapping_add(1_013_904_223); ends[(k >> 16) as usize % ends.len()] }).collect();
            assert_eq!(entries(&tail, 0u32.wrapping_sub(48)), entries(&tail, AT), "{tail:08X?}");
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

    // ---- the bounds of functions -------------------------------------------------------------
    const AT: u32 = 0x0200_0000;
    const BX_LR: u32 = 0xE12F_FF1E;
    const PUSH: u32 = 0xE92D_4000; // push {lr}
    const POP: u32 = 0xE8BD_8000; // pop {pc}
    const NOP: u32 = 0xE1A0_0000;

    /// mov rd, #n
    fn mov(rd: u32, n: u32) -> u32 {
        0xE3A0_0000 | rd << 12 | n
    }

    /// The branch `op` (0xEA00_0000 b, 0xEB00_0000 bl, or with a condition) at the offset `at` to the offset `to`.
    fn go(op: u32, at: u32, to: u32) -> u32 {
        op | to.wrapping_sub(at + 8) >> 2 & 0xFF_FFFF
    }
    const B: u32 = 0xEA00_0000;
    const BL: u32 = 0xEB00_0000;

    /// The runs of addresses [lo, hi) a function's code lies in, as offsets from the program's start.
    fn spans(p: &Program, f: &Function) -> Vec<(u32, u32)> {
        let mut out: Vec<(u32, u32)> = Vec::new();
        for &a in &f.code {
            let (lo, hi) = (a - AT, a - AT + p.mem.insn(a, f.thumb).unwrap().size as u32);
            match out.last_mut() {
                Some(last) if last.1 == lo => last.1 = hi,
                _ => out.push((lo, hi)),
            }
        }
        out
    }

    /// A function as it should be found: its entry (an offset, bit 0 for Thumb) and where its code lies.
    type Want<'a> = (u32, &'a [(u32, u32)]);

    /// What was found and should not have been, and the other way round.
    fn differences(p: &Program, want: &[Want]) -> Vec<String> {
        let hex = |v: &[(u32, u32)]| v.iter().map(|(a, b)| format!("{a:X}-{b:X}")).collect::<Vec<_>>().join(" ");
        let mut out = Vec::new();
        for f in p.functions() {
            let (key, code) = (f.key() - AT, spans(p, f));
            match want.iter().find(|w| w.0 == key) {
                None => out.push(format!("one too many: {key:X} ({})", hex(&code))),
                Some(w) if w.1 != code => out.push(format!("{key:X}: {} and not {}", hex(&code), hex(w.1))),
                _ => {}
            }
            if f.conflict {
                out.push(format!("{key:X}: a conflict"));
            }
        }
        let missing = want.iter().filter(|w| !p.functions().iter().any(|f| f.key() - AT == w.0));
        out.extend(missing.map(|w| format!("missing: {:X} ({})", w.0, hex(w.1))));
        out
    }

    fn same(p: &Program, want: &[Want]) {
        let d = differences(p, want);
        assert!(d.is_empty(), "{}", d.join("; "));
    }

    fn site(p: &Program, f: u32, at: u32) -> Option<Site> {
        p.functions().iter().find(|g| g.key() == AT + f).unwrap().sites.get(&(AT + at)).copied()
    }

    /// 0: bl 10; bl 18. 10: mov r0, #1; b 20. 18: mov r0, #2; b 20. 20: add r0, r0, #16; bx lr
    fn shared_tail() -> Program<'static> {
        run(&[PUSH, go(BL, 4, 0x10), go(BL, 8, 0x18), POP, mov(0, 1), go(B, 0x14, 0x20), mov(0, 2), go(B, 0x1C, 0x20), 0xE280_0010, BX_LR])
    }

    #[test]
    fn a_tail_two_functions_jump_to_is_in_both() {
        let p = shared_tail();
        same(&p, &[(0, &[(0, 0x10)]), (0x10, &[(0x10, 0x18), (0x20, 0x28)]), (0x18, &[(0x18, 0x28)])]);
        assert_eq!(site(&p, 0x10, 0x24).map(|s| s.kind), Some(Kind::Return));
    }

    #[test]
    fn a_map_that_is_wrong_is_told() {
        // (what `same` stands on: the tail as a function of its own, one left out, one made longer)
        let p = shared_tail();
        let (a, b) = ([(0x10, 0x18), (0x20, 0x28)], [(0x18, 0x28)]);
        let d = |want: &[Want]| differences(&p, want);
        assert_eq!(d(&[(0, &[(0, 0x10)]), (0x10, &a), (0x18, &b), (0x20, &[(0x20, 0x28)])]), ["missing: 20 (20-28)"]);
        assert_eq!(d(&[(0, &[(0, 0x10)]), (0x10, &a)]), ["one too many: 18 (18-28)"]);
        assert_eq!(d(&[(0, &[(0, 0x14)]), (0x10, &a), (0x18, &b)]), ["0: 0-10 and not 0-14"]);
    }

    #[test]
    fn code_after_a_conditional_return_is_the_functions() {
        // 0: bl c. c: cmp r0, #0; bxeq lr; mov r0, #5; bx lr
        let p = run(&[PUSH, go(BL, 4, 0xC), POP, 0xE350_0000, 0x012F_FF1E, mov(0, 5), BX_LR]);
        same(&p, &[(0, &[(0, 0xC)]), (0xC, &[(0xC, 0x1C)])]);
        assert_eq!([0x10, 0x18].map(|a| site(&p, 0xC, a).map(|s| s.kind)), [Some(Kind::Return); 2]);
    }

    #[test]
    fn a_branch_into_another_overlay_ends_the_function_there() {
        let at = |words: &[u32], thumb: bool| {
            let data = words.iter().flat_map(|w| w.to_le_bytes()).collect();
            let mut p = Program::new(&[Loaded::new(Segment { base: AT, data, overlay: Some(0) })], Arch::V5TE, &[AT | thumb as u32], None);
            p.areas = vec![(AT + 0x100, AT + 0x200)];
            let p = p.run();
            (p.functions()[0].tails.clone(), p.functions()[0].conflict)
        };
        assert_eq!(at(&[mov(0, 1), go(B, 4, 0x100)], false), (vec![(AT + 0x100, false)], false));
        assert_eq!(at(&[mov(0, 1), go(0x0A00_0000, 4, 0x1FC), BX_LR], false), (vec![(AT + 0x1FC, false)], false), "beq");
        for to in [0xFC, 0x200] {
            assert_eq!(at(&[mov(0, 1), go(B, 4, to)], false), (vec![], true), "no overlay is at {to:X}");
        }
        assert_eq!(at(&[0xE07D_2001], true), (vec![], true), "Thumb's b to 100");
        // no branch: the code runs on to the end of its overlay, and the next begins there
        let mut p = Program::new(&[Loaded::new(Segment { base: AT, data: vec![0; 8], overlay: Some(0) })], Arch::V5TE, &[AT], None);
        p.areas = vec![(AT + 8, AT + 0x100)];
        assert!(p.run().functions()[0].conflict);
    }

    #[test]
    fn a_second_entry_in_the_middle_ends_the_first() {
        // 0: bl 10; bl 14. 10: add r0, r0, #1. 14: add r0, r0, #2; bx lr
        let p = run(&[PUSH, go(BL, 4, 0x10), go(BL, 8, 0x14), POP, 0xE280_0001, 0xE280_0002, BX_LR]);
        same(&p, &[(0, &[(0, 0x10)]), (0x10, &[(0x10, 0x14)]), (0x14, &[(0x14, 0x1C)])]);
        let f = p.functions().iter().find(|f| f.entry == AT + 0x10).unwrap();
        assert_eq!(f.tails, [(AT + 0x14, false)], "it goes on in the other");
    }

    #[test]
    fn recursion_ends_and_each_entry_is_there_once() {
        // 0: bl 10; bl 20. 10 calls itself, 20 and 30 each other: push {lr}; subs r0, r0, #1; blne; pop {pc}
        let one = |at: u32, to: u32| [PUSH, 0xE250_0001, go(0x1B00_0000, at + 8, to), POP];
        let mut w = vec![PUSH, go(BL, 4, 0x10), go(BL, 8, 0x20), POP];
        w.extend([one(0x10, 0x10), one(0x20, 0x30), one(0x30, 0x20)].concat());
        let p = run(&w);
        same(&p, &[(0, &[(0, 0x10)]), (0x10, &[(0x10, 0x20)]), (0x20, &[(0x20, 0x30)]), (0x30, &[(0x30, 0x40)])]);
        assert_eq!(p.functions().len(), 4);
    }

    /// 8: push {r4, lr}; sub sp, #8; bl 14; add sp, #8; pop {r4, pc}, and at 14 this code.
    fn before(code: &[u16]) -> Program<'static> {
        let mut h = vec![0xB510, 0xB082, 0, 0, 0xB002, 0xBD10];
        h[2..4].copy_from_slice(&bl(2, 6));
        h.extend(code);
        run(&thumb(&h))
    }

    #[test]
    fn whose_stack_it_gives_back_tells_a_tail_from_a_function() {
        // two pieces of one size that end alike: adds r0, #1; <two instructions>; add sp, #8; pop {r4, pc}. The first
        // gives back what its caller took; the other takes the same first
        let p = before(&[0x3001, 0x3002, 0x3003, 0xB002, 0xBD10, 0x46C0]);
        same(&p, &[(0, &[(0, 8)]), (9, &[(8, 0x10), (0x14, 0x1E)])]); // (nothing comes back after the bl)
        assert_eq!(site(&p, 9, 0xC), Some(Site { kind: Kind::Jump, target: Some(AT + 0x15), back: None }));
        let p = before(&[0x3001, 0xB510, 0xB082, 0xB002, 0xBD10, 0x46C0]);
        same(&p, &[(0, &[(0, 8)]), (9, &[(8, 0x14)]), (0x15, &[(0x14, 0x1E)])]);
        assert_eq!(site(&p, 9, 0xC), None, "a call");
    }

    #[test]
    fn a_long_tail_is_looked_at_to_its_end() {
        // the same tail past n times adds r0, #1. The limit, 65536, is this analysis's own, nothing of the DS: past it
        // the bl is taken for a call, and the tail for a function
        let tail = |n: usize| before(&[vec![0x3001; n], vec![0xB002, 0xBD10]].concat());
        for n in [2047, 2048, 2060, 65535] {
            let p = tail(n);
            same(&p, &[(0, &[(0, 8)]), (9, &[(8, 0x10), (0x14, 0x18 + 2 * n as u32)])]);
            assert_eq!(site(&p, 9, 0xC).map(|s| s.kind), Some(Kind::Jump), "{n}");
        }
        for n in [65536] {
            let p = tail(n);
            same(&p, &[(0, &[(0, 8)]), (9, &[(8, 0x14)]), (0x15, &[(0x14, 0x18 + 2 * n as u32)])]);
            assert_eq!(site(&p, 9, 0xC), None, "{n}");
        }
    }

    /// 0: ldr r3, [the pool]; mov lr, pc; bx r3; bl to the last function; bx lr, the pool; a Thumb function;
    /// then the ARM function add r0, r0, #7; bx lr, that only a table leads to, beside one that is called.
    #[test]
    fn a_small_arm_function_is_found_after_a_thumb_one() {
        for (thumb, ends) in [(&[0x2001u16, 0x4770][..], true), (&[0x4770], true), (&[0x2001, 0x2002, 0x4770], true), (&[0x2001, 0x3001], false)] {
            // the Thumb code at 0x18, padded to a word with a nop
            let mut h = thumb.to_vec();
            if h.len() % 2 == 1 {
                h.push(0x46C0);
            }
            let small = 0x18 + 2 * h.len() as u32;
            let mut w = vec![0xE59F_300C, 0xE1A0_E00F, 0xE12F_FF13, go(0xEB00_0000, 0xC, small + 8), 0xE12F_FF1E, AT + 0x19];
            w.extend(h.chunks(2).map(|h| h[0] as u32 | (h[1] as u32) << 16));
            w.extend([0xE280_0007, 0xE12F_FF1E, 0xE12F_FF1E, 0, AT + small + 8, AT + small]);
            let p = run(&w);
            let found = p.functions().iter().any(|f| f.key() == AT + small);
            assert_eq!(found, ends, "{thumb:X?}");
        }
    }

    #[test]
    fn a_boundary_is_told_in_the_state_of_the_code_before() {
        const ARM: bool = false;
        const THUMB: bool = true;
        // the words from AT; the instructions already found, (offset, size); then, in that state, is this offset a function's?
        type Row<'a> = (&'a [u32], &'a [(u32, u8)], bool, u32, bool);
        let rows: [Row; 17] = [
            (&[0, 0x4770_2001, 0], &[(4, 2), (6, 2)], ARM, 8, true),     // Thumb: movs r0, #1; bx lr
            (&[0, 0x3001_4770, 0], &[(4, 2), (6, 2)], ARM, 8, false),    // bx lr; adds r0, #1
            (&[0, 0x46C0_4770, 0], &[(4, 2)], ARM, 8, true),             // bx lr, and a nop nobody reached
            (&[0, 0x0000_4770, 0], &[(4, 2)], ARM, 8, true),             // the same with zeros
            (&[0, 0x46C0_3001, 0], &[(4, 2)], ARM, 8, false),            // adds r0, #1, and a nop
            (&[0, 0x1234_4770, 0], &[(4, 2)], ARM, 8, false),            // bx lr, and what is no padding
            (&[0, 0x46C0_4770, 0], &[], ARM, 8, false),                  // nothing of it was found
            (&[0, BX_LR, 0], &[(4, 4)], THUMB, 8, true),                 // Thumb after ARM's bx lr
            (&[0, NOP, 0], &[(4, 4)], THUMB, 8, false),                  // and after ARM code that runs on
            (&[0, BX_LR, 0], &[], THUMB, 8, false),                      // not found: it is not known to be ARM
            (&[0, 0x4770_3001, 0], &[(4, 2), (6, 2)], THUMB, 8, true),   // Thumb after Thumb: adds r0, #1; bx lr
            (&[0, 0xE12F_FF13, 0], &[(4, 4)], ARM, 8, true),             // bx r3, found: it ends
            (&[0, 0xE12F_FF13, 0], &[], ARM, 8, false),                  // not found: only a return tells
            (&[0, BX_LR, 0], &[], ARM, 8, true),
            (&[0, NOP, 0], &[], ARM, 8, false),
            (&[0xE59F_0000, BX_LR, 0x1234_5678, 0], &[], ARM, 0xC, true),    // ldr r0, [pc]; bx lr; the literal
            (&[0xE59F_0000, BX_LR, 0x1234_5678, 0], &[], THUMB, 0xC, false),
        ];
        for (n, (words, found, thumb, at, want)) in rows.iter().enumerate() {
            let data = words.iter().flat_map(|w| w.to_le_bytes()).collect();
            let mut p = Program::new(&[Loaded::new(Segment { base: AT, data, overlay: None })], Arch::V5TE, &[], None);
            for &(o, size) in *found {
                *p.code.of(&p.mem, AT + o) = size;
            }
            assert_eq!(p.boundary(AT + at, *thumb), *want, "row {n}");
        }
        // after data there is always one
        let mut p = Program::new(&[Loaded::new(Segment { base: AT, data: vec![0x11; 12], overlay: None })], Arch::V5TE, &[], None);
        assert!(!p.boundary(AT + 8, ARM) && !p.boundary(AT + 8, THUMB));
        p.mark(AT + 4, 4);
        assert!(p.boundary(AT + 8, ARM) && p.boundary(AT + 8, THUMB));
    }

    #[test]
    fn a_segments_first_address_is_a_boundary() {
        let p = Program::new(&[Loaded::new(Segment { base: AT, data: vec![0; 8], overlay: Some(0) })], Arch::V5TE, &[], None);
        for thumb in [false, true] {
            assert!(p.boundary(AT, thumb) && !p.boundary(AT + 4, thumb), "{thumb}");
        }
    }

    /// The overlay's functions, by offset (an odd one: Thumb), once the program calls these places in it: some of
    /// the calls are meant for another overlay, loaded at the same address.
    fn called_in_overlay(words: &[u32], calls: &[u32]) -> Vec<u32> {
        const OVER: u32 = 0x100;
        const BLX: u32 = 0xFA00_0000;
        let bytes = |w: &[u32]| w.iter().flat_map(|w| w.to_le_bytes()).collect::<Vec<u8>>();
        let mut main = vec![PUSH];
        for (n, &to) in calls.iter().enumerate() {
            let at = 4 + 4 * n as u32;
            main.push(go(if to & 1 != 0 { BLX } else { BL }, at, OVER + (to & !3)));
        }
        main.push(POP);
        let main = Loaded::new(Segment { base: AT, data: bytes(&main), overlay: None });
        let over = Loaded::new(Segment { base: AT + OVER, data: bytes(words), overlay: Some(0) });
        let p = Program::new(&[main, over], Arch::V5TE, &[AT], None).run();
        let mut out: Vec<u32> = p.functions().iter().map(|f| f.key()).filter(|&k| k >= AT + OVER).map(|k| k - AT - OVER).collect();
        out.sort();
        out
    }

    #[test]
    fn a_call_meant_for_another_overlay_splits_no_function() {
        const BEQ: u32 = 0x0A00_0000;
        const CMP: u32 = 0xE350_0000;
        type Row<'a> = (&'a str, &'a [u32], &'a [u32], &'a [u32]);
        let rows: [Row; 11] = [
            ("two functions", &[PUSH, POP, mov(0, 1), BX_LR], &[0, 8], &[0, 8]),
            ("the code runs on into it", &[PUSH, mov(0, 1), mov(1, 2), POP], &[0, 8], &[0]),
            ("also with a prologue, once it is the only guess", &[PUSH, mov(0, 1), PUSH, POP], &[0, 8], &[0, 8]),
            ("after a call that comes back", &[PUSH, go(BL, 4, 0x10), mov(1, 2), POP, mov(0, 1), BX_LR], &[0, 8], &[0, 0x10]),
            ("after one that does not", &[PUSH, go(BL, 4, 0x10), mov(1, 2), BX_LR, go(B, 0x10, 0x10)], &[0, 8], &[0, 8, 0x10]),
            ("a label right after", &[PUSH, CMP, go(BEQ, 8, 0x10), POP, mov(0, 1), POP], &[0, 0x10], &[0]),
            ("a function further on", &[PUSH, CMP, go(BEQ, 8, 0x14), POP, 0, mov(0, 1), BX_LR], &[0, 0x14], &[0, 0x14]),
            ("a jump on a condition to the next function", &[CMP, go(BEQ, 4, 0xC), BX_LR, PUSH, POP], &[0, 0xC], &[0, 0xC]),
            ("data that runs into a prologue", &[mov(0, 1), mov(1, 2), PUSH, POP], &[0, 8], &[8]),
            ("neither has a prologue, the first starts where a function would", &[mov(0, 1), mov(1, 2), mov(2, 3), BX_LR], &[0, 8], &[0]),
            ("... nor does the first: nobody knows", &[mov(0, 1), mov(1, 2), mov(2, 3), BX_LR], &[4, 8], &[4, 8]),
        ];
        for (what, words, calls, want) in rows {
            assert_eq!(called_in_overlay(words, calls), want, "{what}");
        }
    }

    #[test]
    fn zeros_open_no_thumb_function() {
        assert_eq!(called_in_overlay(&[0x4770_2001], &[1]), [1]); // movs r0, #1; bx lr
        assert_eq!(called_in_overlay(&[0x4770_0000], &[1]), [0u32; 0]);
    }

    #[test]
    fn what_a_bl_goes_to_is_told_by_the_stack() {
        use After::*;
        let rows: [(&[u16], After); 19] = [
            (&[0xBC10, 0x4770], Goes),                  // pop {r4}; bx lr
            (&[0xBD10], Goes),                          // pop {r4, pc}
            (&[0xB002, 0x4770], Goes),                  // add sp, #8
            (&[0xB510, 0xBD10], Function),              // push {r4, lr}; pop {r4, pc}
            (&[0xB082, 0xB002, 0x4770], Function),      // sub sp, #8; add sp, #8
            (&[0xB000, 0xB510, 0xBD10], Function),      // add sp, #0 says nothing
            (&[0x3001, 0x4770], Function),              // adds r0, #1; bx lr
            (&[0xC802, 0x4770], Function),              // ldmia r0!, {r1}: not the stack
            (&[0xA801, 0x4770], Function),              // add r0, sp, #4: sp stays
            (&[0x448D, 0x4770], Function),              // add sp, r1: nobody knows by how much
            (&[0xC002, 0xBD10], Goes),                  // stmia r0!, {r1}: not the stack
            (&[0x3801, 0xBD10], Goes),                  // subs r0, #1
            (&[0x4798, 0xBD10], Goes),                  // blx r3 comes back
            (&[0x4718, 0xBD10], Unknown),               // bx r3 does not
            (&[0xE000, 0xBD10, 0x4770], Function),      // b over the pop
            (&[0xD000, 0x4770, 0xBD10], Goes),          // beq: both ways
            (&[0xDE00, 0xBD10], Unknown),               // undefined
            (&[0xF800, 0xBD10], Unknown),               // a bl's second half alone
            (&[0x4800, 0x46C0, 0xBD10, 0xBD10], Unknown),    // ldr r0, [pc]; nop; its literal, which reads as a pop
        ];
        let asked = |h: &[u16]| {
            let data = h.iter().flat_map(|w| w.to_le_bytes()).collect();
            Program::new(&[Loaded::new(Segment { base: AT, data, overlay: None })], Arch::V5TE, &[], None).after_bl(AT)
        };
        for (h, want) in rows {
            assert_eq!(asked(h), want, "{h:X?}");
        }
        // the literal is four bytes and no more: ldr r0, [pc]; b over it; the literal; bx lr
        assert_eq!(asked(&[0x4800, 0xE001, 0xBD10, 0xBD10, 0x4770]), Function);
    }

    #[test]
    fn registers_are_forgotten_by_their_bits() {
        let mut r = Regs { several: vec![(3, vec![1]), (4, vec![2])], ..Regs::default() };
        (r.value, r.word, r.offset) = ([Some(1); 16], [Some(2); 16], [Some(3); 16]);
        r.forget(1 << 3 | 1 << 14);
        for k in 0..16u8 {
            let left = k != 3 && k != 14;
            assert_eq!([r.value, r.word, r.offset].map(|v| v[k as usize].is_some()), [left; 3], "r{k}");
        }
        assert_eq!((r.several(Some(3)), r.several(Some(4))), (None, Some(&vec![2])));
    }

    #[test]
    fn a_bl_before_a_literal_pool_is_a_branch() {
        // 8: ldr r0, [pc, #4]; nop; bl 14; the literal; 14: bx r3 (which alone says neither tail nor function)
        let mut h = vec![0x4801, 0x46C0, 0, 0, 0x1234, 0x0000, 0x4718, 0x46C0];
        h[2..4].copy_from_slice(&bl(2, 6));
        let p = run(&thumb(&h));
        same(&p, &[(0, &[(0, 8)]), (9, &[(8, 0x10), (0x14, 0x16)])]);
        assert_eq!(site(&p, 9, 0xC).map(|s| s.kind), Some(Kind::Jump));
        // the same bl with code after it: a call
        h[0] = 0x3001;
        h[4..6].copy_from_slice(&[0x3001, 0x4718]);
        let p = run(&thumb(&h));
        same(&p, &[(0, &[(0, 8)]), (9, &[(8, 0x14)]), (0x15, &[(0x14, 0x16)])]);
    }

    #[test]
    fn literals_that_read_as_push_and_pop_are_data() {
        // 0: bl c. c: ldr r0, =; ldr r1, =; bx lr; push {r4, lr}; pop {r4, pc}: the literals
        let p = run(&[PUSH, go(BL, 4, 0xC), POP, 0xE59F_0004, 0xE59F_1004, BX_LR, 0xE92D_4010, 0xE8BD_8010]);
        same(&p, &[(0, &[(0, 0xC)]), (0xC, &[(0xC, 0x18)])]);
        assert!((0x18..0x20).all(|a| p.is_data(AT + a, BYTE)) && !p.is_data(AT + 0x14, WORD));
        // the same words that nothing loads are a function: it is the load that tells
        let p = run(&[PUSH, go(BL, 4, 0xC), POP, mov(0, 4), mov(1, 4), BX_LR, 0xE92D_4010, 0xE8BD_8010]);
        assert_eq!(differences(&p, &[(0, &[(0, 0xC)]), (0xC, &[(0xC, 0x18)])]), ["one too many: 18 (18-20)"]);
        // Thumb: a literal that reads as pop {r4, pc}; push {lr} is no proof that the bl before it goes to a tail
        let p = before(&[0x4801, 0x4770, 0x46C0, 0x46C0, 0xBD10, 0xB500]);
        same(&p, &[(0, &[(0, 8)]), (9, &[(8, 0x14)]), (0x15, &[(0x14, 0x18)])]);
    }

    #[test]
    fn a_load_of_pc_goes_where_its_literal_says() {
        // 0: ldr pc, [pc, #-4]; the address; (nothing's); c: mov r0, #5; bx lr
        let p = run(&[0xE51F_F004, AT + 0xC, 0xFFFF_FFFF, mov(0, 5), BX_LR]);
        same(&p, &[(0, &[(0, 4)]), (0xC, &[(0xC, 0x14)])]);
        assert_eq!(site(&p, 0, 0), Some(Site { kind: Kind::Jump, target: Some(AT + 0xC), back: None }));
        assert!(p.is_data(AT + 4, WORD));
        // the ARMv5's changes to Thumb: movs r0, #5; bx lr
        let p = run(&[0xE51F_F004, AT + 0xD, 0xFFFF_FFFF, 0x4770_2005]);
        same(&p, &[(0, &[(0, 4)]), (0xD, &[(0xC, 0x10)])]);
    }

    #[test]
    fn a_prologue_nobody_calls_is_a_function_after_an_end() {
        // 0: bx lr. 4: push {r4, lr}; pop {r4, pc}
        same(&run(&[BX_LR, 0xE92D_4010, 0xE8BD_8010]), &[(0, &[(0, 4)]), (4, &[(4, 0xC)])]);
        // after a word that is neither data nor an end nobody knows what it is
        same(&run(&[BX_LR, NOP, 0xE92D_4010, 0xE8BD_8010]), &[(0, &[(0, 4)])]);
    }

    #[test]
    fn a_pointer_in_data_needs_more_than_an_address() {
        // code nobody calls after a word that says nothing, and a pointer to it: no function
        let lone = [BX_LR, NOP, mov(0, 1), BX_LR, 0, 0, AT + 8, 0];
        same(&run(&lone), &[(0, &[(0, 4)])]);
        // the same in a table, beside a pointer to a known function
        let mut table = lone;
        table[7] = AT;
        table[1] = BX_LR;
        same(&run(&table), &[(0, &[(0, 4)]), (8, &[(8, 0x10)])]);
        // a prologue is enough
        same(&run(&[BX_LR, NOP, 0xE92D_4010, 0xE8BD_8010, 0, 0, AT + 8, 0]), &[(0, &[(0, 4)]), (8, &[(8, 0x10)])]);
    }

    // ---- switches ----------------------------------------------------------------------------
    /// The words `head`, then at each address of `cases` (the order of the table) mov r0, #its place; bx lr, and at
    /// the end the default's: (the words, the offsets of the cases, of the default).
    fn with_cases(head: &[u32], n: u32) -> (Vec<u32>, Vec<u32>, u32) {
        let first = 4 * head.len() as u32;
        let mut w = head.to_vec();
        for k in 0..n {
            w.extend([mov(0, k & 0xFF), BX_LR]);
        }
        w.extend([mov(0, 0x63), BX_LR]);
        (w, (0..n).map(|k| first + 8 * k).collect(), first + 8 * n)
    }

    /// `guard`, the switch, a branch to the default, then `n` branches to the cases: CodeWarrior's table. The first
    /// word of `guard` that is 0 becomes `cond` (a branch) to the default.
    fn branches(guard: &[u32], cond: u32, switch: u32, n: u32) -> (Vec<u32>, u32) {
        let at = 4 * guard.len() as u32;
        let table = at + 8;
        let head = vec![0; (table / 4 + n) as usize];
        let (mut w, cases, default) = with_cases(&head, n);
        w[..guard.len()].copy_from_slice(guard);
        if let Some(k) = guard.iter().position(|&g| g == 0) {
            w[k] = go(cond, 4 * k as u32, default);
        }
        w[(at / 4) as usize] = switch;
        w[(at / 4 + 1) as usize] = go(B, at + 4, default);
        for (k, &c) in cases.iter().enumerate() {
            let a = table + 4 * k as u32;
            w[(a / 4) as usize] = go(B, a, c);
        }
        (w, at)
    }

    fn targets(p: &Program, at: u32) -> Option<Vec<u32>> {
        p.switches.get(&(AT + at)).map(|v| v.iter().map(|a| a - AT).collect())
    }

    /// The whole program is one function without a hole: every case was reached, and nothing else was found.
    fn whole(p: &Program, words: &[u32]) {
        same(p, &[(0, &[(0, 4 * words.len() as u32)])]);
    }

    const ADDLS: u32 = 0x908F_F100; // addls pc, pc, r0, lsl #2

    #[test]
    fn a_table_of_branches_has_as_many_as_its_compare_says() {
        // cmp r0, #n: the default's branch, then n + 1 entries
        for n in [0, 1, 255] {
            let (w, at) = branches(&[0xE350_0000 | n], 0, ADDLS, n + 1);
            let p = run(&w);
            assert_eq!(targets(&p, at), Some((0..n + 2).map(|k| at + 4 + 4 * k).collect()), "#{n}");
            assert_eq!(site(&p, 0, at).map(|s| s.kind), Some(Kind::Switch));
            whole(&p, &w);
        }
    }

    #[test]
    fn a_range_of_cases_is_counted_from_its_first() {
        // cmp r0, #n; bhi default; subs r1, r0, #k; addpl pc, pc, r1, lsl #2: n - k + 1 entries
        for (n, k) in [(5, 5), (12, 10), (255, 200)] {
            let (w, at) = branches(&[0xE350_0000 | n, 0, 0xE250_1000 | k], 0x8A00_0000, 0x508F_F101, n - k + 1);
            let p = run(&w);
            assert_eq!(targets(&p, at), Some((0..n - k + 2).map(|j| at + 4 + 4 * j).collect()), "{k} to {n}");
            whole(&p, &w);
        }
    }

    #[test]
    fn a_signed_switch_takes_the_upper_bound() {
        // cmp r0, #n; bgt default; cmp r0, #0; addge pc, pc, r0, lsl #2
        for n in [0, 3, 255] {
            let (w, at) = branches(&[0xE350_0000 | n, 0, 0xE350_0000], 0xCA00_0000, 0xA08F_F100, n + 1);
            let p = run(&w);
            assert_eq!(targets(&p, at), Some((0..n + 2).map(|j| at + 4 + 4 * j).collect()), "#{n}");
            whole(&p, &w);
        }
    }

    #[test]
    fn a_compare_of_something_else_bounds_nothing() {
        // cmp r1, #1, and cmp r0, #1; add r0, r0, #1: the entries are the branches that lie there (three), not the
        // two the compare would give. Reading them so is this analysis's own rule
        for guard in [vec![0xE351_0001], vec![0xE350_0001, 0xE280_0001]] {
            let (w, at) = branches(&guard, 0, ADDLS, 3);
            let p = run(&w);
            assert_eq!(targets(&p, at), Some((0..4).map(|k| at + 4 + 4 * k).collect()), "{guard:X?}");
            whole(&p, &w);
            // and where no branch lies: no switch
            let mut w = w;
            w[at as usize / 4 + 2] = 0;
            w[at as usize / 4 + 1] = mov(0, 1);
            let p = run(&w);
            assert_eq!((targets(&p, at), site(&p, 0, at)), (None, Some(Site { kind: Kind::Jump, target: None, back: None })));
        }
    }

    /// CodeWarrior's Thumb switch at 8 (past `pad` nops), its table of n + 1 offsets right after it, then the cases
    /// (movs r0, #k; bx lr) and the default. `two`: its other form, add r0, pc; bx r0 with odd offsets.
    fn half_switch(pad: usize, n: u16, two: bool) -> (Vec<u16>, usize) {
        let mut h = vec![0x46C0; pad];
        h.extend([0x2800 | n, 0, 0x1800, 0x4478]); // cmp r0, #n; bhi default; adds r0, r0, r0; add r0, pc
        let tail: &[u16] = if two { &[0x8880, 0x4478, 0x4700] } else { &[0x88C0, 0x0400, 0x1400, 0x4487] }; // ldrh r0, [r0, #4 or 6]; ...
        h.extend(tail);
        let table = h.len();
        let from = if two { table - 2 } else { table - 1 } + 2; // the add of pc, + 4
        let cases = table + n as usize + 1;
        h.extend((0..=n as usize).map(|k| (2 * (cases + 2 * k - from)) as u16 | two as u16));
        for k in 0..=n {
            h.extend([0x2000 | k, 0x4770]);
        }
        h[pad + 1] = 0xD800 | (h.len() - pad - 3) as u16;
        h.extend([0x2063, 0x4770]);
        (h, table)
    }

    /// What a Thumb switch of `half_switch`'s shape should give: the function's spans, and its targets.
    fn half_want(h: &[u16], table: usize, n: u16) -> ([(u32, u32); 2], Vec<u32>) {
        let (t, cases) = (8 + 2 * table as u32, 8 + 2 * (table as u32 + n as u32 + 1));
        ([(8, t), (cases, 8 + 2 * h.len() as u32)], (0..=n as u32).map(|k| cases + 4 * k).collect())
    }

    #[test]
    fn a_table_of_halfwords_gives_all_its_cases() {
        for two in [false, true] {
            for (pad, n) in [(0, 3), (1, 3), (0, 0), (1, 0), (0, 30), (1, 29)] {
                let (h, table) = half_switch(pad, n, two);
                let (code, cases) = half_want(&h, table, n);
                let p = run(&thumb(&h));
                same(&p, &[(0, &[(0, 8)]), (9, &code)]);
                assert_eq!(targets(&p, code[0].1 - 2), Some(cases), "{two} {pad} {n}");
                assert!((code[0].1..code[1].0).all(|a| p.is_data(AT + a, BYTE)), "the table is data");
            }
        }
    }

    #[test]
    fn a_case_may_lie_before_its_table() {
        // 8: b 10; movs r0, #7; bx lr; nop; the switch, whose second offset goes back: a negative halfword, signed
        let (mut h, table) = half_switch(4, 1, false);
        h[..4].copy_from_slice(&[0xE002, 0x2007, 0x4770, 0x46C0]);
        h[table + 1] = (2 * (1 - (table as i32 + 1))) as u16;
        let p = run(&thumb(&h));
        assert!(h[table + 1] >= 0x8000);
        assert_eq!(targets(&p, 8 + 2 * table as u32 - 2), Some(vec![8 + 2 * (table as u32 + 2), 0xA]));
        assert!(p.functions().iter().find(|f| f.thumb).is_some_and(|f| f.has(AT + 0xA) && f.has(AT + 0xC)));
    }

    /// cmp r0, #n; bhi default; add r1, pc, r0, lsl #1; ldrh r1, [r1, #4]; add pc, pc, r1; the halfwords; the cases.
    fn arm_halves(n: u32) -> (Vec<u32>, Vec<u32>) {
        let head = vec![0; 5 + (n as usize + 2) / 2];
        let (mut w, cases, default) = with_cases(&head, n + 1);
        w[..5].copy_from_slice(&[0xE350_0000 | n, go(0x8A00_0000, 4, default), 0xE08F_1080, 0xE1D1_10B4, 0xE08F_F001]);
        for (k, c) in cases.iter().enumerate() {
            w[5 + k / 2] |= (c - 0x18) << (16 * (k % 2));
        }
        (w, cases)
    }

    #[test]
    fn arm_code_has_tables_of_halfwords_too() {
        for n in [0, 3, 200] {
            let (w, cases) = arm_halves(n);
            let p = run(&w);
            assert_eq!(targets(&p, 0x10).as_ref(), Some(&cases), "#{n}");
            same(&p, &[(0, &[(0, 0x14), (cases[0], 4 * w.len() as u32)])]);
        }
    }

    #[test]
    fn a_table_of_halfwords_that_is_not_one_gives_nothing() {
        // the last instruction of each stays a jump to nobody knows where
        let none = |h: &[u16], at: u32, what: &str| {
            let p = run(&thumb(h));
            assert_eq!((targets(&p, at), site(&p, 9, at)), (None, Some(Site { kind: Kind::Jump, target: None, back: None })), "{what}");
        };
        for two in [false, true] {
            let (good, table) = half_switch(0, 3, two);
            let at = 8 + 2 * table as u32 - 2;
            let changed = |k: usize, v: u16| {
                let mut h = good.clone();
                h[k] = v;
                h
            };
            none(&changed(0, 0x2903), at, "cmp r1, #3");
            none(&changed(1, 0x3001), at, "adds r0, #1 after the compare");
            none(&changed(table + 2, 0x7000 | two as u16), at, "a case past the program's end");
            none(&changed(table + 2, 4 | two as u16), at, "a case in the table");
            none(&changed(table + 3, good[table + 3] ^ 1), at, "one offset of the wrong parity");
        }
        // ARM: a case that is not at a word
        let (mut w, _) = arm_halves(3);
        w[5] += 2;
        assert_eq!(targets(&run(&w), 0x10), None);
    }

    /// add r3, pc, #4; ldr r2, [r3, r0, lsl #2]; add pc, r2, r3; at c the table: for each of `slots` a case or none
    /// (0), then the cases. (The words, the offsets of the cases.)
    fn offsets(slots: &[bool]) -> (Vec<u32>, Vec<u32>) {
        let head = vec![0; 3 + slots.len()];
        let (mut w, cases, _) = with_cases(&head, slots.iter().filter(|&&s| s).count() as u32);
        w[..3].copy_from_slice(&[0xE28F_3004, 0xE793_2100, 0xE082_F003]);
        let mut next = cases.iter();
        for (k, _) in slots.iter().enumerate().filter(|(_, s)| **s) {
            w[3 + k] = next.next().unwrap() - 0xC;
        }
        w.truncate(w.len() - 2); // (no default)
        (w, cases)
    }

    #[test]
    fn a_table_of_offsets_ends_where_its_code_begins() {
        for n in [1, 4] {
            let (w, cases) = offsets(&vec![true; n]);
            let p = run(&w);
            assert_eq!(targets(&p, 8), Some(cases.clone()), "{n}");
            same(&p, &[(0, &[(0, 0xC), (cases[0], 4 * w.len() as u32)])]);
            assert!((0xC..cases[0]).all(|a| p.is_data(AT + a, BYTE)));
        }
    }

    #[test]
    fn three_holes_are_passed_over_and_a_fourth_ends_the_table() {
        // (how many are passed over is this analysis's own rule: a DS program may have more)
        let (w, cases) = offsets(&[true, false, false, false, true]);
        let p = run(&w);
        assert_eq!(targets(&p, 8), Some(cases.clone()));
        same(&p, &[(0, &[(0, 0xC), (cases[0], 4 * w.len() as u32)])]);
        let (w, cases) = offsets(&[true, false, false, false, false, true]);
        assert_eq!(targets(&run(&w), 8), Some(vec![cases[0]]));
    }

    #[test]
    fn a_table_with_holes_is_data_to_its_last_offset() {
        for (slots, n) in [(&[true, false, false, false, true][..], 5), (&[true, false, true, true], 4), (&[true, false, false], 1)] {
            let (w, cases) = offsets(slots);
            let p = run(&w);
            let marked: Vec<bool> = (0xC..cases[0]).step_by(4).map(|a| p.is_data(AT + a, WORD)).collect();
            assert_eq!(marked, (0..slots.len()).map(|k| k < n).collect::<Vec<_>>(), "{slots:?}");
        }
    }

    #[test]
    fn a_table_of_offsets_that_is_not_one_gives_nothing() {
        for (what, off) in [("past the end", 0x1000), ("inside the table", 0), ("not at a word", 0x12), ("a byte into a case", 0x11)] {
            let (mut w, _) = offsets(&[true; 4]);
            w[3] = off;
            let p = run(&w);
            assert_eq!(targets(&p, 8), None, "{what}");
        }
        // the word is read from another table than the one it is added to: add r3, pc, #4 becomes add r1, pc, #4
        let (mut w, _) = offsets(&[true; 4]);
        w[0] = 0xE28F_1004;
        assert_eq!(targets(&run(&w), 8), None);
        // a bad offset after good ones ends the table there
        let (mut w, cases) = offsets(&[true; 4]);
        w[5] = 0x1000;
        assert_eq!(targets(&run(&w), 8), Some(cases[..2].to_vec()));
    }

    #[test]
    fn a_jump_into_unrolled_code_may_go_to_any_of_it() {
        // add pc, pc, r0, lsl #3 (#4), sub pc, pc, r0; a word never run; six instructions, the last bx lr; a word past it.
        // The first two go to each second (fourth) of them only: all are taken, which is more than needed, not less
        let code = [NOP, 0xE280_1001, 0xE280_1002, 0xE280_1003, 0xE280_1004, 0xE280_1005, BX_LR, 0xE280_1006];
        for op in [0xE08F_F180, 0xE08F_F200, 0xE04F_F000] {
            let p = run(&[&[op], &code[..]].concat());
            assert_eq!(targets(&p, 0), Some((0..6).map(|k| 8 + 4 * k).collect()), "{op:X}");
            same(&p, &[(0, &[(0, 4), (8, 0x20)])]);
        }
        // a condition on the first form: not one of these
        assert_eq!(targets(&run(&[&[0x008F_F180], &code[..]].concat()), 0), None);
    }

    #[test]
    fn a_jump_back_into_blocks_of_four_has_one_for_each_count_left_over() {
        // l: subs r0, r0, #8; bgt l; sub pc, pc, r0, lsl #2; a word never run; from 10 on blocks of four instructions, each
        // its own return. A copy by 8 bytes that ends with r0 at -4 or 0: pc + 8 + 16 or pc + 8
        let blocks_from = |first: u32| {
            let mut w = vec![first, go(0xCA00_0000, 4, 0), 0xE04F_F100, NOP];
            (0..3).for_each(|k| w.extend([mov(1, k), NOP, NOP, BX_LR]));
            targets(&run(&w), 8)
        };
        assert_eq!(blocks_from(0xE250_0008), Some(vec![0x10, 0x20]));
        // taken off by a sub that sets no flags, or not a multiple of 4: not known
        assert_eq!([0xE240_0008, 0xE250_0006].map(blocks_from), [None, None]);
    }

    #[test]
    fn each_instruction_of_a_halfword_switch_has_to_be_the_one_it_is() {
        // one instruction at a time becomes another that is nearly it: (its place, what it is then)
        let common: [(usize, u16, &str); 13] = [
            (2, 0x1840, "adds r0, r0, r1"),
            (2, 0x1848, "adds r0, r1, r1"),
            (2, 0x1801, "adds r1, r0, r0"),
            (2, 0x1A00, "subs r0, r0, r0"),
            (2, 0x3008, "adds r0, #8"),
            (2, 0x0080, "lsls r0, r0, #2"),
            (2, 0x0840, "lsrs r0, r0, #1"),
            (2, 0x1040, "asrs r0, r0, #1"),
            (3, 0x4408, "add r0, r1"),
            (3, 0x4479, "add r1, pc"),
            (3, 0x4678, "mov r0, pc"),
            (4, 0x8888, "ldrh r0, [r1, #4]"),
            (4, 0x5A40, "ldrh r0, [r0, r1]"),
        ];
        let signed: [(usize, u16, &str); 10] = [
            (4, 0x88C1, "ldrh r1, [r0, #6]"),
            (4, 0x7980, "ldrb r0, [r0, #6]"),
            (5, 0x03C0, "lsls r0, r0, #15"),
            (5, 0x0401, "lsls r1, r0, #16"),
            (5, 0x0408, "lsls r0, r1, #16"),
            (6, 0x13C0, "asrs r0, r0, #15"),
            (6, 0x1401, "asrs r1, r0, #16"),
            (6, 0x1408, "asrs r0, r1, #16"),
            (6, 0x0C00, "lsrs r0, r0, #16"),
            (7, 0x448F, "add pc, r1"),
        ];
        let odd: [(usize, u16, &str); 6] = [
            (4, 0x8881, "ldrh r1, [r0, #4]"),
            (4, 0x7900, "ldrb r0, [r0, #4]"),
            (5, 0x4408, "add r0, r1"),
            (5, 0x4479, "add r1, pc"),
            (5, 0x4678, "mov r0, pc"),
            (6, 0x4708, "bx r1"),
        ];
        for (two, own) in [(false, &signed[..]), (true, &odd[..])] {
            let (good, table) = half_switch(0, 3, two);
            let at = 8 + 2 * table as u32 - 2;
            for &(k, v, what) in common.iter().chain(own) {
                let mut h = good.clone();
                h[k] = v;
                assert_eq!(targets(&run(&thumb(&h)), at), None, "{two}: {what}");
            }
            // the index doubled by a shift is the same switch
            let mut h = good.clone();
            h[2] = 0x0040; // lsls r0, r0, #1
            assert_eq!(targets(&run(&thumb(&h)), at), Some(half_want(&good, table, 3).1), "{two}: lsls r0, r0, #1");
            // a case at any halfword of the table
            for k in 0..4 {
                let mut h = good.clone();
                let from = if two { table } else { table + 1 };
                h[table + 1] = (2 * (table as i32 + k - from as i32)) as u16 | two as u16;
                assert_eq!(targets(&run(&thumb(&h)), at), None, "{two}: a case at the table's halfword {k}");
            }
        }
    }

    #[test]
    fn each_instruction_of_an_arm_halfword_switch_has_to_be_the_one_it_is() {
        let (good, cases) = arm_halves(3);
        for (k, v, what) in [
            (2, 0xE082_1080, "add r1, r2, r0, lsl #1"),
            (2, 0xE28F_1004, "add r1, pc, #4"),
            (2, 0xE08F_10A0, "add r1, pc, r0, lsr #1"),
            (2, 0xE08F_1100, "add r1, pc, r0, lsl #2"),
            (2, 0x108F_1080, "addne r1, pc, r0, lsl #1"),
            (2, 0xE04F_1080, "sub r1, pc, r0, lsl #1"),
            (2, 0xE08F_2080, "add r2, pc, r0, lsl #1"),
            (3, 0xE0D1_10B4, "ldrh r1, [r1], #4"),
            (3, 0xE151_10B4, "ldrh r1, [r1, #-4]"),
            (3, 0xE1F1_10B4, "ldrh r1, [r1, #4]!"),
            (3, 0x11D1_10B4, "ldrhne r1, [r1, #4]"),
            (3, 0xE1D1_20B4, "ldrh r2, [r1, #4]"),
            (3, 0xE1D1_10F4, "ldrsh r1, [r1, #4]"),
            (4, 0xE082_F001, "add pc, r2, r1"),
            (4, 0xE08F_F081, "add pc, pc, r1, lsl #1"),
            (4, 0x108F_F001, "addne pc, pc, r1"),
            (4, 0xE04F_F001, "sub pc, pc, r1"), // (one of another kind, into unrolled code)
        ] {
            let mut w = good.clone();
            w[k] = v;
            assert_ne!(targets(&run(&w), 0x10).as_ref(), Some(&cases), "{what}");
            if v != 0xE04F_F001 {
                assert_eq!(targets(&run(&w), 0x10), None, "{what}");
            }
        }
    }

    #[test]
    fn an_offset_may_be_added_before_the_jump() {
        // add r3, pc, #8; ldr r2, [r3, r0, lsl #2]; add r2, r2, r3; mov pc, r2 (bx r2); the table; two cases
        for jump in [0xE1A0_F002, 0xE12F_FF12] {
            let w = [0xE28F_3008, 0xE793_2100, 0xE082_2003, jump, 8, 16, mov(0, 0), BX_LR, mov(0, 1), BX_LR];
            assert_eq!(targets(&run(&w), 0xC), Some(vec![0x18, 0x20]), "{jump:X}");
        }
    }

    #[test]
    fn a_table_of_words_in_thumb_code_is_none_of_these() {
        // 8: add r3, pc, #4; ldr r2, [r3, r0]; add r2, r3; mov pc, r2; 10: two offsets, to what would read as ARM code
        let mut w = thumb(&[0xA301, 0x581A, 0x441A, 0x4697]);
        w.extend([8, 16, mov(0, 0), BX_LR, mov(0, 1), BX_LR]);
        let p = run(&w);
        assert_eq!((targets(&p, 0xE), site(&p, 9, 0xE)), (None, Some(Site { kind: Kind::Jump, target: None, back: None })));
    }

    #[test]
    fn a_table_of_offsets_ends_at_its_first_case_whatever_that_reads_as() {
        // the first case begins with andeq r0, r0, r12, a word that would be an offset too (to the second)
        let w = [0xE28F_3004, 0xE793_2100, 0xE082_F003, 8, 16, 12, BX_LR, mov(0, 1), BX_LR];
        assert_eq!(targets(&run(&w), 8), Some(vec![0x14, 0x1C]));
        // a case before the table ends nothing: 0: b c; 4: mov r0, #7; bx lr; c: the switch
        let w = [go(B, 0, 0xC), mov(0, 7), BX_LR, 0xE28F_3004, 0xE793_2100, 0xE082_F003, 0u32.wrapping_sub(0x14), 8, mov(0, 1), BX_LR];
        assert_eq!(targets(&run(&w), 0x14), Some(vec![4, 0x20]));
    }

    #[test]
    fn unrolled_code_whose_address_was_kept_is_all_of_it() {
        // 0: mov ip, pc; b 18; 8: four instructions; 18: rsb r3, r0, #4; add pc, ip, r3, lsl #2
        let good = [0xE1A0_C00F, go(B, 4, 0x18), 0xE280_1001, 0xE280_1002, 0xE280_1003, 0xE280_1004, 0xE260_3004, 0xE08C_F103];
        let with = |k: usize, v: u32| {
            let mut w = good;
            w[k] = v;
            targets(&run(&w), 0x1C)
        };
        assert_eq!(with(0, good[0]), Some((2..8).map(|k| 4 * k).collect()));
        // 70 instructions, the most it looks back over less one
        let mut long = vec![good[0], go(B, 4, 0x118)];
        long.extend([0xE280_1001; 68]);
        long.extend(&good[6..]);
        assert_eq!(targets(&run(&long), 0x11C), Some((2..72).map(|k| 4 * k).collect()));
        for (k, v, what) in [
            (0, 0xE1A0_200F, "mov r2, pc"),
            (0, 0xE1A0_C001, "mov ip, r1"),
            (0, 0xE1E0_C00F, "mvn ip, pc"),
            (0, 0xE1A0_C08F, "mov ip, pc, lsl #1"),
            (3, BX_LR, "the code ends before the jump"),
            (7, 0xE08C_F183, "add pc, ip, r3, lsl #3"),
            (7, 0xE08C_F123, "add pc, ip, r3, lsr #2"),
            (7, 0x108C_F103, "addne pc, ip, r3, lsl #2"),
        ] {
            assert_eq!(with(k, v), None, "{what}");
        }
    }

    #[test]
    fn a_jump_by_other_steps_is_none_of_these() {
        // subs r0, r0, #8, the jump, a word never run, then code
        let code = [NOP, 0xE280_1001, 0xE280_1002, 0xE280_1003, 0xE280_1004, BX_LR];
        for (op, what) in [
            (0xE08F_F080, "add pc, pc, r0, lsl #1"),
            (0xE08F_F1A0, "add pc, pc, r0, lsr #3"),
            (0xE082_F180, "add pc, r2, r0, lsl #3"),
            (0xE04F_F080, "sub pc, pc, r0, lsl #1"),
            (0xE042_F100, "sub pc, r2, r0, lsl #2"),
            (0x104F_F100, "subne pc, pc, r0, lsl #2"),
            (0xE042_F000, "sub pc, r2, r0"),
        ] {
            assert_eq!(targets(&run(&[&[0xE250_0008, op], &code[..]].concat()), 4), None, "{what}");
        }
        // with no compare before it, by single instructions: any of them
        let p = run(&[&[0xE250_0008, 0xE08F_F100], &code[..]].concat());
        assert_eq!(targets(&p, 4), Some((0..5).map(|k| 0xC + 4 * k).collect()));
    }

    #[test]
    fn blocks_left_over_are_as_many_as_the_step_up_to_256_bytes() {
        let jump = |step: u32| {
            let mut w = vec![0xE250_0000 | step, 0xE04F_F100];
            w.extend([0xE280_1001; 260]);
            w.push(BX_LR);
            targets(&run(&w), 4)
        };
        assert_eq!(jump(0xC01), Some((0..64).map(|k| 0xC + 16 * k).collect()), "#256");
        assert_eq!(jump(0xF41), None, "#260");
    }

    #[test]
    fn the_compare_says_where_a_table_of_branches_ends_not_the_branches() {
        // cmp r0, #1; addls pc, pc, r0, lsl #2; b default; two entries; the first case is itself a branch
        let w = [0xE350_0001, ADDLS, go(B, 8, 0x18), go(B, 0xC, 0x14), go(B, 0x10, 0x18), go(B, 0x14, 0x1C), BX_LR, BX_LR];
        assert_eq!(targets(&run(&w), 4), Some(vec![8, 0xC, 0x10]));
        // a bound no table has: the branches that lie there
        let mut w = w;
        w[0] = 0xE350_0801; // cmp r0, #0x10000
        assert_eq!(targets(&run(&w), 4), Some(vec![8, 0xC, 0x10, 0x14]));
    }
}
