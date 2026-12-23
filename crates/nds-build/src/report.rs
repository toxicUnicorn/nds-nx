//! A report of a session on the console, to send with a problem: the game's folder from the card (its log and the
//! input of the session, never its saves) and what the PC kept of the build the log names (its manifest and map),
//! with the places of a crash of the program named (the build's ELF and the Switch compiler's addr2line), in a zip.
use crate::build::{compiler, home};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;

/// The id of the last build a log names ("build: ID; ...").
pub fn build_id(log: &str) -> Option<String> {
    log.lines().rev().find_map(|l| {
        let at = l.find("build: ")?;
        let id = l[at + 7..].split(';').next()?.trim();
        (id.len() == 12 && id.bytes().all(|b| b.is_ascii_hexdigit())).then(|| id.to_string())
    })
}

/// The session a log is of ("session id: ID", from 1.0.1 on).
fn session_of_log(log: &str) -> Option<&str> {
    log.lines().find_map(|l| l.split_once("] session id: ")).map(|(_, id)| id.trim())
}

/// The session an input.txt is of (its second line).
fn session_of_input(input: &str) -> Option<&str> {
    input.lines().nth(1)?.strip_prefix("# session ").map(str::trim)
}

/// Whether a log and the input beside it are of one session, in words.
fn sessions(log_name: &str, log: &str, input_name: &str, input: Option<&str>) -> String {
    let none = log.lines().rev().find_map(|l| l.split_once("] recording: none")).map(|(_, why)| why.trim());
    let of = session_of_log(log);
    let words = match (input, of) {
        (None, _) => match none {
            Some(why) => format!("no input was recorded {why}"),
            None => format!("{input_name} is missing"),
        },
        (Some(i), Some(id)) => match session_of_input(i) {
            Some(x) if x == id => format!("{input_name} is of the same session"),
            Some(_) => format!("{input_name} IS OF ANOTHER SESSION: not to be played for this log"),
            None => format!("{input_name} names no session: not known to be this log's"),
        },
        (Some(_), None) => format!("the log names no session (made before 1.0.1): {input_name} is not known to be of the same one"),
    };
    format!("{log_name}{}: {words}\n", of.map(|id| format!(" (session {id})")).unwrap_or_default())
}

/// The offsets into the program a crash of it names ("host: crash ...: pc +X, lr +Y" and the "calls: +A +B ..."
/// line after it), the last crash's, in order.
pub fn crash_places(log: &str) -> Vec<u64> {
    let lines: Vec<&str> = log.lines().collect();
    let Some(i) = lines.iter().rposition(|l| l.contains("host: crash ")) else { return vec![] };
    let mut out = vec![];
    for l in &lines[i..(i + 2).min(lines.len())] {
        for w in l.split(|c: char| c == ' ' || c == ',') {
            if let Some(h) = w.strip_prefix('+') {
                if let Ok(v) = u64::from_str_radix(h, 16) {
                    out.push(v);
                }
            }
        }
    }
    out
}

/// The names addr2line gives the places in the ELF ("+OFFSET function file:line" a line), or why there are none.
fn named(elf: &Path, places: &[u64]) -> String {
    let Some(cc) = compiler() else { return "(no Switch compiler here to name them: nds-nx toolchain)\n".into() };
    let tool = cc.gxx.with_file_name(cc.gxx.file_name().map(|n| n.to_string_lossy().replace("g++", "addr2line")).unwrap_or_default());
    let mut cmd = Command::new(&tool);
    cmd.arg("-e").arg(elf).args(["-f", "-C", "-i", "-a"]);
    for p in places {
        cmd.arg(format!("0x{p:x}"));
    }
    match cmd.output() {
        Ok(o) if o.status.success() => String::from_utf8_lossy(&o.stdout).into_owned(),
        Ok(o) => format!("({} failed: {})\n", tool.display(), String::from_utf8_lossy(&o.stderr).trim()),
        Err(e) => format!("({}: {e})\n", tool.display()),
    }
}

