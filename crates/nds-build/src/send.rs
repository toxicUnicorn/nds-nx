//! A .nro to the console: over USB (MTP, through Windows's own view of it), to the SD card in the PC, or over FTP
//! (what client/send.py did). What goes wrong is an Error::Key: a text of the window's (client/lang.py's keys).
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

/// On the SD card: where the Homebrew Menu and sphaira look.
pub const FOLDER: &str = "switch";

#[derive(Debug)]
pub enum Error {
    /// the text's key, and what the system said (or nothing)
    Key(&'static str, String),
    Cancelled,
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Error::Key(k, d) if d.is_empty() => write!(f, "{k}"),
            Error::Key(k, d) => write!(f, "{k}: {d}"),
            Error::Cancelled => write!(f, "cancelled"),
        }
    }
}

type R<T> = Result<T, Error>;

/// What a sending tells and is told.
pub struct Job<'a> {
    pub progress: &'a (dyn Fn(u64, u64) + Sync),
    pub say: &'a (dyn Fn(&str) + Sync),
    cancelled: AtomicBool,
    child: Mutex<Option<u32>>,
}

impl<'a> Job<'a> {
    pub fn new(progress: &'a (dyn Fn(u64, u64) + Sync), say: &'a (dyn Fn(&str) + Sync)) -> Job<'a> {
        Job { progress, say, cancelled: AtomicBool::new(false), child: Mutex::new(None) }
    }
    /// From another thread: the sending stops at its next step.
    pub fn cancel(&self) {
        self.cancelled.store(true, Ordering::Relaxed);
        if let Some(pid) = *self.child.lock().unwrap() {
            kill_tree(pid);
        }
    }
    fn step(&self, done: u64, size: u64) -> R<()> {
        if self.cancelled.load(Ordering::Relaxed) {
            return Err(Error::Cancelled);
        }
        (self.progress)(done, size);
        Ok(())
    }
}

fn kill_tree(pid: u32) {
    if cfg!(windows) {
        let mut c = Command::new("taskkill");
        c.args(["/T", "/F", "/PID", &pid.to_string()]).stdout(Stdio::null()).stderr(Stdio::null());
        hide(&mut c);
        let _ = c.status();
    } else {
        let _ = Command::new("kill").arg(pid.to_string()).status();
    }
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

/// Whether a .nro is one of ours (its NACP's author is nds-nx). read(offset, n) gives its bytes there (fewer at its
/// end); a read that fails is the caller's error.
pub fn ours<E>(read: &mut dyn FnMut(u64, usize) -> Result<Vec<u8>, E>) -> Result<bool, E> {
    let h = read(0x10, 0x10)?;
    if h.len() < 0x10 || &h[..4] != b"NRO0" {
        return Ok(false);
    }
    let size = u32::from_le_bytes(h[8..12].try_into().unwrap()) as u64;
    let a = read(size, 0x38)?;
    if a.len() < 0x38 || &a[..4] != b"ASET" {
        return Ok(false);
    }
    let nacp = u64::from_le_bytes(a[0x18..0x20].try_into().unwrap());
    // (the file says where, and it may be anyone's: a place past the end of all numbers is nowhere)
    let Some(at) = nacp.checked_add(size + 0x200).filter(|&at| at <= i64::MAX as u64) else { return Ok(false) };
    let author = read(at, 0x100)?;
    Ok(author.split(|&b| b == 0).next() == Some(b"nds-nx"))
}

// ---- USB ----------------------------------------------------------------------------------------
/// What this PC has sent over USB, console by console (send_mtp.ps1 reads and adds to it): there the file on the
/// console cannot be read, and switch/ holds other homebrew too, so only a file on this list is replaced.
pub fn sent_list() -> PathBuf {
    crate::build::home().join("sent.txt")
}

/// The USB way's PowerShell script, built into the program: written to home()/send_mtp.ps1 (again when it
/// differs) for PowerShell to run.
pub fn usb_script() -> std::io::Result<PathBuf> {
    const TEXT: &str = include_str!("../../../client/send_mtp.ps1");
    let p = crate::build::home().join("send_mtp.ps1");
    if std::fs::read_to_string(&p).map_or(true, |t| t != TEXT) {
        std::fs::create_dir_all(crate::build::home())?;
        std::fs::write(&p, TEXT)?;
    }
    Ok(p)
}

/// Through Windows's own view of the console (DBI's or haze's MTP responder); `script`: client/send_mtp.ps1.
/// check: only whether a console is there.
pub fn usb(script: &Path, path: Option<&Path>, job: &Job) -> R<()> {
    let mut c = Command::new("powershell.exe");
    c.args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]).arg(script);
    match path {
        None => { c.arg("-Check"); }
        Some(p) => {
            c.arg("-File").arg(std::path::absolute(p).map_err(|e| Error::Key("x_time", e.to_string()))?).arg("-List").arg(sent_list());
        }
    }
    c.stdout(Stdio::piped()).stderr(Stdio::null());
    hide(&mut c);
    if job.cancelled.load(Ordering::Relaxed) {
        return Err(Error::Cancelled);
    }
    let mut child = c.spawn().map_err(|e| Error::Key("x_time", e.to_string()))?;
    *job.child.lock().unwrap() = Some(child.id());
    // (a cancel between the start and the line above found no process to stop: it is stopped here)
    if job.cancelled.load(Ordering::Relaxed) {
        kill_tree(child.id());
        let _ = child.wait();
        *job.child.lock().unwrap() = None; // (its number may be another's now)
        return Err(Error::Cancelled);
    }
    let mut word = String::new();
    for line in BufReader::new(child.stdout.take().unwrap()).lines().map_while(Result::ok) {
        let l = line.trim();
        if !l.is_empty() {
            word = l.to_string();
        }
        if word == "replacing" || word == "copying" {
            (job.say)(if word == "replacing" { "usb_replace" } else { "usb_wait" });
        }
    }
    let st = child.wait().map_err(|e| Error::Key("x_time", e.to_string()))?;
    *job.child.lock().unwrap() = None;
    if job.cancelled.load(Ordering::Relaxed) {
        return Err(Error::Cancelled);
    }
    if !st.success() {
        let k = match word.as_str() { "none" => "x_none_long", "folder" => "x_folder", "kept" => "x_kept", "other" => "x_not_ours", _ => "x_time" };
        return Err(Error::Key(k, String::new()));
    }
    Ok(())
}

