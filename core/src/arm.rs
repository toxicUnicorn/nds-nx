//! ARM and Thumb instructions, decoded: the ARM9's ARMv5TE and the ARM7's ARMv4T.
//!
//! One form for both instruction sets: a Thumb `lsl r0, r1, #2` is the `mov` with a shifted
//! operand that ARM writes the same way. Encodings later architectures gave a meaning to are
//! `Undefined`. The rules are ndskit/arm.py's, instruction for instruction.

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Arch {
    V4T,
    V5TE,
}

macro_rules! ops {
    ($($op:ident $name:literal),* $(,)?) => {
        #[derive(Clone, Copy, PartialEq, Eq, Debug, Hash)]
        #[repr(u8)]
        pub enum Op { $($op),* }
        impl Op {
            pub fn name(self) -> &'static str { match self { $(Op::$op => $name),* } }
        }
    };
}

ops! {
    And "and", Eor "eor", Sub "sub", Rsb "rsb", Add "add", Adc "adc", Sbc "sbc", Rsc "rsc",
    Tst "tst", Teq "teq", Cmp "cmp", Cmn "cmn", Orr "orr", Mov "mov", Bic "bic", Mvn "mvn",
    Mrs "mrs", Msr "msr", Nop "nop", Clz "clz", Bkpt "bkpt", Swi "swi",
    Qadd "qadd", Qsub "qsub", Qdadd "qdadd", Qdsub "qdsub",
    Smlabb "smlabb", Smlabt "smlabt", Smlatb "smlatb", Smlatt "smlatt",
    Smlawb "smlawb", Smlawt "smlawt", Smulwb "smulwb", Smulwt "smulwt",
    Smlalbb "smlalbb", Smlalbt "smlalbt", Smlaltb "smlaltb", Smlaltt "smlaltt",
    Smulbb "smulbb", Smulbt "smulbt", Smultb "smultb", Smultt "smultt",
    Mul "mul", Mla "mla", Umull "umull", Umlal "umlal", Smull "smull", Smlal "smlal",
    Swp "swp", Swpb "swpb",
    Ldr "ldr", Ldrb "ldrb", Ldrh "ldrh", Ldrsb "ldrsb", Ldrsh "ldrsh", Ldrt "ldrt", Ldrbt "ldrbt", Ldrd "ldrd",
    Str "str", Strb "strb", Strh "strh", Strt "strt", Strbt "strbt", Strd "strd",
    Ldm "ldm", Stm "stm", Pld "pld",
    B "b", Bl "bl", Blx "blx", Bx "bx",
    // the halves of a Thumb BL that stand alone
    BlHi "bl_hi", BlLo "bl_lo", BlxLo "blx_lo",
    Cdp "cdp", Mcr "mcr", Mrc "mrc", Ldc "ldc", Stc "stc", Mcrr "mcrr", Mrrc "mrrc",
    Cdp2 "cdp2", Mcr2 "mcr2", Mrc2 "mrc2", Ldc2 "ldc2", Stc2 "stc2",
    Undefined "undefined",
}

const DP: [Op; 16] = [
    Op::And, Op::Eor, Op::Sub, Op::Rsb, Op::Add, Op::Adc, Op::Sbc, Op::Rsc,
    Op::Tst, Op::Teq, Op::Cmp, Op::Cmn, Op::Orr, Op::Mov, Op::Bic, Op::Mvn,
];

impl Op {
    pub fn is_data(self) -> bool {
        (self as u8) <= Op::Mvn as u8
    }
    pub fn is_compare(self) -> bool {
        matches!(self, Op::Tst | Op::Teq | Op::Cmp | Op::Cmn)
    }
    pub fn is_load(self) -> bool {
        (Op::Ldr as u8..=Op::Ldrd as u8).contains(&(self as u8))
    }
    pub fn is_store(self) -> bool {
        (Op::Str as u8..=Op::Strd as u8).contains(&(self as u8))
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Shift {
    None,
    Lsl,
    Lsr,
    Asr,
    Ror,
    Rrx,
}

const SHIFTS: [Shift; 4] = [Shift::Lsl, Shift::Lsr, Shift::Asr, Shift::Ror];

/// How a transfer picks the state it goes to.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Exchange {
    /// It stays in the state it is in.
    No,
    /// Bit 0 of the target says.
    Dynamic,
    Arm,
    Thumb,
}

/// The order a block of registers goes to memory in.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Mode {
    Da,
    Ia,
    Db,
    Ib,
}

/// The condition "always".
pub const AL: u8 = 14;

/// A coprocessor instruction's fields.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct Cop {
    pub cp: u8,
    pub op1: Option<u8>,
    pub op2: Option<u8>,
    pub crd: Option<u8>,
    pub crn: Option<u8>,
    pub crm: Option<u8>,
    pub long: bool,
    /// ldc/stc `[rn], {option}`.
    pub option: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Insn {
    pub pc: u32,
    /// The encoding; a whole Thumb BL's first half in the top 16 bits.
    pub raw: u32,
    pub size: u8,
    pub thumb: bool,
    pub op: Op,
    pub cond: u8,
    /// It sets the flags.
    pub s: bool,
    pub rd: Option<u8>,
    pub rd2: Option<u8>,
    pub rn: Option<u8>,
    pub rm: Option<u8>,
    pub rs: Option<u8>,
    pub imm: Option<u32>,
    /// How far an ARM immediate was rotated: it is the shifter's carry when not 0.
    pub rot: u8,
    pub shift: Shift,
    pub shift_imm: u8,
    pub pre: bool,
    pub add: bool,
    pub writeback: bool,
    /// The user bank's registers, or a user mode access.
    pub user: bool,
    /// ldm/stm: bit n is register n; never empty.
    pub reglist: u16,
    pub mode: Mode,
    pub spsr: bool,
    pub mask: u8,
    pub cop: Option<Cop>,
    /// Where a branch goes, or the address a pc-relative form makes.
    pub target: Option<u32>,
    pub exchange: Exchange,
}

impl Insn {
    fn new(pc: u32, raw: u32, thumb: bool, op: Op, cond: u8) -> Insn {
        Insn {
            pc,
            raw,
            size: if thumb { 2 } else { 4 },
            thumb,
            op,
            cond,
            s: false,
            rd: None,
            rd2: None,
            rn: None,
            rm: None,
            rs: None,
            imm: None,
            rot: 0,
            shift: Shift::None,
            shift_imm: 0,
            pre: false,
            add: false,
            writeback: false,
            user: false,
            reglist: 0,
            mode: Mode::Ia,
            spsr: false,
            mask: 0,
            cop: None,
            target: None,
            exchange: Exchange::No,
        }
    }

