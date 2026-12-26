//! The Switch's compiler and libraries, without an administrator and without installing anything else (what
//! tools/get_toolchain.py did):
//!
//! Linux:    devkitPro's tools out of devkitPro's own container image (devkitpro/devkita64 on Docker Hub), into
//!           ~/.nds-nx/devkitpro. About 370 MB to download, 1.1 GB on the disk.
//! Windows:  the same version of GCC from Arm (developer.arm.com), and out of that image only devkitPro's headers
//!           and libraries (libnx, deko3d, newlib, libstdc++), which are the same on every system; into
//!           %LOCALAPPDATA%/nds-nx/toolchain. About 530 MB to download, 600 MB on the disk.
//!
//! The downloads go through the system's curl (Windows has had one since 10), so that nothing here needs a TLS
//! library of its own. Its lines are "[p/100] downloading: x of y MB", then what it unpacks.
use sha2::{Digest, Sha256};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const REPO: &str = "devkitpro/devkita64";
const TYPES: &str = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, \
                     application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json";
const PREFIX: &str = "opt/devkitpro/";
const GCC: &str = "15.2.0"; // the two must be of one version: it is checked
const ARM_URL: &str = "https://developer.arm.com/-/media/Files/downloads/gnu/15.2.rel1/binrel/\
                       arm-gnu-toolchain-15.2.rel1-mingw-w64-x86_64-aarch64-none-elf.zip";
const ARM_SHA: &str = "6f6cfd8732d7f5b5ef62ad0663bfe0ad5b89ee3a123ff3f6feda7d8018dd48c1";
const ARM_SIZE: u64 = 168_321_100;

/// Where the toolchain goes by default.
pub fn default_dir() -> PathBuf {
    if cfg!(windows) { crate::build::home().join("toolchain") } else { crate::build::home().join("devkitpro") }
}

fn curl() -> Command {
    let mut c = Command::new(if cfg!(windows) { "curl.exe" } else { "curl" });
    c.args(["-fsSL", "--retry", "3"]);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    c
}

/// A small answer (a token, a manifest) as JSON.
fn json(url: &str, headers: &[String]) -> Result<serde_json::Value, String> {
    let mut c = curl();
    for h in headers {
        c.args(["-H", h]);
    }
    let o = c.arg(url).stderr(Stdio::piped()).output().map_err(|e| format!("curl: {e}"))?;
    if !o.status.success() {
        return Err(format!("{url}: {}", String::from_utf8_lossy(&o.stderr).trim()));
    }
    serde_json::from_slice(&o.stdout).map_err(|e| format!("{url}: {e}"))
}

struct Progress<'a> {
    total: u64,
    before: u64,
    said: i64,
    say: &'a dyn Fn(&str),
}

impl Progress<'_> {
    fn at(&mut self, n: u64) {
        let done = self.before + n;
        let p = (done * 100 / self.total.max(1)).min(100) as i64;
        if p != self.said {
            self.said = p;
            (self.say)(&format!("[{p}/100] downloading: {} of {} MB", done >> 20, self.total >> 20));
        }
    }
}

/// A file fetched to `path`, its sha256 checked.
fn fetch(url: &str, headers: &[String], path: &Path, digest: &str, size: u64, pr: &mut Progress) -> Result<(), String> {
    let mut c = curl();
    for h in headers {
        c.args(["-H", h]);
    }
    let mut child = c.arg("-o").arg(path).arg(url).stderr(Stdio::piped()).spawn().map_err(|e| format!("curl: {e}"))?;
    loop {
        if let Some(st) = child.try_wait().map_err(|e| e.to_string())? {
            if !st.success() {
                let mut e = String::new();
                if let Some(mut s) = child.stderr.take() {
                    let _ = s.read_to_string(&mut e);
                }
                return Err(format!("{url}: {}", e.trim()));
            }
            break;
        }
        pr.at(std::fs::metadata(path).map_or(0, |m| m.len()));
        std::thread::sleep(std::time::Duration::from_millis(300));
    }
    pr.at(size);
    pr.before += size;
    let mut h = Sha256::new();
    let mut f = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = f.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    let got: String = h.finalize().iter().map(|x| format!("{x:02x}")).collect();
    if got != digest {
        return Err("the download came damaged: try again".into());
    }
    Ok(())
}