// ---- the SD card in the PC ----------------------------------------------------------------------
/// The card's free bytes; Err when it is not a console's.
pub fn free(root: &Path) -> R<u64> {
    if root.as_os_str().is_empty() || !root.is_dir() {
        return Err(Error::Key("card_none", String::new()));
    }
    if !root.join("switch").is_dir() {
        return Err(Error::Key("card_not", String::new()));
    }
    disk_free(root).ok_or(Error::Key("card_none", String::new()))
}

#[cfg(windows)]
fn disk_free(root: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn GetDiskFreeSpaceExW(dir: *const u16, free: *mut u64, total: *mut u64, total_free: *mut u64) -> i32;
    }
    let w: Vec<u16> = root.as_os_str().encode_wide().chain([0]).collect();
    let mut free = 0u64;
    // SAFETY: a zero-ended wide string and three out-pointers, as the call takes
    let ok = unsafe { GetDiskFreeSpaceExW(w.as_ptr(), &mut free, std::ptr::null_mut(), std::ptr::null_mut()) };
    (ok != 0).then_some(free)
}

#[cfg(not(windows))]
fn disk_free(root: &Path) -> Option<u64> {
    // df's answer: the free 1K blocks, in its second line's fourth column
    let o = Command::new("df").arg("-Pk").arg(root).output().ok()?;
    let t = String::from_utf8_lossy(&o.stdout);
    t.lines().nth(1)?.split_whitespace().nth(3)?.parse::<u64>().ok().map(|k| k * 1024)
}

