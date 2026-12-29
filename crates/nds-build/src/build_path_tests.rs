//! build() from the dump to the .nro, again and again: each step changes one thing, and only the work that thing
//! asks for is done. The compiler is a script (fake_gxx.sh) that notes each of its runs; each build is a process of
//! its own (this very test program, run again), so HOME, DEVKITPRO and NDS_NX_ROOT are set for it alone and nothing
//! of the user's is read or written.
//!
//! What a step should compile is worked out here from the sources, not taken from build(); and after each step the
//! .nro must be, byte for byte, the one a build of the same things from nothing makes.
use super::*;
use crate::testing::{elf, rom, scratch, sha, tree};
use std::process::{Child, Stdio};
use std::time::{Duration, Instant, SystemTime};

const CHILD: &str = "NDS_TEST_BUILD";

/// One build as the command line would ask for it.
#[derive(Clone)]
struct Ask {
    out: PathBuf,
    work: PathBuf,
    opt: &'static str,
    log: bool,
    conservative: bool,
    jobs: usize,
}

struct Desk {
    top: PathBuf,
    ask: Ask,
    fresh: std::cell::Cell<usize>,
}

struct Built {
    /// What build() said, and its answer.
    said: Vec<String>,
    result: std::result::Result<PathBuf, String>,
    /// The sources compiled, in alphabetical order (one compiled twice is there twice), and how many links.
    compiled: Vec<String>,
    links: usize,
}

fn copy(from: &Path, to: &Path) {
    std::fs::create_dir_all(to).unwrap();
    for e in std::fs::read_dir(from).unwrap().flatten() {
        let (p, q) = (e.path(), to.join(e.file_name()));
        if p.is_dir() { copy(&p, &q) } else { std::fs::write(q, std::fs::read(&p).unwrap()).unwrap() }
    }
}

/// Every file under `d` as if it was written so many seconds ago.
fn age(d: &Path, secs: u64) {
    let when = SystemTime::now() - Duration::from_secs(secs);
    for (name, sum) in tree(d) {
        if !sum.is_empty() {
            std::fs::File::options().write(true).open(d.join(name)).unwrap().set_modified(when).unwrap();
        }
    }
}

/// The compiler put in place. A child process writes it (cp): a file this process has open for writing cannot be
/// run, and another test's child may hold a copy of that handle for a moment.
pub(super) fn install(here: &Path, gxx: &Path, version: &str) {
    let text = include_str!("fake_gxx.sh").replace("@HERE@", &s(here)).replace("@VERSION@", version);
    let plain = here.join("g++.txt");
    std::fs::write(&plain, text).unwrap();
    let ok = Command::new("install").args(["-m", "755"]).arg(&plain).arg(gxx).status().unwrap().success();
    assert!(ok, "install {}", gxx.display());
}

impl Desk {
    fn new(name: &str) -> Desk {
        let top = scratch(name);
        let here = Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(2).unwrap();
        for d in ["ndskit/runtime", "platform/switch"] {
            copy(&here.join(d), &top.join("root").join(d));
        }
        let kit = top.join("devkitpro");
        for d in ["devkitA64/bin", "libnx/lib"] {
            std::fs::create_dir_all(kit.join(d)).unwrap();
        }
        std::fs::write(kit.join("libnx/switch.specs"), "specs").unwrap();
        std::fs::write(kit.join("libnx/lib/libnx.a"), "the library").unwrap();
        install(&top, &kit.join("devkitA64/bin/aarch64-none-elf-g++"), "1");
        // the program to link into: the data's last 64 bytes, and no table of sections after them
        let mut t = elf(&[(0, vec![0xC0; 0x100], 0), (0x1000, vec![0xC1; 0x20], 0), (0x2000, vec![0; 0x80], 0x100)]);
        t[0x28..0x30].fill(0);
        t[0x3C..0x3E].fill(0);
        t.truncate(0x40 + 3 * 56 + 0x100 + 0x20 + 0x80 - 64);
        std::fs::write(top.join("template.elf"), t).unwrap();
        // this very program, without what only a debugger reads (each build sums it, as the recompiler it is)
        let me = std::env::current_exe().unwrap();
        assert!(Command::new("strip").arg("--strip-debug").arg("-o").arg(top.join("child")).arg(me).status().unwrap().success());
        std::fs::write(top.join("game.nds"), rom()).unwrap();
        std::fs::write(top.join("log.txt"), "nothing of use\n").unwrap();
        let ask = Ask { out: top.join("games"), work: top.join("work"), opt: "-O1", log: false, conservative: false, jobs: 4 };
        let d = Desk { top, ask, fresh: Default::default() };
        d.settle();
        d
    }

