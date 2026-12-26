//! Properties: rules that hold for every input, tried on many made ones. For the tests of nds-core, and of nds-build
//! (which takes this same file). What is wanted of each run:
//!
//! - An input is rows of numbers, and nothing else: it can be written down, read back, and made smaller without
//!   knowing what it means. The property gives it its meaning, and drops one that has none.
//! - An input is made from the seed, the property's name and its number alone: not from the clock, the number of
//!   threads or the other tests. NDS_PROP_SEED=N (1 otherwise) and NDS_PROP_TIMES=K (K times as many) change them.
//! - The seed is said before the first one; how many were made, tried and dropped, and a sum of them all, after.
//! - None tried, or all dropped, is a failure.
//! - A failure, a panic too, is made smaller while it still fails, and written to a file: the rows themselves (another
//!   version of the generator makes others from the same seed). `python tests/props.py --case FILE` tries it again;
//!   copied into tests/regressions/ it is tried in every run. A file there that cannot be read is a failure.
//!
//! Why not a crate for it: proptest (1.12, MIT or Apache-2.0) keeps a seed in its file of failures, and the input only
//! as a remark, so another version of a generator loses the case; and it brings 26 crates more. What is needed is
//! this file. tests/props.py has the list of the properties that must run, and tries these rules themselves.
use std::cell::Cell;
use std::io::Write;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};

/// Raised when what `make` functions or `Rng` give for a seed changes.
pub const GENERATOR: u32 = 1;

pub type Input = Vec<Vec<u64>>;

/// Of an input: it was tried and is right, or it is none for this property. (Err: what is wrong.)
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Tried {
    Right,
    Dropped,
}
pub type Answer = Result<Tried, String>;

/// SplitMix64.
pub struct Rng(u64);

impl Rng {
    pub fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ z >> 30).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ z >> 27).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ z >> 31
    }
    /// 0 to n - 1.
    pub fn below(&mut self, n: u64) -> u64 {
        self.next() % n.max(1)
    }
    pub fn pick(&mut self, from: &[u64]) -> u64 {
        from[self.below(from.len() as u64) as usize]
    }
}

pub struct Property<'a> {
    /// The test's own name (tests/props.py finds the test by it).
    pub name: &'static str,
    pub cases: u64,
    /// How many smaller inputs to try at most, once one fails.
    pub tries: usize,
    pub make: &'a dyn Fn(&mut Rng) -> Input,
    pub holds: &'a dyn Fn(&Input) -> Answer,
}

pub struct Settings {
    pub seed: u64,
    pub times: u64,
    /// The kept cases' folder, and the one a failure is written to.
    pub kept: PathBuf,
    pub out: PathBuf,
    /// This one alone.
    pub case: Option<PathBuf>,
}

#[derive(PartialEq, Debug)]
pub struct Report {
    pub made: u64,
    pub ran: u64,
    pub dropped: u64,
    pub kept: u64,
    /// Of all the inputs, in their order.
    pub sum: u64,
}

fn fnv(mut h: u64, b: &[u8]) -> u64 {
    for &x in b {
        h = (h ^ x as u64).wrapping_mul(0x100_0000_01B3);
    }
    h
}

impl Settings {
    pub fn from_env() -> Settings {
        let number = |k: &str| std::env::var(k).ok().map(|v| v.parse().unwrap_or_else(|_| panic!("{k}={v}: not a number")));
        let top = Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().find(|d| d.join("tests/check.py").exists());
        Settings {
            seed: number("NDS_PROP_SEED").unwrap_or(1),
            times: number("NDS_PROP_TIMES").unwrap_or(1),
            kept: top.expect("the repository's root").join("tests/regressions"),
            out: std::env::var_os("NDS_PROP_OUT").map_or_else(|| std::env::temp_dir().join("nds-nx-props"), PathBuf::from),
            case: std::env::var_os("NDS_PROP_CASE").map(PathBuf::from),
        }
    }
}