pub fn card(root: &Path, path: &Path, job: &Job) -> R<()> {
    let io = |e: std::io::Error| Error::Key("x_time", e.to_string());
    let size = std::fs::metadata(path).map_err(io)?.len();
    if free(root)? < size {
        return Err(Error::Key("x_space", String::new()));
    }
    let dest = root.join(FOLDER);
    std::fs::create_dir_all(&dest).map_err(io)?;
    let name = path.file_name().ok_or(Error::Key("x_time", "no name".into()))?;
    let fin = dest.join(name);
    if fin.exists() {
        let mut f = std::fs::File::open(&fin).map_err(io)?;
        let mut read = |at: u64, n: usize| -> std::io::Result<Vec<u8>> {
            use std::io::Seek;
            f.seek(std::io::SeekFrom::Start(at))?;
            let mut v = Vec::new();
            (&mut f).take(n as u64).read_to_end(&mut v)?;
            Ok(v)
        };
        if !ours(&mut read).map_err(io)? {
            return Err(Error::Key("x_not_ours", String::new()));
        }
    }
    let part = dest.join(part_name(&name.to_string_lossy()));
    // (create_new: a file of that name is someone else's, never written over nor removed)
    let mut b = std::fs::OpenOptions::new().write(true).create_new(true).open(&part).map_err(io)?;
    let r = (|| -> R<()> {
        let mut a = std::fs::File::open(path).map_err(io)?;
        let mut buf = vec![0u8; 1 << 20];
        let mut done = 0u64;
        loop {
            let n = a.read(&mut buf).map_err(io)?;
            if n == 0 {
                break;
            }
            b.write_all(&buf[..n]).map_err(io)?;
            done += n as u64;
            job.step(done, size)?;
        }
        b.sync_all().map_err(io)?;
        drop(b);
        std::fs::rename(&part, &fin).map_err(io)
    })();
    if r.is_err() {
        let _ = std::fs::remove_file(&part);
    }
    r
}

// ---- FTP --------------------------------------------------------------------------------------------
/// A name for the copy on its way, of this sending alone: NAME.<process>-<time>.part.
fn part_name(name: &str) -> String {
    let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64);
    format!("{name}.{}-{:x}.part", std::process::id(), t & 0xFFFF_FFFF_FFFF)
}

/// A plain FTP client, as much of one as the console's servers (DBI's, sphaira's, ftpd) need: passive mode, binary.
struct Ftp {
    ctl: BufReader<TcpStream>,
    host: String,
}

fn ftp_err(e: impl std::fmt::Display) -> Error {
    Error::Key("x_ftp", e.to_string())
}

