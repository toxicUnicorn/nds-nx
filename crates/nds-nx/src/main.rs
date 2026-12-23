//! nds-nx: the program a player runs. Alone (or with a .nds: that dump chosen) it opens its window; with a
//! command it does that and says how it goes:
//!
//!   nds-nx rominfo GAME.nds                    the code, the title and the maker, a line each
//!   nds-nx icon GAME.nds OUT.jpg               the Homebrew Menu's icon of it
//!   nds-nx pack ELF OUT.nro TITLE [--icon X.jpg] [/romfs/path=FILE ...]
//!   nds-nx build GAME.nds [NAME] [--title T] [--icon X.jpg] [--opt=-O2] [--no-rom] [--jobs N] [--log FILE]
//!                [--profile FILE] [--plain FILE] [--conservative] [--out DIR] [--work DIR]
//!                                             → games/NAME/NAME.nro (as tools/build.py's help says)
//!   nds-nx toolchain [DIR] [--only gcc|libs] [--console] [--wait-on-error]
//!                                             the Switch's compiler and libraries, fetched (--console: in a
//!                                             console of its own when started without one, as the installer does)
//!   nds-nx send GAME.nro --card DIR | --ftp HOST[:PORT] | --usb    to the console's sdmc:/switch/
//!   nds-nx send --check --ftp HOST[:PORT] | --usb                  whether the console answers
//!   nds-nx report DIR [OUT.zip]               a game's folder from the card (sdmc:/switch/nds-nx/<code>/) as a report
//!                                             to send with a problem: its logs and input (not its saves), the
//!                                             build's manifest and map, a crash's places named
// a window of its own on Windows, no console; a command run from one writes to it (attach_console)
#![cfg_attr(all(windows, feature = "gui"), windows_subsystem = "windows")]

#[cfg(feature = "gui")]
mod gui;
#[cfg(feature = "gui")]
mod lang;

use nds_build::{build, icon, nro, report, rominfo, send, toolchain};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

