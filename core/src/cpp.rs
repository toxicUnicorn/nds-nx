//! The C++ backend: a function's `Body` as a C++ function against ndskit/runtime/arm.h. The compiler does the
//! rest (registers, scheduling); every statement of more than one instruction is a block of its own, so that no
//! `goto` crosses an initialisation.
use crate::arm::{Mode, Op, Shift, AL};
use crate::ir::*;
use crate::locals::{self, Line, LOAD, LOAD_ASIDE, LOOK, SAVE, SAVE_ASIDE};

pub struct Cpp<'a> {
    /// The namespace of the program's module, for an overlay's calls into it.
    pub program: &'a str,
    /// The address its code was looked at, for code that is found elsewhere as the game runs (`recompile::Moving`):
    /// every address of its own is then written as that one plus `M_`, how far the code has moved.
    pub moves: Option<u32>,
    /// Registers may live in the function's own variables (Opts::regs): the ARM9's alone, as a store of the ARM7's can halt it
    /// (HALTCNT), and an interrupt then looks at all of its state.
    pub locals: bool,
}

thread_local! {
    /// The function being written has its registers in its own variables (locals.rs).
    static LOCALS: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
    /// `Cpp::moves` of the function being written.
    static MOVES: std::cell::Cell<Option<u32>> = const { std::cell::Cell::new(None) };
}

/// How far a branch reaches (ARM: 32 MiB): an address no further than this from moving code is said from there.
pub const REACH: u32 = 0x0200_0000;

/// An address of code: one that moves with it, or one the program itself has (a function elsewhere).
fn place(v: u32) -> String {
    match MOVES.get() {
        Some(at) if v.wrapping_sub(at.wrapping_sub(REACH)) < 2 * REACH + 0x2_0000 => // (and the block's own length)
            format!("(M_ + {})", hex(v)),
        _ => hex(v),
    }
}

/// A mark for locals.rs, where it is asked.
fn mark(m: char) -> String {
    if LOCALS.get() { m.into() } else { String::new() }
}

/// Is this still the function in memory (ARM_STILL)?
fn still(index: usize, key: &str) -> String {
    if LOCALS.get() {
        return format!("if (ARM_UNLIKELY(valid[{index}] != ARM_THERE)) {{ {SAVE_ASIDE}if (arm_resumed(c, here | ({index}), {key})) return; }}");
    }
    format!("ARM_STILL(c, {index}, {key});")
}

/// What a switch over addresses looks at: its cases are constants, the code's addresses before it moved.
fn unmoved(x: &str) -> String {
    if MOVES.get().is_some() { format!("{x} - M_") } else { x.into() }
}

/// Emits `$fmt` at the end of a String.
macro_rules! put {
    ($o:expr, $($arg:tt)*) => {{
        use std::fmt::Write;
        let _ = write!($o, $($arg)*);
    }};
}

const COND: [&str; 16] = [
    "c.z", "!c.z", "c.c", "!c.c", "c.n", "!c.n", "c.v", "!c.v", "c.c && !c.z", "!c.c || c.z", "c.n == c.v", "c.n != c.v",
    "!c.z && c.n == c.v", "c.z || c.n != c.v", "true", "true",
];

pub fn name(key: u32) -> String {
    format!("{}_{:08X}", if key & 1 != 0 { 't' } else { 'f' }, key & !1)
}

fn hex(v: u32) -> String {
    if v > 0xFFFF { format!("0x{v:08X}u") } else { format!("0x{v:X}u") }
}

fn reg(r: u8) -> String {
    format!("c.r[{r}]")
}

fn val(v: Val) -> String {
    match v {
        Val::Reg(r) => reg(r),
        Val::Const(k) => hex(k),
        Val::Pc(k) => place(k),
    }
}

fn wrapped(e: String) -> String {
    if e.contains(' ') { format!("({e})") } else { e }
}

fn shift_name(s: Shift) -> &'static str {
    match s {
        Shift::Lsl => "lsl",
        Shift::Lsr => "lsr",
        Shift::Asr => "asr",
        _ => "ror",
    }
}

/// An operand without its carry.
fn operand(o: Operand) -> String {
    match o {
        Operand::Const { value, .. } => hex(value),
        Operand::ByReg { value, shift, by } => format!("arm_{}({}, ({} & 0xFFu))", shift_name(shift), val(value), reg(by)),
        Operand::Shifted { value, shift, by } => {
            let m = val(value);
            match shift {
                Shift::None => m,
                Shift::Lsl => format!("({m} << {by})"),
                Shift::Lsr if by < 32 => format!("({m} >> {by})"),
                Shift::Lsr => "0u".into(),
                Shift::Asr => format!("(uint32_t)((int32_t){m} >> {})", by.min(31)),
                Shift::Ror => format!("arm_ror({m}, {by})"),
                Shift::Rrx => format!("(c.c << 31 | {m} >> 1)"),
            }
        }
    }
}

/// The shifter's carry out of an immediate shift or a rotated constant.
fn carry(o: Operand) -> String {
    match o {
        Operand::Const { carry, .. } => ((carry == Some(true)) as u8).to_string(),
        Operand::Shifted { value, shift, by } => {
            let m = val(value);
            match shift {
                Shift::Lsl => format!("({m} >> {} & 1u)", 32 - by),
                Shift::Lsr | Shift::Asr if by == 32 => format!("({m} >> 31)"),
                Shift::Lsr | Shift::Asr | Shift::Ror => format!("({m} >> {} & 1u)", by - 1),
                _ => format!("({m} & 1u)"),
            }
        }
        Operand::ByReg { .. } => "sc".into(),
    }
}

