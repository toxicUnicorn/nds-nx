//! Your own DS dump → a Switch homebrew (what tools/build.py did): the recompiler run, the C++ compiled with
//! the Switch's compiler (only what changed: a second build of a game is quick), the .nro written.
//!
//! Its lines on stdout are what the window follows: "overlay N:" while the recompiler works, "== building the .nro",
//! then "[done/all] file" for each file compiled.
use crate::{buildid, icon, nro, rominfo};
use nds_core::recompile::{self, Options};
use nds_core::rom::Rom;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Mutex;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
const SHADERS: [(&str, &str); 29] = [("full_vsh", "vert"), ("render_vsh", "vert"), ("render_fsh", "frag"), ("render_w_fsh", "frag"), ("render_s_fsh", "frag"),
                                    ("clear_fsh", "frag"), ("fog_only_fsh", "frag"), ("edge_fsh", "frag"), ("edge_fog_fsh", "frag"), ("comp_fsh", "frag"), ("ovl_fsh", "frag"),
                                    ("render_sn_fsh", "frag"), ("render_st_fsh", "frag"), ("render_stt_fsh", "frag"), ("render_t_fsh", "frag"), ("render_tt_fsh", "frag"),
                                    ("render_a_fsh", "frag"), ("render_at_fsh", "frag"), ("render_wa_fsh", "frag"), ("render_wat_fsh", "frag"),
                                    ("render_osn_fsh", "frag"), ("render_ost_fsh", "frag"), ("render_ostt_fsh", "frag"), ("render_ot_fsh", "frag"), ("render_ott_fsh", "frag"),
                                    ("render_oa_fsh", "frag"), ("render_oat_fsh", "frag"), ("render_owa_fsh", "frag"), ("render_owat_fsh", "frag")];
/// A shader made of another's source with these defined (as 1, or as what is said); the last ones are the 3D's for most
/// polygons (display_dk.cpp, kind_of).
const MADE: [(&str, &str, &str); 24] = [("render_w_fsh", "render_fsh", "WBUFFER"), ("render_s_fsh", "render_fsh", "SOLID"), ("clear_fsh", "fog_fsh", "CLEAR"),
                                       ("fog_only_fsh", "fog_fsh", "FOG"), ("edge_fsh", "fog_fsh", "EDGES"), ("edge_fog_fsh", "fog_fsh", "EDGES FOG"),
                                       ("render_sn_fsh", "render_fsh", "KIND=0 SOLID"), ("render_st_fsh", "render_fsh", "KIND=1 SOLID"), ("render_stt_fsh", "render_fsh", "KIND=1 SOLID TURNED"),
                                       ("render_t_fsh", "render_fsh", "KIND=1"), ("render_tt_fsh", "render_fsh", "KIND=1 TURNED"), ("render_a_fsh", "render_fsh", "KIND=2"),
                                       ("render_at_fsh", "render_fsh", "KIND=2 TURNED"), ("render_wa_fsh", "render_fsh", "KIND=2 WBUFFER"), ("render_wat_fsh", "render_fsh", "KIND=2 WBUFFER TURNED"),
                                       ("render_osn_fsh", "render_fsh", "KIND=0 SOLID TOON"), ("render_ost_fsh", "render_fsh", "KIND=1 SOLID TOON"), ("render_ostt_fsh", "render_fsh", "KIND=1 SOLID TURNED TOON"),
                                       ("render_ot_fsh", "render_fsh", "KIND=1 TOON"), ("render_ott_fsh", "render_fsh", "KIND=1 TURNED TOON"), ("render_oa_fsh", "render_fsh", "KIND=2 TOON"),
                                       ("render_oat_fsh", "render_fsh", "KIND=2 TURNED TOON"), ("render_owa_fsh", "render_fsh", "KIND=2 WBUFFER TOON"), ("render_owat_fsh", "render_fsh", "KIND=2 WBUFFER TURNED TOON")];
const RUNTIME: &str = "core interp machine bios mmio system video gpu2d gx png cart spi sound input";
const PLATFORM: &str = "main_switch display_dk menu audio_switch coro_a64";
const EXE: &str = if cfg!(windows) { ".exe" } else { "" };

/// Where nds-nx keeps what it fetches and builds: %LOCALAPPDATA%/nds-nx, ~/.nds-nx elsewhere.
pub fn home() -> PathBuf {
    if cfg!(windows) {
        PathBuf::from(std::env::var("LOCALAPPDATA").unwrap_or_default()).join("nds-nx")
    } else {
        PathBuf::from(std::env::var("HOME").unwrap_or_default()).join(".nds-nx")
    }
}

/// The folder with the runtime's sources (ndskit/runtime, platform/switch): NDS_NX_ROOT, else the first folder up
/// from the program's own (then from the current one) that has them.
pub fn root() -> Option<PathBuf> {
    if let Some(r) = std::env::var_os("NDS_NX_ROOT") {
        return Some(r.into());
    }
    let has = |d: &Path| d.join("ndskit").join("runtime").join("arm.h").exists();
    let from = [std::env::current_exe().ok().and_then(|e| e.parent().map(Path::to_path_buf)), std::env::current_dir().ok()];
    from.into_iter().flatten().find_map(|d| d.ancestors().find(|a| has(a)).map(Path::to_path_buf))
}

/// Calls that pass through display_dk.cpp first (__wrap_...): what the console says of a GPU fault, and deko3d's own end of
/// the program. The same in tools/build.py (tests/abi.py).
const WRAPS: [&str; 3] = ["nvGpuChannelGetErrorNotification", "nvGpuChannelGetErrorInfo", "diagAbortWithResult"];

/// How to call the Switch's compiler.
pub struct Compiler {
    pub devkitpro: bool,
    pub dir: PathBuf,
    pub gxx: PathBuf,
    pub compile: Vec<String>,
    pub link: Vec<String>,
    pub before: Vec<String>,
    pub libs: Vec<String>,
    /// where it puts what it makes on the way, when not where the system says
    pub tmp: Option<PathBuf>,
}

impl Compiler {
    fn command(&self, launcher: Option<&PathBuf>) -> Command {
        let mut c = match launcher {
            Some(l) => { let mut c = Command::new(l); c.arg(&self.gxx); c }
            None => Command::new(&self.gxx),
        };
        if let Some(t) = &self.tmp {
            c.env("TMP", t).env("TEMP", t).env("TMPDIR", t);
        }
        hide(&mut c);
        c
    }
}

/// The same folder, there already, by a path of English letters alone, where Windows keeps such a name for it (1234~1). The
/// compiler and the linker open files by the system's own letters, or by English ones only: under C:/Users/Іван they find
/// nothing. As it is where there is no such name, or no need of one.
fn plain(p: &Path) -> PathBuf {
    #[cfg(windows)]
    if !s(p).is_ascii() {
        use std::os::windows::ffi::{OsStrExt, OsStringExt};
        #[link(name = "kernel32")]
        extern "system" {
            fn GetShortPathNameW(long: *const u16, short: *mut u16, room: u32) -> u32;
        }
        let mut out = PathBuf::new();
        for part in p.components() {
            out.push(part);
            if part.as_os_str().to_string_lossy().is_ascii() {
                continue;
            }
            let long: Vec<u16> = out.as_os_str().encode_wide().chain([0]).collect();
            let mut short = vec![0u16; 1024];
            // SAFETY: both are ours, ended by a 0 or as long as said
            let n = unsafe { GetShortPathNameW(long.as_ptr(), short.as_mut_ptr(), short.len() as u32) } as usize;
            if n > 0 && n < short.len() {
                if let Some(name) = Path::new(&std::ffi::OsString::from_wide(&short[..n])).file_name() {
                    out.set_file_name(name);
                }
            }
        }
        return out;
    }
    p.to_path_buf()
}

/// Whether the compiler can open what lies there: on Windows, whether the system's own letters (its ANSI code page) can say
/// the path.
fn sayable(p: &Path) -> bool {
    #[cfg(windows)]
    if !s(p).is_ascii() {
        use std::os::windows::ffi::OsStrExt;
        #[link(name = "kernel32")]
        extern "system" {
            fn GetACP() -> u32;
            fn WideCharToMultiByte(page: u32, flags: u32, wide: *const u16, n: i32, out: *mut u8, room: i32,
                                   default: *const u8, lost: *mut i32) -> i32;
        }
        const UTF8: u32 = 65001;
        const NO_BEST_FIT: u32 = 0x400;
        let w: Vec<u16> = p.as_os_str().encode_wide().collect();
        let mut lost = 0;
        // SAFETY: as long as said; with no room for an answer only its length is worked out
        return unsafe {
            GetACP() == UTF8 || (WideCharToMultiByte(0, NO_BEST_FIT, w.as_ptr(), w.len() as i32, std::ptr::null_mut(), 0,
                                                     std::ptr::null(), &mut lost) > 0 && lost == 0)
        };
    }
    let _ = p;
    true
}

