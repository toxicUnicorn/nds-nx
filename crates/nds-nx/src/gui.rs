//! nds-nx's window (ui/app.slint): a dump in, a .nro out, and off to the console. What client/app.py did, without
//! Python or Qt. The build and the toolchain's download run as this program's own commands in the background (a
//! stop ends them and all they started); a sending runs on a thread of its own and is cancelled through its Job.
use crate::lang::WORDS;
use nds_build::{build, rominfo, send};
use slint::{ComponentHandle, Image, ModelRc, Rgba8Pixel, SharedPixelBuffer, SharedString, Timer, TimerMode, VecModel};
use std::cell::RefCell;
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Seek};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::rc::Rc;
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

slint::include_modules!();

// ---- words --------------------------------------------------------------------------------------
fn word(lang: i32, key: &str) -> &'static str {
    WORDS.iter().find(|w| w.0 == key).map_or("", |w| if lang == 0 { w.1 } else { w.2 })
}

/// Python's "%s %d" filled in order ("%%" is a "%"); a text without arguments is left as it is.
fn fill(t: &str, args: &[&str]) -> String {
    if args.is_empty() {
        return t.into();
    }
    let (mut out, mut k, mut it) = (String::new(), 0, t.chars().peekable());
    while let Some(c) = it.next() {
        if c == '%' {
            match it.peek() {
                Some('s') | Some('d') => {
                    it.next();
                    out.push_str(args.get(k).copied().unwrap_or(""));
                    k += 1;
                    continue;
                }
                Some('%') => {
                    it.next();
                    out.push('%');
                    continue;
                }
                _ => {}
            }
        }
        out.push(c);
    }
    out
}

struct Words(i32);
impl Words {
    fn t(&self, key: &str) -> String {
        word(self.0, key).into()
    }
    fn f(&self, key: &str, args: &[&str]) -> String {
        fill(word(self.0, key), args)
    }
    /// 12.34 → "12,3" (12.3 in English); from a hundred on, no fraction.
    fn number(&self, x: f64) -> String {
        let s = if x >= 100.0 { format!("{x:.0}") } else { format!("{x:.1}") };
        if self.0 == 0 { s.replace('.', ",") } else { s }
    }
    fn mb(&self, bytes: u64) -> String {
        self.f("mb", &[&self.number(bytes as f64 / 1048576.0)])
    }
    fn thousands(&self, n: u64) -> String {
        let s = n.to_string();
        let sep = if self.0 == 0 { "\u{a0}" } else { "," };
        let mut out = String::new();
        for (i, c) in s.chars().enumerate() {
            if i > 0 && (s.len() - i) % 3 == 0 {
                out.push_str(sep);
            }
            out.push(c);
        }
        out
    }
    fn took(&self, s: u64) -> String {
        if s < 90 { self.f("s", &[&s.to_string()]) } else { self.f("min_s", &[&(s / 60).to_string(), &(s % 60).to_string()]) }
    }
    fn error(&self, e: &send::Error) -> String {
        match e {
            send::Error::Key(k, d) => self.f(k, &[d.as_str()]),
            send::Error::Cancelled => self.t("cancelled"),
        }
    }
}

fn clock(s: u64) -> String {
    format!("{}:{:02}", s / 60, s % 60)
}

// ---- where things are ---------------------------------------------------------------------------
/// Beside the sources for who works on them; installed, in Documents/nds-nx.
fn games_dir() -> PathBuf {
    if let Some(r) = build::root().filter(|r| r.join("platform").join("headless").is_dir()) {
        return r.join("games");
    }
    documents().join("nds-nx")
}

#[cfg(windows)]
fn documents() -> PathBuf {
    #[repr(C)]
    struct Guid(u32, u16, u16, [u8; 8]);
    #[link(name = "shell32")]
    extern "system" {
        fn SHGetKnownFolderPath(id: *const Guid, flags: u32, token: *mut std::ffi::c_void, out: *mut *mut u16) -> i32;
    }
    #[link(name = "ole32")]
    extern "system" {
        fn CoTaskMemFree(p: *mut std::ffi::c_void);
    }
    const DOCUMENTS: Guid = Guid(0xFDD39AD0, 0x238F, 0x46AF, [0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7]);
    let mut p: *mut u16 = std::ptr::null_mut();
    // SAFETY: the known folder's GUID, no token, and an out-pointer the system fills with a string freed after
    unsafe {
        if SHGetKnownFolderPath(&DOCUMENTS, 0, std::ptr::null_mut(), &mut p) == 0 && !p.is_null() {
            let n = (0..).take_while(|&i| *p.add(i) != 0).count();
            let s = String::from_utf16_lossy(std::slice::from_raw_parts(p, n));
            CoTaskMemFree(p.cast());
            return PathBuf::from(s);
        }
    }
    PathBuf::from(std::env::var("USERPROFILE").unwrap_or_default()).join("Documents")
}

#[cfg(not(windows))]
fn documents() -> PathBuf {
    PathBuf::from(std::env::var("HOME").unwrap_or_default()).join("Documents")
}

/// "uk" when the system speaks Ukrainian.
#[cfg(windows)]
fn system_ukrainian() -> bool {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetUserDefaultLocaleName(name: *mut u16, n: i32) -> i32;
    }
    let mut b = [0u16; 85];
    // SAFETY: a buffer and its length in characters
    let n = unsafe { GetUserDefaultLocaleName(b.as_mut_ptr(), b.len() as i32) };
    n > 1 && String::from_utf16_lossy(&b[..n as usize - 1]).to_lowercase().starts_with("uk")
}

#[cfg(not(windows))]
fn system_ukrainian() -> bool {
    std::env::var("LANG").unwrap_or_default().to_lowercase().starts_with("uk")
}

fn settings_path() -> PathBuf {
    build::home().join("settings.json")
}

fn hide(c: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    #[cfg(not(windows))]
    let _ = c;
}

/// A command and all it started.
fn kill_tree(c: &mut Child) {
    #[cfg(windows)]
    {
        let mut k = Command::new("taskkill");
        k.args(["/T", "/F", "/PID", &c.id().to_string()]).stdout(Stdio::null()).stderr(Stdio::null());
        hide(&mut k);
        if k.status().is_ok_and(|s| s.success()) {
            return;
        }
    }
    let _ = c.kill();
}