    /// b, bl, blx, bx, and the second half of a Thumb BL alone.
    pub fn is_branch(&self) -> bool {
        matches!(self.op, Op::B | Op::Bl | Op::Blx | Op::Bx | Op::BlLo | Op::BlxLo)
    }

    /// It leaves the return address in lr.
    pub fn is_call(&self) -> bool {
        matches!(self.op, Op::Bl | Op::Blx | Op::BlLo | Op::BlxLo)
    }

    pub fn writes_pc(&self) -> bool {
        let writes_rd = self.op.is_data() && !self.op.is_compare() || self.op.is_load() && self.op != Op::Ldrd;
        self.is_branch() || self.op == Op::Ldm && self.reglist & 0x8000 != 0 || self.rd == Some(15) && writes_rd
    }

    /// The bytes a pc-relative load reads at `target`.
    pub fn literal_size(&self) -> Option<u32> {
        if self.rn != Some(15) || self.target.is_none() {
            return None;
        }
        match self.op {
            Op::Ldr => Some(4),
            Op::Ldrh | Op::Ldrsh => Some(2),
            Op::Ldrb | Op::Ldrsb => Some(1),
            Op::Ldrd => Some(8),
            _ => None,
        }
    }

    /// Its form, for coverage: what decides how it is translated, without the registers and the values. Two
    /// instructions of one form take the same path through the recompiler, but for their constants.
    pub fn form(&self) -> String {
        let mut f = format!("{} {}", if self.thumb { "thumb" } else { "arm" }, self.op.name());
        let mut add = |s: &str| {
            f.push(' ');
            f.push_str(s);
        };
        if self.cond != AL {
            add("cond");
        }
        if self.s && !self.op.is_compare() {
            add("s");
        }
        let operand = match (self.imm, self.rs, self.shift) {
            _ if self.op.is_load() || self.op.is_store() => None,
            (Some(_), ..) if self.op.is_data() => Some(if self.rot != 0 { "imm-rot" } else { "imm" }),
            (_, Some(_), _) => Some("by-reg"),
            (_, _, Shift::Rrx) => Some("rrx"),
            (_, _, Shift::None) if self.rm.is_some() => Some("reg"),
            (_, _, Shift::None) => None,
            _ => Some("shifted"),
        };
        if let Some(o) = operand {
            add(o);
        }
        if self.op.is_load() || self.op.is_store() {
            add(if self.rn == Some(15) { "pc-rel" } else if self.rm.is_some() { "reg-off" } else { "imm-off" });
            add(match (self.pre, self.writeback) {
                (false, _) => "post",
                (true, true) => "pre-wb",
                (true, false) => "pre",
            });
            if self.shift != Shift::None {
                add("shifted");
            }
            if !self.add {
                add("down");
            }
        }
        if matches!(self.op, Op::Ldm | Op::Stm) {
            add(match self.mode {
                Mode::Da => "da",
                Mode::Ia => "ia",
                Mode::Db => "db",
                Mode::Ib => "ib",
            });
            if self.writeback {
                add("wb");
            }
            if self.user {
                add("user");
            }
            if self.rn.is_some_and(|r| self.reglist >> r & 1 != 0) {
                add("base-in-list");
            }
        }
        if self.writes_pc() && !self.is_branch() {
            add("to-pc");
        }
        if [self.rn, self.rm, self.rs].contains(&Some(15)) && !self.op.is_load() {
            add("reads-pc");
        }
        if self.spsr {
            add("spsr");
        }
        if self.op == Op::Msr {
            add(&format!("mask{}", self.mask));
        }
        if self.is_branch() && self.target.is_none() {
            add("reg");
        }
        f
    }

    /// Every field on a line, as core/tests/compare.py writes ndskit's.
    pub fn fields(&self) -> String {
        fn o<T: std::fmt::Display>(v: Option<T>) -> String {
            v.map_or_else(|| "-".into(), |v| v.to_string())
        }
        let c = self.cop.unwrap_or_default();
        let shift = match self.shift {
            Shift::None => "-",
            Shift::Lsl => "lsl",
            Shift::Lsr => "lsr",
            Shift::Asr => "asr",
            Shift::Ror => "ror",
            Shift::Rrx => "rrx",
        };
        let mode = match self.mode {
            _ if c.option => "option",
            _ if self.reglist == 0 => "-",
            Mode::Da => "da",
            Mode::Ia => "ia",
            Mode::Db => "db",
            Mode::Ib => "ib",
        };
        let exchange = match self.exchange {
            Exchange::No => "-",
            Exchange::Dynamic => "dynamic",
            Exchange::Arm => "arm",
            Exchange::Thumb => "thumb",
        };
        let bits = |b: &[bool]| b.iter().map(|&b| if b { '1' } else { '0' }).collect::<String>();
        [
            self.op.name().to_string(),
            self.size.to_string(),
            self.cond.to_string(),
            bits(&[self.s]),
            o(self.rd),
            o(self.rd2),
            o(self.rn),
            o(self.rm),
            o(self.rs),
            o(self.imm),
            self.rot.to_string(),
            shift.to_string(),
            self.shift_imm.to_string(),
            bits(&[self.pre, self.add, self.writeback, self.user]),
            self.reglist.to_string(),
            mode.to_string(),
            bits(&[self.spsr]),
            self.mask.to_string(),
            o(self.cop.map(|c| c.cp)),
            o(c.op1),
            o(c.op2),
            o(c.crd),
            o(c.crn),
            o(c.crm),
            bits(&[c.long]),
            o(self.target),
            exchange.to_string(),
            bits(&[self.writes_pc()]),
            bits(&[self.is_call()]),
            o(self.literal_size()),
        ]
        .join(" ")
    }
}

fn sext(v: u32, bits: u32) -> u32 {
    ((v << (32 - bits)) as i32 >> (32 - bits)) as u32
}

fn bit(w: u32, n: u32) -> bool {
    w >> n & 1 != 0
}

/// A register's number, or any four bits.
fn r(w: u32, at: u32) -> u8 {
    (w >> at & 15) as u8
}

/// pc + 8, and an offset from there.
fn from_pc(pc: u32, add: bool, off: u32) -> u32 {
    let base = pc.wrapping_add(8);
    if add {
        base.wrapping_add(off)
    } else {
        base.wrapping_sub(off)
    }
}

/// Bits 11-5: a register operand's shift by an immediate. lsr and asr by 0 mean 32, ror by 0 is rrx.
fn imm_shift(w: u32) -> (Shift, u8) {
    let (n, t) = ((w >> 7 & 31) as u8, w >> 5 & 3);
    match (t, n) {
        (0, 0) => (Shift::None, 0),
        (3, 0) => (Shift::Rrx, 0),
        (_, 0) => (SHIFTS[t as usize], 32),
        _ => (SHIFTS[t as usize], n),
    }
}