fn run(args: &[String]) -> Result<(), String> {
    let e = |x: std::io::Error| x.to_string();
    match args.first().map(String::as_str) {
        Some("report") if args.len() == 2 || args.len() == 3 => {
            let dir = Path::new(&args[1]);
            let name = dir.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| "game".into());
            let out = args.get(2).map(std::path::PathBuf::from).unwrap_or_else(|| format!("nds-nx-report-{name}.zip").into());
            let held = report::report(dir, &out)?;
            println!("{}: {}", out.display(), held.join(", "));
        }
        Some("rominfo") if args.len() == 2 => {
            let r = rominfo::read(Path::new(&args[1])).map_err(|x| format!("{}: {x}", args[1]))?;
            println!("{}\n{}\n{}", r.code, r.title, r.maker);
        }
        Some("icon") if args.len() == 3 => {
            let r = rominfo::read(Path::new(&args[1])).map_err(e)?;
            let art = r.icon.ok_or("the cartridge has no icon")?;
            std::fs::write(&args[2], icon::jpeg(icon::SIZE, icon::SIZE, &icon::picture(&art), 92)).map_err(e)?;
        }
        Some("pack") if args.len() >= 4 => {
            let mut files = BTreeMap::new();
            let mut pic = None;
            let mut i = 4;
            while i < args.len() {
                if args[i] == "--icon" {
                    pic = Some(PathBuf::from(args.get(i + 1).ok_or("--icon FILE")?));
                    i += 2;
                    continue;
                }
                let (k, v) = args[i].split_once('=').ok_or("/romfs/path=FILE")?;
                files.insert(k.to_string(), nro::Source::File(v.into()));
                i += 1;
            }
            nro::write(Path::new(&args[1]), Path::new(&args[2]), &args[3], "nds-nx", env!("CARGO_PKG_VERSION"), pic.as_deref(), &files).map_err(e)?;
        }
        Some("build") if args.len() >= 2 => {
            let root = build::root().ok_or("the runtime's sources are not found: NDS_NX_ROOT=the folder that has them")?;
            let mut r = build::Request::new(args[1].clone().into(), &root);
            let mut i = 2;
            while i < args.len() {
                let a = args[i].as_str();
                let mut value = || { i += 1; args.get(i).cloned().ok_or(format!("{a} needs a value")) };
                match a {
                    "--title" => r.title = Some(value()?),
                    "--icon" => r.icon = Some(value()?.into()),
                    "--no-rom" => r.no_rom = true,
                    "--conservative" => r.conservative = true,
                    "--jobs" => r.jobs = value()?.parse().map_err(|_| "--jobs N")?,
                    "--log" => r.log = Some(value()?.into()),
                    "--profile" => r.profile = Some(value()?.into()),
                    "--plain" => r.plain = Some(value()?.into()),
                    "--out" => r.out = value()?.into(),
                    "--work" => r.work = value()?.into(),
                    _ if a.starts_with("--opt=") => {
                        let o = &a[6..];
                        if !["-O0", "-O1", "-O2", "-O3"].contains(&o) {
                            return Err(format!("{a}: -O0 to -O3"));
                        }
                        r.opt = o.into();
                    }
                    _ if a.starts_with("--") => return Err(format!("{a}: unknown")),
                    _ if r.name.is_none() => r.name = Some(a.into()),
                    _ => return Err(format!("{a}: one name only")),
                }
                i += 1;
            }
            let say = |l: &str| { use std::io::Write; let mut o = std::io::stdout().lock(); let _ = writeln!(o, "{l}"); let _ = o.flush(); };
            build::build(&r, &say)?;
        }
        Some("toolchain") => {
            let (mut dest, mut only, mut wait) = (None, None, false);
            let mut i = 1;
            while i < args.len() {
                match args[i].as_str() {
                    "--only" => { only = Some(args.get(i + 1).cloned().ok_or("--only gcc|libs")?); i += 1; }
                    "--console" => own_console(),
                    "--wait-on-error" => wait = true,
                    a if a.starts_with("--") => return Err(format!("{a}: unknown")),
                    a => dest = Some(PathBuf::from(a)),
                }
                i += 1;
            }
            let say = |l: &str| println!("{l}");
            let r = toolchain::get(&dest.unwrap_or_else(toolchain::default_dir), only.as_deref(), &say);
            if let Err(e) = r {
                if wait {
                    // (a console of its own closes with it: what went wrong is read first)
                    eprintln!("nds-nx: the download failed: {e}\nPress Enter to close.");
                    let _ = std::io::stdin().read_line(&mut String::new());
                }
                return Err(format!("the download failed: {e}"));
            }
        }
        Some("send") => {
            let (mut file, mut card, mut ftp, mut usb, mut check) = (None, None, None, false, false);
            let mut i = 1;
            while i < args.len() {
                match args[i].as_str() {
                    "--card" => { card = Some(PathBuf::from(args.get(i + 1).ok_or("--card DIR")?)); i += 1; }
                    "--ftp" => { ftp = Some(args.get(i + 1).cloned().ok_or("--ftp HOST[:PORT]")?); i += 1; }
                    "--usb" => usb = true,
                    "--check" => check = true,
                    a if a.starts_with("--") => return Err(format!("{a}: unknown")),
                    a => file = Some(PathBuf::from(a)),
                }
                i += 1;
            }
            let progress = |done: u64, all: u64| println!("[{}/{}] sending", done >> 10, all >> 10);
            let say = |k: &str| println!("{k}");
            let job = send::Job::new(&progress, &say);
            // (the USB way's script: only when it is the way)
            let script = || send::usb_script().map_err(|e| e.to_string());
            let r = match (ftp, card, usb, check, &file) {
                (Some(h), None, false, true, None) => {
                    let (host, port) = h.split_once(':').unwrap_or((&h, ""));
                    send::ftp_check(host, port).map(|ms| println!("{ms} ms"))
                }
                (None, None, true, true, None) => send::usb(&script()?, None, &job),
                (Some(h), None, false, false, Some(f)) => { let (host, port) = h.split_once(':').unwrap_or((&h, "")); send::ftp(host, port, f, &job) }
                (None, Some(c), false, false, Some(f)) => send::card(&c, f, &job),
                (None, None, true, false, Some(f)) => send::usb(&script()?, Some(f), &job),
                _ => return Err("send FILE with one of --card DIR, --ftp HOST[:PORT], --usb (or --check)".into()),
            };
            r.map_err(|e| e.to_string())?;
        }
        _ => return Err("usage: see nds-nx's source head".into()),
    }
    Ok(())
}

/// A command typed in a console: what it writes goes there (a program without a console of its own has none, and
/// its output piped, as the window's own build has it, is left as it is).
#[cfg(all(windows, feature = "gui"))]
fn attach_console() {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetStdHandle(n: u32) -> *mut std::ffi::c_void;
        fn AttachConsole(pid: u32) -> i32;
    }
    // SAFETY: plain calls; STD_OUTPUT_HANDLE, and ATTACH_PARENT_PROCESS
    unsafe {
        if GetStdHandle(-11i32 as u32).is_null() {
            AttachConsole(u32::MAX);
        }
    }
}

/// A console of its own, when there is none to write to.
fn own_console() {
    #[cfg(all(windows, feature = "gui"))]
    {
        #[link(name = "kernel32")]
        extern "system" {
            fn GetConsoleWindow() -> *mut std::ffi::c_void;
            fn AllocConsole() -> i32;
        }
        // SAFETY: plain calls
        unsafe {
            if GetConsoleWindow().is_null() {
                AllocConsole();
            }
        }
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    #[cfg(feature = "gui")]
    {
        let first = args.first().map(PathBuf::from);
        if args.is_empty() || (args.len() == 1 && first.as_ref().is_some_and(|p| p.is_file())) {
            return match gui::run(first) {
                Ok(()) => ExitCode::SUCCESS,
                Err(m) => {
                    eprintln!("nds-nx: {m}");
                    ExitCode::FAILURE
                }
            };
        }
        #[cfg(windows)]
        attach_console();
    }
    match run(&args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(m) => {
            eprintln!("nds-nx: {m}");
            ExitCode::FAILURE
        }
    }
}