/// This program's own command in the background: its lines (stdout and stderr) to `lines`, its end to `ended`.
fn start(args: &[String], lines: Sender<Msg>, line: fn(String) -> Msg, ended: fn(i32) -> Msg) -> std::io::Result<Child> {
    let mut c = Command::new(std::env::current_exe()?);
    c.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    hide(&mut c);
    let mut child = c.spawn()?;
    let (out, err) = (child.stdout.take().unwrap(), child.stderr.take().unwrap());
    let l2 = lines.clone();
    let e = std::thread::spawn(move || {
        for l in BufReader::new(err).lines().map_while(Result::ok) {
            let _ = l2.send(line(l));
        }
    });
    std::thread::spawn(move || {
        for l in BufReader::new(out).lines().map_while(Result::ok) {
            let _ = lines.send(line(l));
        }
        let _ = e.join();
        let _ = lines.send(ended(0));
    });
    Ok(child)
}

/// What the background tells the window.
enum Msg {
    Line(String),
    Over(i32),
    GotLine(String),
    GotOver(#[allow(dead_code)] i32),
    Link(i32, u64, String, String), // the way, which check, the words, the kind
    Sent(Result<(), send::Error>),
}

// ---- pictures -----------------------------------------------------------------------------------
fn picture(w: u32, h: u32, rgba: &[u8]) -> Image {
    Image::from_rgba8(SharedPixelBuffer::<Rgba8Pixel>::clone_from_slice(rgba, w, h))
}

/// The cartridge of the empty screen: client/assets/cartridge.svg's squares, 16x16.
fn cartridge() -> Image {
    const SVG: &str = include_str!("../../../client/assets/cartridge.svg");
    let mut px = vec![0u8; 16 * 16 * 4];
    for r in SVG.split("<rect").skip(1) {
        let get = |k: &str| r.split(&format!("{k}=\"")).nth(1).and_then(|x| x.split('"').next()).unwrap_or("");
        let n = |k: &str| get(k).parse::<usize>().unwrap_or(0);
        let c = u32::from_str_radix(get("fill").trim_start_matches('#'), 16).unwrap_or(0);
        for y in n("y")..(n("y") + n("height")).min(16) {
            for x in n("x")..(n("x") + n("width")).min(16) {
                px[(y * 16 + x) * 4..][..4].copy_from_slice(&[(c >> 16) as u8, (c >> 8) as u8, c as u8, 255]);
            }
        }
    }
    picture(16, 16, &px)
}

/// Two screens, one above the other.
fn app_icon() -> Image {
    let mut px = vec![0u8; 64 * 64 * 4];
    for (top, rgb) in [(4usize, [0x00, 0xFF, 0xC5]), (34, [0x00, 0xC3, 0xE3])] {
        for y in top..top + 26 {
            for x in 8..56usize {
                // rounded corners of 6
                let (dx, dy) = (x.min(55 - x), (y - top).min(top + 25 - y));
                if dx < 6 && dy < 6 && (6 - dx) * (6 - dx) + (6 - dy) * (6 - dy) > 36 {
                    continue;
                }
                px[(y * 64 + x) * 4..][..4].copy_from_slice(&[rgb[0], rgb[1], rgb[2], 255]);
            }
        }
    }
    picture(64, 64, &px)
}

/// A built game: its name and icon as the .nro has them.
struct Built {
    path: PathBuf,
    size: u64,
    time: SystemTime,
    name: String,
    icon: Option<(u32, u32, Vec<u8>)>,
}

fn nro_info(path: &Path) -> (String, Option<(u32, u32, Vec<u8>)>) {
    let mut name = path.file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    let read = || -> std::io::Result<(Option<String>, Option<(u32, u32, Vec<u8>)>)> {
        let mut f = std::fs::File::open(path)?;
        let mut u = [0u8; 4];
        f.seek(std::io::SeekFrom::Start(0x18))?;
        f.read_exact(&mut u)?;
        let size = u32::from_le_bytes(u) as u64;
        let mut head = [0u8; 0x38];
        f.seek(std::io::SeekFrom::Start(size))?;
        f.read_exact(&mut head)?;
        if &head[..4] != b"ASET" {
            return Ok((None, None));
        }
        let q = |o: usize| u64::from_le_bytes(head[o..o + 8].try_into().unwrap());
        let (io, il, no) = (q(8), q(16).min(1 << 20), q(24));
        let at = |o: u64| size.checked_add(o).ok_or(std::io::Error::other("a strange .nro"));
        let mut jpg = vec![0u8; il as usize];
        f.seek(std::io::SeekFrom::Start(at(io)?))?;
        f.read_exact(&mut jpg)?;
        let mut nacp = vec![0u8; 0x200];
        f.seek(std::io::SeekFrom::Start(at(no)?))?;
        f.read_exact(&mut nacp)?;
        let title = String::from_utf8_lossy(nacp.split(|&b| b == 0).next().unwrap_or(&[])).to_string();
        // (nds-nx's icon has a border of a sixteenth: cut; a picture of another shape is shown whole)
        let icon = image::load_from_memory_with_format(&jpg, image::ImageFormat::Jpeg).ok().filter(|i| i.width() > 0 && i.height() > 0).map(|img| {
            let img = img.to_rgba8();
            let edge = if img.width() == img.height() { img.width() / 16 } else { 0 };
            let (w, h) = (img.width() - 2 * edge, img.height() - 2 * edge);
            let cut = image::imageops::crop_imm(&img, edge, edge, w, h).to_image();
            (w, h, cut.into_raw())
        });
        Ok((Some(title).filter(|t| !t.is_empty()), icon))
    };
    match read() {
        Ok((t, icon)) => {
            if let Some(t) = t {
                name = t;
            }
            (name, icon)
        }
        Err(_) => (name, None),
    }
}

// ---- the window's state -------------------------------------------------------------------------
struct State {
    ui: slint::Weak<App>,
    set: serde_json::Map<String, serde_json::Value>,
    tx: Sender<Msg>,
    games_dir: PathBuf,
    // the game
    rom: Option<PathBuf>,
    info: Option<rominfo::RomInfo>,
    log: Vec<String>,
    proc: Option<Child>,
    stopped: bool,
    t0: Instant,
    took1: u64,
    secs: u64,
    at: u64,
    of: u64,
    seen: std::collections::HashSet<String>,
    out: PathBuf,
    // the console
    games: Vec<Built>,
    game: Option<PathBuf>,
    links: HashMap<i32, (String, String)>,
    checks: u64,                                 // the last check started (an older one's answer is not shown)
    sending: Option<Sending>,
    // the setup
    getting: Option<Child>,
    get_stopped: bool,
    before_drag: Option<(i32, SharedString)>,    // the page and game screen a file dragged over the window replaced
    get_tail: Vec<String>,
}

struct Sending {
    job: Arc<send::Job<'static>>,
    thread: Option<std::thread::JoinHandle<()>>,
    file: String,                                // the .nro's name, for a cancelled USB sending's words
    at: Arc<Mutex<(u64, u64, String, Instant)>>, // done, size, the word said, since when
    name: String,
    t0: Instant,
}

type S = Rc<RefCell<State>>;

impl State {
    fn ui(&self) -> App {
        self.ui.upgrade().unwrap()
    }
    fn w(&self) -> Words {
        Words(self.ui().global::<L>().get_lang())
    }
    fn keep(&mut self, k: &str, v: serde_json::Value) {
        self.set.insert(k.into(), v);
        let _ = std::fs::create_dir_all(build::home());
        let _ = std::fs::write(settings_path(), serde_json::to_string_pretty(&self.set).unwrap_or_default());
    }
    fn get(&self, k: &str) -> String {
        match self.set.get(k) {
            Some(serde_json::Value::String(s)) => s.clone(),
            Some(serde_json::Value::Number(n)) => n.to_string(),
            _ => String::new(),
        }
    }
    fn ready(&self) -> bool {
        build::compiler().is_some()
    }

