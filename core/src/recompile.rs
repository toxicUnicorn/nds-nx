//! A cartridge to C++: one module for each program and one for each of its overlays.
//!
//! An overlay is discovered with its program, loaded at its address; its module holds its own functions and
//! calls the program's directly. The program's module holds every function of its own that some run found.
//! What an overlay's code reaches in another overlay is looked for there, again and again until nothing new is
//! found: a call may lead from one overlay to the next, and from there to a third.
//!
//! Code a program copies elsewhere before it runs it (into the ITCM, for speed), to a place it chooses as it runs, gets
//! a module of its own that can be anywhere (`moving`): the runtime finds it by its bytes and tells it where it is.
use crate::arm::{Arch, Insn, Op, Shift, AL};
use crate::cpp::{name as function_name, Cpp, REACH};
use crate::discover::{Function, Program};
use crate::ir::{self, Around};
use crate::memory::{Loaded, Map, Memory, Set};
use crate::rom::{Cpu, Overlay, Rom, Segment};
use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::fmt::Write as _;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

pub struct Options {
    pub jobs: usize,
    /// How many instructions go in a file, about.
    pub per_file: usize,
    /// How many times what overlays reach in each other is looked for.
    pub rounds: usize,
    /// Places the game went to that no analysis found, told by the runtime (bit 0 for Thumb).
    pub entries: Vec<(Cpu, u32)>,
    /// The optimisations, and the functions (keys, bit 0 for Thumb) built with none of them.
    pub opts: ir::Opts,
    pub plain: Vec<u32>,
    /// Each basic block's start tells the runtime its state (arm.h, arm_block): for a build with NDS_CHECKED alone.
    pub trace: bool,
    /// Where to write how often each instruction form and each kind of IR step occurs.
    pub coverage: Option<std::path::PathBuf>,
    pub profile: Profile,
}

/// The version of the contract between the generated code and the runtime (ndskit/runtime/arm.h): raised with
/// every change of arm.h that code made before cannot live with, together with core.cpp's nds_runtime_abi_N.
/// (3: ArmModule says where a thread's context was saved, apart from the landings: `saves`.)
pub const ABI: u32 = 3;

/// What a run of the game showed (tools/profile.py): it only adds to what the analysis finds.
#[derive(Default)]
pub struct Profile {
    /// Returns that went to these places, not where their call expected: a saved context loaded, which comes back
    /// there as a call's return.
    pub landings: Vec<(Cpu, u32)>,
    /// (CPU, return address of a call through a register) -> the function it nearly always went to.
    pub promote: Map<(u32, u32), u32>,
    /// The functions most of the time went in: (CPU, overlay or -1, key).
    pub hot: Set<(u32, i32, u32)>,
    /// Code the interpreter ran that no module held, as it was then: (CPU, address, bytes). Each is built as an
    /// overlay of its own (code a game copies or unpacks at run time), found by its bytes like any overlay.
    pub copies: Vec<(Cpu, u32, Vec<u8>)>,
}

impl Profile {
    /// The first line of a profile of this format; the next says the cartridge's SHA-256 ("rom-sha256 HEX").
    pub const FORMAT: &'static str = "nds-profile 2";

    /// From the lines profile.py writes; the places interpreted go to `entries`. Only a profile of this format
    /// made with this very cartridge (its SHA-256) is taken: one of another version, region or format, or cut
    /// short, says why it is not, and the build goes on without it (a profile only adds to what is found).
    pub fn read(text: &str, rom: &[u8], entries: &mut Vec<(Cpu, u32)>) -> std::result::Result<Profile, String> {
        use sha2::{Digest, Sha256};
        let mut lines = text.lines();
        if lines.next().map(str::trim) != Some(Self::FORMAT) {
            return Err(format!("not a profile of this version (its first line is not \"{}\")", Self::FORMAT));
        }
        let want: String = Sha256::digest(rom).iter().map(|b| format!("{b:02x}")).collect();
        match lines.next().and_then(|l| l.trim().strip_prefix("rom-sha256 ")) {
            Some(h) if h.eq_ignore_ascii_case(&want) => {}
            Some(_) => return Err("made with another cartridge (another version, region or dump)".into()),
            None => return Err("its cartridge is not named (no rom-sha256 line)".into()),
        }
        if text.lines().map(str::trim).rfind(|l| !l.is_empty()) != Some("end") {
            return Err("cut short (no end line)".into());
        }
        let mut found = Vec::new();
        let p = Self::lines(text, &mut found);
        entries.extend(found);
        Ok(p)
    }

    fn lines(text: &str, entries: &mut Vec<(Cpu, u32)>) -> Profile {
        let mut p = Profile::default();
        let (mut samples, mut total, mut calls) = (Vec::new(), 0u64, Map::<(u32, u32), Vec<(u32, u64)>>::default());
        let hex = |s: &str| u32::from_str_radix(s, 16).ok();
        for line in text.lines() {
            let f: Vec<&str> = line.split_whitespace().collect();
            let cpu = |s: &str| if s == "7" { Cpu::Arm7 } else { Cpu::Arm9 };
            let n = f.last().and_then(|n| n.parse::<u64>().ok()).unwrap_or(0);
            match f[..] {
                ["sample", c, ov, key, _] => {
                    if let (Some(k), Ok(o)) = (hex(key), ov.parse::<i32>()) {
                        samples.push((c.parse::<u32>().unwrap_or(9), o, k, n));
                    }
                    total += n;
                }
                ["interp-sample", ..] => total += n,
                ["interp-call" | "interp-target", c @ ("7" | "9"), key, _] => entries.extend(hex(key).map(|k| (cpu(c), k))),
                ["code", c @ ("7" | "9"), base, bytes] => {
                    let data: Option<Vec<u8>> = (bytes.len() % 2 == 0 && bytes.bytes().all(|b| b.is_ascii_hexdigit()))
                        .then(|| (0..bytes.len()).step_by(2).map(|i| u8::from_str_radix(bytes.get(i..i + 2)?, 16).ok()).collect())
                        .flatten();
                    if let (Some(b), Some(d)) = (hex(base), data) {
                        if !d.is_empty() && d.len() <= 0x10000 && b.checked_add(d.len() as u32).is_some() {
                            p.copies.push((cpu(c), b, d));
                        }
                    }
                }
                ["bad-return", c, pc, _, _] => p.landings.extend(hex(pc).map(|k| (cpu(c), k))),
                ["indirect", c, site, key, _] => {
                    if let (Some(s), Some(k)) = (hex(site), hex(key)) {
                        calls.entry((c.parse().unwrap_or(9), s & !1)).or_default().push((k, n));
                    }
                }
                _ => {}
            }
        }
        // a call site whose target is one function 9 times in 10 or more, often enough to matter
        for (site, to) in calls {
            let all: u64 = to.iter().map(|t| t.1).sum();
            if let Some(&(k, n)) = to.iter().max_by_key(|t| t.1) {
                if site.1 != 0 && n >= 64 && n * 10 >= all * 9 {
                    p.promote.insert(site, k);
                }
            }
        }
        // the functions that hold 90% of the time, the most first, 400 at most
        samples.sort_by_key(|s| std::cmp::Reverse(s.3));
        let mut sum = 0;
        for (c, o, k, n) in samples.into_iter().take(400) {
            if sum * 10 >= total * 9 {
                break;
            }
            sum += n;
            p.hot.insert((c, o, k));
        }
        p
    }
}

impl Default for Options {
    fn default() -> Options {
        let jobs = std::thread::available_parallelism().map_or(4, |n| n.get());
        Options { jobs, per_file: 8000, rounds: 12, entries: Vec::new(), opts: ir::Opts::ALL, plain: Vec::new(), trace: false, coverage: None, profile: Profile::default() }
    }
}

/// A program outside a cartridge: bytes at an address, for tests.
pub struct Image {
    pub name: String,
    pub cpu: Cpu,
    pub base: u32,
    pub data: Vec<u8>,
    pub seeds: Vec<u32>,
}

/// The places a log of the game played says were interpreted (lines of the runtime's log, or of anything that
/// names a CPU and an address: "ARM9: 021B8428 ..."), to be looked for as functions.
pub fn entries_from_log(text: &str, entries: &mut Vec<(Cpu, u32)>) {
    for line in text.lines() {
        let Some((before, after)) = line.split_once("ARM9: ").or_else(|| line.split_once("ARM7: ")) else { continue };
        let cpu = if line[before.len()..].starts_with("ARM9") { Cpu::Arm9 } else { Cpu::Arm7 };
        let after = after.strip_prefix("a jump to ").unwrap_or(after);
        let Some((key, rest)) = after.split_at_checked(8) else { continue };
        if let (Ok(key), true) = (u32::from_str_radix(key, 16), rest.contains("interpreted")) {
            entries.push((cpu, key));
        }
    }
}