impl Ftp {
    fn connect(host: &str, port: &str) -> R<Ftp> {
        let h = host.trim().trim_start_matches("ftp://").trim_end_matches('/').to_string();
        if h.is_empty() {
            return Err(Error::Key("x_address", String::new()));
        }
        let port: u16 = if port.trim().is_empty() { 5000 } else { port.trim().parse().map_err(ftp_err)? };
        let addr = (h.as_str(), port).to_socket_addrs().map_err(ftp_err)?.next().ok_or(ftp_err("no address"))?;
        let s = TcpStream::connect_timeout(&addr, Duration::from_secs(8)).map_err(ftp_err)?;
        s.set_read_timeout(Some(Duration::from_secs(8))).map_err(ftp_err)?;
        let mut f = Ftp { ctl: BufReader::new(s), host: addr.ip().to_string() };
        f.reply(&[2])?;
        let (code, _) = f.cmd("USER anonymous")?;
        if code == 331 {
            f.expect("PASS anonymous@", &[2])?;
        } else if code / 100 != 2 {
            return Err(ftp_err(format!("{code}: not let in")));
        }
        Ok(f)
    }
    fn timeout(&self, secs: u64) {
        let _ = self.ctl.get_ref().set_read_timeout(Some(Duration::from_secs(secs)));
    }
    /// A reply: its code and text (all its lines).
    fn read_reply(&mut self) -> R<(u32, String)> {
        let mut line = String::new();
        if self.ctl.read_line(&mut line).map_err(ftp_err)? == 0 {
            return Err(ftp_err("the console closed the connection"));
        }
        let code: u32 = line.get(..3).and_then(|c| c.parse().ok()).ok_or(ftp_err(format!("a strange answer: {}", line.trim())))?;
        let mut text = line.clone();
        if line.as_bytes().get(3) == Some(&b'-') {
            let end = format!("{code} ");
            loop {
                let mut l = String::new();
                if self.ctl.read_line(&mut l).map_err(ftp_err)? == 0 {
                    break;
                }
                text.push_str(&l);
                if l.starts_with(&end) {
                    break;
                }
            }
        }
        Ok((code, text.trim().to_string()))
    }
    fn reply(&mut self, ok: &[u32]) -> R<(u32, String)> {
        let r = self.read_reply()?;
        if !ok.contains(&(r.0 / 100)) {
            return Err(ftp_err(&r.1));
        }
        Ok(r)
    }
    fn cmd(&mut self, c: &str) -> R<(u32, String)> {
        let s = self.ctl.get_mut();
        s.write_all(format!("{c}\r\n").as_bytes()).map_err(ftp_err)?;
        self.read_reply()
    }
    fn expect(&mut self, c: &str, ok: &[u32]) -> R<(u32, String)> {
        let r = self.cmd(c)?;
        if !ok.contains(&(r.0 / 100)) {
            return Err(ftp_err(&r.1));
        }
        Ok(r)
    }
    /// A data connection (PASV: its port; its address is the control one's, as Python's ftplib does).
    fn data(&mut self) -> R<TcpStream> {
        let (_, t) = self.expect("PASV", &[2])?;
        let nums: Vec<u32> = t.split(|c: char| !c.is_ascii_digit()).filter(|x| !x.is_empty()).filter_map(|x| x.parse().ok()).collect();
        if nums.len() < 7 {
            return Err(ftp_err(format!("a strange answer: {t}")));
        }
        let port = (nums[nums.len() - 2] * 256 + nums[nums.len() - 1]) as u16;
        let addr = (self.host.as_str(), port).to_socket_addrs().map_err(ftp_err)?.next().ok_or(ftp_err("no address"))?;
        let s = TcpStream::connect_timeout(&addr, Duration::from_secs(8)).map_err(ftp_err)?;
        s.set_read_timeout(Some(Duration::from_secs(60))).map_err(ftp_err)?;
        // (and a write that waits on a console no longer taking: an error, not a hang that a cancel cannot end)
        s.set_write_timeout(Some(Duration::from_secs(60))).map_err(ftp_err)?;
        Ok(s)
    }
    fn names(&mut self) -> R<Option<Vec<String>>> {
        let mut d = self.data()?;
        let (code, _) = self.cmd("NLST")?;
        if code / 100 == 5 {
            return Ok(None); // an empty folder, or a listing refused: then a read says
        }
        if code / 100 != 1 {
            return Err(ftp_err(format!("NLST: {code}")));
        }
        let mut t = String::new();
        d.read_to_string(&mut t).map_err(ftp_err)?;
        drop(d);
        self.reply(&[2])?;
        Ok(Some(t.lines().map(|l| l.trim().rsplit('/').next().unwrap_or("").to_string()).filter(|x| !x.is_empty()).collect()))
    }
}

/// How long the console takes to answer, in ms.
pub fn ftp_check(host: &str, port: &str) -> R<u64> {
    let mut f = Ftp::connect(host, port)?;
    let t = std::time::Instant::now();
    f.expect("NOOP", &[2])?;
    Ok((t.elapsed().as_millis() as u64).max(1))
}

