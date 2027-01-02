//! A function as the backends take it: what each instruction does, no longer how it is encoded.
//!
//! The pc is gone from the operands (its value is known), literals the program does not write are
//! constants, each flag is computed only where some path reads it, and every transfer says where it
//! goes: a label of the same function, another function, or a value to look up as the program runs.
use crate::arm::{Arch, Insn, Mode, Op, Shift, AL};
use crate::discover::{Function, Kind, Site};
use crate::memory::{Map, Memory, Set};

/// Flags, as a mask.
pub const N: u8 = 1;
pub const Z: u8 = 2;
pub const C: u8 = 4;
pub const V: u8 = 8;
const ALL: u8 = 15;

/// The flags each condition reads.
const READS: [u8; 16] = [Z, Z, C, C, N, N, V, V, C | Z, C | Z, N | V, N | V, Z | N | V, Z | N | V, 0, 0];

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Val {
    Reg(u8),
    Const(u32),
    /// What pc reads as: an address in the code itself, which moves with it.
    Pc(u32),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Operand {
    /// `carry`: what the shifter leaves in C when it was rotated.
    Const { value: u32, carry: Option<bool> },
    Shifted { value: Val, shift: Shift, by: u8 },
    /// Shifted by a register's low byte.
    ByReg { value: Val, shift: Shift, by: u8 },
}

impl From<Val> for Operand {
    fn from(value: Val) -> Operand {
        Operand::Shifted { value, shift: Shift::None, by: 0 }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Logic {
    And,
    Eor,
    Orr,
    Bic,
    Mov,
    Mvn,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Arith {
    Add,
    Adc,
    Sub,
    Sbc,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Width {
    Word,
    Half,
    Byte,
    SignedHalf,
    SignedByte,
}

/// base, or base +- offset; `back` is the register it is left in, moved, before (`pre`) or after the access.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Addr {
    pub base: Val,
    pub offset: Option<(bool, Operand)>,
    pub pre: bool,
    pub back: Option<u8>,
}

/// Consecutive words and the registers they go with.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Block {
    pub base: u8,
    pub list: u16,
    pub mode: Mode,
    pub writeback: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Stored {
    Reg(u8),
    /// The user bank's.
    User(u8),
    Const(u32),
    /// The base as it will be left.
    Moved,
}

/// A register's half, signed.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Half {
    pub reg: u8,
    pub top: bool,
}

/// CP15's op1, crn, crm, op2.
pub type Cp15 = [u8; 4];

/// An address (bit 0 the state) outside this function, and what is known to be there.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Target {
    /// A function of this module.
    Own(u32),
    /// One of the program's module, called from an overlay's.
    Program(u32),
    /// Nobody known: looked up as the program runs.
    Unknown(u32),
}

#[derive(Clone, PartialEq, Debug)]
pub enum PcValue {
    Val(Val),
    Alu { op: Op, a: Option<Val>, b: Operand },
    Load(Addr),
    Block(Block),
}

#[derive(Clone, PartialEq, Debug)]
pub enum After {
    Next,
    Goto(u32),
    Leave(Target),
}

/// What becomes of a value written to pc.
#[derive(Clone, PartialEq, Debug)]
pub enum Then {
    /// The CPSR comes back from the SPSR with it.
    Exception,
    Return,
    /// `lr`: this instruction sets it (blx). `expect`: where it goes as far as is known. `by_hand`: lr was set
    /// before it, so its callee may return for the caller. `fresh`: the start of the program calls code it has just
    /// put where something else belongs.
    Call { lr: bool, expect: Option<Target>, back: u32, by_hand: bool, fresh: bool, after: After },
    Switch { cases: Vec<u32>, poll: bool },
    Goto { to: u32, poll: bool },
    Jump(Option<Target>),
}

#[derive(Clone, PartialEq, Debug)]
pub enum Act {
    Nothing,
    Set { rd: u8, value: u32 },
    /// `flags`: those wanted, C from the shifter.
    Logic { op: Logic, rd: Option<u8>, a: Option<Val>, b: Operand, flags: u8 },
    Arith { op: Arith, rd: Option<u8>, a: Operand, b: Operand, flags: u8 },
    Mul { rd: u8, m: u8, s: u8, add: Option<u8>, flags: u8 },
    MulLong { signed: bool, add: bool, lo: u8, hi: u8, m: u8, s: u8, flags: u8 },
    /// 16 by 16 bits, added to 64.
    MulHalvesLong { lo: u8, hi: u8, m: Half, s: Half },
    MulHalves { rd: u8, m: Half, s: Half, add: Option<u8> },
    /// 32 by 16 bits, the top 32 of the 48.
    MulWordHalf { rd: u8, m: u8, s: Half, add: Option<u8> },
    Saturating { op: Op, rd: u8, m: u8, n: u8 },
    Clz { rd: u8, m: u8 },
    Load { rd: u8, width: Width, at: Addr },
    LoadPair { rd: u8, at: Addr },
    Store { value: Val, width: Width, at: Addr },
    StorePair { values: [Val; 2], at: Addr },
    Swap { byte: bool, rd: u8, m: u8, at: u8 },
    LoadBlock { user: bool, block: Block },
    StoreBlock { values: Vec<Stored>, block: Block },
    ReadPsr { rd: u8, spsr: bool },
    WritePsr { value: Val, spsr: bool, mask: u8 },
    /// `rd` None: the flags.
    ReadCp15 { rd: Option<u8>, at: Cp15 },
    /// `still`: the instruction cache is let go, code was written: go on at that address only if this is still the
    /// function in memory.
    WriteCp15 { value: Val, at: Cp15, still: Option<u32> },
    Swi { number: u8, back: u32 },
    Undefined,
    /// To a label; `poll`: backwards, a safe point.
    Goto { lr: Option<u32>, to: u32, poll: bool },
    Leave { lr: Option<u32>, to: Target },
    /// `saves`: the callee returns twice (a context save).
    Call { to: Target, back: u32, saves: bool },
    /// `interwork`: bit 0 of the value is the state.
    Pc { value: PcValue, interwork: bool, then: Then },
}

/// What comes after a step when it is not the next one.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Next {
    Step,
    Goto(u32),
    Leave(Target),
}

#[derive(Clone, PartialEq, Debug)]
pub struct Step {
    pub pc: u32,
    /// Before it: is this still the function in memory? It uses a constant that something done since the last such
    /// check (a store, an interrupt) may have changed.
    pub check: bool,
    pub label: bool,
    /// A basic block begins here, and its state is written down (Around::trace): the flags something still reads.
    pub block: Option<u8>,
    pub cond: u8,
    pub act: Act,
    pub next: Next,
}

#[derive(Clone, Debug)]
pub struct Body {
    pub entry: u32,
    pub thumb: bool,
    /// Its place in the module's table.
    pub index: usize,
    /// Addresses of its own that it puts in lr for a dispatch by hand: control that comes back there goes on there.
    pub own_returns: Vec<u32>,
    /// Return addresses of its calls to a context save, where a context loaded later comes back.
    pub landings: Vec<u32>,
    /// It changes from one of the game's coroutines to another.
    pub exchange: Option<crate::discover::Coroutines>,
    /// Blocks of words (ldm, stm, push, pop) move at once where memory lets them (Opts::blocks).
    pub blocks: bool,
    /// Registers and flags in variables of the function's own where they can be (Opts::regs).
    pub regs: bool,
    pub steps: Vec<Step>,
}

/// What the translation may take for granted. Each can be switched off, for a whole build or for some functions:
/// a fault that goes away with one of them off is that one's.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Opts {
    /// Literals become constants (guarded by the function's checks); off: each is read as the program runs.
    pub fold: bool,
    /// Only the flags something reads are computed; off: every instruction sets all it sets.
    pub flags: bool,
    /// Calls and jumps to functions known here go to them directly; off: each looks for its target as it runs.
    pub calls: bool,
    /// A block of words (ldm, stm, push, pop) in one memory moves at once; off: word by word.
    pub blocks: bool,
    /// Registers and flags live in the function's own variables between calls, safe points and returns (locals.rs, the
    /// ARM9's functions alone); off: in ArmContext at every instruction.
    pub regs: bool,
}