/// (statements before, the address, statements that leave the base moved)
fn addr(a: Addr) -> (String, String, String) {
    let base = val(a.base);
    let offset = a.offset.map(|(add, o)| format!("{} {}", if add { '+' } else { '-' }, operand(o)));
    let moved = |from: &str| offset.as_ref().map_or(from.to_string(), |o| format!("{from} {o}"));
    let Some(back) = a.back else {
        return (String::new(), if a.pre { moved(&base) } else { base }, String::new());
    };
    if a.pre {
        return (format!("const uint32_t a = {}; ", moved(&base)), "a".into(), format!("{} = a; ", reg(back)));
    }
    (format!("const uint32_t a = {base}; "), "a".into(), format!("{} = {}; ", reg(back), moved("a")))
}

/// The same with the address in `a` in any case.
fn addr_named(at: Addr) -> (String, String) {
    let (pre, a, back) = addr(at);
    (if pre.is_empty() { format!("const uint32_t a = {a}; ") } else { pre }, back)
}

/// (statements before, `a` the first word's address; the base moved)
fn block(b: Block) -> (String, String) {
    let n = 4 * b.list.count_ones();
    let first = match b.mode {
        Mode::Ia => String::new(),
        Mode::Ib => " + 4".into(),
        Mode::Da if n == 4 => String::new(),
        Mode::Da => format!(" - {}", n - 4),
        Mode::Db => format!(" - {n}"),
    };
    let sign = if matches!(b.mode, Mode::Ia | Mode::Ib) { '+' } else { '-' };
    (format!("const uint32_t b0 = {}; const uint32_t a = (b0{first}) & ~3u; ", reg(b.base)), format!("b0 {sign} {n}"))
}

/// The k-th word of a block.
fn word(k: usize) -> String {
    if k == 0 { "a".into() } else { format!("a + {}", 4 * k) }
}

fn listed(list: u16) -> impl Iterator<Item = u8> {
    (0..16).filter(move |r| list >> r & 1 != 0)
}

fn half(h: Half) -> String {
    if h.top { format!("(int32_t)(int16_t)({} >> 16)", reg(h.reg)) } else { format!("(int32_t)(int16_t){}", reg(h.reg)) }
}

fn logic(op: Logic, a: &str, b: &str) -> String {
    match op {
        Logic::And => format!("{a} & {b}"),
        Logic::Eor => format!("{a} ^ {b}"),
        Logic::Orr => format!("{a} | {b}"),
        Logic::Bic => format!("{a} & ~{b}"),
        Logic::Mov => b.into(),
        Logic::Mvn => format!("~{b}"),
    }
}

fn do_logic(o: &mut String, op: Logic, rd: Option<u8>, a: Option<Val>, b: Operand, flags: u8) {
    let unary = matches!(op, Logic::Mov | Logic::Mvn);
    if let (0, Some(rd)) = (flags, rd) {
        let b = operand(b);
        let b = if op == Logic::Mov { b } else { format!("({b})") };
        put!(o, "{} = {};", reg(rd), logic(op, &a.map(val).unwrap_or_default(), &b));
        return;
    }
    let by_reg = matches!(b, Operand::ByReg { .. });
    let with_carry = flags & C != 0;
    o.push_str("{ ");
    if with_carry && by_reg {
        o.push_str("uint32_t sc = c.c; ");
    }
    if let (Some(a), false) = (a, unary) {
        put!(o, "const uint32_t a = {}; ", val(a));
    }
    match b {
        Operand::ByReg { value, shift, by } if with_carry => {
            put!(o, "const uint32_t b = arm_{}_c({}, ({} & 0xFFu), sc); ", shift_name(shift), val(value), reg(by));
        }
        _ => put!(o, "const uint32_t b = {}; ", operand(b)),
    }
    if with_carry && !by_reg {
        put!(o, "const uint32_t cf = {}; ", carry(b));
    }
    put!(o, "const uint32_t r = {}; ", logic(op, "a", "b"));
    if let Some(rd) = rd {
        put!(o, "{} = r; ", reg(rd));
    }
    let c = if by_reg { "c.c = sc;" } else { "c.c = cf;" };
    let parts = [(N, "c.n = r >> 31;"), (Z, "c.z = r == 0;"), (C, c)];
    o.push_str(&parts.iter().filter(|p| flags & p.0 != 0).map(|p| p.1).collect::<Vec<_>>().join(" "));
    o.push_str(" }");
}