fn s(p: &Path) -> String {
    p.to_string_lossy().replace('\\', "/")
}

/// devkitPro's own (from $DEVKITPRO, /opt/devkitpro, C:/devkitPro or ~/devkitpro), or the set `toolchain` fetches
/// into home()/toolchain: Arm's GCC in gcc/, devkitPro's libraries in libs/. None when there is none.
pub fn compiler() -> Option<Compiler> {
    let arch: Vec<String> = ["-march=armv8-a+crc+crypto", "-mtune=cortex-a57"].map(String::from).to_vec();
    let mut places: Vec<PathBuf> = vec![];
    if let Ok(d) = std::env::var("DEVKITPRO") {
        if !d.is_empty() {
            places.push(d.into());
        }
    }
    places.push("/opt/devkitpro".into());
    if cfg!(windows) {
        places.push("C:/devkitPro".into());
    }
    places.push(home().join("devkitpro"));
    for d in places {
        let d = plain(&d);
        let b = d.join("devkitA64").join("bin");
        let gxx = b.join(format!("aarch64-none-elf-g++{EXE}"));
        let nx = d.join("libnx");
        if gxx.exists() && nx.join("switch.specs").exists() {
            let mut compile = arch.clone();
            compile.extend(["-mtp=soft".into(), "-ftls-model=local-exec".into(), "-isystem".into(), s(&nx.join("include"))]);
            let mut link = arch.clone();
            link.extend(["-mtp=soft".into(), "-fPIE".into(), format!("-specs={}", s(&nx.join("switch.specs"))), format!("-L{}", s(&nx.join("lib")))]);
            return Some(Compiler { devkitpro: true, dir: d, gxx, compile, link, before: vec![],
                                   libs: ["-ldeko3d", "-lnx", "-lm"].map(String::from).to_vec(), tmp: None });
        }
    }
    let tools = plain(&home().join("toolchain"));
    let gcc = tools.join("gcc").join("bin");
    let lib = tools.join("libs");
    let gxx = gcc.join(format!("aarch64-none-elf-g++{EXE}"));
    if !(gxx.exists() && lib.join("libnx").join("switch.ld").exists()) {
        return None;
    }
    // Arm's build of the same GCC with devkitPro's headers and libraries in place of its own. Their startup
    // files and the order of the libraries are written out, as devkitPro's compiler has them built in.
    let inc = lib.join("include");
    let cxx = std::fs::read_dir(inc.join("c++")).ok()?.flatten().next()?.path();
    let own = std::fs::read_dir(tools.join("gcc").join("lib").join("gcc").join("aarch64-none-elf")).ok()?.flatten().next()?.path().join("include");
    let system = [cxx.clone(), cxx.join("aarch64-none-elf").join("pic"), cxx.join("aarch64-none-elf"), cxx.join("backward"), own, inc.clone(),
                  lib.join("libnx").join("include")];
    let crt = lib.join("gcc");
    let mut compile = arch.clone();
    compile.extend(["-nostdinc".into(), "-nostdinc++".into(), "-fno-use-cxa-atexit".into()]);
    for d in &system {
        compile.extend(["-isystem".into(), s(d)]);
    }
    let mut link = arch;
    link.extend([
        "-nostdlib".into(),
        format!("-Wl,-T,{}", s(&lib.join("libnx").join("switch.ld"))),
        "-Wl,-pie,--no-dynamic-linker,--spare-dynamic-tags=0,--gc-sections,-z,text,-z,now,\
         -z,nodynamic-undefined-weak,-z,pack-relative-relocs,--build-id=sha1,--require-defined=main".into(),
        format!("-L{}", s(&lib.join("libnx").join("lib"))),
        format!("-L{}", s(&lib.join("lib"))),
        format!("-L{}", s(&crt)),
    ]);
    let libs = ["-ldeko3d", "-lnx", "-lstdc++", "-lm", "-Wl,--start-group", "-lgcc", "-lsysbase", "-lc", "-Wl,--end-group"]
        .into_iter().map(String::from).chain([s(&crt.join("crtend.o")), s(&crt.join("crtn.o"))]).collect();
    Some(Compiler { devkitpro: false, dir: tools, gxx, compile, link, before: vec![s(&crt.join("crti.o")), s(&crt.join("crtbegin.o"))], libs, tmp: None })
}

/// What to build, as build.py's options.
pub struct Request {
    pub rom: PathBuf,
    /// the file's name (games/NAME/NAME.nro); from the dump's otherwise
    pub name: Option<String>,
    pub title: Option<String>,
    pub icon: Option<PathBuf>,
    /// -O1 (the default) or -O2: twice the compile time for some 2% of speed
    pub opt: String,
    pub no_rom: bool,
    pub log: Option<PathBuf>,
    pub conservative: bool,
    pub plain: Option<PathBuf>,
    pub profile: Option<PathBuf>,
    pub jobs: usize,
    pub out: PathBuf,
    pub work: PathBuf,
}

impl Request {
    pub fn new(rom: PathBuf, root: &Path) -> Request {
        Request { rom, name: None, title: None, icon: None, opt: "-O1".into(), no_rom: false, log: None, conservative: false,
                  plain: None, profile: None, jobs: std::thread::available_parallelism().map_or(4, |n| n.get()),
                  out: root.join("games"), work: home().join("work") }
    }
}

pub fn clean(name: &str) -> String {
    let mut out = String::new();
    for c in name.chars() {
        let c = if c.is_ascii_alphanumeric() || "._-".contains(c) { c } else { '_' };
        if !(c == '_' && out.ends_with('_')) {
            out.push(c);
        }
    }
    let t = out.trim_matches(|c| "_.-".contains(c));
    if t.is_empty() { "game".into() } else { t.into() }
}

/// Whether a game's folder may take this cartridge's build: it is not there, or its cartridge.txt names this
/// cartridge, or it holds neither a cartridge.txt nor a NAME.nro (nothing in it would be replaced).
pub fn free_for(dir: &Path, name: &str, code: &str) -> bool {
    if !dir.exists() {
        return true;
    }
    match std::fs::read_to_string(dir.join("cartridge.txt")) {
        Ok(t) => t.trim() == code,
        Err(_) => !dir.join("cartridge.txt").exists() && !dir.join(format!("{name}.nro")).exists(),
    }
}

/// The name, or one with the cartridge's code (and a number) after it when its folder is there and is not this
/// cartridge's: one without a cartridge.txt that says so is someone else's.
pub fn own_name(out: &Path, name: &str, code: &str) -> String {
    let code = code.replace('\u{FFFD}', "?");
    let mine = |n: &str| free_for(&out.join(n), n, &code);
    if mine(name) {
        return name.into();
    }
    let with = clean(&format!("{name}-{code}"));
    (1..).map(|k| if k == 1 { with.clone() } else { format!("{with}-{k}") }).find(|n| mine(n)).unwrap()
}

/// The files' contents hashed, each with what it is and its length before it (a log is not a list of plain
/// functions of the same text).
fn sha_files(files: &[(&str, &Path)]) -> std::io::Result<String> {
    let mut h = Sha256::new();
    for (role, f) in files {
        let b = std::fs::read(f)?;
        h.update(format!("{role} {}\n", b.len()).as_bytes());
        h.update(b);
    }
    Ok(hex(&h.finalize()))
}

/// What a file is, for a stamp: its path, length and time (a compiler or a library replaced in place is another).
fn file_id(p: &Path) -> String {
    let m = std::fs::metadata(p).ok();
    let t = m.as_ref().and_then(|m| m.modified().ok()).and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok()).map_or(0, |d| d.as_nanos());
    format!("{}:{}:{t}", s(p), m.map_or(0, |m| m.len()))
}

