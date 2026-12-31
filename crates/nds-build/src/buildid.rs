//! Which build a .nro is (as tools/buildid.py): an id from all it was made of, written into it (the log's `build:`
//! line) and kept with its ELF on the PC, in diagnostics/builds/<id>/ (game.elf, game.map, manifest.json; the last
//! KEEP builds of each cartridge). A crash's addresses mean something only with the very ELF that was linked.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use std::process::Command;

pub const KEEP: usize = 3;

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

/// The runtime's and the Switch host's sources as one digest (a change not yet committed counts too).
pub fn sources_digest(root: &Path) -> String {
    let mut h = Sha256::new();
    fn walk(d: &Path, out: &mut Vec<PathBuf>) {
        for e in std::fs::read_dir(d).into_iter().flatten().flatten() {
            let p = e.path();
            if p.is_dir() {
                walk(&p, out);                          // (the shaders are in a folder of their own)
            } else if p.extension().is_some_and(|x| x == "cpp" || x == "h" || x == "glsl") {
                out.push(p);
            }
        }
    }
    for d in [root.join("ndskit").join("runtime"), root.join("platform").join("switch")] {
        let mut files = vec![];
        walk(&d, &mut files);
        let rel = |p: &Path| p.strip_prefix(&d).map(|r| r.to_string_lossy().replace('\\', "/")).unwrap_or_default();
        files.sort_by_key(|p| rel(p));
        for p in files {
            h.update(rel(&p).as_bytes());
            h.update([0]);
            let b = std::fs::read(&p).unwrap_or_default();
            h.update(String::from_utf8_lossy(&b).replace("\r\n", "\n").as_bytes());   // (a Windows checkout: the same)
        }
    }
    hex(&h.finalize())
}

/// The commit the sources are at ("+changes" when they differ from it), or "" with no git.
pub fn git_commit(root: &Path) -> String {
    let run = |args: &[&str]| {
        let mut c = Command::new("git");
        c.arg("-C").arg(root).args(args);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            c.creation_flags(0x0800_0000);
        }
        c.output().ok().filter(|o| o.status.success()).map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
    };
    let Some(c) = run(&["rev-parse", "--short=12", "HEAD"]) else { return String::new() };
    let dirty = run(&["status", "--porcelain", "--", "ndskit/runtime", "platform/switch", "core/src"]).is_some_and(|d| !d.is_empty());
    if dirty { format!("{c}+changes") } else { c }
}

/// The runtime contract the recompiled code was made for (modules.cpp).
pub fn runtime_abi(recomp: &Path) -> Option<u32> {
    let t = std::fs::read_to_string(recomp.join("modules.cpp")).ok()?;
    let at = t.find("nds_runtime_abi_")? + "nds_runtime_abi_".len();
    t[at..].chars().take_while(|c| c.is_ascii_digit()).collect::<String>().parse().ok()
}

/// Why code recompiled here is not for the runtime in root/ndskit, if it is not: said before the compiler and the linker
/// are asked, which know it only as a symbol that is not there (core.cpp).
pub fn contract(root: &Path, recomp: &Path) -> Result<(), String> {
    let runtime = std::fs::read_to_string(root.join("ndskit").join("runtime").join("core.cpp")).ok().and_then(|t| {
        t.split("nds_runtime_abi_").skip(1).find_map(|r| {
            let n = r.trim_start_matches(|c: char| c.is_ascii_digit());
            n.starts_with(" =").then(|| r[..r.len() - n.len()].parse::<u32>().ok())?
        })
    });
    let code = runtime_abi(recomp);
    if code.is_some() && code == runtime {
        return Ok(());
    }
    let said = |n: Option<u32>| n.map_or("none".to_string(), |n| n.to_string());
    Err(format!("the recompiler and the runtime are of different versions: the code is made for contract {}, ndskit/runtime beside this \
                 program has {}. Install nds-nx again, whole", said(code), said(runtime)))
}

pub fn compiler_version(gxx: &Path) -> String {
    Command::new(gxx).arg("--version").output().ok()
        .and_then(|o| String::from_utf8_lossy(&o.stdout).lines().next().map(|l| l.trim().to_string())).unwrap_or_default()
}