    /// The setup's tools, and the warning dot.
    fn look(&self) {
        let ui = self.ui();
        let w = self.w();
        let tc = nds_build::toolchain::default_dir();
        let cc = build::compiler().is_some();
        let exe = if cfg!(windows) { ".exe" } else { "" };
        let tools = vec![
            Tool { name: w.t("t_gcc").into(), words: w.t("t_gcc_p").into(),
                   ok: cc || tc.join("gcc").join("bin").join(format!("aarch64-none-elf-g++{exe}")).exists() },
            Tool { name: w.t("t_libs").into(), words: w.t("t_libs_p").into(), ok: cc || tc.join("libs").join("libnx").join("switch.ld").exists() },
        ];
        ui.set_tools(ModelRc::new(VecModel::from(tools)));
        ui.set_ready(cc);
        self.named();
    }

    /// The texts made here (not in the markup) in the language now chosen.
    fn relabel(&self) {
        let ui = self.ui();
        let w = self.w();
        if let Some(r) = &self.rom {
            ui.set_g_size(w.f("mb", &[&(std::fs::metadata(r).map_or(0, |m| m.len()) >> 20).to_string()]).into());
        }
        ui.set_log_lines(w.thousands(self.log.len() as u64).into());
        if ui.get_stage() == "done" {
            ui.set_took(w.took(self.secs).into());
            ui.set_out_size(w.mb(std::fs::metadata(&self.out).map_or(0, |m| m.len())).into());
        }
    }

    fn named(&self) {
        let ui = self.ui();
        ui.set_name_ok(ui.get_file_name().chars().any(|c| c.is_ascii_alphanumeric()) && self.ready());
    }

    // ---- the game
    fn choose(&mut self, path: PathBuf) {
        if self.proc.is_some() {
            return;
        }
        let ui = self.ui();
        let w = self.w();
        let name = path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        match rominfo::read(&path) {
            Err(e) => {
                let low = name.to_lowercase();
                let bad = if e.kind() == std::io::ErrorKind::InvalidData {
                    w.f(if low.ends_with(".zip") || low.ends_with(".7z") || low.ends_with(".rar") { "bad_zip" } else { "bad_nds" }, &[&name])
                } else {
                    w.f("bad_read", &[&name, &e.to_string()])
                };
                ui.set_bad(bad.into());
                ui.set_stage("empty".into());
            }
            Ok(info) => {
                ui.set_bad("".into());
                ui.set_stage("chosen".into());
                ui.set_g_title(info.title.clone().into());
                ui.set_g_maker(info.maker.clone().into());
                ui.set_g_code(info.code.clone().into());
                ui.set_g_size(w.f("mb", &[&(std::fs::metadata(&path).map_or(0, |m| m.len()) >> 20).to_string()]).into());
                ui.set_g_icon(info.icon.as_ref().map_or_else(Image::default, |i| picture(32, 32, i)));
                let stem = path.file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
                let short = stem.split(['(', '[']).next().unwrap_or("").trim().to_string();
                let mut n: String = build::clean(&short).chars().take(40).collect();
                n = build::own_name(&self.games_dir, &n, &info.code);
                ui.set_file_name(n.into());
                self.rom = Some(path);
                self.info = Some(info);
                self.log.clear();
                self.named();
            }
        }
        ui.set_page(0);
    }

    fn build(&mut self) {
        let Some(rom) = self.rom.clone() else { return };
        let ui = self.ui();
        let name = build::clean(&ui.get_file_name());
        ui.set_file_name(name.clone().into());
        self.stopped = false;
        self.log.clear();
        self.t0 = Instant::now();
        self.at = 0;
        self.seen.clear();
        self.of = (|| -> std::io::Result<u64> {
            let mut f = std::fs::File::open(&rom)?;
            let mut b = [0u8; 16];
            f.seek(std::io::SeekFrom::Start(0x50))?;
            f.read_exact(&mut b)?;
            let n = |o: usize| u32::from_le_bytes(b[o..o + 4].try_into().unwrap()) as u64;
            Ok((n(4) + n(12)) / 32)
        })().unwrap_or(0);
        self.out = self.games_dir.join(&name).join(format!("{name}.nro"));
        let args = vec!["build".into(), rom.to_string_lossy().to_string(), name, "--out".into(), self.games_dir.to_string_lossy().to_string(),
                        format!("--opt={}", if ui.get_best() { "-O2" } else { "-O1" })];
        ui.set_stage("building".into());
        ui.set_step(1);
        ui.set_stopping(false);
        ui.set_copied(false);
        ui.set_log_tail("".into());
        ui.set_last_line("".into());
        ui.set_page(0);
        match start(&args, self.tx.clone(), Msg::Line, Msg::Over) {
            Ok(c) => self.proc = Some(c),
            Err(e) => {
                self.log.push(e.to_string());
                self.ended(-1);
            }
        }
        self.beat();
    }