/// The compiler as a stamp has it: the driver, the compiler proper it runs (cc1plus), and what it links of its
/// own without being told (its startup objects and libraries).
fn compiler_id(cc: &Compiler, launcher: &Option<PathBuf>) -> String {
    let mut id = file_id(&cc.gxx);
    if let Some(top) = cc.gxx.parent().and_then(Path::parent) {
        let exec = top.join("libexec").join("gcc").join("aarch64-none-elf");
        for v in std::fs::read_dir(&exec).into_iter().flatten().flatten() {
            id.push(' ');
            id.push_str(&file_id(&v.path().join(format!("cc1plus{EXE}"))));
        }
        // (and the -fPIC variants, in pic/, that a Switch program links)
        let gcc = top.join("lib").join("gcc").join("aarch64-none-elf");
        for v in std::fs::read_dir(&gcc).into_iter().flatten().flatten() {
            for d in [v.path(), v.path().join("pic")] {
                for f in ["crti.o", "crtbegin.o", "crtend.o", "crtn.o", "libgcc.a"] {
                    id.push(' ');
                    id.push_str(&file_id(&d.join(f)));
                }
            }
        }
        let lib = top.join("aarch64-none-elf").join("lib");
        for d in [lib.clone(), lib.join("pic")] {
            for f in ["libc.a", "libm.a", "libstdc++.a", "libsysbase.a"] {
                id.push(' ');
                id.push_str(&file_id(&d.join(f)));
            }
        }
    }
    if let Some(l) = launcher {
        id.push_str(&format!(" via {}", s(l)));
    }
    id
}

/// The files a link reads besides the objects: the -l libraries found in the -L folders, the startup objects,
/// the linker script and the specs, each as file_id has it.
fn link_inputs(words: &[String]) -> String {
    let dirs: Vec<&str> = words.iter().filter_map(|w| w.strip_prefix("-L")).collect();
    let mut ids = vec![];
    for (k, w) in words.iter().enumerate() {
        let w = w.as_str();
        if k > 0 && words[k - 1] == "-o" {
            continue; // (what it makes)
        }
        if let Some(l) = w.strip_prefix("-l") {
            for d in &dirs {
                let p = Path::new(d).join(format!("lib{l}.a"));
                if p.exists() {
                    ids.push(file_id(&p));
                    break;
                }
            }
        } else if let Some(p) = w.strip_prefix("-specs=") {
            // (the specs name the linker script beside them: switch.ld)
            ids.push(file_id(Path::new(p)));
            if let Some(d) = Path::new(p).parent() {
                ids.push(file_id(&d.join("switch.ld")));
            }
        } else if let Some(p) = w.strip_prefix("-Wl,-T,") {
            ids.push(file_id(Path::new(p)));
        } else if !w.starts_with('-') && !w.starts_with('@') && Path::new(w).is_file() {
            ids.push(file_id(Path::new(w)));
        }
    }
    ids.join("\n")
}

/// The part of their path that two folders have in common, and the way up to it from the second: ("C:/Users/x/", "../../").
/// None: they have nothing in common (two drives).
fn way_up(one: &Path, from: &Path) -> Option<(String, String)> {
    let top = from.ancestors().skip(1).find(|d| one.starts_with(d) && d.file_name().is_some())?;
    Some((s(top) + "/", "../".repeat(from.strip_prefix(top).ok()?.components().count())))
}

/// A path as a gcc response file reads it: in quotes, its backslashes and quotes escaped (a space in a user's
/// name does not cut it in two).
fn quoted(p: &str) -> String {
    format!("\"{}\"", p.replace('\\', "\\\\").replace('"', "\\\""))
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

/// {romfs path: file}. Built already in shaders/dksh; whoever changes a shader has uam (devkitPro's).
fn shaders(cc: &Compiler, root: &Path, work: &Path) -> Result<BTreeMap<String, nro::Source>, String> {
    let src = root.join("platform").join("switch").join("shaders");
    let e = |x: std::io::Error| format!("the shaders: {x}");
    let mut h = Sha256::new();
    let mut names: Vec<&str> = SHADERS.iter().map(|x| MADE.iter().find(|m| m.0 == x.0).map_or(x.0, |m| m.1)).collect();
    names.sort();
    names.dedup();
    for n in names {
        // (its lines' ends as Python's text mode reads them: a checkout with CRLF is the same shader)
        h.update(std::fs::read_to_string(src.join(format!("{n}.glsl"))).map_err(e)?.replace("\r\n", "\n").as_bytes());
    }
    let sum = hex(&h.finalize());
    let mark = src.join("dksh").join("sources.sha256");
    let fresh = std::fs::read_to_string(&mark).is_ok_and(|t| t.trim() == sum)
        && SHADERS.iter().all(|(n, _)| src.join("dksh").join(format!("{n}.dksh")).is_file());
    if !fresh {
        let uam = cc.dir.join("tools").join("bin").join(format!("uam{EXE}"));
        if !uam.exists() {
            return Err("the shaders changed (or one is missing), and only devkitPro's uam can build them".into());
        }
        for (n, stage) in SHADERS {
            let mut f = src.join(format!("{n}.glsl"));
            if let Some((_, of, with)) = MADE.iter().find(|m| m.0 == n) {
                let defines: String = with.split(' ').map(|x| match x.split_once('=') { Some((n, v)) => format!("\n#define {n} {v}"), None => format!("\n#define {x} 1") }).collect();
                let text = std::fs::read_to_string(src.join(format!("{of}.glsl"))).map_err(e)?;
                f = work.join(format!("{n}.glsl"));
                std::fs::write(&f, text.replace("#version 460", &format!("#version 460{defines}"))).map_err(e)?;
            }
            let ok = Command::new(&uam).args(["-s", stage, "-o"]).arg(src.join("dksh").join(format!("{n}.dksh"))).arg(&f)
                .status().map_err(e)?.success();
            if !ok {
                return Err(format!("uam: {n} does not build"));
            }
        }
        std::fs::write(&mark, format!("{sum}\n")).map_err(e)?;
    }
    Ok(SHADERS.iter().map(|(n, _)| (format!("/shaders/{n}.dksh"), nro::Source::File(src.join("dksh").join(format!("{n}.dksh"))))).collect())
}

/// One object to compile: from, to, its flags.
struct Job {
    src: PathBuf,
    obj: PathBuf,
    flags: Vec<String>,
}

/// The files a .d (make's form, as gcc -MD writes it) says the object was made of.
fn deps(d: &str) -> Vec<PathBuf> {
    // the target first, to its colon (a drive's colon is followed by a slash, the target's by a space or the end)
    let body = d.replace("\\\r\n", " ").replace("\\\n", " ");
    let b = body.as_bytes();
    let mut start = 0;
    for i in 0..b.len() {
        if b[i] == b':' && (i + 1 == b.len() || b[i + 1] == b' ' || b[i + 1] == b'\n' || b[i + 1] == b'\r') {
            start = i + 1;
            break;
        }
    }
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut chars = body[start..].chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\\' if chars.peek() == Some(&' ') => { cur.push(' '); chars.next(); }
            '$' if chars.peek() == Some(&'$') => { cur.push('$'); chars.next(); }
            c if c.is_whitespace() => { if !cur.is_empty() { out.push(PathBuf::from(std::mem::take(&mut cur))); } }
            c => cur.push(c),
        }
    }
    if !cur.is_empty() {
        out.push(cur.into());
    }
    out
}

fn mtime(p: &Path) -> Option<std::time::SystemTime> {
    std::fs::metadata(p).and_then(|m| m.modified()).ok()
}

/// The sums of the files' contents, each file read once in a build. The cache goes by what is in a file and not by its
/// time: a copy may keep an old time, a disk may tell times apart by whole seconds, and a spoilt file has a new one.
struct Sums(Mutex<HashMap<PathBuf, Option<String>>>, std::time::SystemTime);

impl Sums {
    fn new() -> Sums {
        Sums(Mutex::default(), std::time::SystemTime::now())
    }
    /// None: it cannot be read.
    fn of(&self, p: &Path) -> Option<String> {
        if let Some(x) = self.0.lock().unwrap().get(p) {
            return x.clone();
        }
        let x = file_sum(p);
        // (two threads may have read it at once: the first word stays)
        self.0.lock().unwrap().entry(p.into()).or_insert(x).clone()
    }
}

fn file_sum(p: &Path) -> Option<String> {
    std::fs::read(p).ok().map(|b| hex(&Sha256::digest(b)))
}

/// Whether a file in `recomp` is one the recompiler writes and the compiler reads. (Anything else there is no part of the
/// game: it is neither compiled nor taken away.)
fn is_generated(p: &Path) -> bool {
    let n = p.file_name().unwrap_or_default().to_string_lossy();
    n == "modules.cpp" || n.starts_with("p_") && (n.ends_with(".cpp") || n.ends_with(".h"))
}