pub fn rows(input: &Input) -> String {
    input.iter().map(|r| r.iter().fold("row".into(), |s, n| format!("{s} {n}")) + "\n").collect()
}

/// A kept case's rows; Err (with the file's name) when it is not one of this property, whole.
pub fn read(path: &Path, name: &str) -> Result<Input, String> {
    let bad = |what: &str| format!("{}: not a kept case: {what}", path.display());
    let text = std::fs::read_to_string(path).map_err(|e| bad(&e.to_string()))?;
    let mut lines = text.lines();
    if lines.next().and_then(|l| l.strip_prefix("property ")) != Some(name) {
        return Err(bad(&format!("its first line is not \"property {name}\"")));
    }
    let (mut input, mut ended) = (Input::new(), false);
    for l in lines {
        match l.split_once(' ').unwrap_or((l, "")) {
            _ if ended => return Err(bad("something after its end")),
            ("generator" | "seed" | "why", _) => {} // (for whoever reads it)
            ("row", n) => input.push(n.split_whitespace().map(|x| x.parse().map_err(|_| bad(l))).collect::<Result<_, _>>()?),
            ("end", "") => ended = true,
            _ => return Err(bad(l)),
        }
    }
    if ended { Ok(input) } else { Err(bad("cut short")) }
}

thread_local! {
    static QUIET: Cell<bool> = const { Cell::new(false) };
}