impl Opts {
    pub const ALL: Opts = Opts { fold: true, flags: true, calls: true, blocks: true, regs: true };
    pub const NONE: Opts = Opts { fold: false, flags: false, calls: false, blocks: false, regs: false };
    pub const NAMES: [&'static str; 5] = ["fold", "flags", "calls", "blocks", "regs"];

    /// These with the named ones off ("fold,flags").
    pub fn without(mut self, names: &str) -> Result<Opts, String> {
        for n in names.split(',').filter(|n| !n.is_empty()) {
            match n {
                "fold" => self.fold = false,
                "flags" => self.flags = false,
                "calls" => self.calls = false,
                "blocks" => self.blocks = false,
                "regs" => self.regs = false,
                "all" => self = Opts::NONE,
                _ => return Err(format!("{n}: no such optimisation (fold, flags, calls, blocks, regs, all)")),
            }
        }
        Ok(self)
    }
}

/// What a function's translation asks of the program and the module around it.
pub struct Around<'a> {
    pub mem: &'a Memory,
    pub switches: &'a Map<u32, Vec<u32>>,
    pub landings: &'a Map<u32, Vec<u32>>,
    pub returns_twice: &'a Set<u32>,
    pub volatile: &'a Set<u32>,
    pub opts: Opts,
    /// For a build that compares block by block with the interpreter: each block's start tells its state.
    pub trace: bool,
    /// From a profile: where a call through a register that comes back to this address mostly went.
    pub promote: &'a Map<u32, u32>,
    /// The program's entry, in the module that has it.
    pub start: Option<u32>,
    /// The module's functions: by key, their place in its table.
    pub own: &'a Map<u32, usize>,
    /// The program's, for an overlay's module.
    pub program: Option<&'a Set<u32>>,
}

impl Act {
    /// It may change memory: by a store of its own, or by letting something else run (an interrupt, the BIOS). A call
    /// may too, but its return is followed by a check.
    pub fn may_change_memory(&self) -> bool {
        match self {
            Act::Store { .. } | Act::StorePair { .. } | Act::Swap { .. } | Act::StoreBlock { .. } => true,
            Act::Swi { .. } | Act::WriteCp15 { still: None, .. } => true,
            Act::WritePsr { spsr, mask, .. } => !spsr && mask & 1 != 0,
            Act::Pc { then: Then::Switch { poll, .. }, .. } => *poll,
            _ => false,
        }
    }

    fn is_checked_call(&self) -> bool {
        matches!(self, Act::Call { .. } | Act::Pc { then: Then::Call { .. }, .. })
    }
}

impl Step {
    /// What it does, by its kind alone (for coverage): `Pc` with what becomes of the value, and whether it has a
    /// condition and a check before it.
    pub fn kind(&self) -> String {
        let name = |d: String| d.split([' ', '{', '(']).next().unwrap_or_default().to_string();
        let mut k = name(format!("{:?}", self.act));
        if let Act::Pc { then, value, .. } = &self.act {
            k = format!("Pc {} from {}", name(format!("{then:?}")), name(format!("{value:?}")));
        }
        if let Act::Load { at, .. } | Act::Store { at, .. } = &self.act {
            k = format!("{k} {}", name(format!("{at:?}")));
        }
        if self.cond != AL {
            k.push_str(" cond");
        }
        if self.check {
            k.push_str(" checked");
        }
        k
    }
}

/// Why a function is left to the interpreter.
pub struct Unsupported(pub &'static str);

/// The shifter's carry replaces C in a logical instruction that sets the flags.
fn shifter_sets_c(i: &Insn) -> bool {
    if i.imm.is_some() { i.rot != 0 } else { i.shift != Shift::None }
}

fn is_logic(op: Op) -> bool {
    matches!(op, Op::And | Op::Eor | Op::Orr | Op::Bic | Op::Mov | Op::Mvn | Op::Tst | Op::Teq)
}

/// (flags read, flags written when it runs) of an instruction that is no transfer.
fn flags_of(i: &Insn) -> (u8, u8) {
    let mut read = READS[i.cond as usize];
    if i.shift == Shift::Rrx || matches!(i.op, Op::Adc | Op::Sbc | Op::Rsc) {
        read |= C;
    }
    let written = match i.op {
        op if op.is_data() => {
            if !i.s && !op.is_compare() {
                0
            } else if !is_logic(op) {
                ALL
            } else {
                if i.rs.is_some() {
                    read |= C; // by a register: an amount of 0 keeps C
                }
                N | Z | if shifter_sets_c(i) { C } else { 0 }
            }
        }
        Op::Mul | Op::Mla | Op::Umull | Op::Umlal | Op::Smull | Op::Smlal if i.s => N | Z,
        Op::Mrs => {
            read |= if i.spsr { 0 } else { ALL };
            0
        }
        Op::Msr if !i.spsr && i.mask & 8 != 0 => ALL,
        Op::Mrc if i.rd == Some(15) => ALL,
        Op::Swi => {
            read |= ALL;
            0
        }
        _ => 0,
    };
    (read, written)
}

/// A write to pc that also restores the CPSR from the SPSR.
fn is_exception_return(i: &Insn) -> bool {
    i.writes_pc() && (i.op.is_data() && i.s || i.op == Op::Ldm && i.user)
}

/// The literal a pc-relative load may be replaced by, (address, size): not one the program is seen to write, and not
/// one read across a word (the access rotates it, differently on each CPU: left to the memory's own rules).
pub fn foldable(i: &Insn, volatile: &Set<u32>) -> Option<(u32, u32)> {
    let (n, at) = (i.literal_size()?, i.target?);
    (i.op != Op::Ldrd && at % n == 0 && !volatile.contains(&at)).then_some((at, n))
}

/// Where each instruction of a function goes, by their places in it.
struct Flow {
    to: Vec<usize>,
    first: Vec<usize>,
    /// It may leave the function.
    leaves: Vec<bool>,
}

impl Flow {
    fn after(&self, k: usize) -> &[usize] {
        &self.to[self.first[k]..self.first[k + 1]]
    }
}

struct Lower<'a> {
    a: &'a Around<'a>,
    f: &'a Function,
    ops: Vec<Insn>,
    own_returns: Vec<u32>,
}