fn do_arith(o: &mut String, op: Arith, rd: Option<u8>, a: Operand, b: Operand, flags: u8) {
    let (a, b) = (operand(a), operand(b));
    let add = matches!(op, Arith::Add | Arith::Adc);
    let with_carry = matches!(op, Arith::Adc | Arith::Sbc);
    let sign = if add { '+' } else { '-' };
    if let (0, Some(rd)) = (flags, rd) {
        let c = match op {
            Arith::Adc => " + c.c",
            Arith::Sbc => " - !c.c",
            _ => "",
        };
        put!(o, "{} = {a} {sign} {}{c};", reg(rd), wrapped(b));
        return;
    }
    put!(o, "{{ const uint32_t a = {a}, b = {b}; ");
    match op {
        Arith::Adc => o.push_str("const uint64_t s = (uint64_t)a + b + c.c; const uint32_t r = (uint32_t)s; "),
        Arith::Sbc => o.push_str("const uint64_t s = (uint64_t)a + (uint32_t)~b + c.c; const uint32_t r = (uint32_t)s; "),
        _ => put!(o, "const uint32_t r = a {sign} b; "),
    }
    if let Some(rd) = rd {
        put!(o, "{} = r; ", reg(rd));
    }
    let c = match op {
        _ if with_carry => "c.c = (uint32_t)(s >> 32);",
        Arith::Add => "c.c = r < a;",
        _ => "c.c = a >= b;",
    };
    let v = if add { "c.v = (~(a ^ b) & (a ^ r)) >> 31;" } else { "c.v = ((a ^ b) & (a ^ r)) >> 31;" };
    let parts = [(N, "c.n = r >> 31;"), (Z, "c.z = r == 0;"), (C, c), (V, v)];
    o.push_str(&parts.iter().filter(|p| flags & p.0 != 0).map(|p| p.1).collect::<Vec<_>>().join(" "));
    o.push_str(" }");
}