    fn said(&mut self, s: String) {
        let ui = self.ui();
        if s.starts_with("== building") {
            ui.set_step(2);
            self.took1 = self.t0.elapsed().as_secs();
            ui.set_took1(clock(self.took1).into());
            self.at = 0;
            self.of = 0;
        } else if let (Some(n), 2) = (s.strip_prefix('['), ui.get_step()) {
            if let Some((a, b)) = n.split_once(']').and_then(|(x, _)| x.split_once('/')) {
                if let (Ok(a), Ok(b)) = (a.parse(), b.parse()) {
                    self.at = a;
                    self.of = b;
                }
            }
        } else if let Some(o) = s.strip_prefix("overlay ").and_then(|x| x.split_once(':')).map(|x| x.0.to_string()) {
            if ui.get_step() == 1 {
                self.seen.insert(o);
                self.at = (self.seen.len() as u64).min(self.of);
            }
        }
        ui.set_last_line(s.clone().into());
        self.log.push(s);
        if self.log.len() > 50_000 {
            self.log.drain(..10_000);
        }
    }

    fn ended(&mut self, code: i32) {
        let ui = self.ui();
        let w = self.w();
        let child = self.proc.take();
        let ok = code == 0 && child.map_or(false, |mut c| c.wait().is_ok_and(|s| s.success()));
        let secs = self.t0.elapsed().as_secs();
        self.secs = secs;
        ui.set_log_open(false);
        ui.set_log_text(self.log.join("\n").into());
        ui.set_log_lines(w.thousands(self.log.len() as u64).into());
        let title = self.info.as_ref().map(|i| i.title.clone()).unwrap_or_default();
        if self.stopped {
            ui.set_stage("chosen".into());
        } else if ok && self.out.exists() {
            ui.set_stage("done".into());
            ui.set_took(w.took(secs).into());
            ui.set_out_size(w.mb(std::fs::metadata(&self.out).map_or(0, |m| m.len())).into());
            ui.set_out_folder(self.out.parent().map(|p| p.display().to_string()).unwrap_or_default().into());
            tell(&ui, &w.f("note_done", &[&title]));
        } else {
            let r = self.why(ui.get_step());
            let best = ui.get_best();
            let todo: Vec<SharedString> = match r {
                "memory" => { let mut v = vec!["e_memory_1"]; if best { v.push("e_memory_2"); } v.push("e_memory_3"); v }
                "disk" => vec!["e_disk_1", "e_disk_2"],
                "tools" => vec!["e_tools_1", "e_tools_2"],
                _ => vec!["e_code_1", "e_code_2"],
            }.into_iter().map(SharedString::from).collect();
            ui.set_todo(ModelRc::new(VecModel::from(todo)));
            ui.set_reason(r.into());
            let hint = self.log.iter().rev().find(|s| ["error", "Error", "not here", "No space", "out of memory", "nds-nx:"].iter().any(|k| s.contains(k)))
                .or(self.log.last()).cloned().unwrap_or_default();
            ui.set_hint(hint.into());
            ui.set_stage("error".into());
            tell(&ui, &w.f("note_bad", &[&title]));
        }
    }

    fn why(&self, step: i32) -> &'static str {
        let s = self.log[self.log.len().saturating_sub(200)..].join("\n");
        let any = |ks: &[&str]| ks.iter().any(|k| s.contains(k));
        if any(&["MemoryError", "out of memory", "virtual memory", "Cannot allocate", "Killed", "bad_alloc", "paging file"]) {
            "memory"
        } else if any(&["No space left", "not enough space", "os error 112", "os error 28"]) {
            "disk"
        } else if any(&["is not here", "compiler is not here"]) {
            "tools"
        } else if step == 1 {
            "translate"
        } else {
            "compile"
        }
    }

    fn stop(&mut self) {
        self.stopped = true;
        self.ui().set_stopping(true);
        if let Some(c) = self.proc.as_mut() {
            kill_tree(c);
        }
    }

    /// What changes with time.
    fn beat(&mut self) {
        let ui = self.ui();
        let w = self.w();
        if self.proc.is_some() {
            let known = self.of > 1;
            ui.set_bar(if known { self.at as f32 / self.of as f32 } else { -1.0 });
            let mut s = String::new();
            if known {
                s = format!("{} % · {} · ", 100 * self.at / self.of,
                            w.f(if ui.get_step() == 1 { "parts_of" } else { "files_of" }, &[&w.thousands(self.at), &w.thousands(self.of)]));
            }
            s += &w.f("passed", &[&clock(self.t0.elapsed().as_secs())]);
            ui.set_count_text(s.into());
            if ui.get_log_open() {
                let from = self.log.len().saturating_sub(300);
                ui.set_log_tail(self.log[from..].join("\n").into());
            }
        }
        if let Some(sd) = &self.sending {
            let (done, size, said, since) = sd.at.lock().unwrap().clone();
            let passed = sd.t0.elapsed().as_secs_f64();
            if size == 0 {
                ui.set_send_bar(-1.0);
                ui.set_send_percent("".into());
                let t = if said == "usb_wait" { w.f("usb_wait", &[&clock(since.elapsed().as_secs())]) }
                        else if said.is_empty() { w.t("checking") } else { w.t(&said) };
                ui.set_send_count(t.into());
            } else {
                ui.set_send_bar(done as f32 / size as f32);
                ui.set_send_percent(format!("{} %", 100 * done / size).into());
                let speed = done as f64 / passed.max(0.1);
                let left = if passed < 1.0 || speed <= 0.0 { String::new() }
                           else { format!(" · {}", w.f("left_s", &[&w.took(((size - done) as f64 / speed).round().max(1.0) as u64)])) };
                ui.set_send_count(format!("{} {} {} · {}{left}", w.number(done as f64 / 1048576.0), w.t("of"), w.mb(size),
                                          w.f("speed", &[&w.number(speed / 1048576.0)])).into());
            }
        }
    }

    // ---- the console
    fn list_games(&mut self) {
        let mut found = vec![];
        for d in std::fs::read_dir(&self.games_dir).into_iter().flatten().flatten() {
            for f in std::fs::read_dir(d.path()).into_iter().flatten().flatten() {
                let p = f.path();
                if p.extension().is_some_and(|x| x == "nro") {
                    if let Ok(m) = f.metadata() {
                        let (name, icon) = nro_info(&p);
                        found.push(Built { path: p, size: m.len(), time: m.modified().unwrap_or(SystemTime::UNIX_EPOCH), name, icon });
                    }
                }
            }
        }
        found.sort_by(|a, b| b.time.cmp(&a.time));
        self.games = found;
        if !self.games.iter().any(|g| Some(&g.path) == self.game.as_ref()) {
            self.game = self.games.first().map(|g| g.path.clone());
        }
        self.show_games();
    }