pub fn crc32(parts: &[u8]) -> u32 {
    const TABLE: [u32; 256] = {
        let mut t = [0u32; 256];
        let mut i = 0;
        while i < 256 {
            let mut c = i as u32;
            let mut k = 0;
            while k < 8 {
                c = c >> 1 ^ if c & 1 != 0 { 0xEDB8_8320 } else { 0 };
                k += 1;
            }
            t[i] = c;
            i += 1;
        }
        t
    };
    !parts.iter().fold(!0u32, |c, &b| c >> 8 ^ TABLE[((c ^ b as u32) & 0xFF) as usize])
}

/// f of each job, by `jobs` threads, in the jobs' order.
fn parallel<J: Sync, T: Send>(jobs: usize, list: &[J], f: impl Fn(&J) -> T + Sync) -> Vec<T> {
    let next = AtomicUsize::new(0);
    let done: Vec<Mutex<Option<T>>> = list.iter().map(|_| Mutex::new(None)).collect();
    std::thread::scope(|s| {
        for _ in 0..jobs.clamp(1, list.len().max(1)) {
            s.spawn(|| loop {
                let i = next.fetch_add(1, Ordering::Relaxed);
                let Some(job) = list.get(i) else { break };
                *done[i].lock().unwrap() = Some(f(job));
            });
        }
    });
    done.into_iter().map(|d| d.into_inner().unwrap().expect("a job was left")).collect()
}

/// What a module is made from: a run's functions within it, and what they need of the rest.
struct Module {
    name: String,
    cpu: Cpu,
    /// The overlay's id and its segment.
    overlay: Option<(u32, Arc<Loaded>)>,
    segs: Vec<Arc<Loaded>>,
    /// The program as the cartridge loads it, when it decompresses itself.
    stored: Option<(u32, Vec<u8>)>,
    mem: Memory,
    funcs: Vec<Arc<Function>>,
    index: Map<u32, usize>,
    switches: Map<u32, Vec<u32>>,
    landings: Map<u32, Vec<u32>>,
    saves: Set<u32>,
    returns_twice: Set<u32>,
    volatile: Set<u32>,
    opts: ir::Opts,
    trace: bool,
    plain: Set<u32>,
    promote: Map<u32, u32>,
    hot: Set<u32>,
    start: Option<u32>,
    /// Its code may be anywhere in memory: what it is built at is only where it was looked at.
    moves: bool,
    /// For an overlay: its program's functions.
    program: Option<Arc<(String, Set<u32>)>>,
}

fn arch(cpu: Cpu) -> Arch {
    if cpu == Cpu::Arm9 { Arch::V5TE } else { Arch::V4T }
}

fn number(cpu: Cpu) -> u32 {
    if cpu == Cpu::Arm9 { 9 } else { 7 }
}

impl Module {
    /// Of a finished run, the functions in `within` (all, when None).
    fn new(name: String, cpu: Cpu, segs: Vec<Arc<Loaded>>, run: Program, within: Option<Arc<Loaded>>) -> Module {
        let inside = |a: u32| within.as_ref().is_none_or(|s| s.holds(a));
        let mut funcs: Vec<Arc<Function>> = run.functions().iter().filter(|f| inside(f.entry)).cloned().collect();
        funcs.sort_by_key(|f| f.key());
        Module {
            index: funcs.iter().enumerate().map(|(i, f)| (f.key(), i)).collect(),
            volatile: run.volatile_literals(),
            opts: ir::Opts::ALL,
            trace: false,
            plain: Set::default(),
            promote: Map::default(),
            hot: Set::default(),
            start: if within.is_none() { run.start() } else { None },
            overlay: within.map(|s| (s.seg.overlay.unwrap_or(0), s)),
            mem: run.mem,
            switches: run.switches,
            landings: run.landings,
            saves: run.saves,
            returns_twice: run.returns_twice,
            name,
            cpu,
            segs,
            stored: None,
            funcs,
            moves: false,
            program: None,
        }
    }

    fn ns(&self) -> String {
        format!("p_{}", self.name.to_lowercase())
    }

    /// The functions by address, a file ended once it has about `per_file` instructions.
    /// The functions by address, a file ended once it has about `per_file` instructions; the hot ones of a profile
    /// first, in files of their own (`_hot_`), which the build compiles harder.
    fn files(&self, per_file: usize) -> Vec<(String, Vec<Arc<Function>>)> {
        let mut out = Vec::new();
        for hot in [true, false] {
            let (mut file, mut count, mut n) = (Vec::new(), 0, 0);
            let funcs: Vec<&Arc<Function>> = self.funcs.iter().filter(|f| self.hot.contains(&f.key()) == hot).collect();
            for (i, f) in funcs.iter().enumerate() {
                count += f.code.len();
                file.push(Arc::clone(f));
                if count >= per_file || i + 1 == funcs.len() {
                    let name = format!("{}_{}{:03}.cpp", self.ns(), if hot { "hot_" } else { "" }, n);
                    out.push((name, std::mem::take(&mut file)));
                    (count, n) = (0, n + 1);
                }
            }
        }
        out
    }