/// Every such file by name and content: .done has it, so that one that is gone, changed or more is noticed.
fn written(recomp: &Path) -> std::io::Result<String> {
    let mut l = vec![];
    for e in std::fs::read_dir(recomp)? {
        let e = e?;
        if is_generated(&e.path()) {
            l.push(format!("{} {}", e.file_name().to_string_lossy(), hex(&Sha256::digest(std::fs::read(e.path())?))));
        }
    }
    l.sort();
    Ok(stamp(&l))
}

/// What a step was made by: its command line, hashed.
fn stamp(words: &[String]) -> String {
    let mut h = Sha256::new();
    for w in words {
        h.update(w.as_bytes());
        h.update([0]);
    }
    hex(&h.finalize())
}

/// What the object's .o.cmd has to say for it to be used again: `line` (what it is compiled by), its own sum, and that
/// of the source and all else its .d names. None: something of it is not there.
fn state(j: &Job, line: &str, sums: &Sums) -> Option<String> {
    let list = deps(&std::fs::read_to_string(j.obj.with_extension("o.d")).ok()?);
    // (a .d that names nothing is cut short: it tells nothing of what the object was made of)
    if list.is_empty() {
        return None;
    }
    let mut of = vec![sums.of(&j.src)?];
    for p in &list {
        of.push(s(p));
        of.push(sums.of(p)?);
    }
    Some(format!("{line}\n{}\n{}\n", file_sum(&j.obj)?, stamp(&of)))
}

fn needed(j: &Job, line: &str, sums: &Sums) -> bool {
    match std::fs::read_to_string(j.obj.with_extension("o.cmd")) {
        // (the command first: the rest is read only when it is the same)
        Ok(was) if was.lines().next() == Some(line) => state(j, line, sums).is_none_or(|now| now != was),
        _ => true,
    }
}

/// The .o.cmd of an object just compiled. Not written when something it was made of changed since the sums were
/// begun: what the compiler read may not be what was summed, and the object is compiled again the next time. (What is
/// not seen: a file first read here, which someone replaced while the compiler ran by another of an old time.)
fn finished(j: &Job, line: &str, sums: &Sums) {
    let list = std::fs::read_to_string(j.obj.with_extension("o.d")).map(|d| deps(&d)).unwrap_or_default();
    if let Some(now) = state(j, line, sums) {
        if !list.iter().any(|p| mtime(p).is_none_or(|m| m > sums.1)) {
            let _ = std::fs::write(j.obj.with_extension("o.cmd"), now);
        }
    }
}

/// Compiles what changed on `jobs` cores; false (its message said) when one does not.
fn compile_all(cc: &Compiler, launcher: &Option<PathBuf>, list: &[Job], jobs: usize, devkitpro_env: &Option<PathBuf>,
               say: &(dyn Fn(&str) + Sync)) -> bool {
    let sums = Sums::new();
    let command = |j: &Job| {
        let mut words: Vec<String> = vec![];
        words.extend(j.flags.iter().cloned());
        words.extend(["-MD".into(), "-MF".into(), s(&j.obj.with_extension("o.d")), "-c".into(), s(&j.src), "-o".into(), s(&j.obj)]);
        words
    };
    let id = compiler_id(cc, launcher);
    let mut todo: Vec<(&Job, Vec<String>, String)> = list.iter()
        .map(|j| { let w = command(j); let mut v = w.clone(); v.push(id.clone()); let line = stamp(&v); (j, w, line) })
        .collect();
    // (every object is read: on all the cores)
    let old: Vec<AtomicBool> = todo.iter().map(|_| AtomicBool::new(false)).collect();
    let next = AtomicUsize::new(0);
    std::thread::scope(|sc| {
        for _ in 0..jobs.max(1).min(todo.len()) {
            sc.spawn(|| loop {
                let k = next.fetch_add(1, Ordering::Relaxed);
                let Some((j, _, line)) = todo.get(k) else { return };
                old[k].store(needed(j, line, &sums), Ordering::Relaxed);
            });
        }
    });
    let mut k = old.iter();
    todo.retain(|_| k.next().unwrap().load(Ordering::Relaxed));
    let (next, done, failed) = (AtomicUsize::new(0), AtomicUsize::new(0), AtomicBool::new(false));
    let out = Mutex::new(());
    std::thread::scope(|sc| {
        for _ in 0..jobs.max(1).min(todo.len().max(1)) {
            sc.spawn(|| loop {
                if failed.load(Ordering::Relaxed) {
                    return;
                }
                let k = next.fetch_add(1, Ordering::Relaxed);
                let Some((j, words, line)) = todo.get(k) else { return };
                let _ = std::fs::remove_file(j.obj.with_extension("o.cmd"));
                let mut c = cc.command(launcher.as_ref());
                c.args(words);
                if let Some(d) = devkitpro_env {
                    c.env("DEVKITPRO", s(d));
                }
                let r = c.output();
                if r.as_ref().is_ok_and(|o| o.status.success()) {
                    finished(j, line, &sums);
                }
                let _held = out.lock().unwrap();
                match r {
                    Ok(o) if o.status.success() => {
                        let n = done.fetch_add(1, Ordering::Relaxed) + 1;
                        say(&format!("[{n}/{}] {}", todo.len(), j.src.file_name().unwrap_or_default().to_string_lossy()));
                        let warn = String::from_utf8_lossy(&o.stderr);
                        if !warn.trim().is_empty() {
                            say(warn.trim_end());
                        }
                    }
                    Ok(o) => {
                        failed.store(true, Ordering::Relaxed);
                        say(&format!("FAILED: {}", s(&j.src)));
                        say(String::from_utf8_lossy(&o.stderr).trim_end());
                    }
                    Err(e) => {
                        failed.store(true, Ordering::Relaxed);
                        say(&format!("{}: {e}", s(&cc.gxx)));
                    }
                }
            });
        }
    });
    !failed.load(Ordering::Relaxed)
}

/// No console window for each compiler run started from the window, on Windows.
fn hide(c: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    #[cfg(not(windows))]
    let _ = c;
}

/// The path as the disk has it: links followed as far as it exists, "." and ".." worked out; for comparisons.
fn real_path(p: &Path) -> std::io::Result<PathBuf> {
    let mut at = PathBuf::new();
    for c in std::path::absolute(p)?.components() {
        match c {
            std::path::Component::ParentDir => { at.pop(); }
            std::path::Component::CurDir => {}
            c => at.push(c),
        }
        if let Ok(real) = std::fs::canonicalize(&at) {
            at = real;
        }
    }
    // (Windows tells no names apart by their case)
    Ok(if cfg!(windows) { at.to_string_lossy().to_lowercase().into() } else { at })
}

/// The games' folder and the work folder must be apart: work folders are taken away when they grow too large, and a
/// finished game must not lie in one (nor the work among the games).
fn apart(out: &Path, work: &Path) -> Result<(), String> {
    let e = |p: &Path, x: std::io::Error| format!("{}: {x}", p.display());
    let (o, w) = (real_path(out).map_err(|x| e(out, x))?, real_path(work).map_err(|x| e(work, x))?);
    if o.starts_with(&w) || w.starts_with(&o) {
        return Err(format!("--out ({}) and --work ({}) are the same folder, or one is in the other: give two apart (what is \
                            in the work folder is taken away when it grows too large)", out.display(), work.display()));
    }
    Ok(())
}