    /// Everything as made some time ago, the sources before the objects: what changes next is newer than both.
    fn settle(&self) {
        age(&self.top.join("root"), 200);
        if self.recomp().exists() {
            age(&self.recomp(), 200);
            age(&self.build_dir(), 100);
        }
    }

    fn recomp(&self) -> PathBuf { self.ask.work.join("game").join("recomp") }
    fn build_dir(&self) -> PathBuf { self.ask.work.join("game").join("build") }
    fn nro(&self) -> Vec<u8> { std::fs::read(self.ask.out.join("game").join("game.nro")).unwrap() }

    fn start(&self, a: &Ask) -> (Child, PathBuf) {
        self.fresh.set(self.fresh.get() + 1);
        let said = self.top.join(format!("said-{}", self.fresh.get()));
        let child = Command::new(self.top.join("child"))
            .args(["--exact", "build::path_tests::each_change_costs_its_own_work_and_no_more", "--nocapture"])
            .env(CHILD, [s(&self.top), s(&a.out), s(&a.work), a.opt.into(), a.log.to_string(), a.conservative.to_string(), a.jobs.to_string(), s(&said)].join("\n"))
            .env("HOME", self.top.join("home")).env("DEVKITPRO", self.top.join("devkitpro"))
            .env("NDS_NX_ROOT", self.top.join("root")).env("NDS_CCACHE", "")
            .stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
        (child, said)
    }

    fn end(&self, (mut child, said): (Child, PathBuf)) -> (Vec<String>, std::result::Result<PathBuf, String>) {
        assert!(child.wait().unwrap().success(), "the build's process itself failed");
        let text = std::fs::read_to_string(said).unwrap();
        let mut lines: Vec<String> = text.lines().map(String::from).collect();
        let last = lines.pop().unwrap();
        let r = match last.split_once(' ').unwrap() { ("ok", p) => Ok(p.into()), (_, e) => Err(e.into()) };
        (lines, r)
    }

    fn calls(&self) -> Vec<String> {
        std::fs::read_to_string(self.top.join("calls")).unwrap_or_default().lines().map(String::from).collect()
    }

    fn build(&self, a: &Ask) -> Built {
        let _ = std::fs::remove_file(self.top.join("calls"));
        let (said, result) = self.end(self.start(a));
        let calls = self.calls();
        let mut compiled: Vec<String> = calls.iter().filter_map(|c| c.strip_prefix("compile ")).map(String::from).collect();
        compiled.sort();
        Built { said, result, compiled, links: calls.iter().filter(|c| *c == "link").count() }
    }

    /// The .nro of the same things built from nothing, in folders of its own.
    fn anew(&self) -> Vec<u8> {
        let d = self.top.join("anew");
        let _ = std::fs::remove_dir_all(&d);
        let b = self.build(&Ask { out: d.join("games"), work: d.join("work"), ..self.ask.clone() });
        std::fs::read(b.result.unwrap()).unwrap()
    }

    /// Whether the .nro is what a build from nothing makes: Err with the two sums when it is not.
    fn as_anew(&self) -> std::result::Result<(), String> {
        let (a, b) = (self.nro(), self.anew());
        if a == b { Ok(()) } else { Err(format!("the .nro is {}, built from nothing it is {}", &sha(&a)[..12], &sha(&b)[..12])) }
    }

    /// One step: a build that succeeds, does exactly `want` (sources, links), and makes what one from nothing would.
    fn step(&self, what: &str, want: &[String], links: usize) -> Built {
        let b = self.build(&self.ask);
        assert!(b.result.is_ok(), "{what}: {:?} {:?}", b.result, b.said);
        assert_eq!((&b.compiled[..], b.links), (want, links), "{what}: what was compiled, and the links");
        self.as_anew().unwrap_or_else(|e| panic!("{what}: {e}"));
        // (for whoever looks at a run: --nocapture)
        println!("{what}: {} compiled, {links} linked, sha256 {}{}", want.len(), sha(&self.nro()),
                 if want.len() < 12 { format!(": {}", want.join(" ")) } else { String::new() });
        self.settle();
        b
    }