    /// A file of functions, and those left to the interpreter with why.
    /// What its functions' translation asks of the module.
    fn around(&self, opts: ir::Opts) -> Around<'_> {
        Around {
            mem: &self.mem,
            switches: &self.switches,
            landings: &self.landings,
            returns_twice: &self.returns_twice,
            volatile: &self.volatile,
            opts,
            trace: self.trace, // (of code that moves too: the runtime has to know that it runs)
            promote: &self.promote,
            start: self.start,
            own: &self.index,
            program: self.program.as_ref().map(|p| &p.1),
        }
    }

    fn opts(&self, f: &Function) -> ir::Opts {
        if self.plain.contains(&f.key()) { ir::Opts::NONE } else { self.opts }
    }

    fn source(&self, funcs: &[Arc<Function>]) -> (String, Vec<(u32, &'static str)>) {
        let moves = self.overlay.as_ref().filter(|_| self.moves).map(|o| o.1.seg.base);
        let cpp = Cpp { program: self.program.as_ref().map_or("", |p| &p.0), moves, locals: self.cpu == Cpu::Arm9 };
        let (ns, mut left) = (self.ns(), Vec::new());
        let mut o = format!("#include \"{ns}_funcs.h\"\n\nnamespace {ns} {{\nusing namespace nds{};\n\n", number(self.cpu));
        for (k, f) in funcs.iter().enumerate() {
            if k > 0 {
                o.push_str("\n\n");
            }
            let body = if ir::is_not_code(&self.mem, f) {
                Err(ir::Unsupported("not code as it lies: deciphered as the program runs, it seems"))
            } else {
                ir::lower(&self.around(self.opts(f)), f)
            };
            match body {
                Ok(b) => cpp.emit(&mut o, &b),
                Err(why) => {
                    cpp.interpreted(&mut o, f.key(), why.0);
                    left.push((f.key(), why.0));
                }
            }
        }
        let _ = write!(o, "\n\n}}  // namespace {ns}\n");
        (o, left)
    }

    /// Its instruction forms and the kinds of its IR steps, counted into `into`.
    fn coverage(&self, into: &mut BTreeMap<String, u64>) {
        for f in &self.funcs {
            for i in f.code.iter().filter_map(|&a| self.mem.insn(a, f.thumb)) {
                *into.entry(format!("form {}", i.form())).or_default() += 1;
            }
            match ir::lower(&self.around(self.opts(f)), f) {
                Ok(b) => b.steps.iter().for_each(|s| *into.entry(format!("ir {}", s.kind())).or_default() += 1),
                Err(why) => *into.entry(format!("interpreted {}", why.0)).or_default() += 1,
            }
        }
    }

    /// The bytes a function is built from: its instructions and the constants folded into them.
    fn ranges(&self, f: &Function) -> Vec<(u32, u32)> {
        let mut parts = Vec::with_capacity(f.code.len());
        for &a in &f.code {
            let Some(i) = self.mem.insn(a, f.thumb) else { continue };
            parts.push((a, a + i.size as u32));
            if let Some((at, n)) = ir::foldable(&i, &self.volatile).filter(|_| self.opts(f).fold) {
                parts.push((at, at + n));
            }
        }
        parts.sort_unstable();
        let mut out: Vec<(u32, u32)> = Vec::new();
        for (lo, hi) in parts {
            let Some(s) = self.mem.seg(lo) else { continue };
            // on into the next segment where an instruction runs into it (a Thumb BL's second half), as it was read
            let mut end = s.end();
            while end < hi as u64 {
                let Some(n) = self.mem.seg(end as u32) else { break };
                end = n.end();
            }
            let hi = end.min(hi as u64) as u32;
            match out.last_mut() {
                Some(last) if lo <= last.1 => last.1 = last.1.max(hi),
                _ => out.push((lo, hi)),
            }
        }
        out
    }

    fn header(&self) -> String {
        let ns = self.ns();
        let mut o = String::from("#pragma once\n#include \"arm.h\"\n");
        if let Some(p) = &self.program {
            let _ = writeln!(o, "#include \"{}_funcs.h\"", p.0);
        }
        let _ = writeln!(o, "\nnamespace {ns} {{");
        for f in &self.funcs {
            let _ = writeln!(o, "void {}(ArmContext& c);", function_name(f.key()));
        }
        // (arm.h: what `ARM_GUARD` and the like tell the runtime this module by)
        let here = self.overlay.as_ref().map_or(0, |o| o.0 + 1) << 20;
        if self.moves {
            o.push_str("extern uint32_t moved;\nextern uint8_t valid[];\nstatic const uint8_t* const here_valid = valid;\n");
        }
        let _ = write!(o, "extern const ArmModule module;\nextern uint8_t valid[];\nenum : uint32_t {{ here = 0x{here:08X}u }};\n}}  // namespace {ns}\n");
        o
    }

    fn table(&self) -> String {
        let ns = self.ns();
        // (what says where moving code is, the runtime writes)
        let kept = if self.moves { "static" } else { "static const" };
        let mut o = format!("#include \"{ns}_funcs.h\"\n\nnamespace {ns} {{\n\n{kept} ArmSegment segs[] = {{\n");
        let mut segments = 0;
        let mut segment = |o: &mut String, base: u32, data: &[u8], kind: u32| {
            let _ = writeln!(o, "    {{0x{base:08X}u, 0x{:X}u, 0x{:08X}u, {kind}}},", data.len(), crc32(data));
            segments += 1;
        };
        match &self.overlay {
            Some((_, s)) => segment(&mut o, s.seg.base, &s.seg.data, 2),
            None => self.segs.iter().for_each(|s| segment(&mut o, s.seg.base, &s.seg.data, 0)),
        }
        if let Some((base, data)) = &self.stored {
            segment(&mut o, *base, data, 3);
        }
        let _ = write!(o, "}};\n\n{kept} ArmFuncEntry funcs[] = {{\n");
        for f in &self.funcs {
            let _ = writeln!(o, "    {{0x{:08X}u, {}}},", f.key(), function_name(f.key()));
        }
        o.push_str("};\n\n");
        let mut land = BTreeSet::new();
        for f in &self.funcs {
            land.extend(self.landings.get(&f.entry).into_iter().flatten().map(|r| r | f.thumb as u32));
        }
        let saves: Vec<u32> = land.iter().copied().filter(|t| self.saves.contains(&(t & !1))).collect();
        let list = |v: Vec<String>| v.join(", ");
        if !land.is_empty() {
            let land = list(land.iter().map(|t| format!("0x{t:08X}u")).collect());
            let _ = write!(o, "{kept} uint32_t landings[] = {{{land}}};\n\n");
        }
        if !saves.is_empty() {
            let saves = list(saves.iter().map(|t| format!("0x{t:08X}u")).collect());
            let _ = write!(o, "static const uint32_t saves[] = {{{saves}}};\n\n");
        }
        let (mut ranges, mut first, mut crcs) = (String::new(), vec![0], String::new());
        let mut bytes = Vec::new();
        for f in &self.funcs {
            bytes.clear();
            let r = self.ranges(f);
            for &(lo, hi) in &r {
                let _ = writeln!(ranges, "    {{0x{lo:08X}u, 0x{:X}u}},", hi - lo);
                self.mem.slice(lo, hi, &mut bytes);
            }
            first.push(first.last().unwrap() + r.len());
            let _ = writeln!(crcs, "    0x{:08X}u,", crc32(&bytes));
        }
        let first = list(first.iter().map(|n| n.to_string()).collect());
        let _ = write!(o, "{kept} ArmRange ranges[] = {{\n{ranges}    {{0, 0}}}};\n\n");
        let _ = write!(o, "static const uint32_t first[] = {{{first}}};\n\n");
        let _ = write!(o, "static const uint32_t crcs[] = {{\n{crcs}    0}};\n\n");
        let _ = write!(o, "uint8_t valid[{}];\n\n", self.funcs.len().max(1));
        if self.moves {
            o.push_str("uint32_t moved;\n\n");
        }
        let _ = writeln!(
            o,
            "extern const ArmModule module = {{\"{}\", {}, segs, {segments}, funcs, {}, {}, {}, {}, ranges, first, crcs, valid, {}, {}, {}}};",
            self.name,
            number(self.cpu),
            self.funcs.len(),
            if land.is_empty() { "nullptr" } else { "landings" },
            land.len(),
            self.overlay.as_ref().map_or(-1, |o| o.0 as i64),
            if self.moves { "&moved" } else { "nullptr" },
            if saves.is_empty() { "nullptr" } else { "saves" },
            saves.len(),
        );
        if self.trace && !self.moves {
            o.push_str(&self.blocks());
        }
        let _ = write!(o, "\n}}  // namespace {ns}\n");
        o
    }

    /// Where each function's basic blocks begin, for the interpreter to tell its state there too.
    fn blocks(&self) -> String {
        let (mut at, mut first) = (String::new(), vec![0]);
        for f in &self.funcs {
            let body = if ir::is_not_code(&self.mem, f) { None } else { ir::lower(&self.around(self.opts(f)), f).ok() };
            let starts: Vec<u32> = body.iter().flat_map(|b| &b.steps).filter(|s| s.block.is_some()).map(|s| s.pc | f.thumb as u32).collect();
            starts.iter().for_each(|a| { let _ = writeln!(at, "    0x{a:08X}u,"); });
            first.push(first.last().unwrap() + starts.len());
        }
        let first = first.iter().map(|n| n.to_string()).collect::<Vec<_>>().join(", ");
        format!("\nstatic const uint32_t block_at[] = {{\n{at}    0}};\nstatic const uint32_t block_first[] = {{{first}}};\nstatic const ArmBlocks blocks_{{&module, block_at, block_first, nullptr}};\n")
    }
}

/// A function hands its own next instructions to a routine that deciphers them (mov r0, #6; add r0, pc, r0, lsl
/// #1; bl X; pop {r0-r9}; b on: Bowser's Inside Story's checks of the card): not to be known beforehand.
fn deciphers_itself(code: &[u8]) -> bool {
    let w: Vec<u32> = code.as_chunks::<4>().0.iter().map(|b| u32::from_le_bytes(*b)).collect();
    w.windows(4).any(|w| w[0] == 0xE08F_0080 && w[1] >> 24 == 0xEB && w[2] >> 16 == 0xE8BD && w[3] >> 24 == 0xEA)
}

/// Places in an overlay that others reach, and whether it is surely this overlay that is meant: code goes there, and no
/// other overlay has the address.
type Reached = BTreeMap<(u32, bool), bool>;

/// An overlay's run: its module (without the program's functions yet), what it reaches outside its memory, whether
/// by a call or a jump (or a pointer in data alone), and the program's functions it found.
struct Run {
    module: Module,
    outside: Vec<((u32, bool), bool)>,
    program: Vec<u32>,
}

/// One CPU's program and its overlays.
struct Whole<'a> {
    rom: &'a Rom,
    cpu: Cpu,
    segs: Vec<Arc<Loaded>>,
    seeds: Vec<u32>,
    overlays: Vec<(&'a Overlay, Arc<Loaded>)>,
    /// Places in the overlays' areas the game is known to go to.
    known: Vec<(u32, bool)>,
    /// Places a profile saw run in its copied code (as the bytes were then): entries of their copy's module.
    proven: Vec<u32>,
}