/// The ARM instruction `w` at `pc`.
pub fn decode_arm(w: u32, pc: u32, arch: Arch) -> Insn {
    let cond = (w >> 28) as u8;
    if cond == 15 {
        return unconditional(w, pc, arch);
    }
    let new = |op| Insn::new(pc, w, false, op, cond);
    match w >> 25 & 7 {
        0 if w & 0x90 == 0x90 => multiply_or_half(w, pc, cond, arch),
        0 if w & 0x0190_0000 == 0x0100_0000 => miscellaneous(w, pc, cond, arch),
        0 => data(w, pc, cond, false),
        1 if w & 0x0190_0000 == 0x0100_0000 => {
            // msr with an immediate; the rest of this space came with ARMv6
            let mask = r(w, 16);
            if !bit(w, 21) || w & 0xF000 != 0xF000 {
                return new(Op::Undefined);
            }
            if mask == 0 && !bit(w, 22) {
                return new(Op::Nop);
            }
            let rot = r(w, 8) * 2;
            Insn { spsr: bit(w, 22), mask, imm: Some((w & 0xFF).rotate_right(rot as u32)), rot, ..new(Op::Msr) }
        }
        1 => data(w, pc, cond, true),
        k @ (2 | 3) => load_store(w, pc, cond, k == 3, arch),
        4 => block(w, pc, cond, arch),
        5 => {
            let op = if bit(w, 24) { Op::Bl } else { Op::B };
            Insn { target: Some(from_pc(pc, true, sext(w & 0xFF_FFFF, 24) << 2)), ..new(op) }
        }
        6 => cop_memory(w, pc, cond, arch, false),
        _ if bit(w, 24) => Insn { imm: Some(w & 0xFF_FFFF), ..new(Op::Swi) },
        _ => cop(w, pc, cond, false),
    }
}

fn data(w: u32, pc: u32, cond: u8, immediate: bool) -> Insn {
    let op = DP[(w >> 21 & 15) as usize];
    let mut i = Insn { s: bit(w, 20), ..Insn::new(pc, w, false, op, cond) };
    if immediate {
        i.rot = r(w, 8) * 2;
        let v = (w & 0xFF).rotate_right(i.rot as u32);
        i.imm = Some(v);
        if r(w, 16) == 15 && !i.s && matches!(op, Op::Add | Op::Sub) {
            i.target = Some(from_pc(pc, op == Op::Add, v));
        }
    } else {
        i.rm = Some(r(w, 0));
        if bit(w, 4) {
            i.shift = SHIFTS[(w >> 5 & 3) as usize];
            i.rs = Some(r(w, 8));
        } else {
            (i.shift, i.shift_imm) = imm_shift(w);
        }
    }
    if !op.is_compare() {
        i.rd = Some(r(w, 12));
    }
    if !matches!(op, Op::Mov | Op::Mvn) {
        i.rn = Some(r(w, 16));
    }
    i
}

/// Where a compare that sets no flags would be: PSR transfers, bx, clz, the saturating and 16-bit
/// arithmetic. Fields that should be ones or zeroes are checked: later architectures used them.
fn miscellaneous(w: u32, pc: u32, cond: u8, arch: Arch) -> Insn {
    let new = |op| Insn::new(pc, w, false, op, cond);
    let undefined = new(Op::Undefined);
    let (op, kind) = (w >> 21 & 3, w >> 4 & 15);
    let (rd, rn, rs, rm) = (Some(r(w, 12)), Some(r(w, 16)), Some(r(w, 8)), Some(r(w, 0)));
    let ones = w & 0x000F_FF00 == 0x000F_FF00;
    match (kind, op) {
        (0, 0 | 2) if w & 0x000F_0FFF == 0x000F_0000 => Insn { rd, spsr: op == 2, ..new(Op::Mrs) },
        (0, 1 | 3) if w & 0xFFF0 == 0xF000 => Insn { rm, spsr: op == 3, mask: r(w, 16), ..new(Op::Msr) },
        (0, _) => undefined,
        (1, 1) if ones => Insn { rm, exchange: Exchange::Dynamic, ..new(Op::Bx) },
        _ if arch == Arch::V4T => undefined,
        (1, 3) if w & 0x000F_0F00 == 0x000F_0F00 => Insn { rd, rm, ..new(Op::Clz) },
        (3, 1) if ones => Insn { rm, exchange: Exchange::Dynamic, ..new(Op::Blx) },
        (5, _) => Insn { rd, rn, rm, ..new([Op::Qadd, Op::Qsub, Op::Qdadd, Op::Qdsub][op as usize]) },
        (7, 1) if cond == AL => Insn { imm: Some(w >> 4 & 0xFFF0 | w & 15), ..new(Op::Bkpt) },
        _ if kind & 9 == 8 => {
            // the halves of Rm and Rs; the result is in bits 19-16 here, the addend in bits 15-12
            let (x, y) = ((w >> 5 & 1) as usize, (w >> 6 & 1) as usize);
            let (rd, rn) = (rn, rd);
            match op {
                0 => Insn { rd, rn, rs, rm, ..new([Op::Smlabb, Op::Smlabt, Op::Smlatb, Op::Smlatt][x * 2 + y]) },
                1 if x == 0 => Insn { rd, rn, rs, rm, ..new([Op::Smlawb, Op::Smlawt][y]) },
                1 => Insn { rd, rs, rm, ..new([Op::Smulwb, Op::Smulwt][y]) },
                2 => {
                    let op = [Op::Smlalbb, Op::Smlalbt, Op::Smlaltb, Op::Smlaltt][x * 2 + y];
                    Insn { rd: rn, rd2: rd, rs, rm, ..new(op) }
                }
                _ => Insn { rd, rs, rm, ..new([Op::Smulbb, Op::Smulbt, Op::Smultb, Op::Smultt][x * 2 + y]) },
            }
        }
        _ => undefined,
    }
}