/// devkitPro's image on Docker Hub: its last layer holds their packages.
struct Image {
    token: String,
    layer: (String, u64),
}

impl Image {
    fn new(arch: &str) -> Result<Image, String> {
        let t = json(&format!("https://auth.docker.io/token?service=registry.docker.io&scope=repository:{REPO}:pull"), &[])?;
        let token = t["token"].as_str().ok_or("Docker Hub gave no token")?.to_string();
        let mut img = Image { token, layer: (String::new(), 0) };
        let mut m = json(&img.url("manifests", "latest"), &img.headers())?;
        if let Some(list) = m["manifests"].as_array() {
            let r = list.iter().find(|x| x["platform"]["architecture"] == arch).and_then(|x| x["digest"].as_str())
                .ok_or(format!("no tools for this machine ({arch})"))?.to_string();
            m = json(&img.url("manifests", &r), &img.headers())?;
        }
        let last = m["layers"].as_array().and_then(|l| l.last()).ok_or("the image has no layers")?;
        img.layer = (last["digest"].as_str().unwrap_or_default().to_string(), last["size"].as_u64().unwrap_or(0));
        Ok(img)
    }
    fn url(&self, kind: &str, r: &str) -> String {
        format!("https://registry-1.docker.io/v2/{REPO}/{kind}/{r}")
    }
    fn headers(&self) -> Vec<String> {
        vec![format!("Authorization: Bearer {}", self.token), format!("Accept: {TYPES}")]
    }
    fn fetch(&self, path: &Path, pr: &mut Progress) -> Result<(), String> {
        let d = &self.layer.0;
        fetch(&self.url("blobs", d), &self.headers(), path, d.trim_start_matches("sha256:"), self.layer.1, pr)
    }
}

/// The layer's entries, each name without its leading "./".
fn each_entry(layer: &Path, mut f: impl FnMut(&str, &mut tar::Entry<flate2::read::GzDecoder<std::fs::File>>) -> Result<(), String>)
              -> Result<(), String> {
    let file = std::fs::File::open(layer).map_err(|e| e.to_string())?;
    let mut t = tar::Archive::new(flate2::read::GzDecoder::new(file));
    for e in t.entries().map_err(|e| e.to_string())? {
        let mut e = e.map_err(|e| e.to_string())?;
        let name = e.path().map_err(|e| e.to_string())?.to_string_lossy().trim_start_matches("./").to_string();
        f(&name, &mut e)?;
    }
    Ok(())
}