impl Whole<'_> {
    fn name(&self) -> String {
        format!("ARM{}", number(self.cpu))
    }

    /// Whether one overlay alone has this address, of all: those left out for deciphering themselves, and a profile's.
    fn only_one(&self, a: u32) -> bool {
        let holds = |o: &&Overlay| o.ram <= a && a - o.ram < o.ram_size;
        let copied = self.overlays.iter().map(|o| o.0).filter(|o| o.id >= FIRST_COPY);
        self.rom.overlays(self.cpu).iter().filter(|o| o.id < FIRST_COPY).chain(copied).filter(holds).count() == 1
    }

    fn overlay_run(&self, o: &Overlay, seg: &Arc<Loaded>, foreign: &Reached, base: &Program) -> Run {
        let mut segs = self.segs.clone();
        segs.push(seg.clone());
        let hides = self.segs.iter().any(|s| (seg.seg.base as u64) < s.end() && (s.seg.base as u64) < seg.end());
        let mut seeds = self.seeds.clone();
        if o.id >= FIRST_COPY {
            seeds.extend(self.proven.iter().filter(|&&k| seg.holds(k)));
        }
        let mem = Memory::new(&segs, arch(self.cpu));
        // its static initialisers
        let sinit = (o.sinit_start..o.sinit_end).step_by(4).filter_map(|a| mem.u32(a));
        seeds.extend(sinit.filter(|&v| v != 0 && mem.inside(v & !1, 2)));
        // when it hides some of the program, nothing of the program's run holds
        let mut p = Program::new(&segs, arch(self.cpu), &seeds, (!hides).then_some(base));
        p.foreign.extend(foreign.keys());
        p.called.extend(foreign.iter().filter(|x| *x.1).map(|x| x.0));
        let (lo, hi) = (o.ram, o.ram.wrapping_add(o.ram_size));
        let areas = self.rom.overlays(self.cpu).iter().map(|p| (p.ram, p.ram.wrapping_add(p.ram_size)));
        p.areas = areas.filter(|&(a, b)| b <= lo || a >= hi).collect();
        let p = p.run();
        let inside = |a: u32| seg.holds(a);
        let mut outside = Reached::new();
        let mut program = Vec::new();
        let mut code: Set<u32> = Set::default();
        for f in p.functions() {
            code.extend(&f.code);
            // (a function of the program's that this overlay alone led to: no other run may have seen where it goes)
            if inside(f.entry) || !base.has(f.entry) {
                for &to in f.calls.iter().chain(&f.tails).filter(|t| !p.mem.inside(t.0, 1)) {
                    *outside.entry(to).or_insert(false) |= !f.conflict; // (one that ran into data may be no code itself)
                }
            }
            if !inside(f.entry) {
                program.push(f.key());
            }
        }
        // pointers in its data and literal pools (a vtable of a class whose methods another overlay holds)
        for (a, v) in (seg.seg.base as u64..seg.end().saturating_sub(3)).step_by(4).filter_map(|a| Some((a as u32, p.mem.u32(a as u32)?))) {
            if !code.contains(&a) && v != 0 && (v & 1 != 0 || v & 3 == 0) && !p.mem.inside(v & !1, 1) {
                outside.entry((v & !1, v & 1 != 0)).or_insert(false);
            }
        }
        let name = format!("{}_OV{}", self.name(), o.id);
        Run { module: Module::new(name, self.cpu, segs, p, Some(seg.clone())), outside: outside.into_iter().collect(), program }
    }

    fn modules(&self, opt: &Options, log: &mut dyn FnMut(String)) -> Vec<Module> {
        let t = Instant::now();
        let base = Program::new(&self.segs, arch(self.cpu), &self.seeds, None).run();
        log(format!("{}: {} functions discovered without overlays  {:.1} s", self.name(), base.functions().len(), t.elapsed().as_secs_f64()));
        let mut runs: BTreeMap<usize, Run> = BTreeMap::new();
        let mut reached: Vec<Reached> = vec![self.known.iter().map(|&at| (at, false)).collect(); self.overlays.len()];
        let mut todo: Vec<usize> = (0..self.overlays.len()).collect();
        for round in 0..=opt.rounds {
            let list: Vec<(usize, Reached)> = todo.iter().map(|&i| (i, reached[i].clone())).collect();
            let done = parallel(opt.jobs, &list, |(i, foreign)| {
                let t = Instant::now();
                let (o, seg) = &self.overlays[*i];
                (self.overlay_run(o, seg, foreign, &base), t.elapsed().as_secs_f64())
            });
            for (&(i, _), (run, secs)) in list.iter().zip(done) {
                let what = if round == 0 { "with the program".into() } else { format!("again, with {} places other overlays reach", reached[i].len()) };
                log(format!("overlay {}: {} functions discovered {what}  {secs:.1} s", self.overlays[i].0.id, run.module.funcs.len()));
                runs.insert(i, run);
            }
            // what these reach in the others: those that learn of a new place go again
            todo.clear();
            for (i, _) in &list {
                for &(to, by_code) in &runs[i].outside {
                    let there: Vec<usize> = (0..self.overlays.len()).filter(|&k| self.overlays[k].1.holds(to.0)).collect();
                    for &k in there.iter().filter(|&k| k != i) {
                        let sure = by_code && self.only_one(to.0);
                        let was = reached[k].get(&to).copied();
                        if was.is_none_or(|was| sure && !was) {
                            reached[k].insert(to, sure);
                            if !todo.contains(&k) {
                                todo.push(k);
                            }
                        }
                    }
                }
            }
            todo.sort_unstable();
            if todo.is_empty() {
                break;
            }
            if round == opt.rounds {
                let n: usize = todo.iter().map(|&k| reached[k].len()).sum();
                log(format!("{}: not all looked for: {} overlays with {n} places others reach, after {} rounds", self.name(), todo.len(), round + 1));
                break;
            }
        }
        let mut seeds: BTreeSet<u32> = runs.values().flat_map(|r| r.program.iter().copied()).collect();
        let found: Set<u32> = seeds.iter().copied().collect();
        seeds.extend(&self.seeds);
        let mut main = if self.overlays.is_empty() {
            Module::new(self.name(), self.cpu, self.segs.clone(), base, None)
        } else {
            let seeds: Vec<u32> = seeds.into_iter().collect();
            let start = base.start();
            let whole = Program::new(&self.segs, arch(self.cpu), &seeds, Some(&base)).run();
            Module { start, ..Module::new(self.name(), self.cpu, self.segs.clone(), whole, None) }
        };
        let code = self.rom.program(self.cpu);
        main.stored = code.compressed().then(|| (code.ram, code.data.clone()));
        let program = Arc::new((main.ns(), found));
        let mut out = vec![main];
        for r in runs.into_values().filter(|r| !r.module.funcs.is_empty()) {
            out.push(Module { program: Some(program.clone()), ..r.module });
        }
        out
    }
}

/// The overlay number of a profile's first copied code, and how many of a CPU are taken (the runtime tells a
/// module by its overlay number + 1 in 11 bits).
const FIRST_COPY: u32 = 1024;
const COPIES: usize = 64;

fn programs(rom: &Rom, opt: &Options, log: &mut dyn FnMut(String)) -> Result<Vec<Module>> {
    let mut out = Vec::new();
    for cpu in [Cpu::Arm9, Cpu::Arm7] {
        let mut copied: Vec<(Overlay, Vec<u8>)> = Vec::new();
        let segs = rom.segments(cpu)?.into_iter().map(Loaded::new).collect();
        let mut overlays = Vec::new();
        for o in rom.overlays(cpu) {
            let s = rom.overlay(o)?;
            if deciphers_itself(&s.data) {
                log(format!("overlay {}: deciphers its own code, left to the interpreter", o.id));
            } else {
                overlays.push((o, Loaded::new(s)));
            }
        }
        // code a profile saw run that no module held: overlays of their own, numbered after the cartridge's
        if rom.overlays(cpu).iter().all(|o| o.id < FIRST_COPY) {
            for (k, (_, base, data)) in opt.profile.copies.iter().filter(|c| c.0 == cpu).enumerate().take(COPIES) {
                copied.push((Overlay::copied(FIRST_COPY + k as u32, *base, data.len() as u32), data.clone()));
            }
        }
        let known = opt.entries.iter().filter(|e| e.0 == cpu).map(|e| e.1);
        let mut whole = Whole { rom, cpu, segs, seeds: vec![rom.program(cpu).entry], overlays, known: Vec::new(), proven: Vec::new() };
        for (o, data) in &copied {
            whole.overlays.push((o, Loaded::new(Segment { base: o.ram, data: data.clone(), overlay: Some(o.id) })));
        }
        for key in known {
            if !copied.is_empty() && copied.iter().any(|(o, _)| o.ram <= key && key < o.ram.wrapping_add(o.ram_size)) {
                whole.proven.push(key);
            }
            // an overlay's place is only tried: another overlay may have been there
            if whole.overlays.iter().any(|(_, s)| s.holds(key)) {
                whole.known.push((key & !1, key & 1 != 0));
            } else if whole.segs.iter().any(|s| s.holds(key)) {
                whole.seeds.push(key);
            }
        }
        let found = whole.modules(opt, log);
        // (numbered after a profile's; its own, where they were seen to run, are looked for first)
        let first = FIRST_COPY + COPIES as u32;
        let free = rom.overlays(cpu).iter().all(|o| o.id < FIRST_COPY);
        let copied = if free { moving(&found, cpu, first, log) } else { Vec::new() };
        for m in &copied {
            let bytes = m.overlay.as_ref().map_or(0, |o| o.1.seg.data.len());
            log(format!("{}: {bytes} bytes the program copies to run them elsewhere: {} functions", m.name, m.funcs.len()));
        }
        out.extend(found);
        out.extend(copied);
    }
    Ok(out)
}