impl Property<'_> {
    fn ask(&self, input: &Input) -> Answer {
        // (a panic is an answer here: its message goes into it, not to the screen, hundreds of times)
        static HOOK: std::sync::Once = std::sync::Once::new();
        HOOK.call_once(|| {
            let before = std::panic::take_hook();
            std::panic::set_hook(Box::new(move |i| if !QUIET.with(Cell::get) { before(i) }));
        });
        QUIET.with(|q| q.set(true));
        let r = catch_unwind(AssertUnwindSafe(|| (self.holds)(input)));
        QUIET.with(|q| q.set(false));
        r.unwrap_or_else(|p| {
            let text = p.downcast_ref::<String>().cloned().or_else(|| p.downcast_ref::<&str>().map(|s| s.to_string()));
            Err(format!("a panic: {}", text.unwrap_or_default()))
        })
    }

    /// The smallest failing input found from this one: rows left out, numbers left out, numbers made smaller.
    fn smaller(&self, mut input: Input) -> Input {
        let left = Cell::new(self.tries);
        let fails = |i: &Input| left.get() > 0 && { left.set(left.get() - 1); self.ask(i).is_err() };
        // `len` things, taken away in halves, quarters... one by one, by `cut(input, from, to)`
        let thin = |input: &mut Input, len: &dyn Fn(&Input) -> usize, cut: &dyn Fn(&mut Input, usize, usize)| {
            let mut chunk = len(input).div_ceil(2);
            while chunk > 0 {
                let mut at = 0;
                while at < len(input) {
                    let mut t = input.clone();
                    cut(&mut t, at, (at + chunk).min(len(input)));
                    if fails(&t) { *input = t } else { at += chunk }
                }
                chunk = if chunk == 1 { 0 } else { chunk.div_ceil(2) };
            }
        };
        loop {
            let before = input.clone();
            thin(&mut input, &|i| i.len(), &|i, a, b| drop(i.drain(a..b)));
            for r in 0..input.len() {
                thin(&mut input, &|i| i[r].len(), &|i, a, b| drop(i[r].drain(a..b)));
                for n in 0..input[r].len() {
                    // 0, else the smallest that a search by halves comes to (`lo` is right, `hi` fails)
                    let put = |i: &Input, v: u64| { let mut t = i.clone(); t[r][n] = v; t };
                    let (mut lo, mut hi) = (0, input[r][n]);
                    if hi > 0 && fails(&put(&input, 0)) {
                        hi = 0;
                    }
                    while hi - lo > 1 {
                        let mid = lo + (hi - lo) / 2;
                        if fails(&put(&input, mid)) { hi = mid } else { lo = mid }
                    }
                    input[r][n] = hi;
                }
            }
            if input == before || left.get() == 0 {
                return input;
            }
        }
    }

    fn failed(&self, s: &Settings, input: Input, k: u64) -> String {
        let small = self.smaller(input);
        let why = self.ask(&small).err().unwrap_or_else(|| "it failed once, and does not again: it is not of its input alone".into());
        let path = s.out.join(format!("prop-{}.{}-{k}.txt", self.name, s.seed));
        let line = why.replace(['\n', '\r'], " ");
        let text = format!("property {}\ngenerator {GENERATOR}\nseed {} case {k}\nwhy {line}\n{}end\n", self.name, s.seed, rows(&small));
        let kept = std::fs::create_dir_all(&s.out).and_then(|_| std::fs::write(&path, text));
        let place = match kept { Ok(()) => path.display().to_string(), Err(e) => format!("(not written: {e})") };
        format!("property {} does not hold: seed {}, case {k}\nwhy: {line}\n{}again: python tests/props.py --case {place}", self.name, s.seed, rows(&small))
    }

    /// The kept cases, then the made ones; Err with all there is to say of the first that fails.
    pub fn run(&self, s: &Settings, say: &dyn Fn(String)) -> Result<Report, String> {
        if let Some(p) = &s.case {
            return match self.ask(&read(p, self.name)?) {
                Ok(Tried::Right) => Ok(Report { made: 0, ran: 1, dropped: 0, kept: 1, sum: 0 }),
                Ok(Tried::Dropped) => Err(format!("{}: no input for this property", p.display())),
                Err(why) => Err(format!("property {} does not hold\nwhy: {why}\n{}", self.name, rows(&read(p, self.name)?))),
            };
        }
        let cases = self.cases * s.times;
        say(format!("property {}: seed {}, {cases} cases to make", self.name, s.seed));
        let mut r = Report { made: 0, ran: 0, dropped: 0, kept: 0, sum: 0xCBF2_9CE4_8422_2325 };
        let start = format!("prop-{}.", self.name);
        let mut kept: Vec<PathBuf> = std::fs::read_dir(&s.kept).into_iter().flatten().flatten().map(|e| e.path())
            .filter(|p| p.file_name().is_some_and(|n| n.to_string_lossy().starts_with(&start))).collect();
        kept.sort();
        for p in kept {
            match self.ask(&read(&p, self.name)?) {
                Ok(Tried::Right) => r.kept += 1,
                Ok(Tried::Dropped) => return Err(format!("{}: kept, and no longer an input for this property", p.display())),
                Err(why) => return Err(format!("property {} does not hold for the kept {}\nwhy: {why}", self.name, p.display())),
            }
        }
        for k in 0..cases {
            let mut rng = Rng(fnv(fnv(fnv(0xCBF2_9CE4_8422_2325, self.name.as_bytes()), &s.seed.to_le_bytes()), &k.to_le_bytes()));
            let input = (self.make)(&mut rng);
            r.made += 1;
            r.sum = fnv(r.sum, rows(&input).as_bytes());
            match self.ask(&input) {
                Ok(Tried::Right) => r.ran += 1,
                Ok(Tried::Dropped) => r.dropped += 1,
                Err(_) => return Err(self.failed(s, input, k)),
            }
        }
        say(format!("property {}: made {}, tried {}, dropped {}, kept {}, their sum {:016x}", self.name, r.made, r.ran, r.dropped, r.kept, r.sum));
        if r.ran == 0 {
            return Err(format!("property {}: nothing was tried ({} made, {} dropped)", self.name, r.made, r.dropped));
        }
        Ok(r)
    }

    /// As a test: with what the environment asks for, its lines on stderr itself (cargo holds back a passing test's
    /// println).
    pub fn check(&self) {
        let say = |l: String| { let _ = std::io::stderr().write_all((l + "\n").as_bytes()); };
        if let Err(e) = self.run(&Settings::from_env(), &say) {
            panic!("{e}");
        }
    }
}