/// The report of the game folder `dir` into `out` (a zip). What it holds, a line each.
pub fn report(dir: &Path, out: &Path) -> Result<Vec<String>, String> {
    // (a real file, not a link: a link named input.txt could point at a save)
    let real = |p: &Path| std::fs::symlink_metadata(p).is_ok_and(|m| m.file_type().is_file());
    if !real(&dir.join("log.txt")) {
        return Err(format!("{}: no log here (the game's folder from the card: sdmc:/switch/nds-nx/<code>/)", dir.display()));
    }
    let mut files: Vec<(String, PathBuf)> = vec![];
    for f in ["log.txt", "log.txt.prev", "input.txt", "input.txt.prev"] {      // (not session.sav: the player's save)
        if real(&dir.join(f)) {
            files.push((f.into(), dir.join(f)));
        }
    }
    let mut extra: Vec<(String, String)> = vec![];
    let mut builds = vec![];
    let mut whose = String::new();
    // each log: its build's manifest and map, and its crash's places named (a crash may be the session before's)
    for (log_name, suffix) in [("log.txt", ""), ("log.txt.prev", "-prev")] {
        if !real(&dir.join(log_name)) {
            continue;
        }
        let log = std::fs::read_to_string(dir.join(log_name)).map_err(|e| format!("{}: {e}", dir.join(log_name).display()))?;
        let input_name = log_name.replace("log.txt", "input.txt");
        // (as bytes: a file cut short by a full card is still told)
        let input = files.iter().find(|(n, _)| *n == input_name).and_then(|(_, p)| std::fs::read(p).ok());
        let input = input.map(|b| String::from_utf8_lossy(&b).into_owned());
        whose += &sessions(log_name, &log, &input_name, input.as_deref());
        let Some(id) = build_id(&log) else {
            extra.push((format!("build{suffix}.txt"), format!("({log_name} names no build: made by a version before 0.6)\n")));
            continue;
        };
        let kept = home().join("diagnostics").join("builds").join(&id);
        if !builds.contains(&id) {
            for f in ["manifest.json", "game.map"] {
                if real(&kept.join(f)) {
                    files.push((format!("build-{id}/{f}"), kept.join(f)));
                }
            }
            builds.push(id.clone());
        }
        let places = crash_places(&log);
        if !places.is_empty() {
            let elf = kept.join("game.elf");
            let text = if real(&elf) { named(&elf, &places) } else { format!("(this PC has not kept build {id}'s ELF)\n") };
            extra.push((format!("crash-places{suffix}.txt"), text));
        }
    }
    extra.push(("sessions.txt".into(), whose));
    // (never over a file that is there: a report before, or anything else)
    let f = std::fs::OpenOptions::new().write(true).create_new(true).open(out).map_err(|e| format!("{}: {e}", out.display()))?;
    let mut z = zip::ZipWriter::new(f);
    let opt = zip::write::SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);
    let mut held = vec![];
    for (name, path) in &files {
        let data = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
        z.start_file(name.as_str(), opt).map_err(|e| e.to_string())?;
        z.write_all(&data).map_err(|e| e.to_string())?;
        held.push(name.clone());
    }
    for (name, text) in &extra {
        z.start_file(name.as_str(), opt).map_err(|e| e.to_string())?;
        z.write_all(text.as_bytes()).map_err(|e| e.to_string())?;
        held.push(name.clone());
    }
    z.finish().map_err(|e| e.to_string())?;
    Ok(held)
}

#[cfg(test)]
mod tests {
    use super::*;

    const LOG: &str = "[    0:000 -] build: 0123456789ab; commit abc; cartridge YM7E rev 0\n\
                       host: crash 1: pc +1A2B, lr +10, sp 0000000012345678, fault address 0000000000000000 (esr 92000047)\n  calls: +20 +3F0\n";

    #[test]
    fn a_log_names_its_build_and_its_crash() {
        assert_eq!(build_id(LOG).as_deref(), Some("0123456789ab"));
        assert_eq!(build_id("build: none; x"), None);
        assert_eq!(crash_places(LOG), vec![0x1A2B, 0x10, 0x20, 0x3F0]);
        assert!(crash_places("no crash here").is_empty());
    }

    #[test]
    fn a_log_and_an_input_of_two_sessions_are_told_apart() {
        let log = |id: &str| format!("[ 0:000 -] session id: {id}\n[ 9:0 9] exit: GUEST_FATAL\n");
        let input = |id: &str| format!("nds-input 1\n# session {id}\n5 3FE 7F 0 0 0\n");
        let say = |l: &str, i: Option<&str>| sessions("log.txt", l, "input.txt", i);
        assert_eq!(say(&log("aa"), Some(&input("aa"))), "log.txt (session aa): input.txt is of the same session\n");
        assert!(say(&log("aa"), Some(&input("bb"))).contains("ANOTHER SESSION"));
        assert!(say(&log("aa"), Some("nds-input 1\n5 3FE 7F 0 0 0\n")).contains("not known"));
        assert!(say("[ 0:0 -] exit: NORMAL_EXIT\n", Some(&input("aa"))).contains("before 1.0.1"));
        assert!(say(&log("aa"), None).contains("missing"));
        let left = log("aa") + "[ 0:000 -] recording: none (left from the start screen)\n";
        assert!(say(&left, None).contains("no input was recorded (left from the start screen)"));
    }

    #[test]
    fn a_report_holds_the_log_and_the_input_never_the_save() {
        let d = std::env::temp_dir().join(format!("nds-report-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("log.txt"), "[ 1:0 -] exit: NORMAL_EXIT\n").unwrap();
        std::fs::write(d.join("input.txt"), "nds-input 1\n").unwrap();
        std::fs::write(d.join("session.sav"), [0u8; 16]).unwrap();
        let out = d.join("r.zip");
        let held = report(&d, &out).unwrap();
        assert_eq!(held, ["log.txt", "input.txt", "build.txt", "sessions.txt"]);
        let z = zip::ZipArchive::new(std::fs::File::open(&out).unwrap()).unwrap();
        assert!(z.file_names().all(|n| !n.ends_with(".sav")));
        let _ = std::fs::remove_dir_all(&d);
    }
}