/// The game built: its .nro. `say` gets the lines the window follows.
pub fn build(a: &Request, say: &(dyn Fn(&str) + Sync)) -> Result<PathBuf, String> {
    apart(&a.out, &a.work)?;
    let root = plain(&root().ok_or("the runtime's sources are not found (ndskit/runtime): NDS_NX_ROOT=the folder that has them")?);
    let info = rominfo::read(&a.rom).map_err(|e| format!("{}: {e}", a.rom.display()))?;
    let mut cc = compiler().ok_or("the Switch's compiler is not here: nds-nx toolchain")?;
    let stem = a.rom.file_stem().map(|x| x.to_string_lossy().to_string()).unwrap_or_default();
    let mut name = clean(a.name.as_deref().unwrap_or(&stem));
    if a.name.is_none() {
        let latin = |t: &str| t.chars().any(|c| c.is_ascii_alphanumeric());
        if !latin(&stem) {
            // a file's name of no Latin letter or digit (Cyrillic, Japanese...): the cartridge's own title, else its code
            let title: String = info.title.chars().take(32).collect();
            name = clean(if latin(&title) { &title } else { &info.code });
        }
        name = own_name(&a.out, &name, &info.code);
    }
    let title = a.title.clone().unwrap_or(info.title.clone()).trim().to_string();
    let work = std::path::absolute(&a.work).map_err(|e| e.to_string())?.join(&name);
    let (recomp, build) = (work.join("recomp"), work.join("build"));
    let io = |e: std::io::Error| e.to_string();
    std::fs::create_dir_all(&recomp).map_err(io)?;
    std::fs::create_dir_all(&build).map_err(io)?;
    let (recomp, build) = (plain(&recomp), plain(&build));
    if let Some(p) = [&cc.dir, &root, &recomp, &build].into_iter().find(|p| !sayable(p)) {
        return Err(format!("the compiler cannot open {}: Windows keeps no short name for a folder in it, and its letters are not \
                            the system's own. Use a folder with English letters", s(p)));
    }
    if cfg!(windows) && !s(&std::env::temp_dir()).is_ascii() {
        cc.tmp = Some(build.clone());
    }
    // one build of a name at a time: two would share its folder (held to the end; the system lets go of it when
    // the process ends, however it ends)
    let lock = std::fs::OpenOptions::new().create(true).truncate(false).write(true).open(work.join(".lock")).map_err(io)?;
    lock.try_lock().map_err(|_| format!("another build of {name} is going on (its folder: {})", work.display()))?;
    // ... and of its output (another work folder may build into the same one), held the same way, in home()
    let dir = std::path::absolute(&a.out).map_err(io)?.join(&name);
    let locks = home().join("locks");
    std::fs::create_dir_all(&locks).map_err(io)?;
    let mut h = Sha256::new();
    h.update(s(&dir).to_lowercase().as_bytes());
    let out_lock = std::fs::OpenOptions::new().create(true).truncate(false).write(true)
        .open(locks.join(format!("{}.lock", &hex(&h.finalize())[..16]))).map_err(io)?;
    out_lock.try_lock().map_err(|_| format!("another build into {} is going on", dir.display()))?;

    // the C++ again only when the recompiler, the dump or what it was told changed
    let me = std::env::current_exe().map_err(io)?;
    let mut inputs: Vec<(&str, &Path)> = vec![("recompiler", &me), ("rom", &a.rom)];
    for (role, p) in [("log", &a.log), ("plain", &a.plain), ("profile", &a.profile)] {
        if let Some(p) = p {
            inputs.push((role, p));
        }
    }
    let mut sum = sha_files(&inputs).map_err(io)?;
    if a.conservative {
        sum.push_str(" literals read");
    }
    let done = recomp.join(".done");
    let as_it_was = |t: String| t.strip_prefix(&sum).is_some_and(|r| r.strip_prefix('\n').is_some_and(|r| written(&recomp).is_ok_and(|w| w == r)));
    if std::fs::read_to_string(&done).is_ok_and(as_it_was) {
        say(&format!("== {title}: already recompiled"));
    } else {
        say(&format!("== recompiling {title}"));
        if done.exists() {
            // (one that stays would say a later, other recompile's files are this one's)
            std::fs::remove_file(&done).map_err(io)?;
        }
        let mut opt = Options { jobs: a.jobs, ..Options::default() };
        if let Some(l) = &a.log {
            recompile::entries_from_log(&std::fs::read_to_string(l).map_err(io)?, &mut opt.entries);
        }
        if a.conservative {
            opt.opts = opt.opts.without("all").map_err(|e| e.to_string())?;
        }
        if let Some(p) = &a.plain {
            for w in std::fs::read_to_string(p).map_err(io)?.split_whitespace() {
                opt.plain.push(u32::from_str_radix(w, 16).map_err(|e| format!("{}: {e}", p.display()))?);
            }
        }
        let data = std::fs::read(&a.rom).map_err(io)?;
        if let Some(p) = &a.profile {
            match recompile::Profile::read(&std::fs::read_to_string(p).map_err(io)?, &data, &mut opt.entries) {
                Ok(x) => opt.profile = x,
                Err(why) => say(&format!("{}: not used: {why}; built without a profile", p.display())),
            }
        }
        let rom = Rom::new(data).map_err(|e| e.to_string())?;
        let mut log = |s: String| say(&s);
        recompile::cartridge(&rom, &recomp, &opt, &mut log).map_err(|e| e.to_string())?;
        std::fs::write(&done, format!("{sum}\n{}", written(&recomp).map_err(io)?)).map_err(io)?;
    }
    buildid::contract(&root, &recomp)?;

    let mut pic = a.icon.clone();
    if pic.is_none() {
        if let Some(art) = &info.icon {
            let p = work.join("icon.jpg");
            std::fs::write(&p, icon::jpeg(icon::SIZE, icon::SIZE, &icon::picture(art), 92)).map_err(io)?;
            pic = Some(p);
        }
    }
    say("== building the .nro");
    let mut files = shaders(&cc, &root, &work)?;

    // what is compiled, and how (as build.py's build.ninja had it)
    let rt = root.join("ndskit").join("runtime");
    let here = root.join("platform").join("switch");
    let mut base = cc.compile.clone();
    base.extend(["-ffunction-sections", "-fdata-sections", "-D__SWITCH__", "-DNDEBUG", "-DNDS_NO_DEBUG", "-std=gnu++20"].map(String::from));
    base.push(format!("-I{}", s(&rt)));
    let mut game = base.clone();
    // what is hardly ever run is put apart from the rest (arm.h: ARM_COLD, ARM_UNLIKELY): an eighth less to go through the
    // console's instruction cache
    // (hidden, all in one program: its data is found from where the code is, not by a table of addresses read first each time)
    game.extend(["-fPIE", "-fvisibility=hidden", &a.opt, "-freorder-blocks", "-freorder-blocks-and-partition", "-g0", "-Wno-unused-label", "-Wno-unused-variable",
                 "-Wno-unused-but-set-variable"].map(String::from));
    let mut hot: Vec<String> = game.iter().filter(|x| !["-O0", "-O1", "-Os"].contains(&x.as_str())).cloned().collect();
    hot.push("-O2".into());
    let mut own = base.clone();
    own.extend(["-fPIE".into(), "-fvisibility=hidden".into(), "-O2".into()]);
    let mut fast = own.clone();
    fast.push("-O3".into());
    let (nx, gm) = (build.join("nx"), build.join("game"));
    std::fs::create_dir_all(&nx).map_err(io)?;
    std::fs::create_dir_all(&gm).map_err(io)?;
    let mut list = vec![];
    for n in PLATFORM.split(' ') {
        list.push(Job { src: here.join(format!("{n}.cpp")), obj: nx.join(format!("{n}.o")), flags: own.clone() });
    }
    for n in RUNTIME.split(' ') {
        // gpu2d: its lines as vectors
        list.push(Job { src: rt.join(format!("{n}.cpp")), obj: nx.join(format!("{n}.o")), flags: if n == "gpu2d" { fast.clone() } else { own.clone() } });
    }
    if !cc.devkitpro {
        // what devkitPro's linker makes of --nx-module-name
        let m = build.join("module_name.cpp");
        let text = "__attribute__((section(\".nx-module-name\"), used)) static const struct { unsigned zero, size; char name[5]; } n = {0, 4, \"game\"};\n";
        if std::fs::read_to_string(&m).map_or(true, |t| t != text) {
            std::fs::write(&m, text).map_err(io)?;
        }
        list.push(Job { src: m, obj: nx.join("module_name.o"), flags: own.clone() });
    }
    // which build this is (buildid.rs): the log's `build:` line
    let rom_bytes = std::fs::read(&a.rom).map_err(io)?;
    let mut made_of = cc.compile.clone();
    made_of.extend(cc.link.iter().cloned());
    made_of.extend(cc.before.iter().cloned());
    made_of.extend(cc.libs.iter().cloned());
    made_of.push(link_inputs(&made_of));                    // (a library or the compiler replaced in place: another build)
    made_of.push(compiler_id(&cc, &None));
    let manifest = buildid::make(&root, &sum, &rom_bytes, &recomp, &a.opt, &cc.gxx, &made_of);
    drop(rom_bytes);
    let bi = build.join("build_info.cpp");
    let text = buildid::source(&manifest);
    if std::fs::read_to_string(&bi).map_or(true, |t| t != text) {
        std::fs::write(&bi, &text).map_err(io)?;
    }
    list.push(Job { src: bi, obj: nx.join("build_info.o"), flags: own.clone() });
    let mut srcs: Vec<PathBuf> = std::fs::read_dir(&recomp).map_err(io)?.flatten().map(|e| e.path())
        .filter(|p| is_generated(p) && p.extension().is_some_and(|x| x == "cpp")).collect();
    srcs.sort();
    for p in srcs {
        let n = p.file_stem().unwrap().to_string_lossy().to_string();
        let flags = if n.contains("_hot_") { hot.clone() } else { game.clone() };   // (a profile's hot code: harder)
        list.push(Job { obj: gm.join(format!("{n}.o")), src: p, flags });
    }
    let launcher = std::env::var_os("NDS_CCACHE").filter(|x| !x.is_empty()).map(PathBuf::from);
    let env = if cc.devkitpro { Some(cc.dir.clone()) } else { None };
    if !compile_all(&cc, &launcher, &list, a.jobs, &env, say) {
        return Err("a file did not compile (the lines above say why)".into());
    }

    // linked again when an object or the command changed: its objects in a list (hundreds of names do not fit a
    // command line of Windows)
    let elf = build.join("game.elf");
    let rsp = build.join("game.elf.rsp");
    let objs: String = list.iter().map(|j| quoted(&s(&j.obj)) + "\n").collect();
    let mut words: Vec<String> = cc.link.clone();
    words.push(format!("-Wl,-Map={}", s(&build.join("game.map"))));     // (kept with the ELF: diagnostics/builds/<id>/)
    words.extend(WRAPS.map(|w| format!("-Wl,--wrap={w}")));
    words.extend(["-o".into(), s(&elf)]);
    words.extend(cc.before.iter().cloned());
    words.push(format!("@{}", s(&rsp)));
    words.extend(cc.libs.iter().cloned());
    let mut of = vec![objs.clone(), link_inputs(&words), compiler_id(&cc, &None)];
    for j in &list {
        of.push(file_sum(&j.obj).ok_or_else(|| format!("{} is gone", s(&j.obj)))?);
    }
    let mut line = stamp(&words) + &stamp(&of);
    // Windows, a folder with other letters than English ones (elsewhere, and with English letters, the command is `words`)
    let (mut run, mut run_objs, mut near) = (words.clone(), objs.clone(), false);
    if cfg!(windows) && !cc.devkitpro {
        if let Some((top, up)) = way_up(&cc.dir, &build).filter(|(top, _)| !top.is_ascii()) {
            // (Windows keeps no other name for the folder: see `plain`. From the build's own folder every path is one with
            // none of the user's name in it, which is enough for the linker where the letters are the system's own)
            run = words.iter().map(|w| w.replace(&top, &up)).collect();
            run_objs = objs.replace(&top, &up);
            near = true;
        } else if !s(&home()).is_ascii() {
            // (else it looks for its own linker by the folder's long name, which `plain` keeps from it)
            run.insert(0, "-no-canonical-prefixes".into());
        }
    }
    if run != words {
        line += &stamp(&run);
    }
    let made = |sum: String| format!("{line}\n{sum}\n");
    let stale = !build.join("game.map").exists()             // (kept with the ELF: made by the same link)
        || std::fs::read_to_string(build.join("game.elf.cmd")).map_or(true, |c| file_sum(&elf).map(made) != Some(c));
    if stale {
        say("linking");
        std::fs::write(&rsp, &run_objs).map_err(io)?;
        let _ = std::fs::remove_file(build.join("game.elf.cmd"));
        let mut c = cc.command(None);
        c.args(&run);
        if near {
            c.current_dir(&build);
        }
        if let Some(d) = &env {
            c.env("DEVKITPRO", s(d));
        }
        let o = c.output().map_err(|e| format!("{}: {e}", s(&cc.gxx)))?;
        if !o.status.success() {
            say(String::from_utf8_lossy(&o.stderr).trim_end());
            return Err("the program does not link (the lines above say why)".into());
        }
        let sum = file_sum(&elf).ok_or("the linker said it was done, and there is no program")?;
        std::fs::write(build.join("game.elf.cmd"), made(sum)).map_err(io)?;
    }

    if !a.no_rom {
        files.insert("/game.nds".into(), nro::Source::File(std::path::absolute(&a.rom).map_err(io)?));
    }
    // (this cartridge's, or no one's: another's game, or a .nro of no known cartridge, is not replaced, whether
    // the name was given or chosen)
    let code = info.code.replace('\u{FFFD}', "?");
    if !free_for(&dir, &name, &code) {
        return Err(format!("{} holds another game: build this one under another name", dir.display()));
    }
    std::fs::create_dir_all(&dir).map_err(io)?;
    let out = dir.join(format!("{name}.nro"));
    nro::write(&elf, &out, &title, "nds-nx", VERSION, pic.as_deref(), &files).map_err(io)?;
    std::fs::write(dir.join("cartridge.txt"), format!("{code}\n")).map_err(io)?;
    let kept = buildid::archive(&home(), &build, &manifest, &title).map_err(io)?;
    say(&format!("== build {} (its ELF: {})", manifest["build_id"].as_str().unwrap_or(""), kept.display()));
    {   // when it was built last (prune_work): made anew, not written through a link that may be there
        let mark = work.join(".built");
        let _ = std::fs::remove_file(&mark);
        let _ = std::fs::OpenOptions::new().write(true).create_new(true).open(&mark);
    }
    let gone = prune_work(&std::path::absolute(&a.work).map_err(io)?, &work, WORK_BUDGET);
    if !gone.is_empty() {
        let names: Vec<String> = gone.iter().filter_map(|p| p.file_name()).map(|n| n.to_string_lossy().to_string()).collect();
        say(&format!("== the work folders past {} GiB, those built longest ago, taken away: {} (a build of them starts anew)",
                     WORK_BUDGET >> 30, names.join(", ")));
    }
    say(&format!("== done: {}", out.display()));
    say(&format!("   on the SD card: sdmc:/switch/{name}.nro"));
    Ok(out)
}