    /// The sources a build compiles: those of the runtime and the host it names, the C++ that was made, and build_info.
    fn sources(&self) -> Vec<String> {
        let mut all: Vec<String> = RUNTIME.split(' ').chain(PLATFORM.split(' ')).map(|n| format!("{n}.cpp")).collect();
        all.push("build_info.cpp".into());
        all.extend(self.generated());
        all.sort();
        all
    }

    fn generated(&self) -> Vec<String> {
        let mut l: Vec<String> = tree(&self.recomp()).into_iter().map(|f| f.0).filter(|n| n.ends_with(".cpp")).collect();
        l.sort();
        l
    }
}

fn said(b: &Built, line: &str) -> bool {
    b.said.iter().any(|l| l.contains(line))
}

fn just(names: &[&str]) -> Vec<String> {
    names.iter().map(|n| n.to_string()).collect()
}

/// This process is one of the builds the tests start: it does it, writes what it said, and is done.
fn child() -> bool {
    let Ok(ask) = std::env::var(CHILD) else { return false };
    let v: Vec<&str> = ask.split('\n').collect();
    let top = Path::new(v[0]);
    let mut r = Request::new(top.join("game.nds"), top);
    (r.out, r.work, r.opt, r.conservative, r.jobs) = (v[1].into(), v[2].into(), v[3].into(), v[5] == "true", v[6].parse().unwrap());
    r.log = (v[4] == "true").then(|| top.join("log.txt"));
    let lines = Mutex::new(String::new());
    let answer = build(&r, &|l: &str| *lines.lock().unwrap() += &format!("{l}\n"));
    let last = match answer { Ok(p) => format!("ok {}", p.display()), Err(e) => format!("err {}", e.replace('\n', " ")) };
    std::fs::write(v[7], lines.into_inner().unwrap() + &last + "\n").unwrap();
    true
}

#[test]
fn each_change_costs_its_own_work_and_no_more() {
    if child() {
        return;
    }
    let mut d = Desk::new("path");
    // 1: from nothing
    let b = d.build(&d.ask);
    assert!(b.result.is_ok(), "{:?} {:?}", b.result, b.said);
    assert!(d.generated().iter().any(|n| n.starts_with("p_arm9_ov0")) && d.generated().contains(&"p_arm7_000.cpp".into()));
    assert_eq!((b.compiled, b.links), (d.sources(), 1), "each source once");
    assert!(d.recomp().join(".done").exists() && d.build_dir().join("game.elf.cmd").exists());
    assert_eq!(std::fs::read_to_string(d.ask.out.join("game/cartridge.txt")).unwrap(), "ABCE\n");
    d.as_anew().unwrap();
    d.settle();
    let first = d.nro();

    // 2: nothing changed
    let b = d.step("nothing changed", &[], 0);
    assert!(said(&b, "already recompiled") && d.nro() == first);

    // 3: a byte of the cartridge that is no code: recompiled again, to the same C++, which keeps its time
    let times = |d: &Desk| d.generated().iter().map(|n| mtime(&d.recomp().join(n)).unwrap()).collect::<Vec<_>>();
    let mut game = rom();
    *game.last_mut().unwrap() = 0x5A;
    std::fs::write(d.top.join("game.nds"), &game).unwrap();
    let before = times(&d);
    let b = d.build(&d.ask);
    assert!(said(&b, "== recompiling") && times(&d) == before, "the C++ that is the same is not written again");
    assert_eq!((b.compiled, b.links), (just(&["build_info.cpp"]), 1));
    assert!(d.nro().windows(game.len()).any(|w| w == game), "the .nro holds the new dump");
    d.as_anew().unwrap();
    d.settle();
    d.step("a byte of the cartridge, and again", &[], 0);

    // 4: --conservative and back: the constant is read as the program runs, and is in the code again (the overlay's function
    // too: its registers in variables of its own, or not)
    for on in [true, false] {
        d.ask.conservative = on;
        let b = d.step(if on { "--conservative" } else { "without it again" }, &just(&["build_info.cpp", "p_arm9_000.cpp", "p_arm9_ov0_000.cpp", "p_arm9_table.cpp"]), 1);
        assert!(said(&b, "== recompiling"));
    }

    // 5: --log, then the same path with a place in it that was interpreted
    d.ask.log = true;
    let b = d.step("--log", &just(&["build_info.cpp"]), 1);
    assert!(said(&b, "== recompiling"));
    std::fs::write(d.top.join("log.txt"), "ARM9: 02000010 interpreted 5 times\n").unwrap();
    let b = d.build(&d.ask);
    assert!(said(&b, "== recompiling") && b.compiled.contains(&"p_arm9_table.cpp".into()));
    assert!(std::fs::read_to_string(d.recomp().join("p_arm9_table.cpp")).unwrap().contains("0x02000010u"), "the place is a function now");
    d.as_anew().unwrap();
    d.settle();

    // 6: a header of the runtime's: those that include it, directly or through another
    let h = d.top.join("root/ndskit/runtime/render3d.h");
    std::fs::write(&h, std::fs::read_to_string(&h).unwrap() + "// changed\n").unwrap();
    let mut want = just(&["build_info.cpp"]);
    for f in tree(&d.top.join("root")).into_iter().map(|f| f.0).filter(|f| f.ends_with(".cpp")) {
        let name = f.rsplit('/').next().unwrap().to_string();
        let text = std::fs::read_to_string(d.top.join("root").join(&f)).unwrap();
        if text.lines().any(|l| l.starts_with("#include \"render3d.h\"")) && d.sources().contains(&name) {
            want.push(name);
        }
    }
    let through = tree(&d.top.join("root")).into_iter().filter(|f| f.0.ends_with(".h"))
        .any(|f| String::from_utf8_lossy(&std::fs::read(d.top.join("root").join(f.0)).unwrap()).contains("#include \"render3d.h\""));
    assert!(!through, "a header includes render3d.h now: this list is to be worked out through it too");
    want.sort();
    assert!(want.len() > 1 && want.len() < d.sources().len());
    d.step("a header", &want, 1);

    // 7: a library
    std::fs::write(d.top.join("devkitpro/libnx/lib/libnx.a"), "another library").unwrap();
    d.step("a library", &just(&["build_info.cpp"]), 1);

    // 8: the map, which only a link makes
    std::fs::remove_file(d.build_dir().join("game.map")).unwrap();
    d.step("no map", &[], 1);
    assert!(d.build_dir().join("game.map").exists());

    // the flags: --opt is the game's own code's, and named in build_info
    d.ask.opt = "-O2";
    let mut want = d.generated();
    want.push("build_info.cpp".into());
    want.sort();
    d.step("--opt=-O2", &want, 1);
    // the compiler: everything
    install(&d.top, &d.top.join("devkitpro/devkitA64/bin/aarch64-none-elf-g++"), "2");
    d.step("another compiler", &d.sources(), 1);
    std::fs::remove_dir_all(&d.top).unwrap();
}