/// A new folder of this run's own under `parent` (never one that was there: it is removed whole after).
fn fresh_dir(parent: &Path, stem: &str) -> Result<PathBuf, String> {
    for k in 0..1000 {
        let d = parent.join(format!("{stem}-{}-{k}", std::process::id()));
        match std::fs::create_dir(&d) {
            Ok(()) => {
                // (what made it, for forget_run: a folder without this is not one of ours)
                std::fs::write(d.join(RUN), RUN_TEXT).map_err(|e| format!("{}: {e}", d.display()))?;
                return Ok(d);
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(format!("{}: {e}", d.display())),
        }
    }
    Err(format!("no room for a temporary folder in {}", parent.display()))
}

const RUN: &str = "made-by";
const RUN_TEXT: &str = "nds-nx toolchain\n";

/// After a `toolchain` run in `dest` was stopped from outside (its process `pid` killed, before it could clean up):
/// a set it had moved aside is put back where its new one is not in place, and its temporary folders (those it
/// marked as its own) are removed, but for one that still holds the only copy of something.
pub fn forget_run(dest: &Path, pid: u32) {
    let stem = format!("part-{pid}-");
    for e in std::fs::read_dir(dest).into_iter().flatten().flatten() {
        let tmp = e.path();
        if !e.file_name().to_string_lossy().starts_with(&stem) || !tmp.is_dir()
            || std::fs::read_to_string(tmp.join(RUN)).map_or(true, |t| t != RUN_TEXT) {
            continue;
        }
        let mut only_copy = tmp.join(KEEP).exists();
        for set in ["gcc", "libs"] {
            let (old, to) = (tmp.join(format!("old-{set}")), dest.join(set));
            if !old.exists() || to.join(MARK).exists() {
                continue; // (nothing set aside, or the new set is whole in its place: the old one is of no use)
            }
            // not there: put back; there without the mark (not known to be the new set): both kept
            if to.exists() || std::fs::rename(&old, &to).is_err() {
                only_copy = true;
            }
        }
        if !only_copy {
            let _ = std::fs::remove_dir_all(&tmp);
        }
    }
}

/// Written into each folder this puts in place: what has it is replaced when it is incomplete, nothing else is.
const MARK: &str = "nds-nx.txt";
/// In a temporary folder that holds the only copy of something: it is not removed.
const KEEP: &str = "keep";

fn remove_tmp(tmp: &Path) {
    if !KEPT.with(|k| k.get()) && !tmp.join(KEEP).exists() {
        let _ = std::fs::remove_dir_all(tmp);
    }
}

fn owned(d: &Path) -> bool {
    d.join(MARK).exists() || std::fs::read_dir(d).is_ok_and(|mut r| r.next().is_none())
}

thread_local! {
    /// Set when a temporary folder holds the only copy of what was installed: it is not removed.
    static KEPT: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// `new` becomes `to`; what was there (an incomplete set of ours) is kept at `old` until the new one is in place.
fn put(new: &Path, to: &Path, old: &Path) -> Result<(), String> {
    let e = |x: std::io::Error| format!("{}: {x}", to.display());
    if to.exists() {
        if !owned(to) {
            return Err(format!("{} is there and is not nds-nx's: move it away first", to.display()));
        }
        std::fs::rename(to, old).map_err(e)?;
        if let Err(x) = std::fs::rename(new, to) {
            if std::fs::rename(old, to).is_err() {
                // the older one is only there now: its temporary folder is kept (this run's flag; the file for a later
                // one), and said
                KEPT.with(|k| k.set(true));
                let _ = std::fs::write(old.with_file_name(KEEP), "");
                return Err(format!("{}: {x}; what was there is kept in {}", to.display(), old.display()));
            }
            return Err(e(x));
        }
    } else {
        std::fs::rename(new, to).map_err(e)?;
    }
    std::fs::write(to.join(MARK), "fetched by nds-nx toolchain; replaced by it when incomplete\n").map_err(e)
}

/// The path with its "." and ".." worked out, without asking the disk.
fn lexical(p: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for c in p.components() {
        match c {
            std::path::Component::ParentDir => { out.pop(); }
            std::path::Component::CurDir => {}
            c => out.push(c),
        }
    }
    out
}

/// A path under `base` for a name out of an archive, or Err for one that would leave it.
fn inside(base: &Path, rel: &str) -> Result<PathBuf, String> {
    let mut p = base.to_path_buf();
    for c in Path::new(rel).components() {
        match c {
            // (a part that a push would read as a drive or a root on Windows: not a name of an archive's)
            std::path::Component::Normal(x) if !x.to_string_lossy().contains([':', '\\']) => p.push(x),
            std::path::Component::CurDir => {}
            _ => return Err(format!("a strange name in the archive: {rel}")),
        }
    }
    Ok(p)
}

fn linux(dest: &Path, say: &dyn Fn(&str)) -> Result<(), String> {
    if dest.join("libnx").join("switch.specs").exists() {
        say(&format!("already there: {}", dest.display()));
        return Ok(());
    }
    if dest.exists() {
        return Err(format!("{} exists and is not devkitPro: move it away first", dest.display()));
    }
    let arch = match std::env::consts::ARCH { "x86_64" => "amd64", "aarch64" => "arm64", a => a };
    let image = Image::new(arch)?;
    let parent = dest.parent().ok_or("no folder above it")?;
    std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    let tmp = fresh_dir(parent, "devkitpro-part")?;
    let r = (|| {
        let part = tmp.join("layer");
        image.fetch(&part, &mut Progress { total: image.layer.1, before: 0, said: -1, say })?;
        say("unpacking");
        let root = tmp.join("root");
        each_entry(&part, |name, e| {
            if name.starts_with(PREFIX) {
                inside(&root, name)?;
                // (unpack_in: nor through a link out of it)
                e.unpack_in(&root).map_err(|x| format!("{name}: {x}"))?;
            }
            Ok(())
        })?;
        std::fs::rename(root.join(PREFIX.trim_end_matches('/')), dest).map_err(|e| e.to_string())
    })();
    remove_tmp(&tmp);
    r
}

fn windows(dest: &Path, only: Option<&str>, say: &dyn Fn(&str)) -> Result<(), String> {
    let (gcc, libs) = (dest.join("gcc"), dest.join("libs"));
    let need_gcc = only.is_none_or(|o| o == "gcc") && !gcc.join("bin").join("aarch64-none-elf-g++.exe").exists();
    let curl_ok = curl().arg("--version").stdout(Stdio::null()).status().is_ok_and(|s| s.success());
    if !curl_ok {
        return Err("curl is not here (Windows 10 and later have it)".into());
    }
    let need_libs = only.is_none_or(|o| o == "libs") && !libs.join("libnx").join("switch.ld").exists();
    if !(need_gcc || need_libs) {
        say(&format!("already there: {}", dest.display()));
        return Ok(());
    }
    for (need, d) in [(need_gcc, &gcc), (need_libs, &libs)] {
        if need && d.exists() && !owned(d) {
            return Err(format!("{} is there and is not nds-nx's: move it away first", d.display()));
        }
    }
    std::fs::create_dir_all(dest).map_err(|e| e.to_string())?;
    let image = if need_libs { Some(Image::new("amd64")?) } else { None };
    let total = if need_gcc { ARM_SIZE } else { 0 } + image.as_ref().map_or(0, |i| i.layer.1);
    let mut pr = Progress { total, before: 0, said: -1, say };
    let tmp = fresh_dir(dest, "part")?;
    let r = (|| {
        if need_gcc {
            let part = tmp.join("gcc.zip");
            fetch(ARM_URL, &[], &part, ARM_SHA, ARM_SIZE, &mut pr)?;
            say("unpacking the compiler");
            let new = tmp.join("gcc");
            let mut z = zip::ZipArchive::new(std::fs::File::open(&part).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
            // (Arm's zip holds the whole set in one folder: kept as it is, less its documents and its own libraries)
            for i in 0..z.len() {
                let mut f = z.by_index(i).map_err(|e| e.to_string())?;
                let name = f.name().to_string();
                if name.starts_with("share/") || name.starts_with("aarch64-none-elf/lib/") || name.starts_with("aarch64-none-elf/include/") {
                    continue;
                }
                let to = inside(&new, &name)?;
                if f.is_dir() {
                    std::fs::create_dir_all(&to).map_err(|e| e.to_string())?;
                    continue;
                }
                if let Some(d) = to.parent() {
                    std::fs::create_dir_all(d).map_err(|e| e.to_string())?;
                }
                let mut g = std::fs::File::create(&to).map_err(|e| e.to_string())?;
                std::io::copy(&mut f, &mut g).map_err(|e| format!("{name}: {e}"))?;
            }
            drop(z);
            let _ = std::fs::remove_file(&part);
            put(&new, &gcc, &tmp.join("old-gcc"))?;
        }
        if let Some(image) = &image {
            let part = tmp.join("layer");
            let new = tmp.join("libs");
            image.fetch(&part, &mut pr)?;
            say("unpacking the libraries");
            let a64 = format!("{PREFIX}devkitA64/");
            // of the image: its folder → ours. The last two of a compiler: the libraries for -fPIC code
            let wanted = [(format!("{a64}aarch64-none-elf/include/"), "include/"), (format!("{a64}aarch64-none-elf/lib/pic/"), "lib/"),
                          (format!("{a64}lib/gcc/aarch64-none-elf/{GCC}/pic/"), "gcc/"), (format!("{PREFIX}libnx/"), "libnx/"),
                          (format!("{PREFIX}licenses/"), "licenses/")];
            let links = std::cell::RefCell::new(Vec::<(PathBuf, String, bool)>::new());
            each_entry(&part, |name, e| {
                let kind = e.header().entry_type();
                if !(kind.is_file() || kind.is_symlink() || kind.is_hard_link()) {
                    return Ok(());
                }
                for (a, b) in &wanted {
                    if let Some(rest) = name.strip_prefix(a.as_str()) {
                        let to = inside(&new, &format!("{b}{rest}"))?;
                        if let Some(d) = to.parent() {
                            std::fs::create_dir_all(d).map_err(|e| e.to_string())?;
                        }
                        if kind.is_file() {
                            let mut g = std::fs::File::create(&to).map_err(|e| e.to_string())?;
                            std::io::copy(e, &mut g).map_err(|x| format!("{name}: {x}"))?;
                        } else {
                            // a link: Windows has no links for everyone, the file it names is copied in its place after
                            let target = e.link_name().map_err(|x| x.to_string())?.map(|p| p.to_string_lossy().to_string()).unwrap_or_default();
                            links.borrow_mut().push((to, target, kind.is_hard_link()));
                        }
                    }
                }
                Ok(())
            })?;
            for (to, target, hard) in links.borrow().iter() {
                // a hard link names its file from the image's root, a symbolic one from its own folder
                let from = if *hard {
                    wanted.iter().find_map(|(a, b)| target.trim_start_matches("./").strip_prefix(a.as_str()).map(|r| new.join(format!("{b}{r}"))))
                } else {
                    to.parent().map(|d| d.join(target))
                };
                // (only to a file of the set itself)
                if let Some(f) = from.map(|f| lexical(&f)).filter(|f| f.starts_with(&new) && f.is_file()) {
                    std::fs::copy(f, to).map_err(|e| format!("{}: {e}", to.display()))?;
                }
            }
            if !new.join("gcc").join("libgcc.a").exists() || !new.join("libnx").join("switch.ld").exists() {
                return Err(format!("devkitPro has moved on from GCC {GCC}: this version of nds-nx needs an update"));
            }
            put(&new, &libs, &tmp.join("old-libs"))?;
        }
        Ok(())
    })();
    remove_tmp(&tmp);
    r
}

/// Fetches what is missing into `dest`; `only`: "gcc" or "libs" (Windows: the installer's components).
pub fn get(dest: &Path, only: Option<&str>, say: &dyn Fn(&str)) -> Result<(), String> {
    if only.is_some_and(|o| o != "gcc" && o != "libs") {
        return Err("--only gcc or --only libs".into());
    }
    // NDS_TOOLCHAIN_FORM=windows|linux: the other system's way, for its tests
    let form = std::env::var("NDS_TOOLCHAIN_FORM").unwrap_or_else(|_| (if cfg!(windows) { "windows" } else { "linux" }).into());
    // (absolute: a link's target is checked against it)
    let dest = &std::path::absolute(dest).map_err(|e| e.to_string())?;
    let r = if form == "windows" { windows(dest, only, say) } else { linux(dest, say) };
    if r.is_ok() {
        say(&format!("ready: {}", dest.display()));
    }
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{scratch, tree};
    use std::io::Write;

    fn quiet() -> Progress<'static> {
        Progress { total: 3, before: 0, said: -1, say: &|_| {} }
    }

    #[test]
    fn a_download_is_taken_by_its_sum() {
        assert!(curl().arg("--version").stdout(Stdio::null()).status().is_ok_and(|s| s.success()), "curl is needed here, as it is by the program");
        let d = scratch("fetch");
        std::fs::write(d.join("abc"), "abc").unwrap();
        let url = |f: &str| {
            let p = d.join(f).to_string_lossy().replace('\\', "/");
            format!("file://{}{p}", if p.starts_with('/') { "" } else { "/" })
        };
        // SHA-256 of "abc": FIPS 180-2, appendix B.1
        let sum = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
        let get = |f: &str| fetch(&url(f), &[], &d.join("got"), sum, 3, &mut quiet());
        get("abc").unwrap();
        assert_eq!(std::fs::read(d.join("got")).unwrap(), b"abc");
        for (f, bytes) in [("abd", &b"abd"[..]), ("ab", b"ab"), ("none", b"")] {
            std::fs::write(d.join(f), bytes).unwrap();
            assert_eq!(get(f).unwrap_err(), "the download came damaged: try again", "{f}");
        }
        assert!(get("not there").unwrap_err().starts_with("file://"), "what curl said, with the address");
        std::fs::remove_dir_all(&d).unwrap();
    }

    /// A .tar.gz of these files, their names as given (tar's own writer refuses some of them).
    fn packed(at: &Path, files: &[(&str, &[u8])]) {
        let mut t = tar::Builder::new(flate2::write::GzEncoder::new(std::fs::File::create(at).unwrap(), flate2::Compression::none()));
        for (name, data) in files {
            let mut h = tar::Header::new_ustar();
            h.as_old_mut().name[..name.len()].copy_from_slice(name.as_bytes());
            h.set_size(data.len() as u64);
            h.set_mode(0o644);
            h.set_entry_type(tar::EntryType::Regular);
            h.set_cksum();
            t.append(&h, *data).unwrap();
        }
        t.into_inner().unwrap().finish().unwrap().flush().unwrap();
    }

    /// What `layer` holds written under `to`, each file where inside() puts it.
    fn unpack(layer: &Path, to: &Path) -> Result<(), String> {
        each_entry(layer, |name, e| {
            let p = inside(to, name)?;
            std::fs::create_dir_all(p.parent().unwrap()).unwrap();
            std::io::copy(e, &mut std::fs::File::create(p).unwrap()).map(|_| ()).map_err(|e| e.to_string())
        })
    }

    #[test]
    fn a_name_in_an_archive_does_not_leave_its_folder() {
        let d = scratch("inside");
        let layer = d.join("layer");
        packed(&layer, &[("./a/b.txt", b"b"), ("c.txt", b"c")]);
        unpack(&layer, &d.join("good/base")).unwrap();
        assert_eq!(tree(&d.join("good")).into_iter().map(|f| f.0).collect::<Vec<_>>(), ["base/", "base/a/", "base/a/b.txt", "base/c.txt"]);
        let out = d.join("outside.txt").to_string_lossy().to_string();
        for (k, name) in ["../x", "a/../../x", "/x", &out, "C:/x", "C:x", "a\\x", "..\\x", "a:b"].iter().enumerate() {
            let top = d.join(format!("bad{k}"));
            std::fs::create_dir_all(top.join("base")).unwrap();
            assert_eq!(inside(&top.join("base"), name).unwrap_err(), format!("a strange name in the archive: {name}"));
            if name.len() < 100 {
                packed(&layer, &[(name, b"x")]);
                assert!(unpack(&layer, &top.join("base")).is_err(), "{name}");
            }
            assert_eq!(tree(&top).len(), 1, "{name}: nothing made in its folder nor above it");
        }
        assert!(!d.join("outside.txt").exists() && !d.join("x").exists());
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn a_folder_is_ours_by_its_mark_or_empty() {
        let d = scratch("owned");
        assert!(owned(&d), "empty");
        std::fs::write(d.join("someone.txt"), "").unwrap();
        assert!(!owned(&d), "somebody's");
        std::fs::write(d.join(MARK), "").unwrap();
        assert!(owned(&d), "marked");
        assert!(!owned(&d.join("not-there")));
        std::fs::remove_dir_all(&d).unwrap();
        let p = |x: &str| PathBuf::from(x);
        assert_eq!((lexical(&p("a/./b/../c")), lexical(&p("/a/../../b"))), (p("a/c"), p("/b")));
        assert_eq!(inside(&p("base"), "./a/./b"), Ok(p("base/a/b")));
    }

    #[test]
    fn an_archive_cut_short_is_an_error() {
        let d = scratch("cut");
        let (whole, cut) = (d.join("whole"), d.join("cut"));
        let big = vec![7u8; 3000];
        packed(&whole, &[("a.bin", &big), ("b.bin", b"b")]);
        unpack(&whole, &d.join("good")).unwrap();
        assert_eq!(std::fs::read(d.join("good/a.bin")).unwrap(), big);
        let b = std::fs::read(&whole).unwrap();
        // nothing, in gzip's own header, in a file's, in its bytes, before the next file's header
        for n in [0, 1, 9, 10, 100, 600, 2000, b.len() / 2, 512 + 3000 + 72] {
            std::fs::write(&cut, &b[..n]).unwrap();
            assert!(unpack(&cut, &d.join("bad")).is_err(), "cut at {n} of {}", b.len());
        }
        std::fs::write(&cut, vec![0x55; 1000]).unwrap();
        assert!(unpack(&cut, &d.join("bad")).is_err(), "no gzip");
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn a_run_that_was_stopped_is_cleaned_up_after() {
        const PID: u32 = 4242;
        let d = scratch("forget");
        let put = |f: &str, text: &str| { let p = d.join(f); std::fs::create_dir_all(p.parent().unwrap()).unwrap(); std::fs::write(p, text).unwrap(); };
        let have = |f: &str| d.join(f).exists();
        // its new gcc never came to its place: the old one is put back; its libs did, whole: the old ones go
        put("part-4242-0/made-by", RUN_TEXT);
        put("part-4242-0/old-gcc/bin/g++", "old");
        put("part-4242-0/old-libs/x", "old");
        put("libs/nds-nx.txt", "");
        put("libs/x", "new");
        // not this run's: no mark, another's mark, another process's (one that begins alike too); and a file by such a name
        for f in ["part-4242-1/mine.txt", "part-4242-2/made-by", "part-42421-0/made-by", "part-7-0/made-by", "part-4242-file"] {
            put(f, if f.starts_with("part-4242-2") { "someone else" } else { RUN_TEXT });
        }
        let others = |t: Vec<(String, String)>| t.into_iter().filter(|f| f.0.starts_with("part-") && !f.0.starts_with("part-4242-0")).collect::<Vec<_>>();
        let before = others(tree(&d));
        forget_run(&d, PID);
        assert_eq!(std::fs::read_to_string(d.join("gcc/bin/g++")).unwrap(), "old");
        assert_eq!(std::fs::read_to_string(d.join("libs/x")).unwrap(), "new");
        assert!(!have("part-4242-0"));
        assert_eq!((others(tree(&d)), before.len()), (before, 9), "what is not its own stays");
        // the only copy of something is kept: said so by the run, or a gcc in the way that is not known to be the new one
        put("part-4242-0/made-by", RUN_TEXT);
        put("part-4242-0/keep", "");
        put("part-4242-3/made-by", RUN_TEXT);
        put("part-4242-3/old-gcc/x", "older");
        forget_run(&d, PID);
        assert!(have("part-4242-0/keep") && have("part-4242-3/old-gcc/x") && have("gcc/bin/g++"));
        std::fs::remove_dir_all(&d).unwrap();
    }
}