    fn show_games(&self) {
        let ui = self.ui();
        let w = self.w();
        let months_uk = ["січ.", "лют.", "бер.", "квіт.", "трав.", "черв.", "лип.", "серп.", "вер.", "жовт.", "лист.", "груд."];
        let months_en = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
        let list: Vec<Game> = self.games.iter().map(|g| {
            let (m, d) = day(g.time);
            Game {
                name: g.name.clone().into(),
                size: w.mb(g.size).into(),
                day: format!("{d} {}", if w.0 == 0 { months_uk[m] } else { months_en[m] }).into(),
                icon: g.icon.as_ref().map_or_else(Image::default, |(iw, ih, px)| picture(*iw, *ih, px)),
                tip: g.path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default().into(),
            }
        }).collect();
        ui.set_games(ModelRc::new(VecModel::from(list)));
        ui.set_chosen_game(self.games.iter().position(|g| Some(&g.path) == self.game.as_ref()).map_or(-1, |i| i as i32));
        self.foot();
    }

    fn foot(&self) {
        let ui = self.ui();
        let w = self.w();
        let Some(g) = self.games.iter().find(|g| Some(&g.path) == self.game.as_ref()) else { return };
        let way = ui.get_way();
        let where_ = match way { 0 => w.t("usb"), 1 => format!("{} {}", w.t("card"), self.get("card")), _ => format!("FTP {}", self.get("host")) };
        ui.set_foot_text(format!("{} → {} · {}", g.name, where_, w.mb(g.size)).into());
        let (t, k) = self.links.get(&way).cloned().unwrap_or((w.t("unchecked"), String::new()));
        ui.set_link_text(t.into());
        ui.set_link_kind(k.into());
    }

    /// A new check, or a change that makes the ones going on of no use: their "checking" goes.
    fn new_check(&mut self) -> u64 {
        self.checks += 1;
        let checking = self.w().t("checking");
        self.links.retain(|_, (t, _)| *t != checking);
        self.checks
    }

    fn linked(&mut self, way: i32, words: String, kind: &str) {
        self.links.insert(way, (words, kind.into()));
        self.foot();
    }

    fn look_card(&mut self) {
        let w = self.w();
        let root = self.get("card");
        let (t, k) = match send::free(Path::new(root.trim())) {
            Ok(free) => (w.f("card_ok", &[&(free >> 30).to_string()]), "good"),
            Err(_) if root.trim().is_empty() => (w.t("unchecked"), ""),
            Err(e) => (w.error(&e), "bad"),
        };
        self.linked(1, t, k);
    }

    fn check(&mut self) {
        let ui = self.ui();
        let w = self.w();
        let way = ui.get_way();
        let tx = self.tx.clone();
        let n = self.new_check();
        match way {
            0 => {
                let script = match send::usb_script() {
                    Ok(s) => s,
                    Err(e) => return self.linked(0, w.f("x_other", &[&e.to_string()]), "bad"),
                };
                self.linked(0, w.t("checking"), "");
                std::thread::spawn(move || {
                    let (p, s) = (|_: u64, _: u64| {}, |_: &str| {});
                    let r = send::usb(&script, None, &send::Job::new(&p, &s));
                    let _ = tx.send(Msg::Link(0, n, if r.is_ok() { "usb_ok" } else { "x_none" }.into(), if r.is_ok() { "good" } else { "bad" }.into()));
                });
            }
            1 => self.look_card(),
            _ => {
                self.linked(2, w.t("checking"), "");
                let (h, p) = (ui.get_ftp_host().to_string(), ui.get_ftp_port().to_string());
                std::thread::spawn(move || {
                    let m = match send::ftp_check(&h, &p) {
                        Ok(ms) => Msg::Link(2, n, format!("ftp_ok\t{ms}"), "good".into()),
                        Err(_) => Msg::Link(2, n, "x_ftp_short".into(), "bad".into()),
                    };
                    let _ = tx.send(m);
                });
            }
        }
    }

    fn send(&mut self) {
        let ui = self.ui();
        let Some(g) = self.games.iter().find(|g| Some(&g.path) == self.game.as_ref()) else { return };
        let (path, name, way) = (g.path.clone(), g.name.clone(), ui.get_way());
        let (card, host, port) = (self.get("card"), ui.get_ftp_host().to_string(), ui.get_ftp_port().to_string());
        let at = Arc::new(Mutex::new((0u64, 0u64, String::new(), Instant::now())));
        // (the Job's two closures live as long as the program: a sending's few bytes)
        let (a1, a2) = (at.clone(), at.clone());
        let progress: &'static (dyn Fn(u64, u64) + Sync) = Box::leak(Box::new(move |d: u64, s: u64| {
            let mut x = a1.lock().unwrap();
            x.0 = d;
            x.1 = s;
        }));
        let say: &'static (dyn Fn(&str) + Sync) = Box::leak(Box::new(move |k: &str| {
            let mut x = a2.lock().unwrap();
            x.2 = k.into();
            x.3 = Instant::now();
        }));
        let job = Arc::new(send::Job::new(progress, say));
        let w = self.w();
        ui.set_send_title(w.f("sending", &[&name, &w.t(["usb", "card", "ftp"][way.clamp(0, 2) as usize])]).into());
        ui.set_sent_text("".into());
        ui.set_send_bar(-1.0);
        ui.set_send_count("".into());
        ui.set_send_percent("".into());
        ui.set_sending(true);
        let file = path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        let tx = self.tx.clone();
        let job2 = job.clone();
        let thread = std::thread::spawn(move || {
            let job = job2;
            let r = match way {
                0 => send::usb_script().map_err(|e| send::Error::Key("x_other", e.to_string())).and_then(|s| send::usb(&s, Some(&path), &job)),
                1 => send::card(Path::new(card.trim()), &path, &job),
                _ => send::ftp(&host, &port, &path, &job),
            };
            let _ = tx.send(Msg::Sent(r));
        });
        self.sending = Some(Sending { job, thread: Some(thread), file, at, name, t0: Instant::now() });
        self.beat();
    }

    fn sent(&mut self, r: Result<(), send::Error>) {
        let ui = self.ui();
        let w = self.w();
        let Some(mut sd) = self.sending.take() else { return };
        if let Some(t) = sd.thread.take() {
            let _ = t.join();
        }
        let way = ui.get_way();
        let file = sd.file.clone();
        let (t, k) = match r {
            Ok(()) => {
                tell(&ui, &w.f("sent", &[&sd.name]));
                (format!("{}. {}", w.f("sent", &[&sd.name]), w.t("sent_p")), "good")
            }
            Err(send::Error::Cancelled) => (if way == 0 { w.f("cancelled_usb", &[&file]) } else { w.t("cancelled") }, "bad"),
            Err(e) => (w.error(&e), "bad"),
        };
        ui.set_sent_text(t.into());
        ui.set_sent_kind(k.into());
        ui.set_sending(false);
    }

    // ---- the setup
    fn get_tools(&mut self) {
        let ui = self.ui();
        ui.set_get_error("".into());
        ui.set_get_bar(-1.0);
        ui.set_get_words("".into());
        self.get_tail.clear();
        self.get_stopped = false;
        match start(&["toolchain".into()], self.tx.clone(), Msg::GotLine, Msg::GotOver) {
            Ok(c) => {
                self.getting = Some(c);
                ui.set_getting(true);
            }
            Err(e) => ui.set_get_error(self.w().f("get_bad", &[&e.to_string()]).into()),
        }
    }

    fn got_line(&mut self, s: String) {
        let ui = self.ui();
        let w = self.w();
        // "[p/100] downloading: X of Y MB"
        if let Some((p, rest)) = s.strip_prefix('[').and_then(|x| x.split_once("/100] ")) {
            let nums: Vec<&str> = rest.split(|c: char| !c.is_ascii_digit()).filter(|x| !x.is_empty()).collect();
            if let (Ok(p), [a, b, ..]) = (p.parse::<u32>(), nums.as_slice()) {
                ui.set_get_bar(p as f32 / 100.0);
                ui.set_get_words(format!("{p} % · {a} {} {}", w.t("of"), w.f("mb", &[*b])).into());
                return;
            }
        }
        if s.starts_with("unpacking") {
            ui.set_get_bar(-1.0);
            ui.set_get_words(w.t("unpacking").into());
        } else {
            self.get_tail.push(s);
        }
    }

    fn got_over(&mut self) {
        let ui = self.ui();
        let ok = self.getting.take().map_or(false, |mut c| c.wait().is_ok_and(|s| s.success()));
        ui.set_getting(false);
        if !ok && !self.get_stopped {
            let last = self.get_tail.last().cloned().unwrap_or_default();
            ui.set_get_error(self.w().f("get_bad", &[last.trim_start_matches("nds-nx: ")]).into());
        }
        self.look();
    }
}

