//! nds-core recompile GAME.nds --out DIR [--jobs N] [--rounds N] [--entries LOG] [--read-literals]
//!     --entries: a log of the game played, whose interpreted places are functions to look for
//!     --read-literals: no constant taken from the program, each is read as it runs (to tell a fault of that apart)
//!     --off fold,flags,calls,blocks|all: optimisations off (to tell which one a fault comes of)
//!     --plain FILE: functions (keys in hex, a line each) built with none of them
//!     --profile FILE: what a run showed (tools/profile.py): places to convert, landings, calls to make direct, hot code
//!     --coverage FILE: how often each instruction form and each kind of IR step occurs
//! nds-core forms                   every instruction form the decoder knows (Thumb: all; ARM: many at random)
//! nds-core recompile NAME=FILE@BASE:9|7[+SEED,...] ... --out DIR      flat programs (addresses in hex)
//!
//! Its layers one by one, for tests:
//! nds-core segments GAME.nds       the code's segments: CPU, overlay, address, size, crc32
//! nds-core census GAME.nds         every word and halfword of them decoded, counted and timed
//! nds-core decode < LIST           lines of "arm|thumb 4|5 PC WORD [NEXT]" (hex), each answered with its fields
use nds_core::arm::{decode_arm, decode_thumb, Arch, Op};
use nds_core::recompile::{self, crc32, Image, Options};
use nds_core::rom::{Cpu, Rom, Segment};
use std::error::Error;
use std::io::{BufRead, BufWriter, Write};

/// NAME=FILE@BASE:CPU[+SEED,...]
fn image(spec: &str) -> Result<Image, Box<dyn Error>> {
    let parts = || {
        let (name, rest) = spec.split_once('=')?;
        let (path, place) = rest.rsplit_once('@')?;
        let (place, seeds) = place.split_once('+').unwrap_or((place, ""));
        let (base, cpu) = place.split_once(':')?;
        Some((name, path, base, cpu, seeds))
    };
    let (name, path, base, cpu, seeds) = parts().ok_or_else(|| format!("{spec}: not NAME=FILE@BASE:CPU"))?;
    let hex = |s: &str| u32::from_str_radix(s, 16);
    let base = hex(base)?;
    let more: Result<Vec<u32>, _> = seeds.split(',').filter(|s| !s.is_empty()).map(hex).collect();
    Ok(Image {
        name: name.into(),
        cpu: if cpu == "7" { Cpu::Arm7 } else { Cpu::Arm9 },
        base,
        data: std::fs::read(path)?,
        seeds: [vec![base], more?].concat(),
    })
}

fn recompile(args: &[String]) -> Result<(), Box<dyn Error>> {
    let (mut opt, mut out, mut what) = (Options::default(), None, Vec::new());
    let mut args = args.iter();
    while let Some(a) = args.next() {
        let mut value = || args.next().ok_or_else(|| format!("{a} needs a value"));
        match a.as_str() {
            "--out" => out = Some(value()?.clone()),
            "--jobs" => opt.jobs = value()?.parse()?,
            "--rounds" => opt.rounds = value()?.parse()?,
            "--entries" => {
                // lines of the runtime's log, or of anything that names a CPU and an address: "ARM9: 021B8428 ..."
                for line in std::fs::read_to_string(value()?)?.lines() {
                    let Some((before, after)) = line.split_once("ARM9: ").or_else(|| line.split_once("ARM7: ")) else { continue };
                    let cpu = if line[before.len()..].starts_with("ARM9") { Cpu::Arm9 } else { Cpu::Arm7 };
                    let after = after.strip_prefix("a jump to ").unwrap_or(after);
                    let Some((key, rest)) = after.split_at_checked(8) else { continue };
                    if let (Ok(key), true) = (u32::from_str_radix(key, 16), rest.contains("interpreted")) {
                        opt.entries.push((cpu, key));
                    }
                }
            }
            "--read-literals" => opt.opts.fold = false,
            "--off" => opt.opts = opt.opts.without(value()?)?,
            "--plain" => {
                // keys (hex, bit 0 for Thumb), one a line: functions built with no optimisation
                let text = std::fs::read_to_string(value()?)?;
                for w in text.split_whitespace() {
                    opt.plain.push(u32::from_str_radix(w, 16)?);
                }
            }
            "--coverage" => opt.coverage = Some(value()?.into()),
            "--profile" => opt.profile = recompile::Profile::read(&std::fs::read_to_string(value()?)?, &mut opt.entries),
            "--per-file" => opt.per_file = value()?.parse()?,
            _ if a.starts_with("--") => return Err(format!("{a}: unknown").into()),
            _ => what.push(a.as_str()),
        }
    }
    let out = std::path::PathBuf::from(out.ok_or("--out DIR is missing")?);
    let mut log = |s: String| println!("{s}");
    match what[..] {
        [path] if !path.contains('@') => recompile::cartridge(&Rom::new(std::fs::read(path)?)?, &out, &opt, &mut log),
        [] => Err("what to recompile?".into()),
        _ => recompile::images(what.into_iter().map(image).collect::<Result<_, _>>()?, &out, &opt, &mut log),
    }
}