/// What r0-r3 hold at each call of a function, where the instructions right before it say so alone.
fn call_arguments(m: &Module, f: &Function) -> Vec<[Option<u32>; 4]> {
    let mut out = Vec::new();
    let mut r: [Option<u32>; 16] = [None; 16];
    let mut next = f.entry;
    for &a in &f.code {
        let Some(i) = m.mem.insn(a, f.thumb) else { break };
        if a != next {
            r = [None; 16];
        }
        next = a + i.size as u32;
        if i.is_call() {
            out.push([r[0], r[1], r[2], r[3]]);
            [0, 1, 2, 3, 12, 14].iter().for_each(|&k| r[k] = None);
            continue;
        }
        let v = value(m, &i, &r).filter(|_| i.cond == AL);
        let writes = !i.op.is_store() && !i.op.is_compare() && i.op != Op::Stm;
        for k in [i.rd, i.rd2].into_iter().flatten().filter(|_| writes) {
            r[k as usize] = None;
        }
        if i.op == Op::Ldm {
            (0..16).filter(|k| i.reglist >> k & 1 != 0).for_each(|k| r[k] = None);
        }
        if let Some(n) = i.rn.filter(|_| i.writeback) {
            r[n as usize] = None;
        }
        if let (Some(d), Some(v)) = (i.rd, v) {
            r[d as usize] = Some(v);
        }
    }
    out
}

/// The constant an instruction puts in its register: a literal, an immediate, or simple sums and shifts of them (as
/// compilers put numbers together).
fn value(m: &Module, i: &Insn, r: &[Option<u32>; 16]) -> Option<u32> {
    if i.op == Op::Ldr {
        return i.target.filter(|_| i.literal_size().is_some()).and_then(|t| m.mem.u32(t));
    }
    let of = |k: Option<u8>| if k == Some(15) { None } else { r[k? as usize] };
    let b = match (i.imm, i.rs) {
        (Some(v), _) => v,
        (None, None) => match i.shift {
            Shift::None => of(i.rm)?,
            Shift::Lsl if i.shift_imm < 32 => of(i.rm)? << i.shift_imm,
            _ => return None,
        },
        _ => return None,
    };
    match i.op {
        Op::Mov => Some(b),
        Op::Mvn => Some(!b),
        Op::Add if i.rn == Some(15) => i.target,
        Op::Add => Some(of(i.rn)?.wrapping_add(b)),
        Op::Sub if i.rn != Some(15) => Some(of(i.rn)?.wrapping_sub(b)),
        _ => None,
    }
}

/// The code a program copies elsewhere to run it there, each as a module that can be anywhere. A call is taken for a
/// copy by its arguments, as the SDK's copies and C's have them: source, destination, size; destination, source, size;
/// or a DMA channel first; the source an address of the program's own (or the overlay's), the size a number, and what lies
/// there code from its first instruction on. Where it goes is mostly not to be known: a game puts it where the ITCM has
/// room as it runs. Nothing is risked by a wrong guess: a function of these runs only where its very bytes are found.
fn moving(modules: &[Module], cpu: Cpu, first: u32, log: &mut dyn FnMut(String)) -> Vec<Module> {
    const SIZES: std::ops::RangeInclusive<u32> = 0x80..=0x10000;
    let mut seen: BTreeSet<Vec<u8>> = BTreeSet::new();
    let mut out: Vec<Module> = Vec::new();
    let mut left = 0;
    for m in modules {
        for args in m.funcs.iter().flat_map(|f| call_arguments(m, f)) {
            let channel = args[0].is_some_and(|n| n < 4);
            for (from, size) in [(0, 2), (1, 2), (1, 3)].into_iter().filter_map(|(s, n)| Some((args[s]?, args[n]?)).filter(|_| n == 2 || channel)) {
                if from % 4 != 0 || size % 4 != 0 || !SIZES.contains(&size) || !m.mem.inside(from, size) {
                    continue;
                }
                let mut data = Vec::with_capacity(size as usize);
                m.mem.slice(from, from + size, &mut data);
                if !seen.insert(data.clone()) {
                    continue;
                }
                let id = first + out.len() as u32;
                match movable(data, cpu, id) {
                    Some(_) if out.len() == COPIES => left += 1,
                    found => out.extend(found),
                }
            }
        }
    }
    if left > 0 {
        log(format!("ARM{}: {left} more blocks of code are copied: left to the interpreter, more than {COPIES}", number(cpu)));
    }
    out
}

/// Bytes as moving code, when they are code: what is reached from the first one is, all of it.
fn movable(data: Vec<u8>, cpu: Cpu, id: u32) -> Option<Module> {
    // looked at far from every address of the DS's; and no number in it lies near there, to be taken for one of its own
    let words: Vec<u32> = data.as_chunks::<4>().0.iter().map(|b| u32::from_le_bytes(*b)).collect();
    let near = |at: u32| words.iter().any(|w| w.wrapping_sub(at - REACH) < 2 * REACH + 0x2_0000);
    let at = [0x4000_0000, 0x5000_0000, 0x6000_0000, 0x7000_0000, 0x9000_0000u32].into_iter().find(|&at| !near(at))?;
    let seg = Loaded::new(Segment { base: at, data, overlay: Some(id) });
    let segs = vec![seg.clone()];
    // ARM code, or Thumb when it begins as a compiler's function does (nearly anything reads as Thumb): push {..., lr}
    let thumb = words.first().is_some_and(|w| w >> 8 & 0xFF == 0xB5);
    let key = at | thumb as u32;
    let run = Program::new(&segs, arch(cpu), &[key], None).run();
    let mut m = Module::new(format!("ARM{}_OV{id}", number(cpu)), cpu, segs, run, Some(seg));
    // (one that saves a context, for another place to load: such a call waits at an address that is known, not at one
    // that moves)
    if !m.landings.is_empty() || !m.returns_twice.is_empty() {
        return None;
    }
    let start = m.funcs.iter().find(|f| f.key() == key)?;
    let instructions: usize = m.funcs.iter().filter(|f| !f.conflict).map(|f| f.code.len()).sum();
    let plain = |f: &Function| !f.conflict && !ir::is_not_code(&m.mem, f) && ir::lower(&m.around(m.opts), f).is_ok();
    if !plain(start) || instructions < 16 {
        return None;
    }
    m.moves = true;
    Some(m)
}

/// Written only when it changes: a build after a small change compiles only what that touched.
fn write(path: &Path, text: &str) -> Result<()> {
    if std::fs::read(path).is_ok_and(|old| old == text.as_bytes()) {
        return Ok(());
    }
    std::fs::write(path, text).map_err(|e| format!("{}: {e}", path.display()).into())
}