/// Bits 7 and 4 set: the multiplies, swp, and the halfword, signed and doubleword transfers.
fn multiply_or_half(w: u32, pc: u32, cond: u8, arch: Arch) -> Insn {
    let new = |op| Insn::new(pc, w, false, op, cond);
    let undefined = new(Op::Undefined);
    let kind = w >> 5 & 3;
    let (hi, lo, rs, rm) = (Some(r(w, 16)), Some(r(w, 12)), Some(r(w, 8)), Some(r(w, 0)));
    if kind == 0 {
        if w & 0x0F00_0000 == 0 {
            let s = bit(w, 20);
            return match w >> 21 & 7 {
                0 => Insn { s, rd: hi, rm, rs, ..new(Op::Mul) },
                1 => Insn { s, rd: hi, rn: lo, rm, rs, ..new(Op::Mla) },
                k @ 4.. => {
                    let op = [Op::Umull, Op::Umlal, Op::Smull, Op::Smlal][k as usize - 4];
                    Insn { s, rd: lo, rd2: hi, rm, rs, ..new(op) }
                }
                _ => undefined,
            };
        }
        if w & 0x0FB0_0000 == 0x0100_0000 {
            return Insn { rn: hi, rd: lo, rm, ..new(if bit(w, 22) { Op::Swpb } else { Op::Swp }) };
        }
        return undefined;
    }
    let (pre, add, immediate, w_bit, load) = (bit(w, 24), bit(w, 23), bit(w, 22), bit(w, 21), bit(w, 20));
    let double = !load && kind >= 2;
    if !pre && w_bit || double && (arch == Arch::V4T || lo == Some(15)) {
        return undefined;
    }
    let op = match (load, kind) {
        (true, 1) => Op::Ldrh,
        (true, 2) => Op::Ldrsb,
        (true, _) => Op::Ldrsh,
        (false, 1) => Op::Strh,
        (false, 2) => Op::Ldrd,
        (false, _) => Op::Strd,
    };
    let mut i = Insn { rd: lo, rn: hi, pre, add, writeback: w_bit || !pre, ..new(op) };
    if double {
        i.rd2 = Some(r(w, 12) + 1);
    }
    if immediate {
        let v = w >> 4 & 0xF0 | w & 15;
        i.imm = Some(v);
        if hi == Some(15) && pre && !w_bit && op.is_load() {
            i.target = Some(from_pc(pc, add, v));
        }
    } else {
        i.rm = rm;
    }
    i
}

fn load_store(w: u32, pc: u32, cond: u8, by_register: bool, arch: Arch) -> Insn {
    if by_register && bit(w, 4) {
        return Insn::new(pc, w, false, Op::Undefined, cond);
    }
    let (pre, add, byte, w_bit, load) = (bit(w, 24), bit(w, 23), bit(w, 22), bit(w, 21), bit(w, 20));
    let user = !pre && w_bit;
    let op = match (load, byte, user) {
        (true, false, false) => Op::Ldr,
        (true, false, true) => Op::Ldrt,
        (true, true, false) => Op::Ldrb,
        (true, true, true) => Op::Ldrbt,
        (false, false, false) => Op::Str,
        (false, false, true) => Op::Strt,
        (false, true, false) => Op::Strb,
        (false, true, true) => Op::Strbt,
    };
    let (rd, rn) = (r(w, 12), r(w, 16));
    let mut i = Insn {
        rd: Some(rd),
        rn: Some(rn),
        pre,
        add,
        writeback: w_bit || !pre,
        user,
        ..Insn::new(pc, w, false, op, cond)
    };
    if by_register {
        i.rm = Some(r(w, 0));
        (i.shift, i.shift_imm) = imm_shift(w);
    } else {
        i.imm = Some(w & 0xFFF);
        if rn == 15 && pre && !w_bit && load {
            i.target = Some(from_pc(pc, add, w & 0xFFF));
        }
    }
    if op == Op::Ldr && rd == 15 && arch == Arch::V5TE {
        i.exchange = Exchange::Dynamic;
    }
    i
}

fn block(w: u32, pc: u32, cond: u8, arch: Arch) -> Insn {
    let reglist = w as u16;
    let (load, user) = (bit(w, 20), bit(w, 22));
    if reglist == 0 {
        return Insn::new(pc, w, false, Op::Undefined, cond);
    }
    let mut i = Insn {
        rn: Some(r(w, 16)),
        reglist,
        user,
        writeback: bit(w, 21),
        mode: [Mode::Da, Mode::Ia, Mode::Db, Mode::Ib][(w >> 23 & 3) as usize],
        ..Insn::new(pc, w, false, if load { Op::Ldm } else { Op::Stm }, cond)
    };
    if load && reglist & 0x8000 != 0 && !user && arch == Arch::V5TE {
        i.exchange = Exchange::Dynamic;
    }
    i
}

/// cdp, mcr, mrc; `two`: their unconditional forms.
fn cop(w: u32, pc: u32, cond: u8, two: bool) -> Insn {
    let new = |op| Insn::new(pc, w, false, op, cond);
    let c = Cop {
        cp: r(w, 8),
        op2: Some((w >> 5 & 7) as u8),
        crn: Some(r(w, 16)),
        crm: Some(r(w, 0)),
        ..Cop::default()
    };
    if bit(w, 4) {
        let op = match (bit(w, 20), two) {
            (true, false) => Op::Mrc,
            (true, true) => Op::Mrc2,
            (false, false) => Op::Mcr,
            (false, true) => Op::Mcr2,
        };
        return Insn { rd: Some(r(w, 12)), cop: Some(Cop { op1: Some((w >> 21 & 7) as u8), ..c }), ..new(op) };
    }
    let op = if two { Op::Cdp2 } else { Op::Cdp };
    Insn { cop: Some(Cop { op1: Some(r(w, 20)), crd: Some(r(w, 12)), ..c }), ..new(op) }
}

/// ldc, stc, mcrr, mrrc.
fn cop_memory(w: u32, pc: u32, cond: u8, arch: Arch, two: bool) -> Insn {
    let new = |op| Insn::new(pc, w, false, op, cond);
    if w & 0x0FE0_0000 == 0x0C40_0000 {
        if arch == Arch::V4T || two {
            return new(Op::Undefined);
        }
        return Insn {
            rn: Some(r(w, 16)),
            rd: Some(r(w, 12)),
            cop: Some(Cop { cp: r(w, 8), op1: Some(r(w, 4)), crm: Some(r(w, 0)), ..Cop::default() }),
            ..new(if bit(w, 20) { Op::Mrrc } else { Op::Mcrr })
        };
    }
    let (pre, add, writeback) = (bit(w, 24), bit(w, 23), bit(w, 21));
    if !pre && !writeback && !add {
        return new(Op::Undefined);
    }
    let op = match (bit(w, 20), two) {
        (true, false) => Op::Ldc,
        (true, true) => Op::Ldc2,
        (false, false) => Op::Stc,
        (false, true) => Op::Stc2,
    };
    let option = !pre && !writeback;
    Insn {
        rn: Some(r(w, 16)),
        pre,
        add,
        writeback,
        imm: Some(if option { w & 0xFF } else { (w & 0xFF) * 4 }),
        cop: Some(Cop { cp: r(w, 8), crd: Some(r(w, 12)), long: bit(w, 22), option, ..Cop::default() }),
        ..new(op)
    }
}