/// The manifest of a build: its id and what it was made of.
pub fn make(root: &Path, recomp_sum: &str, rom: &[u8], recomp: &Path, opt: &str, gxx: &Path, flags: &[String]) -> Value {
    let code: String = rom.get(0x0C..0x10).map(|b| String::from_utf8_lossy(b).to_string()).unwrap_or_default();
    let mut m = json!({
        "build_id": "", "git_commit": git_commit(root), "rom_code": code, "rom_revision": rom.get(0x1E).copied().unwrap_or(0),
        "rom_sha256": hex(&Sha256::digest(rom)), "runtime_abi": runtime_abi(recomp), "compiler_version": compiler_version(gxx),
        "optimization_flags": opt, "sources": sources_digest(root), "recompiled_from": recomp_sum,
    });
    let id = hex(&Sha256::digest(json!([m, flags]).to_string().as_bytes()))[..12].to_string();
    m["build_id"] = json!(id);
    m
}

/// The text the program logs at its start (`build: ...`).
pub fn line(m: &Value) -> String {
    let s = |k: &str| m[k].as_str().unwrap_or("").to_string();
    let commit = s("git_commit");
    let compiler = s("compiler_version");
    format!("{}; commit {}; cartridge {} rev {}, sha256 {}; runtime contract {}; {}; {}", s("build_id"),
            if commit.is_empty() { "none".into() } else { commit }, s("rom_code"), m["rom_revision"],
            &s("rom_sha256")[..16.min(s("rom_sha256").len())], m["runtime_abi"], s("optimization_flags"),
            if compiler.is_empty() { "compiler unknown".into() } else { compiler })
}

/// build_info.cpp: the line as nds_build_info.
pub fn source(m: &Value) -> String {
    format!("extern \"C\" const char nds_build_info[] = \"{}\";\n", line(m).replace('\\', "\\\\").replace('"', "\\\""))
}