/// Month (0-11) and day of a time, in the local time zone as it was then (its daylight time too).
#[cfg(windows)]
fn day(t: SystemTime) -> (usize, u32) {
    #[repr(C)]
    #[derive(Default)]
    struct St { y: u16, m: u16, wd: u16, d: u16, h: u16, mi: u16, s: u16, ms: u16 }
    #[link(name = "kernel32")]
    extern "system" {
        fn FileTimeToSystemTime(ft: *const u64, st: *mut St) -> i32;
        fn SystemTimeToTzSpecificLocalTime(tz: *const std::ffi::c_void, utc: *const St, local: *mut St) -> i32;
    }
    // (a FILETIME: 100 ns since 1601)
    let ft = t.duration_since(SystemTime::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64 / 100) + 116_444_736_000_000_000;
    let (mut utc, mut local) = (St::default(), St::default());
    // SAFETY: a FILETIME's 64 bits and two SYSTEMTIMEs to fill; no time zone: the system's own, with its history
    let ok = unsafe { FileTimeToSystemTime(&ft, &mut utc) != 0 && SystemTimeToTzSpecificLocalTime(std::ptr::null(), &utc, &mut local) != 0 };
    if ok { ((local.m.max(1) - 1) as usize, local.d as u32) } else { (0, 1) }
}

#[cfg(not(windows))]
fn day(t: SystemTime) -> (usize, u32) {
    let secs = t.duration_since(SystemTime::UNIX_EPOCH).map_or(0, |d| d.as_secs() as i64);
    // days since 1970-01-01 to a civil date (Howard Hinnant's algorithm), in UTC
    let z = secs.div_euclid(86400) + 719468;
    let doe = z - z.div_euclid(146097) * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    ((m - 1) as usize, (doy - (153 * mp + 2) / 5 + 1) as u32)
}

/// In the corner of the screen, when the window is not in front: its taskbar button flashes.
fn tell(ui: &App, _words: &str) {
    use slint::winit_030::{winit, WinitWindowAccessor};
    ui.window().with_winit_window(|w: &winit::window::Window| {
        if !w.has_focus() {
            w.request_user_attention(Some(winit::window::UserAttentionType::Informational));
        }
    });
}

#[cfg(windows)]
fn dark_title(w: &slint::winit_030::winit::window::Window) {
    use slint::winit_030::winit::raw_window_handle::{HasWindowHandle, RawWindowHandle};
    #[link(name = "dwmapi", kind = "raw-dylib")]
    extern "system" {
        fn DwmSetWindowAttribute(h: isize, attr: u32, v: *const i32, n: u32) -> i32;
    }
    if let Ok(RawWindowHandle::Win32(h)) = w.window_handle().map(|h| h.as_raw()) {
        let on: i32 = 1;
        // SAFETY: the window's own handle, DWMWA_USE_IMMERSIVE_DARK_MODE (20) and a BOOL
        unsafe { DwmSetWindowAttribute(h.hwnd.get(), 20, &on, 4) };
    }
}

#[cfg(not(windows))]
fn dark_title(_w: &slint::winit_030::winit::window::Window) {}

fn open_folder(p: &Path) {
    let mut c = Command::new(if cfg!(windows) { "explorer.exe" } else { "xdg-open" });
    c.arg(p);
    let _ = c.spawn();
}