/// Condition 15, which ARMv5 gave instructions of its own.
fn unconditional(w: u32, pc: u32, arch: Arch) -> Insn {
    let undefined = Insn::new(pc, w, false, Op::Undefined, 15);
    if arch == Arch::V4T {
        return undefined;
    }
    if w & 0x0E00_0000 == 0x0A00_0000 {
        let off = sext(w & 0xFF_FFFF, 24) << 2 | w >> 23 & 2;
        let target = Some(from_pc(pc, true, off));
        return Insn { target, exchange: Exchange::Thumb, ..Insn::new(pc, w, false, Op::Blx, AL) };
    }
    if w & 0x0D70_F000 == 0x0550_F000 {
        let mut i = Insn { rn: Some(r(w, 16)), pre: true, add: bit(w, 23), ..Insn::new(pc, w, false, Op::Pld, AL) };
        if bit(w, 25) {
            if bit(w, 4) {
                return undefined;
            }
            i.rm = Some(r(w, 0));
            (i.shift, i.shift_imm) = imm_shift(w);
        } else {
            i.imm = Some(w & 0xFFF);
        }
        return i;
    }
    if w & 0x0F00_0000 == 0x0E00_0000 {
        return cop(w, pc, AL, true);
    }
    if w & 0x0E00_0000 == 0x0C00_0000 {
        let i = cop_memory(w, pc, AL, arch, true);
        return if i.op == Op::Undefined { undefined } else { i };
    }
    undefined
}