fn segments(path: &str) -> Result<Vec<(Cpu, Segment)>, Box<dyn Error>> {
    let rom = Rom::new(std::fs::read(path)?)?;
    let mut out = Vec::new();
    for cpu in [Cpu::Arm9, Cpu::Arm7] {
        out.extend(rom.segments(cpu)?.into_iter().map(|s| (cpu, s)));
        for o in rom.overlays(cpu) {
            out.push((cpu, rom.overlay(o)?));
        }
    }
    Ok(out)
}

fn census(path: &str) -> Result<String, Box<dyn Error>> {
    let segments = segments(path)?;
    let t = std::time::Instant::now();
    let (mut n, mut undefined) = (0u64, 0u64);
    let mut count = |op: Op| {
        n += 1;
        undefined += (op == Op::Undefined) as u64;
    };
    for (cpu, s) in &segments {
        let arch = if *cpu == Cpu::Arm9 { Arch::V5TE } else { Arch::V4T };
        for (pc, w) in (s.base..).step_by(4).zip(s.data.as_chunks::<4>().0) {
            count(decode_arm(u32::from_le_bytes(*w), pc, arch).op);
        }
        let halves: Vec<u16> = s.data.as_chunks::<2>().0.iter().map(|h| u16::from_le_bytes(*h)).collect();
        for (k, &h) in halves.iter().enumerate() {
            count(decode_thumb(h, s.base + 2 * k as u32, halves.get(k + 1).copied(), arch).op);
        }
    }
    Ok(format!("{n} decoded, {undefined} undefined, {:.1} ms", t.elapsed().as_secs_f64() * 1e3))
}

fn run() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|a| a == "recompile") {
        return recompile(&args[1..]);
    }
    let mut out = BufWriter::new(std::io::stdout().lock());
    match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["segments", path] => {
            for (cpu, s) in segments(path)? {
                let cpu = if cpu == Cpu::Arm9 { 9 } else { 7 };
                let id = s.overlay.map_or("-".into(), |o| o.to_string());
                writeln!(out, "{cpu} {id} {:08X} {:X} {:08X}", s.base, s.data.len(), crc32(&s.data))?;
            }
        }
        ["census", path] => writeln!(out, "{}", census(path)?)?,
        ["forms"] => {
            let mut forms = std::collections::BTreeSet::new();
            let mut add = |i: nds_core::arm::Insn| {
                if i.op != Op::Undefined {
                    forms.insert(i.form());
                }
            };
            for arch in [Arch::V4T, Arch::V5TE] {
                for h in 0..=0xFFFFu16 {
                    for next in [0xF800, 0xE800] {
                        add(decode_thumb(h, 0x0200_0000, Some(next), arch));
                    }
                }
                let mut x = 0x2545_F491_4F6C_DD1Du64;
                for k in 0..4_000_000u32 {
                    x ^= x << 13;
                    x ^= x >> 7;
                    x ^= x << 17;
                    let mut w = x as u32;
                    if k % 3 == 0 {
                        w &= 0xF1FF_FFFF; // the crowded corner: bits 27-25 clear
                    }
                    add(decode_arm(w, 0x0200_0000, arch));
                }
            }
            for f in forms {
                writeln!(out, "{f}")?;
            }
        }
        ["decode"] => {
            for line in std::io::stdin().lock().lines() {
                let line = line?;
                let f: Vec<&str> = line.split_whitespace().collect();
                let hex = |i: usize| f.get(i).map(|x| u32::from_str_radix(x, 16)).transpose();
                let arch = if f.get(1) == Some(&"4") { Arch::V4T } else { Arch::V5TE };
                let (pc, w) = (hex(2)?.ok_or("no address")?, hex(3)?.ok_or("no word")?);
                let i = if f[0] == "arm" {
                    decode_arm(w, pc, arch)
                } else {
                    decode_thumb(w as u16, pc, hex(4)?.map(|n| n as u16), arch)
                };
                writeln!(out, "{}", i.fields())?;
            }
        }
        _ => return Err("usage: nds-core recompile GAME.nds --out DIR (or segments|census GAME.nds, decode < LIST)".into()),
    }
    Ok(())
}

fn main() {
    if let Err(e) = run() {
        eprintln!("nds-core: {e}");
        std::process::exit(1);
    }
}