// ---- the window ---------------------------------------------------------------------------------
pub fn run(first: Option<PathBuf>) -> Result<(), String> {
    slint::BackendSelector::new().backend_name("winit".into()).select().map_err(|e| e.to_string())?;
    let ui = App::new().map_err(|e| e.to_string())?;
    let set: serde_json::Map<String, serde_json::Value> =
        std::fs::read_to_string(settings_path()).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or_default();
    let lang = match set.get("lang").and_then(|v| v.as_str()) {
        Some("uk") => 0,
        Some("en") => 1,
        _ => if system_ukrainian() { 0 } else { 1 },
    };
    ui.global::<L>().on_tr(|lang, k, a, b| {
        let args: Vec<&str> = [a.as_str(), b.as_str()].into_iter().filter(|x| !x.is_empty()).collect();
        let mut s = fill(word(lang, &k), &args);
        if k == "game" || k == "console" || k == "setup" || k == "help" {
            s = s.replace('К', "K"); // (the title font draws the Cyrillic one with an accent: the Latin one looks right)
        }
        s.into()
    });
    ui.global::<L>().set_lang(lang);
    ui.set_app_icon(app_icon());
    ui.set_cartridge(cartridge());
    ui.set_version(build::VERSION.into());
    let (tx, rx): (Sender<Msg>, Receiver<Msg>) = channel();
    let games_dir = games_dir();
    ui.set_games_dir(games_dir.display().to_string().into());
    ui.set_best(set.get("best").and_then(|v| v.as_bool()).unwrap_or(false));
    ui.set_way(match set.get("way").and_then(|v| v.as_str()) { Some("card") => 1, Some("ftp") => 2, _ => 0 });
    let st: S = Rc::new(RefCell::new(State {
        ui: ui.as_weak(), set, tx, games_dir, rom: None, info: None, log: vec![], proc: None, stopped: false, t0: Instant::now(),
        took1: 0, secs: 0, at: 0, of: 0, seen: Default::default(), out: PathBuf::new(), games: vec![], game: None, links: HashMap::new(), checks: 0,
        sending: None, getting: None, get_stopped: false, before_drag: None, get_tail: vec![],
    }));
    {
        let s = st.borrow();
        ui.set_card_path(s.get("card").into());
        ui.set_ftp_host(s.get("host").into());
        let port = s.get("port");
        ui.set_ftp_port(if port.is_empty() { "5000".into() } else { port.into() });
        s.look();
    }

    let c = st.clone();
    ui.on_go(move |i| {
        let mut s = c.borrow_mut();
        s.ui().set_page(i);
        if i == 1 && s.sending.is_none() {
            s.list_games();
        }
        if i == 2 {
            s.look();
        }
    });
    let c = st.clone();
    ui.on_speak(move |i| {
        let mut s = c.borrow_mut();
        s.ui().global::<L>().set_lang(i);
        s.keep("lang", serde_json::Value::String(if i == 0 { "uk" } else { "en" }.into()));
        s.links.clear();
        s.look();
        s.relabel();
        if !s.games.is_empty() {
            s.show_games();
        }
        let ui = s.ui();
        ui.set_sent_text("".into());
        ui.set_bad("".into());
    });
    let c = st.clone();
    ui.on_browse(move || {
        let busy = { let s = c.borrow(); s.proc.is_some() || s.sending.is_some() };
        if busy {
            return;
        }
        let words = { c.borrow().w().t("dump") };
        let from = c.borrow().rom.as_ref().and_then(|r| r.parent().map(Path::to_path_buf));
        let mut d = rfd::FileDialog::new().set_title(words).add_filter("Nintendo DS", &["nds"]).add_filter("*", &["*"]);
        if let Some(f) = from {
            d = d.set_directory(f);
        }
        if let Some(p) = d.pick_file() {
            c.borrow_mut().choose(p);
        }
    });
    let c = st.clone();
    ui.on_named(move |_| c.borrow().named());
    let c = st.clone();
    ui.on_set_best(move |on| c.borrow_mut().keep("best", serde_json::Value::Bool(on)));
    let c = st.clone();
    ui.on_build(move || c.borrow_mut().build());
    let c = st.clone();
    ui.on_stop(move || c.borrow_mut().stop());
    let c = st.clone();
    ui.on_copy_log(move || {
        let s = c.borrow();
        let ui = s.ui();
        if !copy_text(&ui, &s.log.join("\n")) {
            return;
        }
        ui.set_copied(true);
        let w = ui.as_weak();
        Timer::single_shot(Duration::from_millis(1500), move || { if let Some(u) = w.upgrade() { u.set_copied(false); } });
    });
    let c = st.clone();
    ui.on_open_folder(move || {
        if let Some(d) = c.borrow().out.parent() {
            open_folder(d);
        }
    });
    let c = st.clone();
    ui.on_to_console(move || {
        let mut s = c.borrow_mut();
        if s.sending.is_some() {
            s.ui().set_page(1); // (what is being sent stays chosen)
            return;
        }
        s.game = Some(s.out.clone());
        s.list_games();
        let ui = s.ui();
        ui.set_sent_text("".into());
        ui.set_page(1);
    });
    let c = st.clone();
    ui.on_another(move || {
        let mut s = c.borrow_mut();
        s.rom = None;
        s.ui().set_stage("empty".into());
    });
    let c = st.clone();
    ui.on_options(move || c.borrow().ui().set_stage("chosen".into()));
    let c = st.clone();
    ui.on_pick_game(move |i| {
        let mut s = c.borrow_mut();
        if s.sending.is_some() {
            return;
        }
        s.game = s.games.get(i as usize).map(|g| g.path.clone());
        s.ui().set_chosen_game(i);
        s.ui().set_sent_text("".into());
        s.foot();
    });
    let c = st.clone();
    ui.on_pick_way(move |i| {
        let mut s = c.borrow_mut();
        s.new_check();
        let ui = s.ui();
        ui.set_way(i);
        ui.set_sent_text("".into());
        s.keep("way", serde_json::Value::String(["usb", "card", "ftp"][i.clamp(0, 2) as usize].into()));
        if i == 1 {
            s.look_card();
        }
        s.foot();
    });
    let c = st.clone();
    ui.on_check_link(move || c.borrow_mut().check());
    let c = st.clone();
    ui.on_card_edited(move |t| {
        let mut s = c.borrow_mut();
        s.keep("card", serde_json::Value::String(t.trim().into()));
        s.look_card();
    });
    let c = st.clone();
    ui.on_card_browse(move || {
        let title = c.borrow().w().t("card_h");
        if let Some(d) = rfd::FileDialog::new().set_title(title).pick_folder() {
            let mut s = c.borrow_mut();
            let t = d.display().to_string();
            s.ui().set_card_path(t.clone().into());
            s.keep("card", serde_json::Value::String(t));
            s.look_card();
        }
    });
    let c = st.clone();
    ui.on_ftp_edited(move |h, p| {
        let mut s = c.borrow_mut();
        s.new_check(); // (a check of the address before is no answer for this one)
        s.keep("host", serde_json::Value::String(h.trim().into()));
        s.keep("port", serde_json::Value::String(p.trim().into()));
        let w = s.w();
        s.linked(2, w.t("unchecked"), "");
    });
    let c = st.clone();
    ui.on_send(move || c.borrow_mut().send());
    let c = st.clone();
    ui.on_cancel_send(move || {
        if let Some(sd) = &c.borrow().sending {
            let job = sd.job.clone();
            std::thread::spawn(move || job.cancel());
        }
    });
    let c = st.clone();
    ui.on_get_tools(move || c.borrow_mut().get_tools());
    let c = st.clone();
    ui.on_stop_getting(move || {
        let mut s = c.borrow_mut();
        s.get_stopped = true;
        if let Some(p) = s.getting.as_mut() {
            kill_tree(p);
            // (killed, it could not remove its temporary folders: they go here, once it has ended)
            let _ = p.wait();
            nds_build::toolchain::forget_run(&nds_build::toolchain::default_dir(), p.id());
        }
    });

    // files dragged over the window from Explorer
    {
        use slint::winit_030::{winit::event::WindowEvent, EventResult, WinitWindowAccessor};
        let c = st.clone();
        let mut dark = false;
        ui.window().on_winit_window_event(move |win, e| {
            // a dark title bar, as the window is: at its first event, once the system's window is there
            if !dark {
                dark = true;
                win.with_winit_window(|w: &slint::winit_030::winit::window::Window| dark_title(w));
            }
            let Ok(mut s) = c.try_borrow_mut() else { return EventResult::Propagate };
            let ui = s.ui();
            let free = s.proc.is_none() && s.sending.is_none();
            match e {
                WindowEvent::HoveredFile(p) if free => {
                    if s.before_drag.is_none() {
                        s.before_drag = Some((ui.get_page(), ui.get_stage()));
                    }
                    ui.set_page(0);
                    if ui.get_stage() == "chosen" || ui.get_stage() == "done" || ui.get_stage() == "error" {
                        ui.set_stage("empty".into());
                    }
                    let w = s.w();
                    let size = std::fs::metadata(p).map(|m| format!(" · {}", w.f("mb", &[&(m.len() >> 20).to_string()]))).unwrap_or_default();
                    ui.set_drag_words(format!("{}{size}", p.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default()).into());
                    ui.set_drag_hot(true);
                }
                WindowEvent::HoveredFileCancelled => {
                    ui.set_drag_hot(false);
                    if let Some((page, st)) = s.before_drag.take() {
                        ui.set_page(page);
                        ui.set_stage(st);
                    }
                }
                WindowEvent::DroppedFile(p) if free => {
                    ui.set_drag_hot(false);
                    s.before_drag = None;
                    s.choose(p.clone());
                }
                _ => {}
            }
            EventResult::Propagate
        });
    }

    // the background's news, ten times a second
    let c = st.clone();
    let pump = Timer::default();
    let mut ticks = 0u32;
    pump.start(TimerMode::Repeated, Duration::from_millis(100), move || {
        let Ok(mut s) = c.try_borrow_mut() else { return };
        while let Ok(m) = rx.try_recv() {
            match m {
                Msg::Line(l) => s.said(l),
                Msg::Over(code) => s.ended(code),
                Msg::GotLine(l) => s.got_line(l),
                Msg::GotOver(_) => s.got_over(),
                Msg::Link(_, n, _, _) if n != s.checks => {}
                Msg::Link(way, _, k, kind) => {
                    let w = s.w();
                    let t = match k.split_once('\t') { Some((k, a)) => w.f(k, &[a]), None => w.t(&k) };
                    s.linked(way, t, &kind);
                }
                Msg::Sent(r) => s.sent(r),
            }
        }
        ticks += 1;
        if ticks % 5 == 0 || s.proc.is_some() {
            s.beat();
        }
    });

    if let Some(p) = first {
        st.borrow_mut().choose(p);
    }
    ui.run().map_err(|e| e.to_string())?;
    // the window closed: what runs in the background stops with it
    let mut s = st.borrow_mut();
    if let Some(p) = s.proc.as_mut() {
        kill_tree(p);
    }
    if let Some(p) = s.getting.as_mut() {
        kill_tree(p);
        let _ = p.wait();
        nds_build::toolchain::forget_run(&nds_build::toolchain::default_dir(), p.id());
    }
    if let Some(sd) = s.sending.as_mut() {
        // (its end runs to the end: an FTP sending puts back the older game it set aside, a card's removes its part)
        sd.job.cancel();
        if let Some(t) = sd.thread.take() {
            let _ = t.join();
        }
    }
    Ok(())
}