impl Lower<'_> {
    fn bit(&self) -> u32 {
        self.f.thumb as u32
    }

    fn site(&self, a: u32) -> Option<Site> {
        self.f.sites.get(&a).copied()
    }

    /// The targets of the switch at a that lie in this function.
    fn cases(&self, a: u32) -> impl Iterator<Item = u32> + '_ {
        self.a.switches.get(&a).into_iter().flatten().copied().filter(|&t| self.f.has(t))
    }

    /// Addresses this function puts in lr itself for its own dispatch (not a call's return address).
    fn find_own_returns(&self) -> Vec<u32> {
        let sites = self.f.sites.values();
        let calls: Set<u32> = sites.clone().filter(|s| s.kind == Kind::Call).filter_map(|s| s.back).collect();
        let mut out: Vec<u32> = sites.filter(|s| s.kind == Kind::Switch).filter_map(|s| s.back.map(|b| b & !1)).collect();
        for i in self.ops.iter().filter(|i| i.rd == Some(14) && !i.thumb) {
            let v = match i.op {
                Op::Mov if i.rm == Some(15) && i.imm.is_none() && i.shift == Shift::None => Some(i.pc + 8),
                Op::Add | Op::Sub if i.rn == Some(15) => i.target,
                _ => None,
            };
            out.extend(v.filter(|v| !calls.contains(v)));
        }
        out.retain(|&v| self.f.has(v));
        out.sort_unstable();
        out.dedup();
        out
    }

    /// The addresses an instruction goes to in this function; and whether it may leave it.
    fn successors(&self, i: &Insn, out: &mut Vec<u32>) -> bool {
        out.clear();
        let (a, next) = (i.pc, i.pc + i.size as u32);
        let mut leaves = false;
        let mut falls = i.cond != AL;
        let site = self.site(a);
        match (i.op, i.target) {
            (Op::B, Some(to)) => out.push(to),
            (Op::Bl | Op::Blx, Some(to)) => out.push(if site.is_some() { to } else { next }),
            _ if (i.op == Op::Blx || site.is_some()) && !is_exception_return(i) => {
                let s = site.unwrap_or(Site { kind: Kind::Call, target: None, back: Some(next) });
                if s.kind == Kind::Call {
                    out.push(s.back.map_or(next, |b| b & !1)); // back at lr: here, further on, or another entry
                } else {
                    leaves = true;
                    out.extend(&self.own_returns);
                    match s.kind {
                        Kind::Switch => {
                            out.extend(self.cases(a));
                            out.extend(s.back.map(|b| b & !1).filter(|&b| self.f.has(b)));
                        }
                        Kind::Jump => out.extend(s.target.map(|t| t & !1).filter(|&t| self.f.has(t))),
                        _ => {}
                    }
                }
            }
            _ if i.writes_pc() => leaves = true,
            _ => {
                out.push(next);
                falls = false;
            }
        }
        if falls && !(matches!(i.op, Op::Bl | Op::Blx) && i.target.is_some()) {
            out.push(next);
        }
        let all = out.len();
        out.retain(|&s| self.f.has(s));
        leaves || out.len() < all
    }

    fn flow(&self) -> Flow {
        let mut flow = Flow { to: Vec::new(), first: vec![0], leaves: Vec::new() };
        let mut out = Vec::new();
        for i in &self.ops {
            flow.leaves.push(self.successors(i, &mut out));
            flow.to.extend(out.iter().map(|a| self.f.code.binary_search(a).unwrap()));
            flow.first.push(flow.to.len());
        }
        flow
    }

    /// Before which steps the function must be checked: those using a constant where memory may have changed since the
    /// last check on some path there (the function's entry, a call's return, another such step).
    fn mark_checks(&self, flow: &Flow, steps: &mut [Step], landings: &[u32]) {
        let constant: Vec<bool> = self.ops.iter().map(|i| self.literal(i).is_some()).collect();
        // control comes back to these from elsewhere
        let mut stale: Vec<bool> = self.f.code.iter().map(|a| landings.contains(a) || self.own_returns.contains(a)).collect();
        loop {
            let mut changed = false;
            for (k, s) in steps.iter().enumerate() {
                let kept = stale[k] && !constant[k] && !(s.act.is_checked_call() && s.cond == AL);
                if kept || s.act.may_change_memory() {
                    for &n in flow.after(k) {
                        changed |= !std::mem::replace(&mut stale[n], true);
                    }
                }
            }
            if !changed {
                break;
            }
        }
        for (k, s) in steps.iter_mut().enumerate() {
            s.check = constant[k] && stale[k];
        }
    }

    /// The flags some path reads after each instruction before they are set again: all of them where the function is
    /// left and before a call.
    /// ... and before each.
    fn live_flags(&self, flow: &Flow) -> (Vec<u8>, Vec<u8>) {
        let n = self.ops.len();
        let (mut uses, mut sets) = (Vec::with_capacity(n), Vec::with_capacity(n));
        for i in &self.ops {
            let (mut read, mut written) = flags_of(i);
            if i.writes_pc() || i.is_call() {
                written = 0;
                if i.is_call() || self.site(i.pc).is_some_and(|s| s.kind == Kind::Call) {
                    (read, written) = (ALL, ALL); // the callee may read them, then sets them
                }
            }
            uses.push(read);
            sets.push(if i.cond == AL { written } else { 0 });
        }
        let (mut after, mut before) = (vec![0u8; n], vec![0u8; n]);
        loop {
            let mut changed = false;
            for k in (0..n).rev() {
                let o = flow.after(k).iter().fold(if flow.leaves[k] { ALL } else { 0 }, |o, &s| o | before[s]);
                let i = uses[k] | o & !sets[k];
                changed |= o != after[k] || i != before[k];
                (after[k], before[k]) = (o, i);
            }
            if !changed {
                return (after, before);
            }
        }
    }

    // ---- operands -----------------------------------------------------------------------------
    /// A register, or what pc reads as; `late` where the instruction reads it a cycle later (a store, a shift by a
    /// register: pc + 12).
    fn reg(&self, i: &Insn, r: u8, late: bool) -> Val {
        if r != 15 {
            return Val::Reg(r);
        }
        Val::Pc(i.pc.wrapping_add(if i.thumb { 4 } else if late { 12 } else { 8 }))
    }

    fn base(&self, i: &Insn) -> Val {
        match i.rn {
            Some(15) if i.thumb && i.imm.is_some() => Val::Pc(i.pc.wrapping_add(4) & !3), // adr, a literal
            r => self.reg(i, r.unwrap_or(0), i.rs.is_some()),
        }
    }

    fn operand(&self, i: &Insn) -> Operand {
        if let Some(value) = i.imm {
            return Operand::Const { value, carry: (i.rot != 0).then_some(value >> 31 != 0) };
        }
        let value = self.reg(i, i.rm.unwrap_or(0), i.rs.is_some());
        match i.rs {
            Some(by) => Operand::ByReg { value, shift: i.shift, by },
            None => Operand::Shifted { value, shift: i.shift, by: i.shift_imm },
        }
    }

    fn addr(&self, i: &Insn) -> Addr {
        let offset = match (i.rm, i.imm) {
            (Some(rm), _) => Some(Operand::Shifted { value: self.reg(i, rm, false), shift: i.shift, by: i.shift_imm }),
            (None, Some(v)) if v != 0 => Some(Operand::Const { value: v, carry: None }),
            _ => None,
        };
        Addr {
            base: self.base(i),
            offset: offset.map(|o| (i.add, o)),
            pre: i.pre,
            back: i.rn.filter(|&rn| i.writeback && rn != 15),
        }
    }

    /// The constant a pc-relative load reads, when the program does not write it.
    fn literal(&self, i: &Insn) -> Option<u32> {
        let (at, n) = foldable(i, self.a.volatile).filter(|&(at, n)| self.a.opts.fold && self.a.mem.inside(at, n))?;
        let mut b = Vec::with_capacity(4);
        self.a.mem.slice(at, at + n, &mut b);
        let v = b.iter().rev().fold(0u32, |v, &b| v << 8 | b as u32);
        Some(match i.op {
            Op::Ldrsb => v as u8 as i8 as u32,
            Op::Ldrsh => v as u16 as i16 as u32,
            _ => v,
        })
    }

    /// Whether ldm writes the base back when it is in the list: on the ARMv5 when it is the only one or not the last.
    fn block(&self, i: &Insn) -> Block {
        let (list, base) = (i.reglist, i.rn.unwrap_or(0));
        let listed = list >> base & 1 != 0;
        let loaded = i.op == Op::Ldm && listed;
        let kept = self.a.mem.arch == Arch::V5TE && !i.thumb && (list == 1 << base || list as u32 >> (base + 1) != 0);
        Block { base, list, mode: i.mode, writeback: i.writeback && (!loaded || kept) }
    }

    fn target(&self, key: u32) -> Target {
        if !self.a.opts.calls {
            Target::Unknown(key)
        } else if self.a.own.contains_key(&key) {
            Target::Own(key)
        } else if self.a.program.is_some_and(|p| p.contains(&key)) {
            Target::Program(key)
        } else {
            Target::Unknown(key)
        }
    }

    // ---- instructions -------------------------------------------------------------------------
    fn data(&self, i: &Insn, live: u8) -> Act {
        let want = if i.s || i.op.is_compare() { live } else { 0 };
        let rd = i.rd;
        if is_logic(i.op) {
            let op = match i.op {
                Op::And | Op::Tst => Logic::And,
                Op::Eor | Op::Teq => Logic::Eor,
                Op::Orr => Logic::Orr,
                Op::Bic => Logic::Bic,
                Op::Mov => Logic::Mov,
                _ => Logic::Mvn,
            };
            let flags = want & (N | Z | if shifter_sets_c(i) { C } else { 0 });
            if flags == 0 && rd.is_none() {
                return Act::Nothing;
            }
            let a = (!matches!(op, Logic::Mov | Logic::Mvn)).then(|| self.base(i));
            return Act::Logic { op, rd, a, b: self.operand(i), flags };
        }
        if want == 0 && rd.is_none() {
            return Act::Nothing;
        }
        let (mut a, mut b) = (Operand::from(self.base(i)), self.operand(i));
        let op = match i.op {
            Op::Add | Op::Cmn => Arith::Add,
            Op::Adc => Arith::Adc,
            Op::Sub | Op::Cmp | Op::Rsb => Arith::Sub,
            _ => Arith::Sbc,
        };
        if matches!(i.op, Op::Rsb | Op::Rsc) {
            std::mem::swap(&mut a, &mut b);
        }
        Act::Arith { op, rd, a, b, flags: want }
    }

    fn multiply(&self, i: &Insn, live: u8) -> Option<Act> {
        let r = |r: Option<u8>| r.unwrap_or(0);
        let (rd, hi, m, s) = (r(i.rd), r(i.rd2), r(i.rm), r(i.rs));
        let flags = if i.s { live & (N | Z) } else { 0 };
        let half = |reg, top| Half { reg, top };
        // which halves, by the encoding: bit 5 for Rm's, bit 6 for Rs's
        let (x, y) = (i.raw >> 5 & 1 != 0, i.raw >> 6 & 1 != 0);
        Some(match i.op {
            Op::Mul | Op::Mla => Act::Mul { rd, m, s, add: i.rn, flags },
            Op::Umull | Op::Umlal | Op::Smull | Op::Smlal => {
                let (signed, add) = (matches!(i.op, Op::Smull | Op::Smlal), matches!(i.op, Op::Umlal | Op::Smlal));
                Act::MulLong { signed, add, lo: rd, hi, m, s, flags }
            }
            Op::Smlalbb | Op::Smlalbt | Op::Smlaltb | Op::Smlaltt => {
                Act::MulHalvesLong { lo: rd, hi, m: half(m, x), s: half(s, y) }
            }
            Op::Smlawb | Op::Smlawt | Op::Smulwb | Op::Smulwt => Act::MulWordHalf { rd, m, s: half(s, y), add: i.rn },
            Op::Smlabb | Op::Smlabt | Op::Smlatb | Op::Smlatt | Op::Smulbb | Op::Smulbt | Op::Smultb | Op::Smultt => {
                Act::MulHalves { rd, m: half(m, x), s: half(s, y), add: i.rn }
            }
            _ => return None,
        })
    }

    fn access(&self, i: &Insn) -> Act {
        let (rd, at) = (i.rd.unwrap_or(0), self.addr(i));
        if let Some(value) = self.literal(i) {
            return Act::Set { rd, value };
        }
        let width = match i.op {
            Op::Ldrb | Op::Ldrbt | Op::Strb | Op::Strbt => Width::Byte,
            Op::Ldrh | Op::Strh => Width::Half,
            Op::Ldrsh => Width::SignedHalf,
            Op::Ldrsb => Width::SignedByte,
            _ => Width::Word,
        };
        match i.op {
            Op::Ldrd => Act::LoadPair { rd, at },
            Op::Strd => Act::StorePair { values: [Val::Reg(rd), self.reg(i, rd + 1, true)], at },
            op if op.is_load() => Act::Load { rd, width, at },
            _ => Act::Store { value: self.reg(i, rd, true), width, at },
        }
    }

    fn store_block(&self, i: &Insn) -> Act {
        let block = self.block(i);
        let lowest = i.reglist.trailing_zeros() as u8;
        let value = |r: u8| {
            if i.user {
                Stored::User(r)
            } else if r == 15 {
                Stored::Const(i.pc.wrapping_add(if i.thumb { 4 } else { 12 }))
            } else if r == block.base && i.writeback && self.a.mem.arch == Arch::V4T && r != lowest {
                Stored::Moved
            } else {
                Stored::Reg(r)
            }
        };
        let values = (0..16).filter(|r| i.reglist >> r & 1 != 0).map(value).collect();
        Act::StoreBlock { values, block }
    }

    fn system(&self, i: &Insn) -> Act {
        let (rd, m) = (i.rd.unwrap_or(0), i.rm.unwrap_or(0));
        match (i.op, i.cop) {
            (Op::Qadd | Op::Qsub | Op::Qdadd | Op::Qdsub, _) => Act::Saturating { op: i.op, rd, m, n: i.rn.unwrap_or(0) },
            (Op::Clz, _) => Act::Clz { rd, m },
            (Op::Swp | Op::Swpb, _) => Act::Swap { byte: i.op == Op::Swpb, rd, m, at: i.rn.unwrap_or(0) },
            (Op::Mrs, _) => Act::ReadPsr { rd, spsr: i.spsr },
            (Op::Msr, _) => Act::WritePsr { value: i.imm.map_or(Val::Reg(m), Val::Const), spsr: i.spsr, mask: i.mask },
            (Op::Mcr | Op::Mrc, Some(c)) if c.cp == 15 => {
                let at = [c.op1, c.crn, c.crm, c.op2].map(|v| v.unwrap_or(0));
                if i.op == Op::Mrc {
                    return Act::ReadCp15 { rd: Some(rd).filter(|&rd| rd != 15), at };
                }
                let still = Some(i.pc + 4).filter(|&a| at[1..3] == [7, 5] && self.f.has(a));
                Act::WriteCp15 { value: self.reg(i, rd, true), at, still }
            }
            (Op::Swi, _) => {
                let n = i.imm.unwrap_or(0);
                Act::Swi { number: if i.thumb { n } else { n >> 16 } as u8, back: (i.pc + i.size as u32) | self.bit() }
            }
            (Op::Pld | Op::Nop, _) => Act::Nothing,
            _ => Act::Undefined,
        }
    }

    /// What an instruction that does not write pc does.
    fn plain(&self, i: &Insn, live: u8) -> Act {
        match i.op {
            op if op.is_data() => self.data(i, live),
            op if op.is_load() || op.is_store() => self.access(i),
            Op::Ldm => Act::LoadBlock { user: i.user, block: self.block(i) },
            Op::Stm => self.store_block(i),
            _ => self.multiply(i, live).unwrap_or_else(|| self.system(i)),
        }
    }

    // ---- transfers ----------------------------------------------------------------------------
    /// To an address of this function or out of it, from `src`.
    fn go(&self, to: u32, src: u32, lr: Option<u32>) -> Act {
        if self.f.has(to) {
            Act::Goto { lr, to, poll: to <= src }
        } else {
            Act::Leave { lr, to: self.target(to | self.bit()) }
        }
    }

    /// The value written to pc, and whether its bit 0 is the state.
    fn pc_value(&self, i: &Insn) -> Result<(PcValue, bool), Unsupported> {
        let v5 = self.a.mem.arch == Arch::V5TE;
        Ok(match i.op {
            Op::Bx | Op::Blx => (PcValue::Val(self.reg(i, i.rm.unwrap_or(0), false)), true),
            op if op.is_data() => {
                let a = (!matches!(op, Op::Mov | Op::Mvn)).then(|| self.base(i));
                (PcValue::Alu { op, a, b: self.operand(i) }, false)
            }
            Op::Ldr => match self.literal(i) {
                Some(v) => (PcValue::Val(Val::Const(v)), v5),
                None => (PcValue::Load(self.addr(i)), v5),
            },
            Op::Ldm => (PcValue::Block(self.block(i)), v5),
            _ => return Err(Unsupported("a load of pc no compiler writes")),
        })
    }

    /// What an instruction that writes pc does, and whether the next one may run after it.
    fn transfer(&self, i: &Insn) -> Result<(Act, bool), Unsupported> {
        let (a, next, bit) = (i.pc, i.pc + i.size as u32, self.bit());
        match (i.op, i.target) {
            (Op::B, Some(to)) => return Ok((self.go(to, a, None), false)),
            (Op::Bl | Op::Blx, Some(to)) => {
                let back = next | bit;
                let there = if i.op == Op::Blx { bit ^ 1 } else { bit };
                if self.site(a).is_none() {
                    let saves = self.a.returns_twice.contains(&to);
                    return Ok((Act::Call { to: self.target(to | there), back, saves }, true));
                }
                // a Thumb bl used as a long branch
                let act = if self.f.has(to) { self.go(to, a, Some(back)) } else { Act::Leave { lr: Some(back), to: self.target(to | there) } };
                return Ok((act, false));
            }
            (Op::BlHi | Op::BlLo | Op::BlxLo, _) => return Err(Unsupported("a lone half of a Thumb bl")),
            _ => {}
        }
        let (value, interwork) = self.pc_value(i)?;
        let pc = |then| Act::Pc { value, interwork, then };
        if is_exception_return(i) {
            return Ok((pc(Then::Exception), false));
        }
        let unknown = Site { kind: if i.op == Op::Blx { Kind::Call } else { Kind::Jump }, target: None, back: None };
        let site = self.site(a).unwrap_or(unknown);
        let aligned = |t: u32| if t & 1 != 0 { t } else { t & !3 };
        let kind = if i.op == Op::Blx { Kind::Call } else { site.kind };
        Ok(match kind {
            Kind::Return => (pc(Then::Return), false),
            Kind::Switch => {
                let mut cases: Vec<u32> = Vec::new();
                for t in self.cases(a).filter(|&t| site.back.is_none_or(|b| t != b & !1)) {
                    if !cases.contains(&t) {
                        cases.push(t);
                    }
                }
                let poll = cases.iter().any(|&t| t <= a);
                (pc(Then::Switch { cases, poll }), false)
            }
            Kind::Call => {
                let lr = i.op == Op::Blx;
                let back = if lr { next | bit } else { site.back.unwrap_or(next | bit) };
                let after = match back & !1 {
                    b if b == next => After::Next,
                    b if self.f.has(b) => After::Goto(b),
                    _ => After::Leave(self.target(aligned(back))), // lr is another function's entry: go on there
                };
                let falls = after == After::Next;
                let elsewhere = |t: u32| {
                    let seg = |a| self.a.mem.seg(a).map(|s| s.seg.base);
                    self.a.start == Some(self.f.entry) && seg(t & !1) != seg(self.f.entry)
                };
                let fresh = site.target.is_some_and(elsewhere);
                let expect = site.target.or_else(|| self.a.promote.get(&(back & !1)).copied()).map(|t| self.target(aligned(t)));
                (pc(Then::Call { lr, expect, back, by_hand: !lr, fresh, after }), falls)
            }
            Kind::Jump => match site.target.map(aligned) {
                Some(k) if self.f.has(k & !1) && k & 1 == bit => (pc(Then::Goto { to: k & !1, poll: k & !1 <= a }), false),
                Some(k) => match self.target(k) {
                    Target::Unknown(_) => (pc(Then::Jump(None)), false),
                    t => (pc(Then::Jump(Some(t))), false),
                },
                None => (pc(Then::Jump(None)), false),
            },
        })
    }

    /// Everywhere something of the function jumps to.
    fn labels(&self, landings: &[u32]) -> Set<u32> {
        let mut out: Set<u32> = self.own_returns.iter().chain(landings).copied().collect();
        for i in &self.ops {
            if i.op == Op::B {
                out.extend(i.target);
            }
            let Some(s) = self.site(i.pc) else { continue };
            if s.kind == Kind::Switch {
                out.extend(self.cases(i.pc));
            }
            out.extend(s.back.map(|b| b & !1).filter(|&b| b != i.pc + i.size as u32));
            if s.kind == Kind::Jump {
                out.extend(s.target.map(|t| if t & 1 != 0 { t & !1 } else { t & !3 }));
            }
        }
        out.retain(|&a| self.f.has(a));
        out
    }
}