/// The Thumb instruction `h` at `pc`. A BL is two halfwords: with the one after (`next`) it is one instruction.
pub fn decode_thumb(h: u16, pc: u32, next: Option<u16>, arch: Arch) -> Insn {
    let h = h as u32;
    let v5 = arch == Arch::V5TE;
    let new = |op| Insn::new(pc, h, true, op, AL);
    let undefined = new(Op::Undefined);
    let (lo, mid, hi) = (Some((h & 7) as u8), Some((h >> 3 & 7) as u8), Some((h >> 6 & 7) as u8));
    let (top3, imm5, imm8) = (Some((h >> 8 & 7) as u8), h >> 6 & 31, h & 0xFF);
    let near = pc.wrapping_add(4) & !3;
    let access = |op, rd, rn| Insn { rd, rn, pre: true, add: true, ..new(op) };
    match h >> 11 {
        0 if imm5 == 0 => Insn { s: true, rd: lo, rm: mid, ..new(Op::Mov) },
        t @ 0..=2 => {
            let shift_imm = if imm5 == 0 { 32 } else { imm5 as u8 };
            Insn { s: true, rd: lo, rm: mid, shift: SHIFTS[t as usize], shift_imm, ..new(Op::Mov) }
        }
        3 => {
            let i = Insn { s: true, rd: lo, rn: mid, ..new(if bit(h, 9) { Op::Sub } else { Op::Add }) };
            if bit(h, 10) {
                Insn { imm: Some(h >> 6 & 7), ..i }
            } else {
                Insn { rm: hi, ..i }
            }
        }
        4 => Insn { s: true, rd: top3, imm: Some(imm8), ..new(Op::Mov) },
        5 => Insn { s: true, rn: top3, imm: Some(imm8), ..new(Op::Cmp) },
        t @ (6 | 7) => {
            let op = if t == 6 { Op::Add } else { Op::Sub };
            Insn { s: true, rd: top3, rn: top3, imm: Some(imm8), ..new(op) }
        }
        8 if !bit(h, 10) => {
            let i = |op| Insn { s: true, rd: lo, rn: lo, rm: mid, ..new(op) };
            let shifted = |shift| Insn { s: true, rd: lo, rm: lo, shift, rs: mid, ..new(Op::Mov) };
            match h >> 6 & 15 {
                0 => i(Op::And),
                1 => i(Op::Eor),
                2 => shifted(Shift::Lsl),
                3 => shifted(Shift::Lsr),
                4 => shifted(Shift::Asr),
                5 => i(Op::Adc),
                6 => i(Op::Sbc),
                7 => shifted(Shift::Ror),
                8 => Insn { rd: None, ..i(Op::Tst) },
                9 => Insn { s: true, rd: lo, rn: mid, imm: Some(0), ..new(Op::Rsb) },
                10 => Insn { rd: None, ..i(Op::Cmp) },
                11 => Insn { rd: None, ..i(Op::Cmn) },
                12 => i(Op::Orr),
                13 => Insn { s: true, rd: lo, rm: mid, rs: lo, ..new(Op::Mul) },
                14 => i(Op::Bic),
                _ => Insn { rn: None, ..i(Op::Mvn) },
            }
        }
        8 => {
            let (rd, rm) = (Some((h & 7 | h >> 4 & 8) as u8), Some(r(h, 3)));
            match h >> 8 & 3 {
                0 => Insn { rd, rn: rd, rm, ..new(Op::Add) },
                1 => Insn { s: true, rn: rd, rm, ..new(Op::Cmp) },
                2 => Insn { rd, rm, ..new(Op::Mov) },
                _ if !bit(h, 7) => Insn { rm, exchange: Exchange::Dynamic, ..new(Op::Bx) },
                _ if v5 => Insn { rm, exchange: Exchange::Dynamic, ..new(Op::Blx) },
                _ => undefined,
            }
        }
        9 => {
            let target = Some(near.wrapping_add(imm8 * 4));
            Insn { imm: Some(imm8 * 4), target, ..access(Op::Ldr, top3, Some(15)) }
        }
        10 | 11 => {
            const OPS: [Op; 8] =
                [Op::Str, Op::Strh, Op::Strb, Op::Ldrsb, Op::Ldr, Op::Ldrh, Op::Ldrb, Op::Ldrsh];
            Insn { rm: hi, ..access(OPS[(h >> 9 & 7) as usize], lo, mid) }
        }
        t @ 12..=17 => {
            const OPS: [(Op, u32); 6] =
                [(Op::Str, 4), (Op::Ldr, 4), (Op::Strb, 1), (Op::Ldrb, 1), (Op::Strh, 2), (Op::Ldrh, 2)];
            let (op, scale) = OPS[t as usize - 12];
            Insn { imm: Some(imm5 * scale), ..access(op, lo, mid) }
        }
        t @ (18 | 19) => {
            let op = if t == 19 { Op::Ldr } else { Op::Str };
            Insn { imm: Some(imm8 * 4), ..access(op, top3, Some(13)) }
        }
        20 => {
            let target = Some(near.wrapping_add(imm8 * 4));
            Insn { rd: top3, rn: Some(15), imm: Some(imm8 * 4), target, ..new(Op::Add) }
        }
        21 => Insn { rd: top3, rn: Some(13), imm: Some(imm8 * 4), ..new(Op::Add) },
        22 | 23 => {
            if h & 0xFF00 == 0xB000 {
                let op = if bit(h, 7) { Op::Sub } else { Op::Add };
                return Insn { rd: Some(13), rn: Some(13), imm: Some((h & 0x7F) * 4), ..new(op) };
            }
            if h & 0xF600 == 0xB400 {
                let pop = bit(h, 11);
                let reglist = (h & 0xFF | (h & 0x100) << if pop { 7 } else { 6 }) as u16;
                if reglist == 0 {
                    return undefined;
                }
                let (op, mode) = if pop { (Op::Ldm, Mode::Ia) } else { (Op::Stm, Mode::Db) };
                let to_pc = pop && reglist & 0x8000 != 0 && v5;
                let exchange = if to_pc { Exchange::Dynamic } else { Exchange::No };
                return Insn { rn: Some(13), reglist, mode, writeback: true, exchange, ..new(op) };
            }
            if h & 0xFF00 == 0xBE00 && v5 {
                return Insn { imm: Some(imm8), ..new(Op::Bkpt) };
            }
            undefined
        }
        t @ (24 | 25) => {
            if imm8 == 0 {
                return undefined;
            }
            let load = t == 25;
            let writeback = !(load && bit(imm8, h >> 8 & 7));
            Insn { rn: top3, reglist: imm8 as u16, writeback, ..new(if load { Op::Ldm } else { Op::Stm }) }
        }
        26 | 27 => match r(h, 8) {
            15 => Insn { imm: Some(imm8), ..new(Op::Swi) },
            14 => undefined,
            cond => Insn { cond, target: Some(pc.wrapping_add(4).wrapping_add(sext(imm8, 8) << 1)), ..new(Op::B) },
        },
        28 => Insn { target: Some(pc.wrapping_add(4).wrapping_add(sext(h & 0x7FF, 11) << 1)), ..new(Op::B) },
        30 => {
            let off = sext(h & 0x7FF, 11) << 12;
            match next.map(u32::from) {
                Some(n) if n & 0xF800 == 0xF800 || v5 && n & 0xF801 == 0xE800 => {
                    let to = pc.wrapping_add(4).wrapping_add(off).wrapping_add((n & 0x7FF) << 1);
                    let whole = Insn { raw: h << 16 | n, size: 4, ..undefined };
                    if bit(n, 12) {
                        Insn { op: Op::Bl, target: Some(to), ..whole }
                    } else {
                        Insn { op: Op::Blx, target: Some(to & !3), exchange: Exchange::Arm, ..whole }
                    }
                }
                _ => Insn { imm: Some(off), ..new(Op::BlHi) },
            }
        }
        31 => Insn { imm: Some((h & 0x7FF) << 1), ..new(Op::BlLo) },
        _ if v5 && !bit(h, 0) => Insn { imm: Some((h & 0x7FF) << 1), exchange: Exchange::Arm, ..new(Op::BlxLo) },
        _ => undefined,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn arm(w: u32) -> Insn {
        decode_arm(w, 0x1000, Arch::V5TE)
    }

    #[test]
    fn branches_go_where_they_say() {
        let b = arm(0xEAFF_FFFE);
        assert_eq!((b.op, b.target, b.cond), (Op::B, Some(0x1000), AL));
        let bl = arm(0x0B00_0001);
        assert_eq!((bl.op, bl.target, bl.cond), (Op::Bl, Some(0x100C), 0));
        let blx = arm(0xFB00_0000); // to Thumb, the H bit two bytes on
        assert_eq!((blx.op, blx.target, blx.exchange), (Op::Blx, Some(0x100A), Exchange::Thumb));
        assert_eq!(decode_arm(0xFB00_0000, 0x1000, Arch::V4T).op, Op::Undefined);
    }

    #[test]
    fn thumb_long_branch_takes_both_halves() {
        let i = decode_thumb(0xF000, 0x2000, Some(0xF801), Arch::V4T);
        assert_eq!((i.op, i.size, i.target), (Op::Bl, 4, Some(0x2006)));
        assert_eq!(decode_thumb(0xF000, 0x2000, None, Arch::V4T).op, Op::BlHi);
    }

    #[test]
    fn literals_know_their_address_and_size() {
        let i = arm(0xE59F_0001); // ldr r0, [pc, #1]
        assert_eq!((i.literal_size(), i.target), (Some(4), Some(0x1009)));
        let i = arm(0xE1DF_00B2); // ldrh r0, [pc, #2]
        assert_eq!((i.literal_size(), i.target), (Some(2), Some(0x100A)));
        let i = decode_thumb(0x4801, 0x1002, None, Arch::V4T); // ldr r0, [pc, #4]: from the word pc lies in
        assert_eq!((i.literal_size(), i.target), (Some(4), Some(0x1008)));
        assert_eq!(arm(0xE591_0001).literal_size(), None);
    }

    #[test]
    fn immediates_are_rotated() {
        let i = arm(0xE3A0_04FF); // mov r0, #0xFF000000
        assert_eq!((i.op, i.imm, i.rot), (Op::Mov, Some(0xFF00_0000), 8));
    }

    #[test]
    fn every_halfword_and_many_words_decode() {
        for h in 0..=0xFFFFu16 {
            for a in [Arch::V4T, Arch::V5TE] {
                assert!(matches!(decode_thumb(h, 0, Some(0xF800), a).size, 2 | 4));
            }
        }
        let mut w = 1u32;
        for _ in 0..200_000 {
            w = w.wrapping_mul(0x9E37_79B1).rotate_left(7) ^ 0x5A5A_1234;
            assert_eq!(arm(w).size, 4);
        }
    }

    /// The fields that say what an instruction is, those it has: `name/size ifCOND s rdN ... #IMM ->TARGET to-STATE`.
    fn said(i: &Insn) -> String {
        let mut t = format!("{}/{}", i.op.name(), i.size);
        let mut add = |s: String| {
            t.push(' ');
            t.push_str(&s);
        };
        if i.cond != AL {
            add(format!("if{}", i.cond));
        }
        if i.s {
            add("s".into());
        }
        for (name, r) in [("rd", i.rd), ("hi", i.rd2), ("rn", i.rn), ("rm", i.rm), ("rs", i.rs)] {
            if let Some(r) = r {
                add(format!("{name}{r}"));
            }
        }
        if let Some(v) = i.imm {
            add(format!("#{v:X}"));
        }
        if i.rot != 0 {
            add(format!("rot{}", i.rot));
        }
        match i.shift {
            Shift::None => {}
            Shift::Rrx => add("rrx".into()),
            k => add(format!("{k:?}{}", if i.rs.is_some() { String::new() } else { i.shift_imm.to_string() }).to_lowercase()),
        }
        if i.reglist != 0 {
            add(format!("{:?}{:04X}", i.mode, i.reglist).to_lowercase());
        }
        if i.writeback {
            add("wb".into());
        }
        if let Some(to) = i.target {
            add(format!("->{to:08X}"));
        }
        match i.exchange {
            Exchange::No => {}
            Exchange::Dynamic => add("to-bit0".into()),
            Exchange::Arm => add("to-arm".into()),
            Exchange::Thumb => add("to-thumb".into()),
        }
        t
    }

    #[derive(Clone, Copy)]
    enum Code {
        A(u32),
        T(u16),
        /// Two halves.
        TT(u16, u16),
    }
    use Code::*;
    const V4: &[Arch] = &[Arch::V4T];
    const V5: &[Arch] = &[Arch::V5TE];
    const ALL: &[Arch] = &[Arch::V4T, Arch::V5TE];
    type Row = (&'static str, &'static [Arch], u32, Code, &'static str);

    /// The encodings at the edges, by hand from the ARM ARM (DDI 0100, A3, A4.1, A5, A6 and A7.1): the farthest branches
    /// both ways, the encodings where 0 means something else, and what the ARMv5TE added, which the ARMv4T has not.
    #[rustfmt::skip]
    const EDGES: &[Row] = &[
        // ARM branches: 24 bits of words from pc + 8
        ("b, the farthest on", ALL, 0x0200_0000, A(0xEA7F_FFFF), "b/4 ->04000004"),
        ("b, the farthest back", ALL, 0x0200_0000, A(0xEA80_0000), "b/4 ->00000008"),
        ("b to itself", ALL, 0x0200_0000, A(0xEAFF_FFFE), "b/4 ->02000000"),
        ("b back past address 0", ALL, 0, A(0xEAFF_FFFD), "b/4 ->FFFFFFFC"),
        ("bl, the farthest on", ALL, 0x0200_0000, A(0xEB7F_FFFF), "bl/4 ->04000004"),
        ("bl, the farthest back", ALL, 0x0200_0000, A(0xEB80_0000), "bl/4 ->00000008"),
        ("bl to itself", ALL, 0x0200_0000, A(0xEBFF_FFFE), "bl/4 ->02000000"),
        ("bl with a condition", ALL, 0x0200_0000, A(0xDB00_0000), "bl/4 if13 ->02000008"),
        ("blx, the farthest on", V5, 0x0200_0000, A(0xFB7F_FFFF), "blx/4 ->04000006 to-thumb"),
        ("blx, the farthest back", V5, 0x0200_0000, A(0xFA80_0000), "blx/4 ->00000008 to-thumb"),
        ("blx on the ARMv4T", V4, 0x0200_0000, A(0xFA80_0000), "undefined/4 if15"),
        ("bx", ALL, 0x0200_0000, A(0xE12F_FF11), "bx/4 rm1 to-bit0"),
        ("blx to a register", V5, 0x0200_0000, A(0xE12F_FF3E), "blx/4 rm14 to-bit0"),
        ("blx to a register on the ARMv4T", V4, 0x0200_0000, A(0xE12F_FF3E), "undefined/4"),
        // Thumb branches: halfwords from pc + 4
        ("thumb b if, the farthest on", ALL, 0x0200_0000, T(0xD07F), "b/2 if0 ->02000102"),
        ("thumb b if, the farthest back", ALL, 0x0200_0000, T(0xDD80), "b/2 if13 ->01FFFF04"),
        ("thumb b if, to itself", ALL, 0x0200_0002, T(0xD1FE), "b/2 if1 ->02000002"),
        ("thumb condition 14 is no branch", ALL, 0x0200_0000, T(0xDE00), "undefined/2"),
        ("thumb condition 15 is swi", ALL, 0x0200_0000, T(0xDF0B), "swi/2 #B"),
        ("thumb b, the farthest on", ALL, 0x0200_0000, T(0xE3FF), "b/2 ->02000802"),
        ("thumb b, the farthest back", ALL, 0x0200_0000, T(0xE400), "b/2 ->01FFF804"),
        ("thumb b to itself", ALL, 0x0200_0000, T(0xE7FE), "b/2 ->02000000"),
        ("thumb bl, the farthest on", ALL, 0x0200_0000, TT(0xF3FF, 0xFFFF), "bl/4 ->02400002"),
        ("thumb bl, the farthest back", ALL, 0x0200_0000, TT(0xF400, 0xF800), "bl/4 ->01C00004"),
        ("thumb bl to itself", ALL, 0x0200_0000, TT(0xF7FF, 0xFFFE), "bl/4 ->02000000"),
        ("thumb bl with no second half", ALL, 0x0200_0000, TT(0xF000, 0x4770), "bl_hi/2 #0"),
        ("thumb bl's first half at the end", ALL, 0x0200_0000, T(0xF7FF), "bl_hi/2 #FFFFF000"),
        ("thumb bl's second half alone", ALL, 0x0200_0000, T(0xF801), "bl_lo/2 #2"),
        ("thumb blx, from 0 mod 4", V5, 0x0200_0000, TT(0xF000, 0xE802), "blx/4 ->02000008 to-arm"),
        ("thumb blx, from 2 mod 4", V5, 0x0200_0002, TT(0xF000, 0xE802), "blx/4 ->02000008 to-arm"),
        ("thumb blx, the farthest on", V5, 0x0200_0000, TT(0xF3FF, 0xEFFE), "blx/4 ->02400000 to-arm"),
        ("thumb blx, the farthest back", V5, 0x0200_0002, TT(0xF400, 0xE800), "blx/4 ->01C00004 to-arm"),
        ("thumb blx to an odd halfword is none", V5, 0x0200_0000, TT(0xF000, 0xE801), "bl_hi/2 #0"),
        ("thumb blx on the ARMv4T", V4, 0x0200_0000, TT(0xF000, 0xE802), "bl_hi/2 #0"),
        ("thumb blx's second half alone", V5, 0x0200_0000, T(0xE802), "blx_lo/2 #4 to-arm"),
        ("thumb blx's second half on the ARMv4T", V4, 0x0200_0000, T(0xE802), "undefined/2"),
        ("thumb bx pc", ALL, 0x0200_0000, T(0x4778), "bx/2 rm15 to-bit0"),
        ("thumb blx to a register", V5, 0x0200_0000, T(0x4788), "blx/2 rm1 to-bit0"),
        ("thumb blx to a register on the ARMv4T", V4, 0x0200_0000, T(0x4788), "undefined/2"),
        // pc loaded: only the ARMv5TE changes state
        ("ldr pc", V5, 0x0200_0000, A(0xE59D_F004), "ldr/4 rd15 rn13 #4 to-bit0"),
        ("ldr pc on the ARMv4T", V4, 0x0200_0000, A(0xE59D_F004), "ldr/4 rd15 rn13 #4"),
        ("ldmia sp!, {r4, pc}", V5, 0x0200_0000, A(0xE8BD_8010), "ldm/4 rn13 ia8010 wb to-bit0"),
        ("ldmia sp!, {r4, pc} on the ARMv4T", V4, 0x0200_0000, A(0xE8BD_8010), "ldm/4 rn13 ia8010 wb"),
        ("pop {r4, pc}", V5, 0x0200_0000, T(0xBD10), "ldm/2 rn13 ia8010 wb to-bit0"),
        ("pop {r4, pc} on the ARMv4T", V4, 0x0200_0000, T(0xBD10), "ldm/2 rn13 ia8010 wb"),
        ("push {r4, lr}", ALL, 0x0200_0000, T(0xB510), "stm/2 rn13 db4010 wb"),
        ("thumb ldmia, the base in the list: not written back", ALL, 0x0200_0000, T(0xC903), "ldm/2 rn1 ia0003"),
        // where 0 means something else
        ("lsl #0 is no shift", ALL, 0x0200_0000, A(0xE1B0_0001), "mov/4 s rd0 rm1"),
        ("lsr #0 is 32", ALL, 0x0200_0000, A(0xE1B0_0021), "mov/4 s rd0 rm1 lsr32"),
        ("asr #0 is 32", ALL, 0x0200_0000, A(0xE1B0_0041), "mov/4 s rd0 rm1 asr32"),
        ("ror #0 is rrx", ALL, 0x0200_0000, A(0xE1B0_0061), "mov/4 s rd0 rm1 rrx"),
        ("ror #31", ALL, 0x0200_0000, A(0xE1B0_0FE1), "mov/4 s rd0 rm1 ror31"),
        ("lsl by a register", ALL, 0x0200_0000, A(0xE1B0_0211), "mov/4 s rd0 rm1 rs2 lsl"),
        ("thumb lsl #0 is no shift", ALL, 0x0200_0000, T(0x0008), "mov/2 s rd0 rm1"),
        ("thumb lsr #0 is 32", ALL, 0x0200_0000, T(0x0808), "mov/2 s rd0 rm1 lsr32"),
        ("thumb asr #0 is 32", ALL, 0x0200_0000, T(0x1008), "mov/2 s rd0 rm1 asr32"),
        ("a constant rotated by 30", ALL, 0x0200_0000, A(0xE3B0_0F01), "mov/4 s rd0 #4 rot30"),
        // the ARMv5TE's own
        ("clz", V5, 0x0200_0000, A(0xE16F_0F11), "clz/4 rd0 rm1"),
        ("clz on the ARMv4T", V4, 0x0200_0000, A(0xE16F_0F11), "undefined/4"),
        ("qadd", V5, 0x0200_0000, A(0xE102_0051), "qadd/4 rd0 rn2 rm1"),
        ("qadd on the ARMv4T", V4, 0x0200_0000, A(0xE102_0051), "undefined/4"),
        ("smlabb", V5, 0x0200_0000, A(0xE100_3281), "smlabb/4 rd0 rn3 rm1 rs2"),
        ("smlabb on the ARMv4T", V4, 0x0200_0000, A(0xE100_3281), "undefined/4"),
        ("smlaltb: the bottom of rs, the top of rm", V5, 0x0200_0000, A(0xE144_32A1), "smlaltb/4 rd3 hi4 rm1 rs2"),
        ("ldrd", V5, 0x0200_0000, A(0xE1C1_80D8), "ldrd/4 rd8 hi9 rn1 #8"),
        ("ldrd on the ARMv4T", V4, 0x0200_0000, A(0xE1C1_80D8), "undefined/4"),
        ("strd on the ARMv4T", V4, 0x0200_0000, A(0xE1C1_80F8), "undefined/4"),
        ("pld", V5, 0x0200_0000, A(0xF5D1_F020), "pld/4 rn1 #20"),
        ("pld on the ARMv4T", V4, 0x0200_0000, A(0xF5D1_F020), "undefined/4 if15"),
        ("bkpt", V5, 0x0200_0000, A(0xE121_2374), "bkpt/4 #1234"),
        ("bkpt on the ARMv4T", V4, 0x0200_0000, A(0xE121_2374), "undefined/4"),
        ("thumb bkpt", V5, 0x0200_0000, T(0xBE12), "bkpt/2 #12"),
        ("thumb bkpt on the ARMv4T", V4, 0x0200_0000, T(0xBE12), "undefined/2"),
        // what both have
        ("umull: the high word in bits 19-16", ALL, 0x0200_0000, A(0xE081_0392), "umull/4 rd0 hi1 rm2 rs3"),
        ("mul", ALL, 0x0200_0000, A(0xE000_0291), "mul/4 rd0 rm1 rs2"),
        ("an empty list", ALL, 0x0200_0000, A(0xE8B1_0000), "undefined/4"),
    ];

    /// The rows that are not decoded as they say.
    fn wrong<'a>(rows: impl IntoIterator<Item = &'a Row>) -> Vec<String> {
        let mut out = Vec::new();
        for (name, archs, pc, code, want) in rows {
            for &a in *archs {
                let got = said(&match *code {
                    A(w) => decode_arm(w, *pc, a),
                    T(h) => decode_thumb(h, *pc, None, a),
                    TT(h, next) => decode_thumb(h, *pc, Some(next), a),
                });
                if got != *want {
                    out.push(format!("{name} ({a:?}): {got}, not {want}"));
                }
            }
        }
        out
    }

    #[test]
    fn encodings_at_the_edges() {
        assert_eq!(wrong(EDGES), Vec::<String>::new());
    }

    /// One target two bytes off: that row is named, and no other.
    #[test]
    fn a_wrong_target_is_named() {
        let name = "thumb bl, the farthest on";
        let mut n = 0;
        let rows: Vec<Row> = EDGES
            .iter()
            .map(|&(row, archs, pc, code, want)| {
                n += (row == name) as u32;
                (row, archs, pc, code, if row == name { "bl/4 ->02400004" } else { want })
            })
            .collect();
        assert_eq!(n, 1);
        let red = wrong(&rows);
        assert_eq!(red.len(), 2, "{red:?}"); // on both CPUs
        assert!(red.iter().all(|r| r.starts_with(name) && r.contains("->02400002, not bl/4 ->02400004")), "{red:?}");
    }
}