impl Cpp<'_> {
    fn function(&self, t: Target) -> Option<String> {
        match t {
            Target::Own(k) => Some(name(k)),
            Target::Program(k) => Some(format!("{}::{}", self.program, name(k))),
            Target::Unknown(_) => None,
        }
    }

    /// After a jump: control that comes back to one of the function's own lr addresses goes on there.
    fn back(&self, b: &Body) -> String {
        if b.own_returns.is_empty() {
            return "return;".into();
        }
        format!("switch ({}) {{ {} }} return;", unmoved("c.pc"), self.cases(b, &b.own_returns))
    }

    fn cases(&self, b: &Body, to: &[u32]) -> String {
        let one = |&t: &u32| format!("case {}: goto L_{t:08X};", hex(t | b.thumb as u32));
        to.iter().map(one).collect::<Vec<_>>().join(" ")
    }

    fn leave(&self, b: &Body, to: Target) -> String {
        match (self.function(to), to) {
            (Some(f), Target::Own(k) | Target::Program(k) | Target::Unknown(k)) => format!("{}{} {}", mark(SAVE_ASIDE), self.direct(&f, k), self.back(b)),
            (None, Target::Own(k) | Target::Program(k) | Target::Unknown(k)) => format!("{}arm_jump(c, {}); {}", mark(SAVE_ASIDE), place(k), self.back(b)),
        }
    }

    /// A function called by its name. In moving code only while the module is still where this call of it began: the
    /// runtime may have found it elsewhere since, and the function would take itself to be there.
    fn direct(&self, f: &str, k: u32) -> String {
        if self.moves.is_some() { format!("{{ if (moved == M_) {f}(c); else arm_call(c, {}); }}", place(k)) } else { format!("{f}(c);") }
    }

    fn goto(&self, b: &Body, to: u32, poll: bool) -> String {
        if poll && LOCALS.get() {
            let key = place(to | b.thumb as u32);
            return format!(
                "if (ARM_UNLIKELY(--c.budget < 0)) {{ {SAVE_ASIDE}arm_poll(c); ARM_STILL(c, {}, {key}); {LOAD_ASIDE}}} goto L_{to:08X};",
                b.index
            );
        }
        if poll {
            return format!("ARM_LOOP(c, {}, {}); goto L_{to:08X};", b.index, place(to | b.thumb as u32));
        }
        format!("goto L_{to:08X};")
    }

    /// A call and the check of its return, in a function a loaded context may come back to: by an ArmUnwind thrown, or,
    /// nearly always, through this very call, seen here without a throw.
    fn call(&self, b: &Body, call: &str, back: u32) -> String {
        let ret = format!("ARM_RET(c, {}, {});", place(back), b.index);
        if b.landings.is_empty() {
            return format!("{call} {ret}");
        }
        let bit = b.thumb as u32;
        // (a landing past the function's end, where it goes on in another: left for there)
        let own = |t: u32| b.steps.iter().any(|s| s.pc == t && s.label);
        let to = |what: &str, t: u32| {
            if own(t) { format!("if ({what}) goto L_{t:08X}; ") } else { format!("if ({what}) {{ arm_jump(c, {}); {} }} ", place(t | bit), self.back(b)) }
        };
        let others = b.landings.iter().filter(|&&t| t | bit != back);
        let here: String = others.map(|&t| to(&format!("ARM_UNLIKELY(c.pc == {})", place(t | bit)), t)).collect();
        let thrown: String = b.landings.iter().map(|&t| to(&format!("u.pc == {}", place(t | bit)), t)).collect();
        let list: Vec<String> = b.landings.iter().map(|&t| place(t | bit)).collect();
        format!(
            "try {{ {}const uint32_t land_[] = {{{}}}; ArmLanding held_(c, land_, {}); {call} {here}{ret} }} catch (const ArmUnwind& u) {{ {thrown}throw; }}",
            if MOVES.get().is_some() { "" } else { "static " },
            list.join(", "),
            list.len()
        )
    }

    /// (statements before, the value) of a write to pc.
    fn pc_value(&self, v: &PcValue, fast: bool) -> (String, String) {
        match v {
            PcValue::Val(v) => (String::new(), val(*v)),
            PcValue::Alu { op, a, b } => {
                let raw = operand(*b);
                let b = format!("({raw})");
                let a = a.map(val).unwrap_or_default();
                let e = match op {
                    Op::And => format!("{a} & {b}"),
                    Op::Eor => format!("{a} ^ {b}"),
                    Op::Orr => format!("{a} | {b}"),
                    Op::Bic => format!("{a} & ~{b}"),
                    Op::Mov => raw,
                    Op::Mvn => format!("~{b}"),
                    Op::Add => format!("{a} + {b}"),
                    Op::Sub => format!("{a} - {b}"),
                    Op::Adc => format!("{a} + {b} + c.c"),
                    Op::Sbc => format!("{a} - {b} - !c.c"),
                    Op::Rsb => format!("{raw} - ({a})"),
                    _ => format!("{raw} - ({a}) - !c.c"),
                };
                (String::new(), format!("(uint32_t)({e})"))
            }
            PcValue::Load(at) => {
                let (pre, a, back) = addr(*at);
                (format!("{pre}{back}const uint32_t v = ldr32({a}); "), "v".into())
            }
            PcValue::Block(b) => {
                let (mut o, moved) = block(*b);
                let n = b.list.count_ones() as usize - 1;
                if n == 0 || !fast {
                    for (k, r) in listed(b.list & 0x7FFF).enumerate() {
                        put!(o, "{} = ld32({}); ", reg(r), word(k));
                    }
                    put!(o, "const uint32_t v = ld32({}); ", word(n));
                } else {
                    put!(o, "uint32_t w_[{}]; ldm(a, w_, {}); ", n + 1, n + 1);
                    for (k, r) in listed(b.list & 0x7FFF).enumerate() {
                        put!(o, "{} = w_[{k}]; ", reg(r));
                    }
                    put!(o, "const uint32_t v = w_[{n}]; ");
                }
                if b.writeback {
                    put!(o, "{} = {moved}; ", reg(b.base));
                }
                (o, "v".into())
            }
        }
    }

    fn pc(&self, o: &mut String, b: &Body, value: &PcValue, interwork: bool, then: &Then) {
        let (pre, v) = self.pc_value(value, b.blocks);
        let key = if interwork {
            format!("arm_iw({v})")
        } else if b.thumb {
            format!("({v} & ~1u) | 1u")
        } else {
            format!("{v} & ~3u")
        };
        put!(o, "{{ {pre}");
        match then {
            Then::Exception => put!(o, "{}arm_exception_return(c, {v}); return; }}", mark(SAVE_ASIDE)),
            Then::Return if b.exchange.is_some() => put!(o, "c.pc = {key}; {}arm_exchange(c, sp_, lr_, at_); return; }}", mark(SAVE_ASIDE)),
            Then::Return if b.own_returns.is_empty() => put!(o, "c.pc = {key}; {}return; }}", mark(SAVE_ASIDE)),
            Then::Return => {
                put!(o, "const uint32_t x = {key}; switch ({}) {{ {} }} c.pc = x; return; }}", unmoved("x"), self.cases(b, &b.own_returns));
            }
            Then::Switch { cases, poll } => {
                let poll = match poll {
                    true if self.moves.is_some() => format!("ARM_POLL(c); ARM_STILL(c, {}, x); ", b.index),
                    true if LOCALS.get() => format!("if (ARM_UNLIKELY(--c.budget < 0)) {{ {SAVE_ASIDE}arm_poll(c); {LOAD_ASIDE}}} "),
                    true => "ARM_POLL(c); ".into(),
                    false => String::new(),
                };
                put!(o, "const uint32_t x = {key}; {poll}switch ({}) {{ {} default: {}arm_jump(c, x); {} }} }}", unmoved("x"), self.cases(b, cases), mark(SAVE_ASIDE), self.back(b));
            }
            Then::Goto { to, poll } => put!(o, "{} }}", self.goto(b, *to, *poll)),
            Then::Jump(t) => match t.and_then(|t| self.function(t).zip(Some(t))) {
                Some((f, Target::Own(k) | Target::Program(k) | Target::Unknown(k))) => {
                    put!(o, "const uint32_t x = {key}; {}if (x == {}) {} else arm_jump(c, x); {} }}", mark(SAVE_ASIDE), place(k), self.direct(&f, k), self.back(b));
                }
                None => put!(o, "{{ const uint32_t x = {key}; {}arm_jump(c, x); }} {} }}", mark(SAVE_ASIDE), self.back(b)),
            },
            Then::Call { lr, expect, back, by_hand, fresh, after } => {
                let mut call = match expect.and_then(|t| self.function(t).zip(Some(t))) {
                    _ if *fresh => "arm_interpret(c, x);".to_string(),
                    Some((f, Target::Own(k) | Target::Program(k) | Target::Unknown(k))) => {
                        format!("if (x == {}) {} else arm_call(c, x);", place(k), self.direct(&f, k))
                    }
                    None => "arm_call(c, x);".to_string(),
                };
                if *by_hand {
                    call.push_str(" ARM_LEFT(c);");
                }
                let lr = if *lr { format!("{} = {}; ", reg(14), place(*back)) } else { String::new() };
                put!(o, "const uint32_t x = {key}; {lr}{}ARM_POLL(c); {}{}", mark(SAVE), self.call(b, &call, *back), mark(LOAD));
                match after {
                    After::Next => {}
                    After::Goto(to) => put!(o, " goto L_{to:08X};"),
                    After::Leave(t) => put!(o, " {}", self.leave(b, *t)),
                }
                o.push_str(" }");
            }
        }
    }

    fn act(&self, o: &mut String, b: &Body, s: &Step) {
        let fast = b.blocks;
        let lr_first = |o: &mut String, lr: &Option<u32>| {
            if let Some(v) = lr {
                put!(o, "{} = {}; ", reg(14), place(*v));
            }
        };
        match &s.act {
            Act::Nothing => o.push(';'),
            Act::Set { rd, value } => put!(o, "{} = {};", reg(*rd), hex(*value)),
            Act::Logic { op, rd, a, b, flags } => do_logic(o, *op, *rd, *a, *b, *flags),
            Act::Arith { op, rd, a, b, flags } => do_arith(o, *op, *rd, *a, *b, *flags),
            Act::Mul { rd, m, s, add, flags } => {
                let add = add.map_or(String::new(), |r| format!(" + {}", reg(r)));
                let e = format!("{} * {}{add}", reg(*m), reg(*s));
                if *flags == 0 {
                    put!(o, "{} = {e};", reg(*rd));
                } else {
                    put!(o, "{{ const uint32_t r = {e}; {} = r; ", reg(*rd));
                    o.push_str(if flags & N != 0 { "c.n = r >> 31; " } else { "" });
                    o.push_str(if flags & Z != 0 { "c.z = r == 0; " } else { "" });
                    o.push('}');
                }
            }
            Act::MulLong { signed, add, lo, hi, m, s, flags } => {
                let (m, s, lo, hi) = (reg(*m), reg(*s), reg(*lo), reg(*hi));
                let mut e = if *signed {
                    format!("(uint64_t)((int64_t)(int32_t){m} * (int32_t){s})")
                } else {
                    format!("(uint64_t){m} * {s}")
                };
                if *add {
                    put!(e, " + ((uint64_t){hi} << 32 | {lo})");
                }
                put!(o, "{{ const uint64_t p = {e}; {lo} = (uint32_t)p; {hi} = (uint32_t)(p >> 32); ");
                o.push_str(if flags & N != 0 { "c.n = (uint32_t)(p >> 63); " } else { "" });
                o.push_str(if flags & Z != 0 { "c.z = p == 0; " } else { "" });
                o.push('}');
            }
            Act::MulHalvesLong { lo, hi, m, s } => {
                let (lo, hi) = (reg(*lo), reg(*hi));
                put!(o, "{{ const int64_t p = (int64_t){} * {}; ", half(*m), half(*s));
                put!(o, "const uint64_t s = ((uint64_t){hi} << 32 | {lo}) + (uint64_t)p; ");
                put!(o, "{lo} = (uint32_t)s; {hi} = (uint32_t)(s >> 32); }}");
            }
            Act::MulHalves { rd, m, s, add } => self.add_saturating(o, *rd, format!("({} * {})", half(*m), half(*s)), *add),
            Act::MulWordHalf { rd, m, s, add } => {
                self.add_saturating(o, *rd, format!("(int32_t)(((int64_t)(int32_t){} * {}) >> 16)", reg(*m), half(*s)), *add);
            }
            Act::Saturating { op, rd, m, n } => put!(o, "{} = arm_{}(c, {}, {});", reg(*rd), op.name(), reg(*m), reg(*n)),
            Act::Clz { rd, m } => put!(o, "{} = {m} ? (uint32_t)__builtin_clz({m}) : 32u;", reg(*rd), m = reg(*m)),
            Act::Load { rd, width, at } => {
                let (pre, a, back) = addr(*at);
                let v = match width {
                    Width::Word => format!("ldr32({a})"),
                    Width::Half => format!("ldrh({a})"),
                    Width::Byte => format!("ld8({a})"),
                    Width::SignedHalf => format!("ldrsh({a})"),
                    Width::SignedByte => format!("(uint32_t)(int8_t)ld8({a})"),
                };
                if pre.is_empty() {
                    put!(o, "{} = {v};", reg(*rd));
                } else {
                    put!(o, "{{ {pre}{back}{} = {v}; }}", reg(*rd));
                }
            }
            Act::LoadPair { rd, at } => {
                let (pre, back) = addr_named(*at);
                put!(o, "{{ {pre}{back}{} = ld32(a & ~3u); {} = ld32((a & ~3u) + 4); }}", reg(*rd), reg(rd + 1));
            }
            Act::Store { value, width, at } => {
                let (pre, a, back) = addr(*at);
                let store = match width {
                    Width::Word => format!("st32({} & ~3u, v)", wrapped(a)),
                    Width::Half | Width::SignedHalf => format!("st16({} & ~1u, v)", wrapped(a)),
                    _ => format!("st8({}, v)", wrapped(a)),
                };
                put!(o, "{{ {pre}const uint32_t v = {}; {store}; {back}}}", val(*value));
            }
            Act::StorePair { values, at } => {
                let (pre, back) = addr_named(*at);
                put!(o, "{{ {pre}const uint32_t v0 = {}, v1 = {}; ", val(values[0]), val(values[1]));
                put!(o, "st32(a & ~3u, v0); st32((a & ~3u) + 4, v1); {back}}}");
            }
            Act::Swap { byte: true, rd, m, at } => {
                put!(o, "{{ const uint32_t a = {}, v = ld8(a); st8(a, {}); {} = v; }}", reg(*at), reg(*m), reg(*rd));
            }
            Act::Swap { rd, m, at, .. } => {
                put!(o, "{{ const uint32_t a = {}, v = ldr32(a); st32(a & ~3u, {}); {} = v; }}", reg(*at), reg(*m), reg(*rd));
            }
            Act::LoadBlock { user, block: b } => {
                let (pre, moved) = block(*b);
                put!(o, "{{ {pre}");
                let n = b.list.count_ones();
                if *user {
                    o.push_str(&mark(SAVE));
                }
                if fast && !*user && n > 1 {
                    // (all at once where it can)
                    put!(o, "uint32_t w_[{n}]; ldm(a, w_, {n}); ");
                    for (k, r) in listed(b.list).enumerate() {
                        put!(o, "{} = w_[{k}]; ", reg(r));
                    }
                }
                for (k, r) in listed(b.list).enumerate().filter(|_| !fast || *user || n == 1) {
                    if *user {
                        put!(o, "arm_set_user_reg(c, {r}, ld32({})); ", word(k));
                    } else {
                        put!(o, "{} = ld32({}); ", reg(r), word(k));
                    }
                }
                if *user {
                    o.push_str(&mark(LOAD));
                }
                if b.writeback {
                    put!(o, "{} = {moved}; ", reg(b.base));
                }
                o.push('}');
            }
            Act::StoreBlock { values, block: b } => {
                let (pre, moved) = block(*b);
                put!(o, "{{ {pre}");
                if values.iter().any(|v| matches!(v, Stored::User(_))) {
                    o.push_str(&mark(SAVE_ASIDE));
                }
                let text: Vec<String> = values
                    .iter()
                    .map(|v| match v {
                        Stored::Reg(r) => reg(*r),
                        Stored::User(r) => format!("arm_user_reg(c, {r})"),
                        Stored::Const(v) => place(*v),
                        Stored::Moved => format!("({moved})"),
                    })
                    .collect();
                if fast && text.len() > 1 && !values.iter().any(|v| matches!(v, Stored::User(_))) {
                    put!(o, "const uint32_t w_[{}] = {{{}}}; stm(a, w_, {}); ", text.len(), text.join(", "), text.len());
                } else {
                    for (k, v) in text.iter().enumerate() {
                        put!(o, "st32({}, {v}); ", word(k));
                    }
                }
                if b.writeback {
                    put!(o, "{} = {moved}; ", reg(b.base));
                }
                o.push('}');
            }
            // (the SPSR of a mode that has none is the CPSR)
            Act::ReadPsr { rd, spsr } => put!(o, "{}{} = arm_get_{}(c);", mark(SAVE_ASIDE), reg(*rd), if *spsr { "spsr" } else { "cpsr" }),
            Act::WritePsr { value, spsr, mask } => {
                put!(o, "{}arm_set_{}(c, {}, {mask});", mark(SAVE), if *spsr { "spsr" } else { "cpsr" }, val(*value));
                if !spsr && mask & 1 != 0 {
                    o.push_str(" ARM_POLL(c);"); // it may let interrupts in
                }
                put!(o, " {}", mark(LOAD));
            }
            Act::ReadCp15 { rd, at: [op1, n, m, op2] } => {
                let read = format!("arm_cp15_read(c, {op1}, {n}, {m}, {op2})");
                match rd {
                    Some(rd) => put!(o, "{} = {read};", reg(*rd)),
                    None => put!(o, "{}arm_set_nzcv(c, {read}); {}", mark(SAVE), mark(LOAD)),
                }
            }
            Act::WriteCp15 { value, at: [op1, n, m, op2], still } => {
                put!(o, "{}arm_cp15_write(c, {op1}, {n}, {m}, {op2}, {});", mark(SAVE), val(*value));
                if let Some(a) = still {
                    put!(o, " ARM_STILL(c, {}, {});", b.index, place(*a));
                }
                o.push_str(&mark(LOAD));
            }
            Act::Swi { number, back } => put!(o, "{}arm_swi(c, {number}, {}); {}", mark(SAVE), place(*back), mark(LOAD)),
            Act::Undefined => put!(o, "{}arm_undefined(c, {});", mark(SAVE_ASIDE), place(s.pc | b.thumb as u32)),
            Act::Goto { lr, to, poll } => {
                lr_first(o, lr);
                o.push_str(&self.goto(b, *to, *poll));
            }
            Act::Leave { lr, to } => {
                lr_first(o, lr);
                o.push_str(&self.leave(b, *to));
            }
            Act::Call { to, back, saves } => {
                let call = match (self.function(*to), to) {
                    (Some(f), Target::Own(k) | Target::Program(k) | Target::Unknown(k)) => self.direct(&f, *k),
                    (None, Target::Own(k) | Target::Program(k) | Target::Unknown(k)) => format!("arm_call(c, {});", place(*k)),
                };
                put!(o, "{} = {}; {}ARM_POLL(c); {}", reg(14), place(*back), mark(SAVE), self.call(b, &call, *back));
                o.push_str(if *saves { " arm_context_saved(c);" } else { "" });
                o.push_str(&mark(LOAD));
            }
            Act::Pc { value, interwork, then } => self.pc(o, b, value, *interwork, then),
        }
    }

    /// rd = p, or p + a register with Q set when that overflows.
    fn add_saturating(&self, o: &mut String, rd: u8, p: String, add: Option<u8>) {
        match add {
            None => put!(o, "{} = (uint32_t){p};", reg(rd)),
            Some(n) => {
                put!(o, "{{ const int64_t s = (int64_t){p} + (int32_t){}; if (s != (int32_t)s) c.q = 1; {} = (uint32_t)s; }}", reg(n), reg(rd));
            }
        }
    }

    /// A function's first lines. In moving code, how far it is moved as this call of it begins, kept: the runtime may
    /// find it elsewhere while the call waits for another to return (arm.h, `ArmMoved`).
    fn begin(&self, o: &mut String, key: u32) {
        MOVES.set(self.moves);
        if self.moves.is_some() {
            o.push_str("    const uint32_t M_ = moved; const ArmMoved valid{here_valid, moved, M_};\n    const ArmResumed arm_resumed{moved, M_}; const ArmReturned arm_returned{moved, M_};\n");
        }
        put!(o, "    ARM_ENTER(c, {});\n", place(key));
    }

    /// The whole function.
    pub fn emit(&self, o: &mut String, b: &Body) {
        let key = b.entry | b.thumb as u32;
        put!(o, "void {}(ArmContext& c) {{\n", name(key));
        self.begin(o, key);
        put!(o, "    ARM_GUARD(c, {});\n", b.index);
        if b.exchange.is_some() {
            o.push_str("    const uint32_t sp_ = c.r[13], lr_ = c.r[14]; uint32_t at_ = 0;\n");
        }
        // (a context that is loaded later, or a jump by hand that comes back, goes on in the middle of the function: rare
        // ones, left as they are)
        LOCALS.set(b.regs && self.locals && self.moves.is_none() && b.landings.is_empty() && b.own_returns.is_empty());
        let (mut lines, whole) = (Vec::new(), std::mem::take(o));
        let mut act = String::new();
        for s in &b.steps {
            o.clear();
            if s.label {
                put!(o, "L_{:08X}:\n", s.pc);
            }
            if let Some(live) = s.block {
                put!(o, "    if (ARM_UNLIKELY(g_arm_trial)) {{ ArmContext b_ = c; {}arm_block(b_, here | ({}), {}, {live}); }}\n", mark(LOOK), b.index, place(s.pc | b.thumb as u32));
            }
            if s.check {
                put!(o, "    {}\n", still(b.index, &place(s.pc | b.thumb as u32)));
            }
            act.clear();
            if let Some((_, to, sp)) = b.exchange.and_then(|e| e.kept).filter(|k| k.0 == s.pc) {
                put!(o, "    at_ = {} + {sp};\n", reg(to));
            }
            self.act(&mut act, b, s);
            let transfer = matches!(s.act, Act::Goto { .. } | Act::Leave { .. } | Act::Call { .. } | Act::Pc { .. });
            if s.cond == AL || act == ";" {
                put!(o, "    {act}\n");
            } else if !transfer && act.starts_with('{') {
                put!(o, "    if ({}) {act}\n", COND[s.cond as usize]);
            } else {
                put!(o, "    if ({}) {{ {act} }}\n", COND[s.cond as usize]);
            }
            match s.next {
                Next::Step => {}
                Next::Goto(a) => put!(o, "    goto L_{a:08X};\n"),
                Next::Leave(t) => put!(o, "    {}\n", self.leave(b, t)),
            }
            let on = match &s.act {
                Act::Goto { .. } | Act::Leave { .. } => false,
                Act::Pc { then: Then::Call { after, .. }, .. } => *after == After::Next,
                Act::Pc { .. } => false,
                _ => true,
            };
            lines.push(Line { text: o.clone(), maybe: s.cond != AL, falls: s.next == Next::Step && (on || s.cond != AL) });
        }
        *o = whole;
        let begin = if b.steps[0].pc != b.entry { format!("    goto L_{:08X};\n", b.entry) } else { String::new() };
        if LOCALS.replace(false) {
            let at: Vec<u32> = b.steps.iter().map(|s| s.pc).collect();
            let (head, text) = locals::place(lines, &at, b.entry);
            put!(o, "{head}{begin}{}", text.concat());
        } else {
            put!(o, "{begin}");
            lines.iter().for_each(|l| o.push_str(&l.text));
        }
        o.push('}');
    }

    /// A function left to the interpreter: it runs whatever is there when it is called.
    pub fn interpreted(&self, o: &mut String, key: u32, why: &str) {
        put!(o, "// {}: interpreted ({why})\nvoid {}(ArmContext& c) {{\n", name(key), name(key));
        self.begin(o, key);
        put!(o, "    arm_interpret(c, {});\n}}", place(key));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ir::tests::body;

    fn text(words: &[u32], fold: bool) -> String {
        let mut o = String::new();
        Cpp { program: "p", moves: None, locals: false }.emit(&mut o, &body(words, fold));
        o
    }

    #[test]
    fn a_function_is_guarded_and_returns() {
        let t = text(&[0xE3A0_0001, 0xE12F_FF1E], true);
        assert!(t.starts_with("void f_02000000(ArmContext& c) {\n    ARM_ENTER(c, 0x02000000u);\n    ARM_GUARD(c, 0);\n"), "{t}");
        assert!(t.contains("c.r[0] = 0x1u;") && t.contains("c.pc = arm_iw(c.r[14]); return;"), "{t}");
    }

    #[test]
    fn a_change_of_coroutines_is_told() {
        let t = text(&[0xE8A0_6FF0, 0xE8B1_6FF0, 0xE12F_FF1E], true);
        assert!(t.contains("const uint32_t sp_ = c.r[13], lr_ = c.r[14]; uint32_t at_ = 0;") && t.contains("at_ = c.r[0] + 32;"), "{t}");
        assert!(t.contains("arm_exchange(c, sp_, lr_, at_); return;"), "{t}");
    }

    #[test]
    fn a_check_comes_right_before_the_constant() {
        let t = text(&[0xE582_1000, 0xE59F_0000, 0xE12F_FF1E, 7], true);
        assert!(t.contains("    ARM_STILL(c, 0, 0x02000004u);\n    c.r[0] = 0x7u;"), "{t}");
        let t = text(&[0xE582_1000, 0xE59F_0000, 0xE12F_FF1E, 7], false);
        assert!(!t.contains("ARM_STILL") && t.contains("c.r[0] = ldr32(0x0200000Cu);"), "{t}");
    }

    #[test]
    fn conditions_and_loops() {
        // l: subs r0, r0, #1; bne l; moveq r1, #2; bx lr
        let t = text(&[0xE250_0001, 0x1AFF_FFFD, 0x03A0_1002, 0xE12F_FF1E], true);
        assert!(t.contains("L_02000000:") && t.contains("ARM_LOOP(c, 0, 0x02000000u)") && t.contains("goto L_02000000;"), "{t}");
        assert!(t.contains("if (c.z)"), "{t}");
    }

    #[test]
    fn code_that_moves_says_its_own_addresses_from_where_it_is() {
        let moving = |words: &[u32]| {
            let mut o = String::new();
            Cpp { program: "p", moves: Some(0x0200_0000), locals: false }.emit(&mut o, &body(words, true));
            o
        };
        // l: subs r0, r0, #1; bne l; add r1, pc, #4; mov r2, pc; ldr r3, =; bx lr; the constant is an address like its own
        let w = [0xE250_0001, 0x1AFF_FFFD, 0xE28F_1004, 0xE1A0_200F, 0xE59F_3000, 0xE12F_FF1E, 0x0200_0000];
        let t = moving(&w);
        for want in ["const uint32_t M_ = moved;", "ARM_LOOP(c, 0, (M_ + 0x02000000u))", "c.r[1] = (M_ + 0x02000010u) + 0x4u;", "c.r[2] = (M_ + 0x02000014u);", "c.r[3] = 0x02000000u;"] {
            assert!(t.contains(want), "{want}: {t}");
        }
        assert!(!text(&w, true).contains("(M_ "));
        // add pc, pc, r0, lsl #2 with its cases, and a call out of it and on to its return
        let t = moving(&[0xE350_0001, 0x908F_F100, 0xEA00_0001, 0xEA00_0001, 0xEA00_0001, 0xE12F_FF1E, 0xE12F_FF1E, 0xE12F_FF1E]);
        assert!(t.contains("switch (x - M_) { case 0x02000008u: goto L_02000008;"), "{t}");
        let t = moving(&[0xE92D_4000, 0xEB00_1000, 0xE8BD_8000]);
        assert!(t.contains("c.r[14] = (M_ + 0x02000008u); ARM_POLL(c); arm_call(c, (M_ + 0x0200400Cu)); ARM_RET(c, (M_ + 0x02000008u), 0);"), "{t}");
    }

    #[test]
    fn names() {
        assert_eq!((name(0x0200_0001).as_str(), name(0x0200_0000).as_str()), ("t_02000000", "f_02000000"));
        assert_eq!((hex(0xFFFF), hex(0x10000)), ("0xFFFFu".into(), "0x00010000u".into()));
    }

    /// The text of a function of these words with some of the optimisations off.
    fn without(words: &[u32], names: &str) -> String {
        let mut o = String::new();
        let b = crate::ir::tests::lowered(words, crate::arm::Arch::V5TE, Opts::ALL.without(names).unwrap());
        Cpp { program: "p", moves: None, locals: false }.emit(&mut o, &b);
        o
    }

    #[test]
    fn a_block_moves_at_once_or_word_by_word() {
        // ldmia r1!, {r2, r3}; stmia r1!, {r2, r3}; pop {r4, pc}
        for (w, at_once, by_word) in [
            (0xE8B1_000C, "ldm(a, w_, 2); c.r[2] = w_[0]; c.r[3] = w_[1];", "c.r[2] = ld32(a); c.r[3] = ld32(a + 4);"),
            (0xE8A1_000C, "stm(a, w_, 2);", "st32(a, c.r[2]); st32(a + 4, c.r[3]);"),
            (0xE8BD_8010, "ldm(a, w_, 2); c.r[4] = w_[0]; const uint32_t v = w_[1];", "c.r[4] = ld32(a); const uint32_t v = ld32(a + 4);"),
        ] {
            let (on, off) = (without(&[w, 0xE12F_FF1E], ""), without(&[w, 0xE12F_FF1E], "blocks"));
            assert!(on.contains(at_once) && !on.contains(by_word), "{on}");
            assert!(off.contains(by_word) && !off.contains(at_once), "{off}");
        }
    }

    #[test]
    fn one_word_and_the_user_bank_are_no_block() {
        // ldmia r1, {r2}; stmia r1, {r2}; ldmia r1, {r8, r9}^; stmia r1, {r8, r9}^: the same text on and off
        for w in [0xE891_0004, 0xE881_0004, 0xE8D1_0300, 0xE8C1_0300] {
            let on = without(&[w, 0xE12F_FF1E], "");
            assert_eq!(on, without(&[w, 0xE12F_FF1E], "blocks"));
            assert!(!on.contains("w_"), "{on}");
        }
    }
}