/// game.elf, game.map and manifest.json to home/diagnostics/builds/<id>/; only the last KEEP of the cartridge stay.
pub fn archive(home: &Path, build: &Path, m: &Value, title: &str) -> std::io::Result<PathBuf> {
    let top = home.join("diagnostics").join("builds");
    let id = m["build_id"].as_str().unwrap_or("unknown").to_string();
    let d = top.join(&id);
    let link = |p: &Path| std::fs::symlink_metadata(p).is_ok_and(|x| x.file_type().is_symlink());
    // (no link or junction on the way, each looked at before anything is made in it: the folder is where home says,
    // home's own place taken as it is)
    std::fs::create_dir_all(home)?;
    let (mut at, mut want) = (home.to_path_buf(), std::fs::canonicalize(home)?);
    for part in ["diagnostics", "builds", id.as_str()] {
        at.push(part);
        want.push(part);
        if std::fs::symlink_metadata(&at).is_ok() && std::fs::canonicalize(&at)? != want {
            return Err(std::io::Error::other(format!("{}: a link where the builds are kept", at.display())));
        }
        std::fs::create_dir_all(&at)?;
    }
    let gone = |p: &Path| match std::fs::remove_file(p) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e),
        _ => Ok(()),
    };
    for f in ["game.elf", "game.map", "manifest.json"] {
        // (what a run before left half written, or a link)
        gone(&d.join(format!("{f}.new")))?;
        if link(&d.join(f)) {
            gone(&d.join(f))?;
        }
    }
    for f in ["game.elf", "game.map"] {
        if build.join(f).exists() {
            let tmp = d.join(format!("{f}.new"));
            std::fs::copy(build.join(f), &tmp)?;
            std::fs::rename(&tmp, d.join(f))?;
        } else {
            gone(&d.join(f))?;                                // (not another build's left in its place)
        }
    }
    let mut full = m.clone();
    full["title"] = json!(title);
    full["built_at"] = json!(std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|t| t.as_secs()).unwrap_or(0));
    let tmp = d.join("manifest.json.new");
    std::fs::write(&tmp, serde_json::to_string_pretty(&full).unwrap_or_default())?;
    std::fs::rename(&tmp, d.join("manifest.json"))?;
    let mut same = vec![];
    for e in std::fs::read_dir(&top)?.flatten() {
        let name = e.file_name().to_string_lossy().to_string();
        // (only the folders it makes: a 12-digit id, named so in its manifest; not a link)
        if name.len() != 12 || !name.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()) || link(&e.path()) {
            continue;
        }
        let p = e.path().join("manifest.json");
        if link(&p) {
            continue;
        }
        let Ok(t) = std::fs::read_to_string(&p) else { continue };
        let Ok(v) = serde_json::from_str::<Value>(&t) else { continue };      // (not one of these: left alone)
        if v["build_id"] == json!(name) && name != id && v["rom_code"] == m["rom_code"] {   // (this one stays)
            if let Ok(when) = std::fs::metadata(&p).and_then(|x| x.modified()) {
                same.push((when, e.path()));
            }
        }
    }
    same.sort_by(|a, b| b.0.cmp(&a.0));
    for (_, old) in same.into_iter().skip(KEEP - 1) {
        let _ = std::fs::remove_dir_all(old);
    }
    Ok(d)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_last_builds_of_a_cartridge_stay() {
        let home = std::env::temp_dir().join(format!("nds-buildid-{}", std::process::id()));
        let build = home.join("b");
        std::fs::create_dir_all(&build).unwrap();
        std::fs::write(build.join("game.elf"), b"elf").unwrap();
        let top = home.join("diagnostics").join("builds");
        // a folder of the user's with a manifest of the same cartridge: not one of these, left alone
        std::fs::create_dir_all(top.join("kept by hand")).unwrap();
        std::fs::write(top.join("kept by hand").join("manifest.json"), r#"{"rom_code": "ABCE"}"#).unwrap();
        for k in 0..5 {
            let m = json!({"build_id": format!("00000000000{k}"), "rom_code": "ABCE"});
            archive(&home, &build, &m, "t").unwrap();
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        archive(&home, &build, &json!({"build_id": "ffffffffffff", "rom_code": "XYZE"}), "t").unwrap();
        let mut left: Vec<String> = std::fs::read_dir(&top).unwrap().flatten().map(|e| e.file_name().to_string_lossy().to_string()).collect();
        left.sort();
        assert_eq!(left, ["000000000002", "000000000003", "000000000004", "ffffffffffff", "kept by hand"]);
        assert_eq!(std::fs::read(top.join("000000000004").join("game.elf")).unwrap(), b"elf");
        std::fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn code_for_another_runtime_is_told_apart() {
        let d = std::env::temp_dir().join(format!("nds-contract-{}", std::process::id()));
        let (rt, code) = (d.join("ndskit").join("runtime"), d.join("recomp"));
        std::fs::create_dir_all(&rt).unwrap();
        std::fs::create_dir_all(&code).unwrap();
        std::fs::write(rt.join("core.cpp"), "// nds_runtime_abi_N, was nds_runtime_abi_8\nextern const int nds_runtime_abi_12 = 12;\n").unwrap();
        for (n, fits) in [(12, true), (1, false), (11, false), (13, false)] {
            std::fs::write(code.join("modules.cpp"), format!("extern const int nds_runtime_abi_{n};\nextern const int* const g_arm_abi = &nds_runtime_abi_{n};\n")).unwrap();
            let said = contract(&d, &code);
            assert_eq!(said.is_ok(), fits, "{n}: {said:?}");
            assert!(fits || said.unwrap_err().contains(&format!("contract {n}, ndskit/runtime beside this program has 12")));
        }
        std::fs::write(code.join("modules.cpp"), "").unwrap();          // (made before there was a number)
        assert!(contract(&d, &code).unwrap_err().contains("contract none"));
        std::fs::remove_dir_all(&d).unwrap();
        // the core this program is made with, and the runtime of the same commit
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
        std::fs::create_dir_all(&code).unwrap();
        std::fs::write(code.join("modules.cpp"), format!("nds_runtime_abi_{};", nds_core::recompile::ABI)).unwrap();
        assert_eq!(contract(&root, &code), Ok(()));
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn the_line_names_the_build() {
        let m = json!({"build_id": "abc", "git_commit": "", "rom_code": "AMCE", "rom_revision": 0, "rom_sha256": "0123456789abcdef00",
                       "runtime_abi": 1, "optimization_flags": "-O1", "compiler_version": "g\"cc"});
        assert_eq!(line(&m), "abc; commit none; cartridge AMCE rev 0, sha256 0123456789abcdef; runtime contract 1; -O1; g\"cc");
        assert!(source(&m).contains("g\\\"cc"));
    }
}