#[test]
fn a_build_that_fails_leaves_the_last_game_and_the_next_one_ends_it() {
    let d = Desk::new("path-fails");
    assert!(d.build(&d.ask).result.is_ok());
    d.settle();
    let game = tree(&d.ask.out);
    // two sources change, and one of them does not compile
    for n in ["gx.cpp", "video.cpp"] {
        let p = d.top.join("root/ndskit/runtime").join(n);
        std::fs::write(&p, std::fs::read_to_string(&p).unwrap() + "// changed\n").unwrap();
    }
    std::fs::write(d.top.join("fail-gx.cpp"), "").unwrap();
    let b = d.build(&d.ask);
    assert!(b.result.unwrap_err().contains("did not compile") && b.said.iter().any(|l| l.starts_with("FAILED: ") && l.ends_with("/gx.cpp")));
    assert_eq!((tree(&d.ask.out), b.links), (game, 0), "the last game is as it was");
    assert!(!d.build_dir().join("nx/gx.o.cmd").exists(), "the object that failed is not a finished one");
    std::fs::remove_file(d.top.join("fail-gx.cpp")).unwrap();
    // (which of the other two were ready before it failed is the threads' affair: together it is each of them, once)
    let c = d.build(&d.ask);
    assert!(c.result.is_ok());
    let mut all = [b.compiled, c.compiled].concat();
    all.sort();
    assert_eq!((all, c.links), (just(&["build_info.cpp", "gx.cpp", "video.cpp"]), 1));
    d.as_anew().unwrap();
    std::fs::remove_dir_all(&d.top).unwrap();
}