/// The function f of the module around it.
pub fn lower(around: &Around, f: &Function) -> Result<Body, Unsupported> {
    let ops: Vec<Insn> = f.code.iter().filter_map(|&a| around.mem.insn(a, f.thumb)).collect();
    if ops.is_empty() || ops.len() != f.code.len() {
        return Err(Unsupported("no code decoded at its entry"));
    }
    let mut l = Lower { a: around, f, ops, own_returns: Vec::new() };
    l.own_returns = l.find_own_returns();
    let flow = l.flow();
    let (live, before) = if around.opts.flags { l.live_flags(&flow) } else { (vec![ALL; l.ops.len()], vec![ALL; l.ops.len()]) };
    let landings = around.landings.get(&f.entry).cloned().unwrap_or_default();
    let mut labels = l.labels(&landings);
    if f.code[0] != f.entry {
        labels.insert(f.entry); // code shared from below the entry
    }
    let mut steps: Vec<Step> = Vec::with_capacity(l.ops.len());
    for (k, i) in l.ops.iter().enumerate() {
        let after = i.pc + i.size as u32;
        let (act, falls) = if i.writes_pc() || i.is_call() { l.transfer(i)? } else { (l.plain(i, live[k]), true) };
        let next = if !falls && i.cond == AL || f.code.get(k + 1) == Some(&after) {
            Next::Step
        } else if f.has(after) {
            labels.insert(after); // (a fall-through goes forward)
            Next::Goto(after)
        } else {
            Next::Leave(l.target(after | f.thumb as u32))
        };
        steps.push(Step { pc: i.pc, check: false, label: labels.contains(&i.pc), block: None, cond: i.cond, act, next });
    }
    if around.trace {
        // (after a call too: what it left is the next block's beginning)
        for k in 0..steps.len() {
            let ends = |s: &Step| s.next != Next::Step || matches!(s.act, Act::Goto { .. } | Act::Leave { .. } | Act::Call { .. } | Act::Pc { .. });
            if steps[k].label || steps[k].pc == f.entry || k > 0 && ends(&steps[k - 1]) {
                steps[k].block = Some(before[k]);
            }
        }
    }
    l.mark_checks(&flow, &mut steps, &landings);
    Ok(Body { entry: f.entry, thumb: f.thumb, index: around.own[&f.key()], own_returns: l.own_returns, landings, exchange: crate::discover::exchange(around.mem, f), blocks: around.opts.blocks, regs: around.opts.regs, steps })
}