/// The text on the clipboard (Windows's own, as Unicode text), the window its owner; whether it is there.
#[cfg(windows)]
fn copy_text(ui: &App, t: &str) -> bool {
    use slint::winit_030::winit::raw_window_handle::{HasWindowHandle, RawWindowHandle};
    use slint::winit_030::WinitWindowAccessor;
    #[link(name = "user32")]
    extern "system" {
        fn OpenClipboard(w: isize) -> i32;
        fn EmptyClipboard() -> i32;
        fn SetClipboardData(f: u32, h: *mut std::ffi::c_void) -> *mut std::ffi::c_void;
        fn CloseClipboard() -> i32;
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GlobalAlloc(f: u32, n: usize) -> *mut std::ffi::c_void;
        fn GlobalLock(h: *mut std::ffi::c_void) -> *mut std::ffi::c_void;
        fn GlobalUnlock(h: *mut std::ffi::c_void) -> i32;
        fn GlobalFree(h: *mut std::ffi::c_void) -> *mut std::ffi::c_void;
    }
    // (an owner: with none, EmptyClipboard leaves the clipboard no one's and SetClipboardData fails)
    let hwnd = ui.window().with_winit_window(|w: &slint::winit_030::winit::window::Window| match w.window_handle().map(|h| h.as_raw()) {
        Ok(RawWindowHandle::Win32(h)) => h.hwnd.get(),
        _ => 0,
    }).unwrap_or(0);
    if hwnd == 0 {
        return false;
    }
    let w: Vec<u16> = t.replace('\n', "\r\n").encode_utf16().chain([0]).collect();
    // SAFETY: a movable global block of the text's size, filled while locked; the clipboard owns it once set
    unsafe {
        let h = GlobalAlloc(0x0002, w.len() * 2); // GMEM_MOVEABLE
        if h.is_null() {
            return false;
        }
        let p = GlobalLock(h) as *mut u16;
        if p.is_null() {
            GlobalFree(h);
            return false;
        }
        std::ptr::copy_nonoverlapping(w.as_ptr(), p, w.len());
        GlobalUnlock(h);
        if OpenClipboard(hwnd) == 0 {
            GlobalFree(h);
            return false;
        }
        EmptyClipboard();
        let ok = !SetClipboardData(13, h).is_null(); // CF_UNICODETEXT
        if !ok {
            GlobalFree(h); // (not taken: still ours)
        }
        CloseClipboard();
        ok
    }
}

#[cfg(not(windows))]
fn copy_text(_ui: &App, _t: &str) -> bool {
    false
}