/// How much the games' work folders may hold together (their objects: a build of one again is quick).
pub const WORK_BUDGET: u64 = 3 << 30;

fn tree_size(p: &Path) -> u64 {
    let Ok(m) = std::fs::symlink_metadata(p) else { return 0 };
    if m.file_type().is_symlink() {
        return 0;                                                     // (a link is not followed)
    }
    if !m.is_dir() {
        return m.len();
    }
    std::fs::read_dir(p).map(|d| d.flatten().map(|e| tree_size(&e.path())).sum()).unwrap_or(0)
}

/// Whether a work folder holds what a build puts there and nothing else: no file of another name beside recomp/ and
/// build/, and no game, cartridge or save anywhere in it. What cannot be read is not known to be so.
fn only_work(p: &Path) -> bool {
    fn no_game(d: &Path) -> bool {
        let Ok(l) = std::fs::read_dir(d) else { return false };
        l.into_iter().all(|e| e.is_ok_and(|e| {
            let kept = e.path().extension().is_some_and(|x| ["nro", "nds", "sav"].iter().any(|k| x.eq_ignore_ascii_case(k)));
            !kept && e.file_type().is_ok_and(|t| !t.is_dir() || no_game(&e.path()))
        }))
    }
    let Ok(l) = std::fs::read_dir(p) else { return false };
    l.into_iter().all(|e| e.is_ok_and(|e| match e.file_name().to_str() {
        Some("recomp" | "build") => no_game(&e.path()),
        Some(".lock" | ".built" | "icon.jpg") => e.file_type().is_ok_and(|t| t.is_file()),
        Some(n) if MADE.iter().any(|m| n == format!("{}.glsl", m.0)) => e.file_type().is_ok_and(|t| t.is_file()),
        _ => false,
    }))
}