fn emit(mut modules: Vec<Module>, out: &Path, opt: &Options, log: &mut dyn FnMut(String)) -> Result<()> {
    let t = Instant::now();
    std::fs::create_dir_all(out)?;
    for m in modules.iter_mut() {
        m.opts = opt.opts;
        m.trace = opt.trace;
        m.plain = opt.plain.iter().copied().collect();
        let (cpu, ov) = (number(m.cpu), m.overlay.as_ref().map_or(-1, |o| o.0 as i32));
        m.hot = opt.profile.hot.iter().filter(|h| h.0 == cpu && h.1 == ov).map(|h| h.2).collect();
        m.promote = opt.profile.promote.iter().filter(|(s, _)| s.0 == cpu).map(|(s, &k)| (s.1, k)).collect();
        // a profile's returns to a place no call expected: the return address of a call there, which a loaded
        // context comes back to
        for &(_, at) in opt.profile.landings.iter().filter(|l| l.0 == m.cpu) {
            let call = |f: &Function| [4, 2].into_iter().find(|&n| {
                f.has(at.wrapping_sub(n)) && m.mem.insn(at.wrapping_sub(n), f.thumb).is_some_and(|i| i.is_call() && i.size as u32 == n)
            });
            let found = m.funcs.iter().find(|f| call(f).is_some()).map(|f| f.entry);
            if let Some(e) = found {
                let l = m.landings.entry(e).or_default();
                if !l.contains(&(at & !1)) {
                    l.push(at & !1);
                    l.sort_unstable();
                }
            }
        }
    }
    let modules = &modules;
    let mut files: Vec<(usize, String, Vec<Arc<Function>>)> = Vec::new();
    for (i, m) in modules.iter().enumerate() {
        files.extend(m.files(opt.per_file).into_iter().map(|(name, funcs)| (i, name, funcs)));
        files.push((i, format!("{}_funcs.h", m.ns()), Vec::new()));
        files.push((i, format!("{}_table.cpp", m.ns()), Vec::new()));
    }
    log(format!("generating {} files", files.len()));
    let done = parallel(opt.jobs, &files, |(i, name, funcs)| {
        let m = &modules[*i];
        let (text, left) = match name.rsplit('_').next() {
            Some("funcs.h") => (m.header(), Vec::new()),
            Some("table.cpp") => (m.table(), Vec::new()),
            _ => m.source(funcs),
        };
        write(&out.join(name), &text).map(|_| left).map_err(|e| e.to_string())
    });
    let mut report = String::new();
    for ((i, _, _), left) in files.iter().zip(done) {
        for (key, why) in left? {
            let _ = writeln!(report, "{}: {key:08X} left to the interpreter ({why})", modules[*i].name);
        }
    }
    let mut all = String::new();
    for m in modules {
        let _ = writeln!(all, "#include \"{}_funcs.h\"", m.ns());
    }
    all.push_str("\nextern const ArmModule* const g_arm_modules[] = {\n");
    for m in modules {
        let _ = writeln!(all, "    &{}::module,", m.ns());
    }
    let _ = write!(all, "}};\nextern const int g_arm_nmodules = {};\n", modules.len());
    // the runtime contract (arm.h) this code was made for: a runtime of another does not define the symbol, and the
    // link fails there, by name, instead of a game that runs wrongly (core.cpp, arm_abi)
    let _ = write!(all, "extern const int nds_runtime_abi_{ABI};\nextern const int* const g_arm_abi = &nds_runtime_abi_{ABI};\n");
    write(&out.join("modules.cpp"), &all)?;
    // what another version left there, or another dump
    let ours: BTreeSet<&str> = files.iter().map(|f| f.1.as_str()).collect();
    for e in std::fs::read_dir(out)?.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        if name.starts_with("p_") && (name.ends_with(".cpp") || name.ends_with(".h")) && !ours.contains(name.as_str()) {
            // (one that stays would be compiled with the rest)
            std::fs::remove_file(e.path())?;
        }
    }
    if let Some(path) = &opt.coverage {
        let mut all = BTreeMap::new();
        modules.iter().for_each(|m| m.coverage(&mut all));
        write(path, &all.iter().map(|(k, n)| format!("{n} {k}\n")).collect::<String>())?;
    }
    let functions: usize = modules.iter().map(|m| m.funcs.len()).sum();
    let instructions: usize = modules.iter().flat_map(|m| &m.funcs).map(|f| f.code.len()).sum();
    let total = format!("total: {} modules, {functions} functions, {instructions} instructions, {} files, {:.1} s", modules.len(), files.len() + 1, t.elapsed().as_secs_f64());
    write(&out.join("report.txt"), &format!("{total}\n{report}"))?;
    log(total);
    Ok(())
}

/// The cartridge's code, into `out`.
pub fn cartridge(rom: &Rom, out: &Path, opt: &Options, log: &mut dyn FnMut(String)) -> Result<()> {
    emit(programs(rom, opt, log)?, out, opt, log)
}