pub fn ftp(host: &str, port: &str, path: &Path, job: &Job) -> R<()> {
    let io = |e: std::io::Error| Error::Key("x_ftp", e.to_string());
    let name = path.file_name().ok_or(ftp_err("no name"))?.to_string_lossy().to_string();
    let size = std::fs::metadata(path).map_err(io)?.len();
    let part = part_name(&name);
    let old = format!("{part}.old");
    let set_aside = std::cell::RefCell::new(None::<String>); // the older one's name while it is at `old`
    let mut f = Ftp::connect(host, port)?;
    let r = (|| -> R<()> {
        f.expect("CWD /", &[2])?;
        if f.cmd(&format!("CWD {FOLDER}"))?.0 / 100 != 2 {
            f.expect(&format!("MKD {FOLDER}"), &[2])?;
            f.expect(&format!("CWD {FOLDER}"), &[2])?;
        }
        f.timeout(60);
        // a file of the name there, its case aside (the card's FAT does not tell names apart by it)
        let listed = f.names()?;
        let there = match &listed {
            Some(l) => l.iter().find(|n| n.eq_ignore_ascii_case(&name)).cloned(),
            None => Some(name.clone()),
        };
        // the file there that is ours, read to be: only it is ever set aside and removed
        let mut mine_there: Option<String> = None;
        if let Some(there) = &there {
            // a connection of its own, closed after: a transfer cut short must not unsettle the one that sends
            let mut read = |at: u64, n: usize| -> R<Vec<u8>> {
                let mut g = Ftp::connect(host, port)?;
                g.expect(&format!("CWD /{FOLDER}"), &[2])?;
                g.expect("TYPE I", &[2])?;
                let mut d = g.data()?;
                g.expect(&format!("REST {at}"), &[3])?;
                let (code, t) = g.cmd(&format!("RETR {there}"))?;
                if code / 100 != 1 {
                    return Err(Error::Key("x_ftp", format!("{code} {t}")));
                }
                let mut got = Vec::new();
                (&mut d).take(n as u64).read_to_end(&mut got).map_err(ftp_err)?;
                Ok(got)
            };
            match ours(&mut read) {
                Ok(true) => mine_there = Some(there.clone()),
                Ok(false) => return Err(Error::Key("x_not_ours", String::new())),
                // 550 is "no such file" or "not let read". With no listing it may be no file at all: the sending goes
                // on, nothing is set aside, and a file there after all is kept (the console's servers do not rename
                // onto one: the new one is not named). SIZE seeing it: there, unreadable, not known to be ours.
                Err(Error::Key("x_ftp", t)) if listed.is_none() && t.starts_with("550") => {
                    f.expect("TYPE I", &[2])?;
                    if f.cmd(&format!("SIZE {there}"))?.0 / 100 == 2 {
                        return Err(Error::Key("x_not_ours", String::new()));
                    }
                }
                Err(e) => return Err(e),
            }
        }
        f.expect("TYPE I", &[2])?;
        let mut d = f.data()?;
        let (code, t) = f.cmd(&format!("STOR {part}"))?;
        if code / 100 != 1 {
            return Err(ftp_err(t));
        }
        let mut src = std::fs::File::open(path).map_err(io)?;
        let mut buf = vec![0u8; 1 << 18];
        let mut done = 0u64;
        loop {
            let n = src.read(&mut buf).map_err(io)?;
            if n == 0 {
                break;
            }
            d.write_all(&buf[..n]).map_err(ftp_err)?;
            done += n as u64;
            job.step(done, size)?;
        }
        drop(d);
        f.reply(&[2])?;
        // the older one (read ours above) is set aside, not deleted, until the new one has its name: a rename
        // that fails puts it back (on a connection of its own, below, when this one is gone)
        let there = mine_there.clone().unwrap_or_default();
        if mine_there.is_none() {
            // nothing read ours there: a file there now (unreadable, or come meanwhile) is no one's to replace, and
            // a server that renames onto a file would replace it. Asked again: by the listing when there is one,
            // else by SIZE, whose 550 alone says "no such file" (any other answer: not known, so not replaced).
            // (What is left: a server that lists nothing, lets nothing be read, answers 550 for a file it hides and
            // renames onto files. The console's servers list.)
            let present = match f.names()? {
                Some(l) => l.iter().any(|n| n.eq_ignore_ascii_case(&name)),
                None => {
                    f.expect("TYPE I", &[2])?;
                    match f.cmd(&format!("SIZE {name}"))?.0 {
                        550 => false,
                        _ => true,
                    }
                }
            };
            if present {
                return Err(Error::Key("x_not_ours", String::new()));
            }
        }
        let mut aside = false;
        if mine_there.is_some() && f.cmd(&format!("RNFR {there}"))?.0 / 100 == 3 {
            // (noted before the answer: one lost with the connection still has it put back below)
            *set_aside.borrow_mut() = Some(there.clone());
            aside = f.cmd(&format!("RNTO {old}"))?.0 / 100 == 2;
            if !aside {
                *set_aside.borrow_mut() = None;
            }
        }
        let named = f.cmd(&format!("RNFR {part}")).and_then(|(c, t)| if c / 100 == 3 { f.cmd(&format!("RNTO {name}")) } else { Ok((c, t)) });
        match named {
            Ok((c, _)) if c / 100 == 2 => {
                if aside {
                    let _ = f.cmd(&format!("DELE {old}"));
                }
                Ok(())
            }
            other => {
                if aside {
                    let back = f.cmd(&format!("RNFR {old}")).and_then(|(c, _)| if c / 100 == 3 { f.cmd(&format!("RNTO {there}")) } else { Ok((c, String::new())) });
                    if back.is_ok_and(|(c, _)| c / 100 == 2) {
                        *set_aside.borrow_mut() = None;
                    }
                }
                Err(match other { Ok((_, t)) => ftp_err(t), Err(e) => e })
            }
        }
    })();
    if r.is_err() {
        // what came of the new one is of no use (it is this sending's own name: nothing else is touched); the older
        // one, still set aside, gets its name back
        if let Ok(mut g) = Ftp::connect(host, port) {
            let _ = g.cmd(&format!("CWD /{FOLDER}"));
            let _ = g.cmd(&format!("DELE {part}"));
            if let Some(there) = set_aside.borrow().as_ref() {
                if g.cmd(&format!("RNFR {old}")).is_ok_and(|(c, _)| c / 100 == 3) {
                    let _ = g.cmd(&format!("RNTO {there}"));
                }
            }
        }
    }
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{good_elf, scratch};
    use std::collections::BTreeMap;

    fn nro(author: &str) -> Vec<u8> {
        // (the tests run at once, and more than one may ask for the same author)
        static N: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let d = scratch(&format!("send-{}", N.fetch_add(1, Ordering::Relaxed)));
        std::fs::write(d.join("e"), good_elf()).unwrap();
        crate::nro::write(&d.join("e"), &d.join("o"), "t", author, "1", None, &BTreeMap::new()).unwrap();
        let b = std::fs::read(d.join("o")).unwrap();
        std::fs::remove_dir_all(&d).unwrap();
        b
    }

    /// ours() of a file of these bytes; Err when it panics.
    fn asked(b: &[u8]) -> Result<bool, String> {
        std::panic::catch_unwind(|| {
            ours::<()>(&mut |at, n| Ok(b.get(at.min(b.len() as u64) as usize..).map_or(vec![], |r| r[..n.min(r.len())].to_vec()))).unwrap()
        }).map_err(|_| "it panics".into())
    }

    /// Where the .nro's assets begin (the program's size, at 0x18), and the place of the NACP's offset in them.
    fn assets(b: &[u8]) -> (usize, usize) {
        let size = u32::from_le_bytes(b[0x18..0x1C].try_into().unwrap()) as usize;
        (size, size + 0x18)
    }

    #[test]
    fn a_nro_is_ours_by_its_author_alone() {
        let good = nro("nds-nx");
        assert_eq!(asked(&good), Ok(true));
        assert_eq!((asked(&nro("nds-nx2")), asked(&nro("someone"))), (Ok(false), Ok(false)));
        // cut in its header, before its assets, in their header, before the author's name, in it
        let (size, nacp) = assets(&good);
        for n in [0, 0x1F, 0x20, size, size + 0x37, size + 0x38, size + 0x38 + 0x200, size + 0x38 + 0x205] {
            assert_eq!(asked(&good[..n]), Ok(false), "cut at 0x{n:X}");
        }
        for at in [0x10, size] {
            let mut b = good.clone();
            b[at] ^= 1;
            assert_eq!(asked(&b), Ok(false), "its magic at 0x{at:X}");
        }
        let mut b = good.clone();
        b[nacp..nacp + 8].copy_from_slice(&(1u64 << 40).to_le_bytes());
        assert_eq!(asked(&b), Ok(false), "a NACP past the end");
    }

    /// A NACP said to be near u64::MAX is nowhere: such a file is not ours. A sum that goes round (it did: a panic in
    /// a debug build) ends near the assets' beginning, where this file has the name put.
    #[test]
    fn a_nacp_at_the_end_of_all_is_nowhere() {
        let good = nro("someone");
        let (size, nacp) = assets(&good);
        for back in [0, 0x100, 0x1C0] {
            let mut b = good.clone();
            b[nacp..nacp + 8].copy_from_slice(&(u64::MAX - back).to_le_bytes());
            let round = size + 0x1FF - back as usize;
            b[round..round + 7].copy_from_slice(b"nds-nx\0");
            assert_eq!(asked(&b), Ok(false), "u64::MAX - 0x{back:X}");
        }
        // and one whose sum is a number, but no place a file can have: nothing is read there
        for at in [u64::MAX, i64::MAX as u64 + 1] {
            let mut b = good.clone();
            b[nacp..nacp + 8].copy_from_slice(&(at - size as u64 - 0x200).to_le_bytes());
            let far = ours::<String>(&mut |o, n| if o > 1 << 40 { Err(format!("read at {o:X}")) } else { Ok(b[o as usize..][..n].to_vec()) });
            assert_eq!(far, Ok(false));
        }
    }
}