/// The work folders under root but `current`, the longest built ago first, taken away while they all hold more than
/// `budget`; only folders a build made (recomp/, build/, .lock and .built in them, no link) that hold nothing else (an
/// older version could build a game into its own work folder), and none another build holds (its .lock). What was
/// taken away.
pub fn prune_work(root: &Path, current: &Path, budget: u64) -> Vec<PathBuf> {
    // (a folder of ours: a real folder holding real recomp/, build/ and .lock, no link anywhere on the way; what cannot
    // be looked at is not taken for one)
    let ours = |p: &Path| {
        let real = |q: &Path| std::fs::symlink_metadata(q).ok().filter(|m| !m.file_type().is_symlink());
        real(p).is_some_and(|m| m.is_dir())
            && real(&p.join("recomp")).is_some_and(|m| m.is_dir())
            && real(&p.join("build")).is_some_and(|m| m.is_dir())
            && real(&p.join(".lock")).is_some_and(|m| m.is_file())
            && real(&p.join(".built")).is_some_and(|m| m.is_file())     // (written by a build of this version on)
            && only_work(p)
    };
    let free = |p: &Path| {
        std::fs::OpenOptions::new().write(true).open(p.join(".lock")).ok().filter(|l| l.try_lock().is_ok())
    };
    let mut total = tree_size(current);
    let mut others = vec![];
    for e in std::fs::read_dir(root).into_iter().flatten().flatten() {
        let p = e.path();
        if p == current || !ours(&p) {
            continue;
        }
        if e.file_name().to_string_lossy().starts_with(".gone-") {
            if let Some(_held) = free(&p) {
                let _ = std::fs::remove_dir_all(&p);                  // (one a run before could not finish taking away)
            }
            continue;
        }
        let when = std::fs::symlink_metadata(p.join(".built")).or_else(|_| std::fs::symlink_metadata(p.join("build"))).and_then(|m| m.modified());
        let size = tree_size(&p);
        total += size;
        others.push((when.unwrap_or(std::time::UNIX_EPOCH), size, p));
    }
    others.sort_by(|a, b| a.0.cmp(&b.0));
    let mut gone = vec![];
    for (_, size, p) in others {
        if total <= budget {
            break;
        }
        if !ours(&p) {
            continue;                                                 // (changed since it was looked at)
        }
        let Some(held) = free(&p) else { continue };                 // (being built now)
        // out of the way first, whole, then taken away: never half a folder left under its name. Its lock is held
        // through the move where a folder with an open file may move (Linux); on Windows it may not, so the lock is
        // let go first, and a build that opens it meanwhile keeps the folder where it is
        if cfg!(windows) {
            drop(held);
        }
        let name = p.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        let trash = root.join(format!(".gone-{name}-{}", std::process::id()));
        let moved = std::fs::rename(&p, &trash).is_ok();
        if !moved {
            continue;
        }
        let _ = std::fs::remove_dir_all(&trash);
        total = total.saturating_sub(size);
        gone.push(p);
    }
    gone
}

/// The whole of build(), step by step, with a compiler that is a script.
#[cfg(all(test, unix))]
#[path = "build_path_tests.rs"]
mod path_tests;