/// Programs that are no cartridge's, into `out`.
pub fn images(list: Vec<Image>, out: &Path, opt: &Options, log: &mut dyn FnMut(String)) -> Result<()> {
    let one = |i: Image| {
        let segs = vec![Loaded::new(Segment { base: i.base, data: i.data, overlay: None })];
        let run = Program::new(&segs, arch(i.cpu), &i.seeds, None).run();
        Module::new(i.name, i.cpu, segs, run, None)
    };
    emit(list.into_iter().map(one).collect(), out, opt, log)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::prop::{Input, Property, Rng, Tried};
    use crate::rom::Segment;

    fn module(words: &[u32], fold: bool) -> Module {
        let data = words.iter().flat_map(|w| w.to_le_bytes()).collect();
        let segs = vec![Loaded::new(Segment { base: 0x0200_0000, data, overlay: None })];
        let run = Program::new(&segs, Arch::V5TE, &[0x0200_0000], None).run();
        let mut m = Module::new("ARM9".into(), Cpu::Arm9, segs, run, None);
        m.opts.fold = fold;
        m
    }

    fn ranges(words: &[u32], fold: bool) -> Vec<(u32, u32)> {
        let m = module(words, fold);
        m.ranges(&m.funcs[0]).into_iter().map(|(a, b)| (a & 0xFFF, b & 0xFFF)).collect()
    }

    #[test]
    fn crc32_is_the_usual_one() {
        assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
        assert_eq!(crc32(b""), 0);
    }

    #[test]
    fn ranges_are_the_code_and_the_constants_taken() {
        // ldr r0, [pc, #4]; bx lr; (not its own); 7
        let far = [0xE59F_0004, 0xE12F_FF1E, 0xE1A0_0000, 7];
        assert_eq!(ranges(&far, true), [(0, 8), (12, 16)]);
        assert_eq!(ranges(&far, false), [(0, 8)]);
        assert_eq!(ranges(&[0xE59F_0000, 0xE12F_FF1E, 7], true), [(0, 12)]);
        assert_eq!(ranges(&[0xE59F_0000, 0xE12F_FF1E, 7, 8], true), [(0, 12)], "the constant, not what is after it");
        // read across a word: no constant, so not among them
        assert_eq!(ranges(&[0xE59F_0001, 0xE12F_FF1E, 7, 8], true), [(0, 8)]);
        // an ldrd's: read as it runs
        assert_eq!(ranges(&[0xE1CF_00D0, 0xE12F_FF1E, 7, 8], true), [(0, 8)]);
    }

    #[test]
    fn an_instruction_across_two_segments_is_in_both() {
        // Thumb: push {lr}; bl +0; pop {pc}, the bl's halves in two segments that touch; and in one with nothing after it
        let half = |at: u32, h: &[u16]| Loaded::new(Segment { base: at, data: h.iter().flat_map(|h| h.to_le_bytes()).collect(), overlay: None });
        let segs = vec![half(0x0200_0000, &[0xB500, 0xF000]), half(0x0200_0004, &[0xF800, 0xBD00])];
        let run = Program::new(&segs, Arch::V5TE, &[0x0200_0001], None).run();
        let m = Module::new("ARM9".into(), Cpu::Arm9, segs, run, None);
        assert_eq!(m.ranges(&m.funcs[0]), [(0x0200_0000, 0x0200_0008)]);
    }

    /// The entries found in each overlay (its number, and the address) of a cartridge with this program at 02000000 and
    /// these overlays.
    fn found_in_overlays(program: &[u32], overlays: &[(u32, &[u32])]) -> Vec<(i32, u32)> {
        let bytes = |w: &[u32]| w.iter().flat_map(|w| w.to_le_bytes()).collect::<Vec<u8>>();
        let mut d = vec![0u8; 0x4000];
        let mut put = |at: usize, w: &[u32]| d[at..at + 4 * w.len()].copy_from_slice(&bytes(w));
        put(0x20, &[0x4000, 0x0200_0000, 0x0200_0000, 4 * program.len() as u32]);
        put(0x30, &[0x4000, 0x0380_0000, 0x0380_0000, 0]);
        put(0x48, &[0x200, 8 * overlays.len() as u32, 0x400, 32 * overlays.len() as u32]);
        let mut at = 0x5000;
        for (k, (ram, words)) in overlays.iter().enumerate() {
            let size = 4 * words.len() as u32;
            put(0x400 + 32 * k, &[k as u32, *ram, size, 0, 0, 0, k as u32, 0]);
            put(0x200 + 8 * k, &[at, at + size]);
            at += size;
        }
        d.extend(bytes(program));
        d.resize(0x5000, 0);
        overlays.iter().for_each(|o| d.extend(bytes(o.1)));
        let modules = programs(&Rom::new(d).unwrap(), &Options::default(), &mut |_| {}).unwrap();
        let mut out = Vec::new();
        for m in &modules {
            let Some(o) = &m.overlay else { continue };
            out.extend(m.funcs.iter().map(|f| (o.0 as i32, f.entry)));
        }
        out.sort();
        out
    }

    #[test]
    fn a_call_into_another_overlay_is_looked_for_there() {
        let go = |op: u32, at: u32, to: u32| op | to.wrapping_sub(at + 8) >> 2 & 0xFF_FFFF;
        let (bl, b) = (0xEB00_0000, 0xEA00_0000);
        const PUSH: u32 = 0xE92D_4000;
        const POP: u32 = 0xE8BD_8000;
        let (first, second) = (0x0210_0000, 0x0220_0000);
        // the second overlay: two numbers, then mov r0, #1; bx lr: nothing there says that a function begins
        let leaf: &[u32] = &[0x1234_5678, 0x0234_5678, 0xE3A0_0001, 0xE12F_FF1E];
        // the program: push {lr}; bl first; pop {pc}; then mov r1, #1; b leaf, which the first overlay alone calls
        let program = [PUSH, go(bl, 0x0200_0004, first), POP, 0xE3A0_1001, go(b, 0x0200_0010, second + 8)];
        let calls = |to: u32| [PUSH, go(bl, first + 4, to), POP];
        let through = calls(0x0200_000C);
        assert_eq!(found_in_overlays(&program, &[(first, &through), (second, leaf)]), [(0, first), (1, second + 8)], "through the program");
        let straight = calls(second + 8);
        assert_eq!(found_in_overlays(&program[..3], &[(first, &straight), (second, leaf)]), [(0, first), (1, second + 8)], "straight");
        // another overlay at that address: which one is meant is not known, and neither looks like a function
        assert_eq!(found_in_overlays(&program[..3], &[(first, &straight), (second, leaf), (second, leaf)]), [(0, first)], "two of them");
        // where one looks like a function, it is one
        let sure: &[u32] = &[0x1234_5678, 0x0234_5678, PUSH, POP];
        assert_eq!(found_in_overlays(&program[..3], &[(first, &straight), (second, leaf), (second, sure)]), [(0, first), (2, second + 8)]);
        // ... or one that deciphers itself, and so is not looked into
        let secret: &[u32] = &[0x1234_5678, 0x0234_5678, 0xE08F_0080, 0xEB00_0000, 0xE8BD_0001, 0xEA00_0000];
        assert!(deciphers_itself(&secret.iter().flat_map(|w| w.to_le_bytes()).collect::<Vec<u8>>()));
        assert_eq!(found_in_overlays(&program[..3], &[(first, &straight), (second, leaf), (second, secret)]), [(0, first)], "one kept secret");
        // called by what runs into no code: it may be data itself
        let broken = [PUSH, go(bl, first + 4, second + 8), 0xE7FF_FFFF];
        assert_eq!(found_in_overlays(&program[..3], &[(first, &broken), (second, leaf)]).iter().filter(|x| x.0 == 1).count(), 0, "a conflict");
        // a number in data alone that could be its address
        let pointer = [PUSH, POP, second + 8];
        assert_eq!(found_in_overlays(&program[..3], &[(first, &pointer), (second, leaf)]), [(0, first)], "a pointer in data");
    }

    /// push {lr}; bl A; bl B; pop {pc} at 0, A (mov r0, #1; bx lr) at 0x10, B (mov r0, #2; bx lr) at 0x18.
    const THREE: [u32; 8] = [0xE52D_E004, 0xEB00_0001, 0xEB00_0002, 0xE49D_F004, 0xE3A0_0001, 0xE12F_FF1E, 0xE3A0_0002, 0xE12F_FF1E];

    #[test]
    fn a_file_ends_once_it_has_its_instructions() {
        let mut m = module(&THREE, true);
        let files = |m: &Module, n: usize| -> Vec<(String, Vec<u32>)> {
            m.files(n).into_iter().map(|(name, f)| (name, f.iter().map(|f| f.entry & 0xFF).collect())).collect()
        };
        let named = |n: u32, f: &[u32]| (format!("p_arm9_{n:03}.cpp"), f.to_vec());
        // (4, 2 and 2 instructions)
        assert_eq!(files(&m, 1), [named(0, &[0]), named(1, &[0x10]), named(2, &[0x18])]);
        assert_eq!(files(&m, 4), [named(0, &[0]), named(1, &[0x10, 0x18])]);
        assert_eq!(files(&m, 5), [named(0, &[0, 0x10]), named(1, &[0x18])]);
        assert_eq!(files(&m, 6), [named(0, &[0, 0x10]), named(1, &[0x18])]);
        assert_eq!(files(&m, 8), [named(0, &[0, 0x10, 0x18])]);
        // the hot ones first, in files of their own
        m.hot.insert(0x0200_0010);
        assert_eq!(files(&m, 100), [("p_arm9_hot_000.cpp".into(), vec![0x10]), named(0, &[0, 0x18])]);
    }

    /// What `images` writes for THREE with these options: the names, and the text of each.
    fn written(out: &Path, opt: &Options) -> BTreeMap<String, String> {
        written_of(&THREE, out, opt)
    }

    fn written_of(words: &[u32], out: &Path, opt: &Options) -> BTreeMap<String, String> {
        let data = words.iter().flat_map(|w| w.to_le_bytes()).collect();
        let image = Image { name: "ARM9".into(), cpu: Cpu::Arm9, base: 0x0200_0000, data, seeds: vec![0x0200_0000] };
        images(vec![image], out, opt, &mut |_| {}).unwrap();
        let read = |e: std::fs::DirEntry| (e.file_name().into_string().unwrap(), std::fs::read_to_string(e.path()).unwrap());
        let mut all: BTreeMap<_, _> = std::fs::read_dir(out).unwrap().flatten().map(read).collect();
        all.remove("report.txt"); // (it tells the time it took)
        all
    }

    #[test]
    fn what_a_build_leaves_in_its_folder() {
        let out = std::env::temp_dir().join(format!("nds-core-written-{}", std::process::id()));
        std::fs::create_dir_all(&out).unwrap();
        // of another dump, or of a file with more functions: gone, as it would be compiled with the rest; the others stay
        for name in ["p_arm9_007.cpp", "p_old_funcs.h", "p_notes.txt", "mine.cpp", "mine.h"] {
            std::fs::write(out.join(name), "old").unwrap();
        }
        let plain = written(&out, &Options::default());
        let names: Vec<&str> = plain.keys().map(|k| k.as_str()).collect();
        assert_eq!(names, ["mine.cpp", "mine.h", "modules.cpp", "p_arm9_000.cpp", "p_arm9_funcs.h", "p_arm9_table.cpp", "p_notes.txt"]);
        assert!(plain["modules.cpp"].contains("g_arm_nmodules = 1;") && plain["modules.cpp"].contains("&p_arm9::module,"));
        let with = |change: &dyn Fn(&mut Options)| {
            let mut opt = Options::default();
            change(&mut opt);
            written(&out, &opt)
        };
        // a profile's hot function: only of its CPU and its overlay (-1: the program)
        let hot = |k: (u32, i32, u32)| with(&|o| { o.profile.hot.insert(k); });
        assert!(hot((9, -1, 0x0200_0010)).contains_key("p_arm9_hot_000.cpp"));
        assert_eq!(hot((7, -1, 0x0200_0010)), plain);
        assert_eq!(hot((9, 0, 0x0200_0010)), plain);
        // a place a context was loaded back to: the return address of a call there, and no other place
        let landing = |cpu, at| with(&|o| o.profile.landings.push((cpu, at)));
        assert_ne!(landing(Cpu::Arm9, 0x0200_0008), plain);
        assert_ne!(landing(Cpu::Arm9, 0x0200_000C), landing(Cpu::Arm9, 0x0200_0008));
        assert_eq!(landing(Cpu::Arm7, 0x0200_0008), plain);
        assert_eq!(landing(Cpu::Arm9, 0x0200_0004), plain, "after the push: no call's");
        assert_eq!(landing(Cpu::Arm9, 0x0200_000A), plain, "within an instruction");
        // that address itself is written, and once, however often the profile says it
        let one = landing(Cpu::Arm9, 0x0200_0008);
        assert!(one["p_arm9_table.cpp"].contains("landings[] = {0x02000008u};"), "{}", one["p_arm9_table.cpp"]);
        assert_eq!(with(&|o| o.profile.landings.extend([(Cpu::Arm9, 0x0200_0008); 3])), one);
        // a function built with none of the optimisations
        assert_ne!(with(&|o| o.plain.push(0x0200_0000)), plain);
        assert_eq!(with(&|o| o.plain.push(0x0200_0100)), plain);
        std::fs::remove_dir_all(&out).unwrap();
    }

    #[test]
    fn a_call_made_direct_is_of_the_profiles_own_cpu() {
        // push {lr}; bl 10; blx r1; pop {pc}; 10: mov r0, #1; bx lr
        let words = [0xE52D_E004, 0xEB00_0001, 0xE12F_FF31, 0xE49D_F004, 0xE3A0_0001, 0xE12F_FF1E];
        let out = std::env::temp_dir().join(format!("nds-core-direct-{}", std::process::id()));
        std::fs::create_dir_all(&out).unwrap();
        let with = |cpu: Option<u32>| {
            let mut opt = Options::default();
            opt.profile.promote.extend(cpu.map(|c| ((c, 0x0200_000C), 0x0200_0010)));
            written_of(&words, &out, &opt)
        };
        assert_eq!(with(Some(7)), with(None));
        assert_ne!(with(Some(9)), with(None));
        std::fs::remove_dir_all(&out).unwrap();
    }

    #[test]
    fn a_program_and_its_overlay_know_of_each_other() {
        // 0: add r0, r0, #1; bx lr. The program's start, 8: push {lr}; bl the overlay; ldr r1, =; blx r1: to the ITCM;
        // pop {pc}. The overlay: push {lr}; bl 0; pop {pc}. In the ITCM: mov r0, #1; bx lr
        let bl = |at: u32, to: u32| 0xEB00_0000 | to.wrapping_sub(at + 8) >> 2 & 0xFF_FFFF;
        let (base, over, itcm) = (0x0200_0000, 0x0210_0000, 0x01FF_8000);
        let mut d = crate::rom::tests::with_overlay();
        let mut put = |at: usize, words: &[u32]| words.iter().enumerate().for_each(|(k, w)| d[at + 4 * k..at + 4 * k + 4].copy_from_slice(&w.to_le_bytes()));
        put(0x24, &[base + 8]);
        put(0x4000, &[0xE280_0001, 0xE12F_FF1E, 0xE52D_E004, bl(base + 0xC, over), 0xE59F_1004, 0xE12F_FF31, 0xE49D_F004, itcm]);
        put(0x4044, &[0xE3A0_0001, 0xE12F_FF1E]);
        put(0x4108, &[12]);
        put(0x4144, &[0x418C]);
        put(0x4180, &[0xE52D_E004, bl(over + 4, base), 0xE49D_F004]);
        let modules = programs(&Rom::new(d).unwrap(), &Options::default(), &mut |_| {}).unwrap();
        let text = |ns: &str| modules.iter().find(|m| m.ns() == ns).map(|m| m.source(&m.funcs).0).unwrap();
        // the start's call to a block it has only just copied there goes by what lies there, though the overlay made a
        // function below the start known
        assert_eq!(text("p_arm9").matches("arm_interpret(c, ").count(), 1, "{}", text("p_arm9"));
        // the overlay calls the program's function by its name
        assert!(text("p_arm9_ov5").contains(&format!("p_arm9::{}(", function_name(base))), "{}", text("p_arm9_ov5"));
    }

    #[test]
    fn results_come_in_the_jobs_order() {
        let list: Vec<usize> = (0..200).collect();
        assert_eq!(parallel(8, &list, |&i| i * 2), (0..200).map(|i| i * 2).collect::<Vec<_>>());
        assert_eq!(parallel(8, &[] as &[usize], |&i| i), [0usize; 0]);
    }

    #[test]
    fn crc32_is_the_bit_by_bit_one() {
        // the CRC of IEEE 802.3 as it is defined: the bits of each byte lowest first, divided by 0x04C11DB7, begun with
        // ones, the rest turned over and round (the table's one works on it reversed)
        let slow = |b: &[u8]| {
            let mut c = !0u32;
            for bit in b.iter().flat_map(|&x| (0..8).map(move |k| (x >> k & 1) as u32)) {
                c = c << 1 ^ if c >> 31 ^ bit != 0 { 0x04C1_1DB7 } else { 0 };
            }
            !c.reverse_bits()
        };
        // rows: the bytes
        let make = |rng: &mut Rng| vec![(0..rng.below(200)).map(|_| rng.below(256)).collect()];
        let holds = |i: &Input| {
            let b: Vec<u8> = i.concat().iter().map(|&x| x as u8).collect();
            if crc32(&b) == slow(&b) { Ok(Tried::Right) } else { Err(format!("{:08X}, not {:08X}", crc32(&b), slow(&b))) }
        };
        Property { name: "crc32_is_the_bit_by_bit_one", cases: 500, tries: 3000, make: &make, holds: &holds }.check();
    }

    #[test]
    fn parallel_does_each_job_once_in_its_place() {
        use std::sync::atomic::AtomicU32;
        // rows: [threads, jobs]
        let make = |rng: &mut Rng| {
            let n = rng.pick(&[0, 1, 2, 3, 7, 8, 9, 60]);
            vec![vec![rng.pick(&[0, 1, 2, 3, 8, 64, n + 1]), n]]
        };
        let holds = |i: &Input| {
            let Some(&[threads, n]) = i.first().map(|r| &r[..]) else { return Ok(Tried::Dropped) };
            if threads > 64 || n > 1000 || i.len() > 1 {
                return Ok(Tried::Dropped);
            }
            let list: Vec<usize> = (0..n as usize).collect();
            let times: Vec<AtomicU32> = list.iter().map(|_| AtomicU32::new(0)).collect();
            let ended = AtomicU32::new(0);
            let got = parallel(threads as usize, &list, |&j| {
                // (where two threads are at work, the first job ends after another one: the order they end in is not theirs)
                while j == 0 && threads > 1 && n > 1 && ended.load(Ordering::SeqCst) == 0 {
                    std::thread::yield_now();
                }
                times[j].fetch_add(1, Ordering::SeqCst);
                ended.fetch_add(1, Ordering::SeqCst);
                j * 3 + 1
            });
            if got != list.iter().map(|j| j * 3 + 1).collect::<Vec<_>>() {
                return Err(format!("{n} jobs, {threads} threads: the answers are not in the jobs' order"));
            }
            if times.iter().any(|t| t.load(Ordering::SeqCst) != 1) { Err("a job not done once".into()) } else { Ok(Tried::Right) }
        };
        Property { name: "parallel_does_each_job_once_in_its_place", cases: 200, tries: 200, make: &make, holds: &holds }.check();
    }
}

