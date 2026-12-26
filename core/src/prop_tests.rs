//! The rules of prop.rs themselves, on two properties made for it: a list turned round twice is the list, and "no
//! list holds a number above 100", which is false. tests/props.py tries the rest, which needs a process of its own.
use crate::prop::*;
use std::cell::RefCell;
use std::path::PathBuf;

fn list(rng: &mut Rng) -> Input {
    let n = rng.below(20);
    vec![(0..n).map(|_| rng.below(1000)).collect()]
}

fn twice(i: &Input) -> Answer {
    let mut l = i.concat();
    l.reverse();
    l.reverse();
    if l == i.concat() { Ok(Tried::Right) } else { Err("not the same".into()) }
}

fn none_above_100(i: &Input) -> Answer {
    match i.concat().iter().find(|&&n| n > 100) { None => Ok(Tried::Right), Some(n) => Err(format!("{n} is above 100")) }
}

fn property<'a>(name: &'static str, holds: &'a dyn Fn(&Input) -> Answer) -> Property<'a> {
    Property { name, cases: 50, tries: 2000, make: &list, holds }
}

/// Settings with folders of this test's own.
fn own(name: &str, seed: u64) -> Settings {
    let d: PathBuf = std::env::temp_dir().join(format!("nds-core-test-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    Settings { seed, times: 1, kept: d.join("kept"), out: d.join("out"), case: None }
}

const QUIET: &dyn Fn(String) = &|_| {};

#[test]
fn a_seed_makes_the_same_inputs_wherever_it_runs() {
    let run = |seed| {
        let seen = RefCell::new(Input::new());
        let see = |i: &Input| { seen.borrow_mut().extend(i.clone()); twice(i) };
        let lines = RefCell::new(vec![]);
        let r = property("turned_twice", &see).run(&own("seeds", seed), &|l| lines.borrow_mut().push(l)).unwrap();
        (seen.into_inner(), r, lines.into_inner())
    };
    let one = run(1);
    assert_eq!((one.1.made, one.1.ran, one.1.dropped, one.1.kept), (50, 50, 0, 0), "(no folder of kept cases: none)");
    assert_eq!(one.2, ["property turned_twice: seed 1, 50 cases to make".into(),
                       format!("property turned_twice: made 50, tried 50, dropped 0, kept 0, their sum {:016x}", one.1.sum)]);
    assert_eq!(run(1), one);
    std::thread::scope(|s| {
        let all: Vec<_> = (0..8).map(|_| s.spawn(|| run(1))).collect();
        assert!(all.into_iter().all(|t| t.join().unwrap() == one), "eight at once");
    });
    let two = run(2);
    assert!(two.0 != one.0 && two.1.sum != one.1.sum && two.2[0].contains("seed 2"));
}

/// The failure of `holds`: what is said, and the file it is kept in.
fn failure(s: &Settings, holds: &dyn Fn(&Input) -> Answer) -> (String, PathBuf) {
    let said = property("no_number_above_100", holds).run(s, QUIET).unwrap_err();
    let file = said.lines().last().unwrap().strip_prefix("again: python tests/props.py --case ").unwrap().into();
    (said, file)
}

#[test]
fn a_failure_is_made_small_and_can_be_tried_again() {
    let s = own("small", 1);
    let (said, file) = failure(&s, &none_above_100);
    assert!(said.contains("\nwhy: 101 is above 100\nrow 101\n"), "{said}");
    assert_eq!(read(&file, "no_number_above_100").unwrap(), [[101]]);
    // that file alone, and among the kept: another version of the generator changes nothing of it
    let text = std::fs::read_to_string(&file).unwrap();
    std::fs::write(&file, text.replace(&format!("generator {GENERATOR}\n"), "generator 999\n")).unwrap();
    let p = property("no_number_above_100", &none_above_100);
    let again = p.run(&Settings { case: Some(file.clone()), ..own("small-again", 5) }, QUIET).unwrap_err();
    assert!(again.contains("why: 101 is above 100\nrow 101\n"), "{again}");
    std::fs::create_dir_all(&s.kept).unwrap();
    std::fs::copy(&file, s.kept.join("prop-no_number_above_100.a.txt")).unwrap();
    assert!(p.run(&s, QUIET).unwrap_err().contains("does not hold for the kept "));
    // once it is mended, the kept case is tried and counted; another property's is not looked at
    let mended = |_: &Input| Ok(Tried::Right);
    std::fs::write(s.kept.join("prop-no_number_above_1000.a.txt"), "another's").unwrap();
    assert_eq!(property("no_number_above_100", &mended).run(&s, QUIET).unwrap().kept, 1);
    let dropped = |_: &Input| Ok(Tried::Dropped);
    assert!(property("no_number_above_100", &dropped).run(&s, QUIET).unwrap_err().contains("no longer an input"));
    std::fs::remove_dir_all(s.kept.parent().unwrap()).unwrap();
}

#[test]
fn a_panic_is_kept_as_a_failure_is() {
    let s = own("panic", 1);
    let (said, file) = failure(&s, &|i| { let l = i.concat(); let _ = [0; 101][*l.iter().max().unwrap_or(&0) as usize]; Ok(Tried::Right) });
    assert!(said.contains("why: a panic: index out of bounds: the len is 101 but the index is 101\nrow 101\n"), "{said}");
    assert_eq!(read(&file, "no_number_above_100").unwrap(), [[101]]);
    std::fs::remove_dir_all(s.out.parent().unwrap()).unwrap();
}

#[test]
fn nothing_tried_is_a_failure() {
    let s = own("none", 1);
    let none = Property { cases: 0, ..property("turned_twice", &twice) };
    assert_eq!(none.run(&s, QUIET).unwrap_err(), "property turned_twice: nothing was tried (0 made, 0 dropped)");
    let all = property("turned_twice", &|_| Ok(Tried::Dropped));
    assert_eq!(all.run(&s, QUIET).unwrap_err(), "property turned_twice: nothing was tried (50 made, 50 dropped)");
}

#[test]
fn a_kept_case_that_cannot_be_read_is_a_failure() {
    let s = own("spoilt", 1);
    std::fs::create_dir_all(&s.kept).unwrap();
    let file = s.kept.join("prop-turned_twice.x.txt");
    let run = |text: &str| {
        std::fs::write(&file, text).unwrap();
        property("turned_twice", &twice).run(&s, QUIET)
    };
    assert_eq!(run("property turned_twice\ngenerator 1\nseed 1 case 2\nwhy x\nrow 1 2\nrow\nend\n").unwrap().kept, 1);
    for bad in ["", "property turned_twice\nrow 1 2\n", "property turned_twice\nrow 1 x\nend\n", "property turned_twice\nrow -1\nend\n",
                "property other\nrow 1\nend\n", "property turned_twice\nrow 1\nend\nrow 2\n", "property turned_twice\nraw 1\nend\n"] {
        let e = run(bad).unwrap_err();
        assert!(e.contains("prop-turned_twice.x.txt: not a kept case"), "{bad:?}: {e}");
    }
    std::fs::remove_dir_all(s.kept.parent().unwrap()).unwrap();
}

/// False on purpose: what a failure looks like from outside. tests/props.py runs it, and wants it to fail.
#[test]
#[ignore = "false on purpose: tests/props.py runs it and wants it to fail"]
fn no_number_above_100() {
    property("no_number_above_100", &none_above_100).check();
}