/// compile_all() after any order of changes, against a simple model of it.
#[cfg(all(test, unix))]
#[path = "build_order_tests.rs"]
mod order_tests;

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, SystemTime};

    #[test]
    fn work_folders_past_the_budget_go_oldest_first() {
        let root = scratch("prune");
        let make = |n: &str, bytes: usize, age: u64| {
            let d = root.join(n);
            for f in ["recomp", "build"] {
                std::fs::create_dir_all(d.join(f)).unwrap();
            }
            std::fs::write(d.join(".lock"), b"").unwrap();
            std::fs::write(d.join("build").join("o"), vec![0u8; bytes]).unwrap();
            let f = std::fs::File::create(d.join(".built")).unwrap();
            f.set_modified(SystemTime::now() - Duration::from_secs(age)).unwrap();
            d
        };
        let cur = make("now", 100, 0);
        make("old", 100, 300);
        make("older", 100, 600);
        make("new", 100, 60);
        std::fs::create_dir_all(root.join("mine")).unwrap();          // (not a work folder: left alone)
        std::fs::write(root.join("mine").join("x"), vec![0u8; 1000]).unwrap();
        let gone = prune_work(&root, &cur, 250);
        let names: Vec<_> = gone.iter().map(|p| p.file_name().unwrap().to_string_lossy().to_string()).collect();
        assert_eq!(names, ["older", "old"]);
        assert!(cur.exists() && root.join("new").exists() && root.join("mine").exists());
        let held = std::fs::OpenOptions::new().write(true).open(root.join("new").join(".lock")).unwrap();
        held.try_lock().unwrap();
        assert!(prune_work(&root, &cur, 0).is_empty(), "one being built is left");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_work_folder_with_anything_else_in_it_stays() {
        let root = scratch("mixed");
        let make = |n: &str| {
            let d = root.join(n);
            std::fs::create_dir_all(d.join("recomp")).unwrap();
            std::fs::create_dir_all(d.join("build").join("game")).unwrap();
            for f in [".lock", ".built", "icon.jpg", "render_w_fsh.glsl", "edge_fog_fsh.glsl", "build/game/a.o", "build/game.elf"] {
                std::fs::write(d.join(f), [0u8; 10]).unwrap();
            }
            d
        };
        let cur = make("now");
        let plain = make("plain");
        // what an older version left where --out was --work: the game beside its work; a file of one's own; a save
        // put into build/; a folder of one's own
        let mixed: Vec<PathBuf> = [("game", "game.nro"), ("cart", "cartridge.txt"), ("notes", "keep.txt"), ("deep", "build/game/my.SAV")]
            .iter().map(|(n, f)| { let d = make(n); std::fs::write(d.join(f), "mine").unwrap(); d }).collect();
        let other = make("other");
        std::fs::create_dir_all(other.join("photos")).unwrap();
        let named = make("named"); // (a folder by the name of a file of ours)
        std::fs::remove_file(named.join("icon.jpg")).unwrap();
        std::fs::create_dir_all(named.join("icon.jpg")).unwrap();
        std::fs::write(named.join("icon.jpg").join("keep.txt"), "mine").unwrap();
        assert_eq!(prune_work(&root, &cur, 0), [plain.clone()]);
        assert!(!plain.exists() && cur.exists() && other.join("photos").exists() && named.join("icon.jpg").join("keep.txt").exists());
        assert!(mixed.iter().all(|d| d.join("build").join("game.elf").exists()));
        assert_eq!(std::fs::read_to_string(root.join("game").join("game.nro")).unwrap(), "mine");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn the_games_and_the_work_must_be_apart() {
        let d = scratch("apart");
        let (a, b) = (d.join("a"), d.join("b"));
        std::fs::create_dir_all(&a).unwrap();
        assert!(apart(&a, &b).is_ok() && apart(&a, &d.join("ab")).is_ok(), "a name that only begins alike is another folder");
        for (o, w) in [(a.clone(), a.clone()), (a.clone(), a.join("w")), (a.join("x").join("o"), a.clone()), (a.clone(), b.join("..").join("a")),
                       (d.join(".").join("a"), a.clone())] {
            assert!(apart(&o, &w).is_err(), "{} {}", o.display(), w.display());
        }
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&a, d.join("link")).unwrap();
            assert!(apart(&d.join("link"), &a).is_err() && apart(&a, &d.join("link").join("w")).is_err());
        }
        #[cfg(windows)]
        assert!(apart(&a, &d.join("A")).is_err());
        // (refused before anything is written)
        let mut r = Request::new(d.join("none.nds"), &d);
        (r.out, r.work) = (d.join("new"), d.join("new"));
        assert!(build(&r, &|_: &str| {}).unwrap_err().contains("--work") && !d.join("new").exists());
        let _ = std::fs::remove_dir_all(&d);
    }

    fn scratch(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("nds-build-test-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    /// The file's time set to so many seconds ago.
    fn ago(p: &Path, secs: u64) {
        let f = std::fs::File::options().write(true).open(p).unwrap();
        f.set_modified(SystemTime::now() - Duration::from_secs(secs)).unwrap();
    }

    #[test]
    fn a_d_file_names_what_the_object_was_made_of() {
        let got = deps("o.o: a.cpp b.h \\\n  c\\ d.h $$x.h\n");
        assert_eq!(got, ["a.cpp", "b.h", "c d.h", "$x.h"].map(PathBuf::from));
        assert_eq!(deps("C:/w/o.o: C:/w/a.cpp C:/w/h.h"), ["C:/w/a.cpp", "C:/w/h.h"].map(PathBuf::from));
        assert!(deps("o.o:").is_empty());
        // the target alone on its line, in both kinds of line ends; a backslash or a $ that escapes nothing stays
        assert_eq!(deps("o.o:\n a.h\n"), ["a.h"].map(PathBuf::from));
        assert_eq!(deps("o.o:\r\n a.h\r\n"), ["a.h"].map(PathBuf::from));
        assert_eq!(deps("o.o: a\\b.h $x.h"), ["a\\b.h", "$x.h"].map(PathBuf::from));
    }

    #[test]
    fn a_name_is_made_safe_for_a_folder() {
        assert_eq!(clean("Mario Kart DS (USA)"), "Mario_Kart_DS_USA");
        assert_eq!(clean("../../x"), "x");
        assert_eq!(clean("Ёлка"), "game");
        assert_eq!(clean("a//b\\c"), "a_b_c");
    }

    #[test]
    fn the_linker_is_given_no_path_with_the_users_name() {
        let home = std::env::temp_dir().join("Іван").join("nds-nx");
        let (tools, build) = (home.join("toolchain"), home.join("work").join("game").join("build"));
        let (top, up) = way_up(&tools, &build).unwrap();
        assert_eq!((top.as_str(), up.as_str()), (format!("{}/", s(&home)).as_str(), "../../../"));
        assert_eq!(format!("-Wl,-T,{}", s(&tools.join("switch.ld"))).replace(&top, &up), "-Wl,-T,../../../toolchain/switch.ld");
        assert_eq!(s(&build.join("a.o")).replace(&top, &up), "../../../work/game/build/a.o");
        #[cfg(windows)]
        assert_eq!(way_up(Path::new("D:/toolchain"), Path::new("C:/work/game/build")), None);
    }

    #[test]
    fn a_stamp_keeps_the_words_apart() {
        assert_ne!(stamp(&["a b".into()]), stamp(&["a".into(), "b".into()]));
        assert_eq!(stamp(&["-O1".into()]), stamp(&["-O1".into()]));
    }

    #[test]
    fn a_link_stamp_leaves_out_what_it_makes() {
        let d = scratch("link");
        let (lib, out) = (d.join("libx.a"), d.join("game.elf"));
        std::fs::write(&lib, "lib").unwrap();
        std::fs::write(&out, "elf").unwrap();
        let words: Vec<String> = vec!["-L".to_string() + &s(&d), "-lx".into(), "-o".into(), s(&out)];
        let before = link_inputs(&words);
        assert!(before.contains("libx.a") && !before.contains("game.elf"));
        std::fs::write(&out, "another elf").unwrap(); // (the output rewritten: no relink for that)
        assert_eq!(link_inputs(&words), before);
        std::fs::write(&lib, "another lib").unwrap(); // (a library replaced: a relink)
        assert_ne!(link_inputs(&words), before);
        // an object is known by its file; an option, a list (@) and a name with no file say nothing here
        assert!(link_inputs(&[s(&out)]).contains("game.elf"));
        for w in ["-O2", "@objects.rsp", "no-such-object.o"] {
            assert_eq!(link_inputs(&[w.into()]), "", "{w}");
        }
    }

    #[test]
    fn another_cartridge_of_the_same_name_gets_its_own_folder() {
        let out = scratch("names");
        assert_eq!(own_name(&out, "game", "AMCE"), "game");
        std::fs::create_dir_all(out.join("game")).unwrap();
        std::fs::write(out.join("game").join("cartridge.txt"), "AMCE\n").unwrap();
        assert_eq!(own_name(&out, "game", "AMCE"), "game");
        assert_eq!(own_name(&out, "game", "ABCD"), "game-ABCD");
        std::fs::create_dir_all(out.join("game-ABCD")).unwrap();
        std::fs::write(out.join("game-ABCD").join("cartridge.txt"), "XXXX").unwrap();
        assert_eq!(own_name(&out, "game", "ABCD"), "game-ABCD-2");
        // a folder of someone else's (a NAME.nro, no cartridge.txt) is not taken
        std::fs::create_dir_all(out.join("mine")).unwrap();
        std::fs::write(out.join("mine").join("mine.nro"), "x").unwrap();
        assert!(!free_for(&out.join("mine"), "mine", "AMCE"));
        // one with neither is; one whose cartridge.txt cannot be read is not
        std::fs::create_dir_all(out.join("bare")).unwrap();
        assert!(free_for(&out.join("bare"), "bare", "AMCE"));
        std::fs::write(out.join("bare").join("cartridge.txt"), [0xFF, 0xFE]).unwrap();
        assert!(!free_for(&out.join("bare"), "bare", "AMCE"));
    }

    /// A compiler that writes the object and its .d (the source and h.h beside it) and counts its runs.
    #[cfg(unix)]
    fn fake_compiler(d: &Path, extra: &str) -> Compiler {
        use std::os::unix::fs::PermissionsExt;
        let gxx = d.join("g++");
        let script = format!(r#"#!/bin/sh
# {extra}
while [ $# -gt 0 ]; do
  case "$1" in -MF) dfile="$2"; shift;; -c) src="$2"; shift;; -o) obj="$2"; shift;; esac; shift
done
echo run >> "{count}"
echo obj > "$obj"
e() {{ printf '%s' "$1" | sed 's/ /\\ /g'; }}
printf '%s: %s %s\n' "$(e "$obj")" "$(e "$src")" "$(e "$(dirname "$src")/h.h")" > "$dfile"
"#, count = s(&d.join("runs")));
        std::fs::write(&gxx, script).unwrap();
        std::fs::set_permissions(&gxx, std::fs::Permissions::from_mode(0o755)).unwrap();
        Compiler { devkitpro: false, dir: d.into(), gxx, compile: vec![], link: vec![], before: vec![], libs: vec![], tmp: None }
    }

    #[cfg(unix)]
    #[test]
    fn an_object_whose_header_changed_meanwhile_is_not_finished() {
        let d = scratch("meanwhile");
        let (src, h, obj) = (d.join("a.cpp"), d.join("h.h"), d.join("a.o"));
        for p in [&src, &h, &obj] {
            std::fs::write(p, "").unwrap();
        }
        std::fs::write(d.join("a.o.d"), format!("a.o: {} {}", s(&src), s(&h))).unwrap();
        // (every time here is set, none is waited for)
        ago(&src, 50);
        ago(&h, 50);
        let j = Job { src, obj, flags: vec![] };
        let sums = Sums(Mutex::default(), SystemTime::now() - Duration::from_secs(10));
        assert!(needed(&j, "line", &sums), "it has no .o.cmd");
        std::fs::write(&h, "another").unwrap(); // (while the compiler ran)
        ago(&h, 5);
        finished(&j, "line", &sums);
        assert!(!d.join("a.o.cmd").exists());
        let sums = Sums::new(); // (the next build: the same file, changed 5 s before it)
        finished(&j, "line", &sums);
        assert!(d.join("a.o.cmd").exists() && !needed(&j, "line", &sums) && needed(&j, "another line", &sums));
    }

    #[cfg(unix)]
    #[test]
    fn only_what_changed_is_compiled_again() {
        let d = scratch("compile");
        let (src, h) = (d.join("a.cpp"), d.join("h.h"));
        std::fs::write(&src, "int a;").unwrap();
        std::fs::write(&h, "").unwrap();
        let runs = || std::fs::read_to_string(d.join("runs")).map_or(0, |t| t.lines().count());
        let job = |flags: &[&str]| vec![Job { src: src.clone(), obj: d.join("a.o"), flags: flags.iter().map(|f| f.to_string()).collect() }];
        let quiet = |_: &str| {};
        let mut cc = fake_compiler(&d, "1");
        assert!(compile_all(&cc, &None, &job(&["-O1"]), 2, &None, &quiet));
        assert_eq!(runs(), 1, "the first build compiles");
        assert!(compile_all(&cc, &None, &job(&["-O1"]), 2, &None, &quiet));
        assert_eq!(runs(), 1, "a build with nothing changed compiles nothing");
        ago(&h, 50); // (a new time alone)
        assert!(compile_all(&cc, &None, &job(&["-O1"]), 2, &None, &quiet));
        assert_eq!(runs(), 1, "a header touched");
        std::fs::write(&h, "int h;").unwrap();
        ago(&h, 500);
        assert!(compile_all(&cc, &None, &job(&["-O1"]), 2, &None, &quiet));
        assert_eq!(runs(), 2, "a header it was made of changed");
        assert!(compile_all(&cc, &None, &job(&["-O2"]), 2, &None, &quiet));
        assert_eq!(runs(), 3, "its command changed");
        std::fs::remove_file(d.join("a.o.cmd")).unwrap(); // (a build cut off while compiling it leaves none)
        assert!(compile_all(&cc, &None, &job(&["-O2"]), 2, &None, &quiet));
        assert_eq!(runs(), 4, "an object of a build cut short");
        std::fs::write(d.join("a.o.d"), "a.o:").unwrap();
        assert!(compile_all(&cc, &None, &job(&["-O2"]), 2, &None, &quiet));
        assert_eq!(runs(), 5, "a .d that names nothing");
        cc = fake_compiler(&d, "2, another compiler");
        assert!(compile_all(&cc, &None, &job(&["-O2"]), 2, &None, &quiet));
        assert_eq!(runs(), 6, "the compiler replaced");
        assert!(compile_all(&cc, &None, &job(&["-O2"]), 2, &None, &quiet));
        assert_eq!(runs(), 6, "and then nothing again");
    }
}