#[cfg(test)]
mod profile_tests {
    use super::*;

    fn sha(b: &[u8]) -> String {
        use sha2::{Digest, Sha256};
        Sha256::digest(b).iter().map(|x| format!("{x:02x}")).collect()
    }

    #[test]
    fn a_profile_is_taken_only_for_its_own_cartridge() {
        let rom = b"a cartridge";
        let body = "interp-call 9 02001000 3\nend\n";
        let good = format!("nds-profile 2\nrom-sha256 {}\nframes 60\n{body}", sha(rom));
        let mut e = Vec::new();
        assert!(Profile::read(&good, rom, &mut e).is_ok());
        assert_eq!(e, vec![(Cpu::Arm9, 0x02001000)]);
        let mut e = Vec::new();
        assert!(Profile::read(&good, b"another cartridge", &mut e).is_err());
        assert!(Profile::read(body, rom, &mut e).is_err(), "an old one, without its first lines");
        assert!(Profile::read(&good.replace("end\n", ""), rom, &mut e).is_err(), "cut short");
        assert!(Profile::read(&good.replace("end\n", "friend\n"), rom, &mut e).is_err(), "a last line that only ends so");
        assert!(Profile::read(&good.replace('\n', "\r\n"), rom, &mut e).is_ok(), "written on Windows");
        e.clear();
        assert!(Profile::read(&format!("nds-profile 2\nframes 60\n{body}"), rom, &mut e).is_err());
        assert!(e.is_empty(), "nothing of a profile left out is used");
    }

    #[test]
    fn a_profile_says_where_the_time_went() {
        let read = |t: &str| Profile::lines(t, &mut Vec::new());
        // the most first, until they hold 90% of it all, the interpreter's part of that included
        let hot = |t: &str| { let mut v: Vec<u32> = read(t).hot.into_iter().map(|h| h.2).collect(); v.sort(); v };
        assert_eq!(hot("sample 9 -1 10 5\nsample 9 -1 20 45\nsample 9 -1 30 50\n"), [0x20, 0x30]);
        assert_eq!(hot("sample 9 -1 10 11\nsample 9 -1 20 44\nsample 9 -1 30 45\n"), [0x10, 0x20, 0x30]);
        assert_eq!(hot("sample 9 -1 10 5\nsample 9 -1 20 45\nsample 9 -1 30 50\ninterp-sample 9 1 900\n"), [0x10, 0x20, 0x30]);
        assert_eq!(read("sample 7 3 10 5\n").hot.into_iter().collect::<Vec<_>>(), [(7, 3, 0x10)]);
        // a call nearly always to one function: 64 times at least, 9 of 10 at least
        let one = |n: u32, others: u32| read(&format!("indirect 9 2000101 2000200 {n}\nindirect 9 2000101 2000300 {others}\n")).promote.get(&(9, 0x0200_0100)).copied();
        assert_eq!((one(64, 7), one(64, 8), one(63, 0)), (Some(0x0200_0200), None, None));
        assert_eq!(read("bad-return 7 37F8004 0 1\n").landings, [(Cpu::Arm7, 0x037F_8004)]);
    }

    #[test]
    fn code_a_profile_saw_is_read_as_bytes() {
        let mut e = Vec::new();
        let p = Profile::lines("code 9 01FF9A00 1EFF2FE1\ncode 7 037F8000 1EF\ncode 9 02000000 ZZ\ncode 9 02000000 +1\ncode 5 02000000 00\n", &mut e);
        assert_eq!(p.copies, vec![(Cpu::Arm9, 0x01FF9A00, vec![0x1E, 0xFF, 0x2F, 0xE1])], "odd or not hex: left out");
    }
}