#[test]
fn two_builds_of_one_game_do_not_meet() {
    let d = Desk::new("path-two");
    std::fs::write(d.top.join("hold"), "").unwrap();
    let mut first = d.start(&Ask { jobs: 1, ..d.ask.clone() });
    let until = Instant::now() + Duration::from_secs(60);
    while !d.calls().iter().any(|c| c.starts_with("hold ")) {
        assert!(Instant::now() < until && first.0.try_wait().unwrap().is_none(), "the first build did not come to its compiler");
        std::thread::sleep(Duration::from_millis(5));
    }
    // (it waits in its first compile: nothing moves but what the second one does)
    let before = (tree(&d.ask.work), d.ask.out.exists());
    let (_, r) = d.end(d.start(&d.ask));
    assert!(r.unwrap_err().starts_with("another build of game is going on"));
    assert_eq!((tree(&d.ask.work), d.ask.out.exists()), before, "the second changed nothing");
    // into the same games' folder from another work folder: refused as well
    let (_, r) = d.end(d.start(&Ask { work: d.top.join("work2"), ..d.ask.clone() }));
    assert!(r.unwrap_err().starts_with("another build into "));
    assert_eq!((tree(&d.ask.work), d.ask.out.exists()), before);
    std::fs::remove_file(d.top.join("hold")).unwrap();
    assert!(d.end(first).1.is_ok(), "the first one ends as if nothing was");
    d.as_anew().unwrap();
    std::fs::remove_dir_all(&d.top).unwrap();
}

// ---- what the times of the files do not say ----------------------------------------------------------------------

/// A header changed that has the very time its objects have, or an older one (a copy that keeps times, an update
/// unpacked, a disk of coarse times).
#[test]
fn a_change_is_seen_whatever_its_time() {
    let d = Desk::new("path-time");
    d.build(&d.ask).result.unwrap();
    d.settle();
    let h = d.top.join("root/ndskit/runtime/render3d.h");
    let of_it: Vec<String> = d.sources().into_iter().filter(|n| {
        let o = d.build_dir().join("nx").join(n.replace(".cpp", ".o.d"));
        n == "build_info.cpp" || std::fs::read_to_string(o).is_ok_and(|t| t.contains("/render3d.h"))
    }).collect();
    assert!(of_it.contains(&"gx.cpp".into()) && of_it.len() < d.sources().len());
    for older in [0, 1000] {
        std::fs::write(&h, std::fs::read_to_string(&h).unwrap() + "// changed\n").unwrap();
        let t = mtime(&d.build_dir().join("nx/gx.o")).unwrap() - Duration::from_secs(older);
        std::fs::File::options().write(true).open(&h).unwrap().set_modified(t).unwrap();
        d.step(&format!("a header changed {older} s before its objects' time"), &of_it, 1);
    }
    // and the other way: a new time alone is no change
    age(&d.top.join("root"), 0);
    d.step("every source touched", &[], 0);
    std::fs::remove_dir_all(&d.top).unwrap();
}

/// An object, or the program linked, whose bytes were spoilt: its .cmd is there and its time is new.
#[test]
fn what_was_spoilt_is_made_again() {
    let d = Desk::new("path-spoilt");
    d.build(&d.ask).result.unwrap();
    d.settle();
    for (f, bytes) in [("nx/gx.o", "spoilt"), ("nx/gx.o", "")] {
        std::fs::write(d.build_dir().join(f), bytes).unwrap();
        d.step(&format!("{f} spoilt"), &just(&["gx.cpp"]), 0);
    }
    std::fs::write(d.build_dir().join("game.elf"), "spoilt").unwrap();
    d.step("the program spoilt", &[], 1);
    std::fs::remove_dir_all(&d.top).unwrap();
}

/// A file of the C++ taken away, changed or put there since .done was written: it is all made again, and what was
/// as it should be is not compiled again.
#[test]
fn the_cpp_is_what_the_recompiler_wrote() {
    let d = Desk::new("path-gone");
    d.build(&d.ask).result.unwrap();
    d.settle();
    let one = d.recomp().join("p_arm9_table.cpp");
    for what in ["gone", "changed", "one more"] {
        match what {
            "gone" => std::fs::remove_file(&one).unwrap(),
            "changed" => std::fs::write(&one, "int spoilt;\n").unwrap(),
            _ => std::fs::write(d.recomp().join("p_arm9_999.cpp"), "int spoilt;\n").unwrap(),
        }
        let b = d.step(what, &[], 0);
        assert!(said(&b, "== recompiling"), "{what}");
    }
    // a file of someone else's is no part of the game, and stays
    let extra = d.recomp().join("extra.cpp");
    std::fs::write(&extra, "int extra;\n").unwrap();
    let b = d.step("a file of another name", &[], 0);
    assert!(said(&b, "already recompiled") && extra.exists());
    std::fs::remove_dir_all(&d.top).unwrap();
}