/// What was taken for a function is something else as it lies in the cartridge: a game may decipher a function
/// before it calls it (Spirit Tracks). ARM code that starts with a condition on flags nobody set, or holds
/// instructions no compiler makes.
pub fn is_not_code(mem: &Memory, f: &Function) -> bool {
    let Some(first) = mem.insn(f.entry, f.thumb).filter(|_| !f.thumb) else {
        return false;
    };
    let strange = |a: &&u32| {
        mem.insn(**a, false).is_none_or(|i| {
            use Op::*;
            matches!(i.op, Undefined | Cdp | Cdp2 | Ldc | Stc | Ldc2 | Stc2 | Mcrr | Mrrc)
        })
    };
    let odd = f.code.iter().filter(strange).count();
    let access = matches!(first.op, Op::Ldm | Op::Stm | Op::Ldr | Op::Str | Op::Ldrb | Op::Strb);
    odd > 0 && (first.cond != AL || odd * 8 > f.code.len()) || first.cond != AL && access
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::arm::Arch;
    use crate::discover::Program;
    use crate::memory::Loaded;
    use crate::rom::Segment;

    /// The first function of a program of these words, lowered.
    pub fn body(words: &[u32], fold: bool) -> Body {
        lowered(words, Arch::V5TE, Opts { fold, ..Opts::ALL })
    }

    /// The same for one CPU, with these optimisations.
    pub fn lowered(words: &[u32], arch: Arch, opts: Opts) -> Body {
        landed(words, arch, opts, &[])
    }

    /// ... and these places a saved context comes back to.
    fn landed(words: &[u32], arch: Arch, opts: Opts, places: &[u32]) -> Body {
        let data = words.iter().flat_map(|w| w.to_le_bytes()).collect();
        let seg = Loaded::new(Segment { base: 0x0200_0000, data, overlay: None });
        let p = Program::new(&[seg], arch, &[0x0200_0000], None).run();
        let mut keys: Vec<u32> = p.functions().iter().map(|f| f.key()).collect();
        keys.sort();
        let own = keys.iter().enumerate().map(|(i, &k)| (k, i)).collect();
        let volatile = p.volatile_literals();
        let mut landings = p.landings.clone();
        if !places.is_empty() {
            landings.insert(0x0200_0000, places.to_vec());
        }
        let a = Around {
            mem: &p.mem, switches: &p.switches, landings: &landings, returns_twice: &p.returns_twice, volatile: &volatile, opts, trace: false, promote: &Map::default(),
            start: None, own: &own, program: None,
        };
        let f = p.functions().iter().find(|f| f.entry == 0x0200_0000).unwrap();
        lower(&a, f).ok().unwrap()
    }

    fn checks(words: &[u32]) -> Vec<u32> {
        body(words, true).steps.iter().filter(|s| s.check).map(|s| s.pc & 0xFFF).collect()
    }

    const BX_LR: u32 = 0xE12F_FF1E;
    const LDR_12: u32 = 0xE59F_0000; // ldr r0, [pc]: of the word 8 on
    const STR: u32 = 0xE582_1000; // str r1, [r2]

    #[test]
    fn a_literal_after_a_store_is_asked_for_again() {
        assert_eq!(checks(&[STR, LDR_12, BX_LR, 7]), [4]);
        assert_eq!(checks(&[LDR_12, STR, BX_LR]), [0u32; 0]);
        // once after each store is enough
        assert_eq!(checks(&[STR, 0xE59F_0008, 0xE59F_0004, BX_LR, 0, 7]), [4]);
    }

    #[test]
    fn a_store_further_on_in_a_loop_counts() {
        // l: ldr r0, =7; str r1, [r2]; subs r3, r3, #1; bne l; bx lr
        assert_eq!(checks(&[0xE59F_000C, STR, 0xE253_3001, 0x1AFF_FFFB, BX_LR, 7]), [0]);
    }

    #[test]
    fn what_lets_something_else_run_counts_as_a_store() {
        // the instruction, then ldr r0, =7: is the constant asked for again?
        let again = |w: u32| checks(&[w, LDR_12, BX_LR, 7]) == [4];
        assert!(again(0xEF00_0000), "swi 0: the BIOS may write anything");
        assert!(again(0xE121_F000), "msr cpsr_c, r0: an interrupt may be let in");
        assert!(!again(0xE128_F000), "msr cpsr_f, r0: the flags alone");
        assert!(!again(0xE161_F000), "msr spsr_c, r0: nothing runs by it");
        assert!(again(0xEE07_0F9A), "mcr p15, 0, r0, c7, c10, 4: the caches' kind");
        assert!(!again(0xE1A0_0000), "mov r0, r0");
        // a switch that may go back is a safe point (an interrupt); one that only goes on is none
        let to = |poll| Act::Pc { value: PcValue::Val(Val::Reg(0)), interwork: false, then: Then::Switch { cases: vec![0], poll } };
        assert!(to(true).may_change_memory() && !to(false).may_change_memory());
    }

    #[test]
    fn staleness_goes_round_a_loop_and_on() {
        // l: mov r0, r0; ldr r0, =7; str r1, [r2]; subs r3, r3, #1; bne l; bx lr: seen only on the second way round
        assert_eq!(checks(&[0xE1A0_0000, 0xE59F_000C, STR, 0xE253_3001, 0x1AFF_FFFA, BX_LR, 7]), [4]);
        // a saved context comes back at 4: who knows what ran meanwhile
        let w = [0xE1A0_0000, LDR_12, BX_LR, 7];
        let at = |places: &[u32]| landed(&w, Arch::V5TE, Opts::ALL, places).steps.iter().filter(|s| s.check).map(|s| s.pc & 0xFFF).collect::<Vec<_>>();
        assert_eq!((at(&[]), at(&[0x0200_0004]), at(&[0x0200_0008])), (vec![], vec![4], vec![]));
    }

    #[test]
    fn each_instruction_reads_and_writes_its_own_flags() {
        // (the ARM ARM's descriptions: what is read, what is set when it runs)
        let of = |w: u32| flags_of(&crate::arm::decode_arm(w, 0x0200_0000, Arch::V5TE));
        for (w, want, what) in [
            (0xE090_0001, (0, ALL), "adds"), (0xE080_0001, (0, 0), "add"), (0xE350_0000, (0, ALL), "cmp"), (0xE0B0_0001, (C, ALL), "adcs"),
            (0xE110_0001, (0, N | Z), "tst r0, r1"), (0xE1B0_0001, (0, N | Z), "movs r0, r1"), (0xE1B0_0081, (0, N | Z | C), "movs r0, r1, lsl #1"),
            (0xE1B0_0211, (C, N | Z | C), "movs r0, r1, lsl r2: an amount of 0 keeps C"), (0xE1B0_0061, (C, N | Z | C), "movs r0, r1, rrx"),
            (0xE3B0_0001, (0, N | Z), "movs r0, #1"), (0xE3B0_04FF, (0, N | Z | C), "movs r0, #0xFF000000: a rotated one"),
            (0xE010_0291, (0, N | Z), "muls"), (0xE000_0291, (0, 0), "mul"), (0xE091_0392, (0, N | Z), "umulls"), (0xE081_0392, (0, 0), "umull"),
            (0xE10F_0000, (ALL, 0), "mrs r0, cpsr"), (0xE14F_0000, (0, 0), "mrs r0, spsr"),
            (0xE128_F000, (0, ALL), "msr cpsr_f, r0"), (0xE121_F000, (0, 0), "msr cpsr_c, r0"), (0xE168_F000, (0, 0), "msr spsr_f, r0"),
            (0xEE10_FF10, (0, ALL), "mrc p15, 0, r15, c0, c0, 0"), (0xEE10_0F10, (0, 0), "mrc p15, 0, r0, c0, c0, 0"),
            (0xEF00_0000, (ALL, 0), "swi: the BIOS sees them"), (0x0080_0001, (Z, 0), "addeq"), (0x8080_0001, (C | Z, 0), "addhi"),
            (0xC080_0001, (Z | N | V, 0), "addgt"), (0xE592_1000, (0, 0), "ldr"),
        ] {
            assert_eq!(of(w), want, "{what}");
        }
    }

    #[test]
    fn a_call_through_lr_reads_all_flags_and_a_loop_passes_them_round() {
        // push; adds; mov lr, pc; bx r3; adds; pop: the callee may read what the first adds leaves
        assert_eq!(flags(&[PUSH, ADDS, 0xE1A0_E00F, 0xE12F_FF13, ADDS, POP], Opts::ALL, 1), ALL);
        // l: adc; adds; b l, for ever: the carry of each turn is the next one's
        assert_eq!(flags(&[ADC, ADDS, 0xEAFF_FFFC], Opts::ALL, 1), C);
        // adds; beq c; adc; cmp; bx lr; c: adc; cmp; bx lr: read on both ways, and still read
        assert_eq!(flags(&[ADDS, 0x0A00_0002, ADC, CMP, BX_LR, ADC, CMP, BX_LR], Opts::ALL, 0), Z | C);
    }

    #[test]
    fn a_call_is_followed_by_a_check_already() {
        // push {lr}; bl f; ldr r0, =7; pop {pc}; 7; f: bx lr
        assert_eq!(checks(&[0xE92D_4000, 0xEB00_0002, LDR_12, 0xE8BD_8000, 7, BX_LR]), [0u32; 0]);
    }

    #[test]
    fn literals_fold_only_when_aligned_and_asked_to() {
        let constant = |b: Body| matches!(b.steps[0].act, Act::Set { rd: 0, value: 7 });
        let load = |b: Body| matches!(b.steps[0].act, Act::Load { .. });
        assert!(constant(body(&[LDR_12, BX_LR, 7], true)));
        assert!(load(body(&[LDR_12, BX_LR, 7], false)));
        assert!(load(body(&[0xE59F_0001, BX_LR, 7, 8], true)));
    }

    // ---- each optimisation: where it acts, and where it must not ---------------------------------
    // (tests/optimisations.py runs the same programs with each of them on and off)
    const ADDS: u32 = 0xE090_0001; // adds r0, r0, r1
    const ADC: u32 = 0xE0A3_2004; // adc r2, r3, r4
    const CMP: u32 = 0xE355_0000; // cmp r5, #0
    const PUSH: u32 = 0xE92D_4000; // push {lr}
    const POP: u32 = 0xE8BD_8000; // pop {pc}

    fn off(names: &str) -> Opts {
        Opts::ALL.without(names).unwrap()
    }

    fn act(words: &[u32], arch: Arch, opts: Opts, k: usize) -> Act {
        lowered(words, arch, opts).steps[k].act.clone()
    }

    /// The flags the k-th step computes.
    fn flags(words: &[u32], opts: Opts, k: usize) -> u8 {
        match act(words, Arch::V5TE, opts, k) {
            Act::Arith { flags, .. } | Act::Logic { flags, .. } => flags,
            a => panic!("{a:?} sets no flags"),
        }
    }

    #[test]
    fn without_takes_the_names_in_any_order_and_no_others() {
        assert_eq!(off("fold,flags"), off("flags,fold"));
        assert_eq!(off("fold,flags,calls,blocks,regs"), Opts::NONE);
        assert_eq!((off(""), off("all")), (Opts::ALL, Opts::NONE));
        for (k, n) in Opts::NAMES.iter().enumerate() {
            let o = off(n);
            assert_eq!([o.fold, o.flags, o.calls, o.blocks, o.regs].iter().position(|on| !on), Some(k), "{n} alone is off");
        }
        for n in ["unknown", "fold,unknown", "Fold", " fold"] {
            assert!(Opts::ALL.without(n).is_err(), "{n:?}");
        }
    }

    #[test]
    fn flags_nobody_reads_are_not_computed() {
        // adds; adds; bx lr: the second sets all the first did. Off: both set all
        assert_eq!([0, 1].map(|k| flags(&[ADDS, ADDS, BX_LR], Opts::ALL, k)), [0, ALL]);
        assert_eq!([0, 1].map(|k| flags(&[ADDS, ADDS, BX_LR], off("flags"), k)), [ALL, ALL]);
        // a compare whose flags nobody reads does nothing at all
        assert_eq!(act(&[CMP, ADDS, BX_LR], Arch::V5TE, Opts::ALL, 0), Act::Nothing);
    }

    #[test]
    fn a_flag_that_is_read_is_kept_alone() {
        // adds; mov r5, #0; adc: the carry; and no other when something sets them all after it
        let w = [ADDS, 0xE3A0_5000, ADC, CMP, BX_LR];
        assert_eq!(flags(&w, Opts::ALL, 0), C);
        assert_eq!(flags(&w, off("flags"), 0), ALL);
        // a logical instruction without a shift leaves C and V as they were: movs r5, r2
        assert_eq!(flags(&[ADDS, 0xE1B0_5002, BX_LR], Opts::ALL, 0), C | V);
        // with one it sets C: movs r5, r2, lsl #1
        assert_eq!(flags(&[ADDS, 0xE1B0_5082, BX_LR], Opts::ALL, 0), V);
        // by a register it may keep C (an amount of 0): movs r5, r2, lsl r3
        assert_eq!(flags(&[ADDS, 0xE1B0_5312, BX_LR], Opts::ALL, 0), C | V);
        // rrx takes it in: mov r5, r2, rrx
        assert_eq!(flags(&[ADDS, 0xE1A0_5062, CMP, BX_LR], Opts::ALL, 0), C);
    }

    #[test]
    fn a_flag_one_path_reads_is_kept() {
        // adds; beq c; cmp; bx lr; c: adc; cmp; bx lr
        assert_eq!(flags(&[ADDS, 0x0A00_0001, CMP, BX_LR, ADC, CMP, BX_LR], Opts::ALL, 0), Z | C);
        // l: adc; adds; bne l; cmp; bx lr: the carry is the next turn's
        assert_eq!(flags(&[ADC, ADDS, 0x1AFF_FFFC, CMP, BX_LR], Opts::ALL, 1), Z | C);
        // ... which nobody has where the loop does not read it: mov r2, #0 in place of the adc
        assert_eq!(flags(&[0xE3A0_2000, ADDS, 0x1AFF_FFFC, CMP, BX_LR], Opts::ALL, 1), Z);
    }

    #[test]
    fn what_may_not_run_does_not_end_a_flag() {
        // adds; addseq r2, r2, #1; bx lr: when it is not run the first's are left; when always, only the last's
        assert_eq!(flags(&[ADDS, 0x0292_2001, BX_LR], Opts::ALL, 0), ALL);
        assert_eq!(flags(&[ADDS, 0xE292_2001, BX_LR], Opts::ALL, 0), 0);
    }

    #[test]
    fn a_call_and_the_end_of_a_function_read_all_flags() {
        // push; adds; bl f; adds; pop; f: bx lr
        let w = [PUSH, ADDS, 0xEB00_0001, ADDS, POP, BX_LR];
        assert_eq!([1, 3].map(|k| flags(&w, Opts::ALL, k)), [ALL, ALL]);
        // through a register too (blx r3), and a jump out (b, to a function called before)
        assert_eq!(flags(&[PUSH, ADDS, 0xE12F_FF33, CMP, POP], Opts::ALL, 1), ALL);
        assert_eq!(flags(&[0x0B00_0001, ADDS, 0xEAFF_FFFF, BX_LR], Opts::ALL, 1), ALL);
        // mrs r2, cpsr: all; msr cpsr_f, r2: it sets them all
        assert_eq!(flags(&[ADDS, 0xE10F_2000, CMP, BX_LR], Opts::ALL, 0), ALL);
        assert_eq!(flags(&[ADDS, 0xE128_F002, BX_LR], Opts::ALL, 0), 0);
    }

    #[test]
    fn signed_literals_are_extended() {
        // ldrsb r0, [pc] of 0x80; ldrsh r0, [pc] of 0x8000; their unsigned kind
        for (op, word, value) in [
            (0xE1DF_00D0, 0x80, 0xFFFF_FF80), (0xE1DF_00D0, 0x7F, 0x7F), (0xE1DF_00F0, 0x8000, 0xFFFF_8000),
            (0xE1DF_00F0, 0x7FFF, 0x7FFF), (0xE1DF_00B0, 0xFFFF_8000, 0x8000), (0xE5DF_0000, 0xFFFF_FF80, 0x80),
        ] {
            assert_eq!(act(&[op, BX_LR, word], Arch::V5TE, Opts::ALL, 0), Act::Set { rd: 0, value }, "{op:X}");
            assert!(matches!(act(&[op, BX_LR, word], Arch::V5TE, off("fold"), 0), Act::Load { .. }), "{op:X}");
        }
    }

    #[test]
    fn a_literal_that_may_not_be_a_constant_is_read() {
        let load = |w: &[u32], k| matches!(act(w, Arch::V5TE, Opts::ALL, k), Act::Load { .. });
        // ldrh, ldrsh across a halfword: ldrh r0, [pc, #1]
        assert!(load(&[0xE1DF_00B1, BX_LR, 7], 0) && load(&[0xE1DF_00F1, BX_LR, 7], 0));
        // a byte has no alignment: ldrb r0, [pc, #1]
        assert_eq!(act(&[0xE5DF_0001, BX_LR, 0x700], Arch::V5TE, Opts::ALL, 0), Act::Set { rd: 0, value: 7 });
        // one the program holds the address of: ldr r1, =slot; ldr r0, slot
        let w = [0xE59F_1008, 0xE59F_0008, BX_LR, 0, 0x0200_0014, 7];
        assert!(load(&w, 1));
        // the same slot with nobody pointing at it
        let mut w = w;
        w[4] = 1;
        assert_eq!(act(&w, Arch::V5TE, Opts::ALL, 1), Act::Set { rd: 0, value: 7 });
    }

    #[test]
    fn a_function_that_is_known_is_called_directly() {
        // push; bl f; pop; f: bx lr
        let w = [PUSH, 0xEB00_0000, POP, BX_LR];
        let to = |opts| match act(&w, Arch::V5TE, opts, 1) {
            Act::Call { to, back: 0x0200_0008, .. } => to,
            a => panic!("{a:?}"),
        };
        assert_eq!((to(Opts::ALL), to(off("calls"))), (Target::Own(0x0200_000C), Target::Unknown(0x0200_000C)));
        // a jump to one (bleq f; b f), and by a pointer from the pool (ldr r3, =f; bx r3)
        let jump = [0x0B00_0001, 0xE1A0_0000, 0xEAFF_FFFF, BX_LR];
        assert_eq!(act(&jump, Arch::V5TE, Opts::ALL, 2), Act::Leave { lr: None, to: Target::Own(0x0200_000C) });
        assert_eq!(act(&jump, Arch::V5TE, off("calls"), 2), Act::Leave { lr: None, to: Target::Unknown(0x0200_000C) });
        let then = |opts| match act(&[0xE59F_3000, 0xE12F_FF13, 0x0200_000C, BX_LR], Arch::V5TE, opts, 1) {
            Act::Pc { then, .. } => then,
            a => panic!("{a:?}"),
        };
        assert_eq!((then(Opts::ALL), then(off("calls"))), (Then::Jump(Some(Target::Own(0x0200_000C))), Then::Jump(None)));
    }

    #[test]
    fn a_target_nobody_knows_is_looked_for_either_way() {
        // push; bl past the end of the program; pop: the same step on and off
        let w = [PUSH, 0xEB00_0100, POP];
        assert_eq!(act(&w, Arch::V5TE, Opts::ALL, 1), act(&w, Arch::V5TE, off("calls"), 1));
        assert!(matches!(act(&w, Arch::V5TE, Opts::ALL, 1), Act::Call { to: Target::Unknown(0x0200_040C), .. }));
    }

    #[test]
    fn a_base_in_its_own_list_is_each_cpus_own() {
        // GBATEK, ldm with the base in the list and writeback: ARMv4 none; ARMv5 when it is the only one or not the last
        let back = |w: u32, arch| match act(&[w, BX_LR], arch, Opts::ALL, 0) {
            Act::LoadBlock { block, .. } => block.writeback,
            a => panic!("{a:?}"),
        };
        for (w, v5) in [(0xE8B1_0006, true), (0xE8B1_0003, false), (0xE8B1_0002, true)] { // ldmia r1!, {r1, r2}; {r0, r1}; {r1}
            assert_eq!((back(w, Arch::V5TE), back(w, Arch::V4T)), (v5, false), "{w:X}");
        }
        assert!(back(0xE8B1_0005, Arch::V5TE) && back(0xE8B1_0005, Arch::V4T), "not in it: ldmia r1!, {{r0, r2}}");
        // stm: the base as it was where it comes first, and on the ARMv5 always; else as it is left
        let stored = |w: u32, arch| match act(&[w, BX_LR], arch, Opts::ALL, 0) {
            Act::StoreBlock { values, .. } => values,
            a => panic!("{a:?}"),
        };
        let as_it_was = vec![Stored::Reg(0), Stored::Reg(1)];
        assert_eq!(stored(0xE8A1_0003, Arch::V5TE), as_it_was); // stmia r1!, {r0, r1}
        assert_eq!(stored(0xE8A1_0003, Arch::V4T), [Stored::Reg(0), Stored::Moved]);
        assert_eq!(stored(0xE8A0_0003, Arch::V4T), as_it_was); // stmia r0!, {r0, r1}
    }

    #[test]
    fn blocks_are_moved_at_once_only_when_asked_to() {
        let w = [0xE8B1_000C, BX_LR]; // ldmia r1!, {r2, r3}
        let (on, without) = (lowered(&w, Arch::V5TE, Opts::ALL), lowered(&w, Arch::V5TE, off("blocks")));
        assert!(on.blocks && !without.blocks);
        assert_eq!(on.steps, without.steps); // (how it moves is the backend's: cpp.rs)
    }
}
