//! What a cache gets wrong shows only after some order of things: a compile that failed, then a header, then another
//! compiler. Orders are made by prop.rs, done with the compiler of fake_gxx.sh, and foretold by a model that knows
//! nothing of times, sums or files: of each object it keeps what it was last made of.
//!
//! A change has a time of its own, later than all before it, or (9) one older than every object: the times are to say
//! nothing.
use super::path_tests::install;
use super::*;
use crate::prop::{Input, Property, Rng, Tried};
use crate::testing::scratch;
use std::time::{Duration, UNIX_EPOCH};

const SOURCES: usize = 4;
const HEADERS: usize = 3;
const FLAGS: [&str; 3] = ["-O1", "-O2", "-O3"];

/// What an object is made of: the source's version, that of each header it includes, the flag, the compiler.
#[derive(Clone, PartialEq, Debug)]
struct Made {
    source: u64,
    headers: Vec<(usize, u64)>,
    flag: usize,
    compiler: u64,
}

#[derive(Default)]
struct Object {
    /// None: not there.
    made: Option<Made>,
    /// Its .o.cmd is there, and its .o.d says something.
    cmd: bool,
    d: bool,
}

/// The headers that a version of a source includes: other ones as it changes.
fn includes(k: usize, version: u64) -> Vec<usize> {
    (0..HEADERS).filter(|h| (k as u64 + version * 3 + 1) >> h & 1 == 1).collect()
}

struct World {
    d: PathBuf,
    cc: Compiler,
    clock: u64,
    now: Made,             // (headers: all of them; source: not used)
    sources: [u64; SOURCES],
    objects: [Object; SOURCES],
}

impl World {
    fn new(d: &Path) -> World {
        let _ = std::fs::remove_dir_all(d);
        std::fs::create_dir_all(d).unwrap();
        std::fs::create_dir_all(d.join("lib")).unwrap();
        let gxx = d.join("g++");
        let mut w = World {
            d: d.into(), clock: 0, sources: [0; SOURCES], objects: Default::default(),
            cc: Compiler { devkitpro: false, dir: d.into(), gxx, compile: vec![], link: vec![], before: vec![], libs: vec![], tmp: None },
            now: Made { source: 0, headers: (0..HEADERS).map(|h| (h, 0)).collect(), flag: 0, compiler: 0 },
        };
        install(d, &w.cc.gxx, "0");
        (0..HEADERS).for_each(|h| w.header(h));
        (0..SOURCES).for_each(|k| w.source(k));
        w
    }

    /// The file with the next tick of a clock of its own as its time (all long ago: what is written now is later).
    fn tick(&mut self, p: &Path) {
        self.clock += 1;
        std::fs::File::options().write(true).open(p).unwrap().set_modified(UNIX_EPOCH + Duration::from_secs(1_000_000_000 + self.clock)).unwrap();
    }

    fn header_text(&self, h: usize) -> String {
        format!("// h{h}, {}\n", self.now.headers[h].1)
    }

    fn source_text(&self, k: usize) -> String {
        includes(k, self.sources[k]).iter().map(|h| format!("#include \"h{h}.h\"\n")).collect::<String>() + &format!("int v{};\n", self.sources[k])
    }

    fn header(&mut self, h: usize) {
        let p = self.d.join(format!("h{h}.h"));
        std::fs::write(&p, self.header_text(h)).unwrap();
        self.tick(&p);
    }

    fn source(&mut self, k: usize) {
        let p = self.d.join(format!("s{k}.cpp"));
        std::fs::write(&p, self.source_text(k)).unwrap();
        self.tick(&p);
    }

    fn object(&self, k: usize) -> PathBuf {
        self.d.join(format!("s{k}.o"))
    }

    /// What source k would be made of now.
    fn wanted(&self, k: usize) -> Made {
        Made { source: self.sources[k], headers: includes(k, self.sources[k]).into_iter().map(|h| self.now.headers[h]).collect(), ..self.now }
    }

    /// The model's word: these are to be compiled.
    fn foretold(&self) -> Vec<usize> {
        (0..SOURCES).filter(|&k| { let o = &self.objects[k]; !(o.cmd && o.d) || o.made.as_ref() != Some(&self.wanted(k)) }).collect()
    }

    /// compile_all() once: its answer, and what the compiler was run for ("compile" or "fail", the source).
    fn compile(&mut self) -> (bool, Vec<(String, usize)>) {
        let _ = std::fs::remove_file(self.d.join("calls"));
        let list: Vec<Job> = (0..SOURCES).map(|k| Job { src: self.d.join(format!("s{k}.cpp")), obj: self.object(k), flags: vec![FLAGS[self.now.flag].into()] }).collect();
        let ok = compile_all(&self.cc, &None, &list, 2, &None, &|_: &str| {});
        let calls: Vec<(String, usize)> = std::fs::read_to_string(self.d.join("calls")).unwrap_or_default().lines()
            .map(|l| { let (what, name) = l.split_once(" s").unwrap(); (what.into(), name.trim_end_matches(".cpp").parse().unwrap()) }).collect();
        for (what, k) in &calls {
            if what == "compile" {
                self.objects[*k] = Object { made: Some(self.wanted(*k)), cmd: true, d: true };
                self.tick(&self.object(*k));
            } else {
                self.objects[*k].cmd = false;
            }
        }
        (ok, calls)
    }

    /// An object's own bytes say what it was made of (fake_gxx.sh).
    fn bytes(&self, k: usize) -> String {
        let heads: String = includes(k, self.sources[k]).iter().map(|&h| self.header_text(h)).collect();
        format!("{} {}\n{}{heads}", self.now.compiler, FLAGS[self.now.flag], self.source_text(k))
    }

    fn step(&mut self, op: u64, a: usize, failing: &mut Vec<usize>) -> std::result::Result<(), String> {
        let k = a % SOURCES;
        match op {
            0 => {
                let want = self.foretold();
                let bad: Vec<usize> = failing.iter().copied().filter(|k| want.contains(k)).collect();
                let (ok, calls) = self.compile();
                let mut done: Vec<usize> = calls.iter().map(|c| c.1).collect();
                done.sort();
                if ok != bad.is_empty() {
                    return Err(format!("it says {ok}, with {bad:?} failing of {want:?}"));
                }
                if !ok {
                    // (how many of the others were done before it stopped is the threads' affair)
                    let failed: Vec<usize> = calls.iter().filter(|c| c.0 == "fail").map(|c| c.1).collect();
                    let ready = failed.iter().find(|&&k| self.object(k).with_extension("o.cmd").exists());
                    if failed.is_empty() || !failed.iter().all(|k| bad.contains(k)) || ready.is_some() || done.iter().any(|k| !want.contains(k)) {
                        return Err(format!("after a failure: ran {calls:?} of {want:?}, {bad:?} failing, {ready:?} taken for ready"));
                    }
                } else {
                    if done != want {
                        return Err(format!("compiled {done:?}, not {want:?}"));
                    }
                    if let Some(k) = (0..SOURCES).find(|&k| std::fs::read_to_string(self.object(k)).ok() != Some(self.bytes(k))) {
                        return Err(format!("s{k}.o is not made of what there is now"));
                    }
                    let (_, again) = self.compile();
                    if !again.is_empty() {
                        return Err(format!("at once again: {again:?}"));
                    }
                }
                for k in failing.drain(..) {
                    let _ = std::fs::remove_file(self.d.join(format!("fail-s{k}.cpp")));
                }
            }
            1 => { self.sources[k] += 1; self.source(k); }
            2 => { self.now.headers[a % HEADERS].1 += 1; self.header(a % HEADERS); }
            3 => self.now.flag = a % FLAGS.len(),
            4 => { self.now.compiler += 1; install(&self.d, &self.cc.gxx, &self.now.compiler.to_string()); }
            5 => { let _ = std::fs::remove_file(self.object(k)); self.objects[k].made = None; }
            6 => { let _ = std::fs::remove_file(self.object(k).with_extension("o.cmd")); self.objects[k].cmd = false; }
            7 => { std::fs::write(self.object(k).with_extension("o.d"), "").unwrap(); self.objects[k].d = false; }
            9 => {
                self.now.headers[a % HEADERS].1 += 1;
                self.header(a % HEADERS);
                let f = std::fs::File::options().write(true).open(self.d.join(format!("h{}.h", a % HEADERS))).unwrap();
                f.set_modified(UNIX_EPOCH + Duration::from_secs(999_999_999)).unwrap();
            }
            10 => { std::fs::write(self.object(k), "spoilt").unwrap(); self.objects[k].made = None; }
            _ => { std::fs::write(self.d.join(format!("fail-s{k}.cpp")), "").unwrap(); if !failing.contains(&k) { failing.push(k) } }
        }
        Ok(())
    }
}

#[test]
fn any_order_of_changes_compiles_what_the_model_says() {
    let d = scratch("order");
    // rows: [what, of which one]: 0 compile, 1 a source changes, 2 a header, 3 the flag, 4 another compiler, 5 no .o,
    // 6 no .o.cmd, 7 an empty .o.d, 8 a source that will not compile the next time, 9 a header of an old time, 10 a spoilt .o
    let make = |rng: &mut Rng| {
        let mut i: Input = vec![vec![0, 0]];
        i.extend((0..2 + rng.below(12)).map(|_| vec![rng.pick(&[0, 0, 0, 0, 0, 1, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10]), rng.below(12)]));
        i.push(vec![0, 0]);
        i
    };
    let holds = |i: &Input| {
        if !i.iter().any(|r| r.first() == Some(&0)) || i.iter().any(|r| r.len() != 2 || r[0] > 10 || r[1] > 1000) {
            return Ok(Tried::Dropped);
        }
        let mut w = World::new(&d);
        let mut failing = vec![];
        for (n, r) in i.iter().enumerate() {
            w.step(r[0], r[1] as usize, &mut failing).map_err(|e| format!("step {}: {e}", n + 1))?;
        }
        Ok(Tried::Right)
    };
    Property { name: "any_order_of_changes_compiles_what_the_model_says", cases: 60, tries: 300, make: &make, holds: &holds }.check();
    let _ = std::fs::remove_dir_all(&d);
}
