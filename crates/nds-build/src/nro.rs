//! A linked program (.elf) → a Switch homebrew (.nro): what devkitPro's elf2nro, nacptool and build_romfs
//! do (tools/nro.py, the same bytes), so that a build needs none of them.
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

fn up(n: u64, to: u64) -> u64 {
    n.div_ceil(to) * to
}

fn bad(what: &str) -> std::io::Error {
    std::io::Error::new(std::io::ErrorKind::InvalidData, what.to_string())
}

/// What the Homebrew Menu shows: the title in all the languages, and the defaults of a homebrew.
pub fn nacp(title: &str, author: &str, version: &str) -> Vec<u8> {
    let mut b = vec![0u8; 0x4000];
    // cut on a whole character, always ended by a zero
    fn text(s: &str, n: usize) -> Vec<u8> {
        let mut end = s.len().min(n - 1);
        while !s.is_char_boundary(end) {
            end -= 1;
        }
        let mut v = s.as_bytes()[..end].to_vec();
        v.resize(n, 0);
        v
    }
    for i in 0..12 {
        let mut e = text(title, 0x200);
        e.extend(text(author, 0x100));
        b[i * 0x300..i * 0x300 + 0x300].copy_from_slice(&e);
    }
    b[0x3024..0x3026].copy_from_slice(&[0, 1]);
    b[0x302C..0x302E].copy_from_slice(&[0xFF, 0x0B]);
    b[0x3036] = 1;
    b[0x3040..0x304C].copy_from_slice(&[0x0c, 0xff, 0xff, 0x0a, 0xff, 0x0c, 0x0c, 0x0c, 0x0c, 0x0c, 0x0d, 0x0d]);
    b[0x304C..0x3060].fill(0xFF);
    b[0x3060..0x3070].copy_from_slice(&text(version, 16));
    b[0x3080..0x3088].copy_from_slice(&0x3E00000u64.to_le_bytes());
    b[0x3088..0x3090].copy_from_slice(&0x180000u64.to_le_bytes());
    b[0x30F0..0x30F2].copy_from_slice(&[2, 1]);
    b
}

/// A file of the romfs: its bytes, or a file on disk.
pub enum Source {
    Bytes(Vec<u8>),
    File(PathBuf),
}

impl Source {
    fn size(&self) -> std::io::Result<u64> {
        Ok(match self {
            Source::Bytes(b) => b.len() as u64,
            Source::File(p) => std::fs::metadata(p)?.len(),
        })
    }
}

enum Part<'a> {
    Bytes(Vec<u8>),
    Of(&'a Source),
}

fn parent(p: &str) -> String {
    let t = p.trim_end_matches('/');
    match t.rfind('/') {
        Some(0) | None => "/".into(),
        Some(i) => t[..i].into(),
    }
}

fn base(p: &str) -> Vec<u8> {
    let t = p.trim_end_matches('/');
    t[t.rfind('/').map_or(0, |i| i + 1)..].as_bytes().to_vec()
}

fn buckets(n: usize) -> usize {
    if n < 3 {
        return 3;
    }
    if n < 19 {
        return n | 1;
    }
    let mut n = n;
    while [2, 3, 5, 7, 11, 13, 17].iter().any(|p| n % p == 0) {
        n += 1;
    }
    n
}

fn key(at: u32, name: &[u8]) -> u32 {
    let mut h = at ^ 123456789;
    for &c in name {
        h = h.rotate_right(5) ^ c as u32;
    }
    h
}

/// The image as a list of parts, and its size.
fn romfs(files: &BTreeMap<String, Source>) -> std::io::Result<(Vec<Part<'_>>, u64)> {
    const NONE: u32 = 0xFFFF_FFFF;
    let mut dirs: BTreeMap<String, Vec<String>> = BTreeMap::new(); // a directory: its subdirectories
    dirs.insert("/".into(), vec![]);
    for f in files.keys() {
        let mut d = "/".to_string();
        let parts: Vec<&str> = f.trim_matches('/').split('/').collect();
        for part in &parts[..parts.len() - 1] {
            let sub = format!("{}/{}", d.trim_end_matches('/'), part);
            if !dirs.contains_key(&sub) {
                dirs.insert(sub.clone(), vec![]);
                dirs.get_mut(&d).unwrap().push(sub.clone());
            }
            d = sub;
        }
    }
    let name = |p: &str| base(p);
    let dorder: Vec<String> = dirs.keys().cloned().collect();
    let forder: Vec<String> = files.keys().cloned().collect();
    let (mut dat, mut at) = (BTreeMap::new(), 0u32);
    for d in &dorder {
        dat.insert(d.clone(), at);
        at += 0x18 + up(name(d).len() as u64, 4) as u32;
    }
    let dsize = at;
    let (mut fat, mut at) = (BTreeMap::new(), 0u32);
    for f in &forder {
        fat.insert(f.clone(), at);
        at += 0x20 + up(name(f).len() as u64, 4) as u32;
    }
    let fsize = at;
    let mut sizes = BTreeMap::new();
    for (f, v) in files {
        sizes.insert(f.clone(), v.size()?);
    }
    let (mut place, mut at) = (BTreeMap::new(), 0u64);
    for f in &forder {
        at = up(at, 16);
        place.insert(f.clone(), at);
        at += sizes[f];
    }
    let data = at;
    let after = |p: &String, group: &Vec<String>| -> Option<String> {
        let i = group.iter().position(|x| x == p).unwrap() + 1;
        group.get(i).cloned()
    };
    let in_dir: BTreeMap<String, Vec<String>> =
        dorder.iter().map(|d| (d.clone(), forder.iter().filter(|f| &parent(f) == d).cloned().collect())).collect();
    let subs: BTreeMap<String, Vec<String>> = dorder.iter().map(|d| { let mut s = dirs[d].clone(); s.sort(); (d.clone(), s) }).collect();
    let table = |order: &Vec<String>, offs: &BTreeMap<String, u32>, entry: &dyn Fn(&String, u32, u32) -> Vec<u8>| {
        let mut heads = vec![NONE; buckets(order.len())];
        let mut out = Vec::new();
        for p in order {
            let up_ = if p != "/" { dat[&parent(p)] } else { 0 };
            let n = name(p);
            let k = key(up_, &n) as usize % heads.len();
            out.extend(entry(p, up_, heads[k]));
            let mut padded = n.clone();
            padded.resize(up(n.len() as u64, 4) as usize, 0);
            out.extend(padded);
            heads[k] = offs[p];
        }
        let h: Vec<u8> = heads.iter().flat_map(|v| v.to_le_bytes()).collect();
        (h, out)
    };
    let dir_entry = |d: &String, p: u32, chain: u32| -> Vec<u8> {
        let s = if d != "/" { after(d, &subs[&parent(d)]) } else { None };
        let w = [
            p,
            s.map_or(NONE, |s| dat[&s]),
            subs[d].first().map_or(NONE, |x| dat[x]),
            in_dir[d].first().map_or(NONE, |x| fat[x]),
            chain,
            name(d).len() as u32,
        ];
        w.iter().flat_map(|v| v.to_le_bytes()).collect()
    };
    let file_entry = |f: &String, p: u32, chain: u32| -> Vec<u8> {
        let s = after(f, &in_dir[&parent(f)]);
        let mut v = Vec::new();
        v.extend(p.to_le_bytes());
        v.extend(s.map_or(NONE, |s| fat[&s]).to_le_bytes());
        v.extend(place[f].to_le_bytes());
        v.extend(sizes[f].to_le_bytes());
        v.extend(chain.to_le_bytes());
        v.extend((name(f).len() as u32).to_le_bytes());
        v
    };
    let (dhash, dtable) = table(&dorder, &dat, &dir_entry);
    let (fhash, ftable) = table(&forder, &fat, &file_entry);
    assert_eq!((dtable.len() as u32, ftable.len() as u32), (dsize, fsize));
    let mut o = up(0x200 + data, 4);
    let mut head = vec![0x50u64];
    for t in [&dhash, &dtable, &fhash, &ftable] {
        head.push(o);
        head.push(t.len() as u64);
        o += t.len() as u64;
    }
    head.push(0x200);
    let mut first: Vec<u8> = head.iter().flat_map(|v| v.to_le_bytes()).collect();
    first.resize(0x200, 0);
    let mut parts = vec![Part::Bytes(first)];
    let mut at = 0u64;
    for f in &forder {
        parts.push(Part::Bytes(vec![0; (place[f] - at) as usize]));
        parts.push(Part::Of(&files[f]));
        at = place[f] + sizes[f];
    }
    parts.push(Part::Bytes(vec![0; (up(0x200 + data, 4) - 0x200 - at) as usize]));
    for t in [dhash, dtable, fhash, ftable] {
        parts.push(Part::Bytes(t));
    }
    Ok((parts, o))
}

fn u16_at(b: &[u8], o: usize) -> u16 { u16::from_le_bytes(b[o..o + 2].try_into().unwrap()) }
fn u32_at(b: &[u8], o: usize) -> u32 { u32::from_le_bytes(b[o..o + 4].try_into().unwrap()) }
fn u64_at(b: &[u8], o: usize) -> u64 { u64::from_le_bytes(b[o..o + 8].try_into().unwrap()) }

/// The .nro without its assets.
pub fn program(elf: &[u8]) -> std::io::Result<Vec<u8>> {
    if elf.len() < 0x40 || &elf[..6] != b"\x7fELF\x02\x01" {
        return Err(bad("not a 64-bit little-endian ELF"));
    }
    let (phoff, shoff) = (u64_at(elf, 0x20) as usize, u64_at(elf, 0x28) as usize);
    let (phentsize, phnum, shentsize, shnum) =
        (u16_at(elf, 0x36) as usize, u16_at(elf, 0x38) as usize, u16_at(elf, 0x3A) as usize, u16_at(elf, 0x3C) as usize);
    // every table and piece within the file, before it is read (a cut or strange ELF: an error, not a panic)
    let within = |off: usize, n: usize| off.checked_add(n).is_some_and(|end| end <= elf.len());
    if phentsize < 56 || !within(phoff, phnum * phentsize) || (shnum > 0 && (shentsize < 64 || !within(shoff, shnum * shentsize))) {
        return Err(bad("the ELF's tables are not within it"));
    }
    let mut segs = Vec::new();
    for i in 0..phnum {
        let e = phoff + i * phentsize;
        if u32_at(elf, e) == 1 {
            segs.push((u64_at(elf, e + 8), u64_at(elf, e + 16), u64_at(elf, e + 32), u64_at(elf, e + 40)));
        }
    }
    if segs.len() != 3 || segs[0].1 != 0 {
        return Err(bad("the program has not the three segments of a .nro"));
    }
    let mut end = 0u64;
    for &(off, va, fsize, msize) in &segs {
        // in order, each after the last, within the file and within the 4 GB a .nro's offsets can name
        // (and within 1 GB: a .nro's program is a few MB, and its picture is allocated here whole)
        if va < end || fsize > msize || !within(off as usize, fsize as usize) || va.checked_add(msize).is_none_or(|e| e > (1 << 30) - 0x1000) {
            return Err(bad("the program's segments are not as a .nro's"));
        }
        end = up(va + fsize, 0x1000);
    }
    let mut out: Vec<u8> = Vec::new();
    let mut place = Vec::new();
    for &(off, va, fsize, _) in &segs {
        out.resize(va as usize, 0);
        out.extend_from_slice(&elf[off as usize..(off + fsize) as usize]);
        out.resize(up(out.len() as u64, 0x1000) as usize, 0);
        place.push(va as u32);
        place.push(out.len() as u32 - va as u32);
    }
    let bss = (up(segs[2].1 + segs[2].3, 0x1000) - out.len() as u64) as u32;
    let mut build = Vec::new();
    for i in 0..shnum {
        let e = shoff + i * shentsize;
        let (kind, off, size) = (u32_at(elf, e + 4), u64_at(elf, e + 24) as usize, u64_at(elf, e + 32) as usize);
        if kind == 7 && size >= 16 && within(off, size) && &elf[off + 12..off + 16] == b"GNU\0" && u32_at(elf, off + 8) == 3 {
            build = elf[off + 16..off + size].iter().take(32).copied().collect();
        }
    }
    let mut h = Vec::with_capacity(0x70);
    h.extend_from_slice(b"NRO0");
    for v in [0u32, out.len() as u32, 0] {
        h.extend(v.to_le_bytes());
    }
    for v in &place {
        h.extend(v.to_le_bytes());
    }
    h.extend(bss.to_le_bytes());
    h.extend(0u32.to_le_bytes());
    build.resize(32, 0);
    h.extend(&build);
    h.resize(0x70, 0);
    if out.len() < 0x80 {
        return Err(bad("the program is too small for a .nro's header"));
    }
    out[0x10..0x80].copy_from_slice(&h);
    Ok(out)
}

pub fn write(elf: &Path, out: &Path, title: &str, author: &str, version: &str, icon: Option<&Path>,
             files: &BTreeMap<String, Source>) -> std::io::Result<()> {
    let code = program(&std::fs::read(elf)?)?;
    let pic = match icon { Some(p) => std::fs::read(p)?, None => vec![] };
    let info = nacp(title, author, version);
    let (parts, size) = if files.is_empty() { (vec![], 0) } else { romfs(files)? };
    let a = 0x38u64;
    let b = a + pic.len() as u64;
    let c = b + info.len() as u64;
    // a name of this run's own for the file on its way: one that is there is not written over nor removed
    let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64);
    let part = PathBuf::from(format!("{}.{}-{:x}.part", out.display(), std::process::id(), t & 0xFFFF_FFFF_FFFF));
    let file = std::fs::OpenOptions::new().write(true).create_new(true).open(&part)?;
    // (what goes wrong takes the unfinished file with it: it is this run's own)
    let r = (|| -> std::io::Result<()> {
        let mut f = std::io::BufWriter::new(file);
        f.write_all(&code)?;
        f.write_all(b"ASET")?;
        f.write_all(&0u32.to_le_bytes())?;
        for v in [a, pic.len() as u64, b, info.len() as u64, c, size] {
            f.write_all(&v.to_le_bytes())?;
        }
        f.write_all(&pic)?;
        f.write_all(&info)?;
        let mut written = 0u64;
        for p in &parts {
            match p {
                Part::Bytes(v) => { f.write_all(v)?; written += v.len() as u64; }
                Part::Of(Source::Bytes(v)) => { f.write_all(v)?; written += v.len() as u64; }
                Part::Of(Source::File(path)) => {
                    let mut g = std::fs::File::open(path)?;
                    let mut buf = vec![0u8; 1 << 20];
                    loop {
                        let n = g.read(&mut buf)?;
                        if n == 0 { break; }
                        f.write_all(&buf[..n])?;
                        written += n as u64;
                    }
                }
            }
        }
        if written != size {
            return Err(std::io::Error::other("a file changed while the .nro was being written"));
        }
        f.flush()?;
        drop(f);
        std::fs::rename(&part, out)
    })();
    if r.is_err() {
        let _ = std::fs::remove_file(&part);
    }
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::prop::{Input, Property, Rng, Tried};
    use crate::testing::{elf, good_elf, scratch, tree};

    fn files(list: &[(&str, Source)]) -> BTreeMap<String, Source> {
        let same = |s: &Source| match s { Source::Bytes(b) => Source::Bytes(b.clone()), Source::File(p) => Source::File(p.clone()) };
        list.iter().map(|(n, s)| (n.to_string(), same(s))).collect()
    }

    #[test]
    fn a_program_of_three_segments_is_laid_out() {
        // by the NRO's header (switchbrew, "NRO"): its magic at 0x10, its size at 0x18, each segment's place and
        // size (whole pages) from 0x20, the zeros after them at 0x38, the build-id at 0x40
        let b = program(&good_elf()).unwrap();
        assert_eq!((b.len(), &b[0x10..0x14], u32_at(&b, 0x18)), (0x3000, &b"NRO0"[..], 0x3000));
        assert_eq!((0..7).map(|k| u32_at(&b, 0x20 + 4 * k)).collect::<Vec<_>>(), [0, 0x1000, 0x1000, 0x1000, 0x2000, 0x1000, 0]);
        assert_eq!((&b[0x40..0x54], &b[0x54..0x60]), (&[0xAB; 20][..], &[0; 12][..]));
        assert!(b[0x80..0x100].iter().all(|&x| x == 0xC0) && b[0x2000..0x2041].iter().all(|&x| x == 0xC2) && b[0x2041..].iter().all(|&x| x == 0));
        // more zeros than the last page has room for: 0x2041 + 0x2000 ends in the page before 0x5000
        let far = elf(&[(0, vec![1; 0x100], 0), (0x1000, vec![2; 4], 0), (0x2000, vec![3; 0x41], 0x2000)]);
        assert_eq!(u32_at(&program(&far).unwrap(), 0x38), 0x2000);
    }

    #[test]
    fn the_tables_of_a_program_are_read_as_they_say() {
        let good = good_elf();
        let want = program(&good).unwrap();
        let with = |edits: &[(usize, &[u8])]| { let mut b = good.clone(); for (at, v) in edits { b[*at..*at + v.len()].copy_from_slice(v); } b };
        let (phoff, shoff) = (u64_at(&good, 0x20) as usize, u64_at(&good, 0x28) as usize);
        // program headers of 64 bytes each (more than this version's 56), in a table at the end
        let mut wide = with(&[(0x20, &(good.len() as u64).to_le_bytes()), (0x36, &64u16.to_le_bytes())]);
        for k in 0..3 {
            wide.extend(&good[phoff + 56 * k..phoff + 56 * (k + 1)]);
            wide.extend([0xEE; 8]);
        }
        assert_eq!(program(&wide).unwrap(), want);
        assert!(program(&wide[..wide.len() - 1]).is_err(), "the last of them cut");
        assert!(program(&with(&[(0x36, &55u16.to_le_bytes())])).is_err());
        // no sections: wherever their table is said to be; sections shorter than theirs are: an error
        let none = program(&with(&[(0x28, &[0xFF; 8]), (0x3C, &[0, 0])])).unwrap();
        assert_eq!((&none[..0x40], &none[0x40..0x60], &none[0x60..]), (&want[..0x40], &[0u8; 32][..], &want[0x60..]), "all but the build-id");
        assert!(program(&with(&[(0x3A, &63u16.to_le_bytes())])).is_err());
        // zeros up to the last page under 1 GB, and a byte more
        let zeros = |end: u64| with(&[(phoff + 2 * 56 + 40, &(end - 0x2000).to_le_bytes())]);
        assert_eq!(u32_at(&program(&zeros((1 << 30) - 0x1000)).unwrap(), 0x38), (1 << 30) - 0x1000 - 0x3000);
        assert!(program(&zeros((1 << 30) - 0xFFF)).is_err());
        // the build-id: of a note (7) of GNU's with 16 bytes at least and the type 3, whichever section it is
        let id = |b: &[u8]| program(b).unwrap()[0x40..0x54].to_vec();
        let note = u64_at(&good, shoff + 24) as usize;
        let mut second = with(&[(0x3C, &2u16.to_le_bytes()), (0x28, &(good.len() as u64 + 64).to_le_bytes())]);
        second.extend([0; 128]); // (the first of the two, and as much before it: no section is found going back)
        second.extend(&good[shoff..shoff + 64]);
        assert_eq!(id(&second), [0xAB; 20]);
        for (what, b) in [
            ("no note", with(&[(shoff + 4, &[1])])), ("too short", with(&[(shoff + 32, &15u64.to_le_bytes())])),
            ("another's", with(&[(note + 12, b"XXX\0")])), ("of another type", with(&[(note + 8, &[1])])),
            ("outside the file", with(&[(shoff + 24, &(good.len() as u64 - 8).to_le_bytes())])),
        ] {
            assert_eq!(id(&b), [0; 20], "{what}");
        }
    }

    #[test]
    fn a_spoilt_program_is_an_error_and_leaves_no_file() {
        let d = scratch("nro-elf");
        let (from, to) = (d.join("game.elf"), d.join("game.nro"));
        let pack = |b: &[u8]| {
            std::fs::write(&from, b).unwrap();
            write(&from, &to, "t", "nds-nx", "1", None, &BTreeMap::new())
        };
        let good = good_elf();
        pack(&good).unwrap();
        assert!(to.exists());
        std::fs::remove_file(&to).unwrap();
        // cut anywhere: in its header, its tables, a segment or the table of sections, which ends it
        for n in 0..good.len() {
            assert!(program(&good[..n]).is_err(), "cut at 0x{n:X}");
        }
        let seg = |va: u64, n: usize| (va, vec![1u8; n], 0u64);
        let field = |at: usize, v: u64| { let mut b = good.clone(); b[at..at + 8].copy_from_slice(&v.to_le_bytes()); b };
        let (one, two, three) = (0x40, 0x40 + 56, 0x40 + 112); // (the program headers; p_offset 8, p_filesz 32, p_memsz 40 in each)
        let cases: Vec<(&str, Vec<u8>)> = vec![
            ("cut in its header", good[..0x3F].to_vec()), ("cut in its tables", good[..0x60].to_vec()), ("cut in a segment", good[..0x120].to_vec()),
            ("no ELF", vec![0; 0x400]), ("a 32-bit one", { let mut b = good.clone(); b[4] = 1; b }),
            ("two segments", elf(&[seg(0, 0x100), seg(0x1000, 8)])), ("four", elf(&[seg(0, 0x100), seg(0x1000, 8), seg(0x2000, 8), seg(0x3000, 8)])),
            ("the last two the other way round", elf(&[seg(0, 0x100), seg(0x2000, 8), seg(0x1000, 8)])),
            ("the first not at 0", elf(&[seg(0x1000, 0x100), seg(0x2000, 8), seg(0x3000, 8)])),
            ("one over another", elf(&[seg(0, 0x1001), seg(0x1000, 8), seg(0x2000, 8)])),
            ("too small for the header", elf(&[seg(0, 0), seg(0, 0), seg(0, 0)])),
            ("p_memsz past 1 GB", field(three + 40, 1 << 30)), ("p_memsz of all ones", field(three + 40, u64::MAX)),
            ("p_memsz under p_filesz", field(three + 40, 1)), ("p_filesz of all ones", field(two + 32, u64::MAX)),
            ("p_offset of all ones", field(one + 8, u64::MAX)), ("the tables' place of all ones", field(0x20, u64::MAX)),
            ("the sections' place of all ones", field(0x28, u64::MAX)),
        ];
        for (what, b) in &cases {
            let e = pack(b).expect_err(what);
            assert_eq!(e.kind(), std::io::ErrorKind::InvalidData, "{what}: {e}");
            assert_eq!(tree(&d).len(), 1, "{what}: only the ELF is there");
        }
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn a_write_that_fails_leaves_everything_as_it_was() {
        let d = scratch("nro-write");
        std::fs::write(d.join("game.elf"), good_elf()).unwrap();
        std::fs::write(d.join("a.bin"), "a file").unwrap();
        std::fs::write(d.join("game.nro.1-2.part"), "another run's").unwrap();
        for (n, f) in [("full.nro", Some("mine.txt")), ("empty.nro", None)] {
            std::fs::create_dir(d.join(n)).unwrap();
            f.map(|f| std::fs::write(d.join(n).join(f), "mine").unwrap());
        }
        let pack = |to: &str, icon: Option<&str>, list: &[(&str, Source)]| {
            write(&d.join("game.elf"), &d.join(to), "t", "nds-nx", "1", icon.map(|i| d.join(i)).as_deref(), &files(list))
        };
        let a = || ("/a.bin", Source::File(d.join("a.bin")));
        pack("game.nro", Some("a.bin"), &[a()]).unwrap();
        let before = tree(&d);
        assert!(before.iter().any(|f| f.0 == "game.nro") && before.iter().filter(|f| f.0.ends_with(".part")).count() == 1);
        // the .nro's place is a folder: with something in it, and empty (which a rename may not take either)
        assert!(pack("full.nro", None, &[a()]).is_err() && pack("empty.nro", None, &[a()]).is_err());
        assert_eq!(tree(&d), before);
        // a file of the romfs is not there, nor the icon
        assert!(pack("game.nro", None, &[a(), ("/b.bin", Source::File(d.join("none")))]).is_err());
        assert!(pack("game.nro", Some("none.jpg"), &[a()]).is_err());
        assert_eq!(tree(&d), before);
        // a file that is not as long as it was said to be, once half of the .nro is written (/proc says 0 of its own)
        #[cfg(target_os = "linux")]
        {
            let e = pack("game.nro", None, &[a(), ("/b.bin", Source::File("/proc/self/status".into()))]).unwrap_err();
            assert_eq!(e.to_string(), "a file changed while the .nro was being written");
            assert_eq!(tree(&d), before);
        }
        // and one that goes well takes the old one's place, with nothing left beside it
        pack("game.nro", None, &[a()]).unwrap();
        let after = tree(&d);
        assert_eq!(after.iter().zip(&before).filter(|(x, y)| x != y).map(|(x, _)| x.0.as_str()).collect::<Vec<_>>(), ["game.nro"]);
        assert_eq!(after.len(), before.len());
        std::fs::remove_dir_all(&d).unwrap();
    }

    // ---- properties (prop.rs) ----

    /// The files of a RomFS image, read by its format (switchbrew, "RomFS") and by nothing of this module: the tree
    /// walked from its root by each entry's first child and next brother; and each entry found a second time as the
    /// console's libnx finds it, by its name's hash in its table. Err says what is wrong.
    fn read_romfs(b: &[u8]) -> Result<BTreeMap<String, Vec<u8>>, String> {
        const NONE: usize = 0xFFFF_FFFF;
        let four = |at: usize| b.get(at..at + 4).map(|x| u32::from_le_bytes(x.try_into().unwrap()) as usize).ok_or(format!("nothing at 0x{at:X}"));
        let eight = |at: usize| Ok::<usize, String>(four(at)? | four(at + 4)? << 32);
        // the header: its own size, then the place and the size of four tables, then where the files' bytes begin
        if eight(0)? != 0x50 {
            return Err("its header's size".into());
        }
        let (dir_hash, dirs, file_hash, files, data) = ((eight(8)?, eight(16)?), (eight(24)?, eight(32)?), (eight(40)?, eight(48)?), (eight(56)?, eight(64)?), eight(72)?);
        if files.0 + files.1 > b.len() || dirs.0 + dirs.1 > file_hash.0 || data % 16 != 0 {
            return Err("its tables' places".into());
        }
        let name = |at: usize, n: usize| b.get(at..at + n).map(<[u8]>::to_vec).ok_or("a name past the end".to_string());
        // an entry's place in its table by its parent and name; `head`: how long an entry is before its name
        let find = |hash: (usize, usize), table: (usize, usize), head: usize, chain: usize, parent: usize, want: &[u8]| {
            let mut h = parent as u32 ^ 123_456_789;
            for &c in want {
                h = (h >> 5 | h << 27) ^ c as u32;
            }
            let mut at = four(hash.0 + 4 * (h as usize % (hash.1 / 4)))?;
            for _ in 0..table.1 / head + 1 {
                if at == NONE {
                    break;
                }
                let e = table.0 + at;
                if four(e)? == parent && name(e + head, four(e + head - 4)?)? == want {
                    return Ok(at);
                }
                at = four(e + chain)?;
            }
            Err::<usize, String>(format!("{:?} is not where its hash says", String::from_utf8_lossy(want)))
        };
        let mut out = BTreeMap::new();
        let mut todo = vec![(0usize, String::new())];
        let mut seen = 0;
        while let Some((at, path)) = todo.pop() {
            seen += 1;
            if seen > 10_000 {
                return Err("its folders go round".into());
            }
            // a folder: its parent, next brother, first folder, first file, next of its hash, its name's length
            let e = dirs.0 + at;
            let own = name(e + 24, four(e + 20)?)?;
            if find(dir_hash, dirs, 24, 16, four(e)?, &own)? != at {
                return Err("a folder found by its hash is another".into());
            }
            let mut sub = four(e + 8)?;
            while sub != NONE {
                let s = dirs.0 + sub;
                if four(s)? != at {
                    return Err("a folder whose parent is another".into());
                }
                todo.push((sub, format!("{path}/{}", String::from_utf8(name(s + 24, four(s + 20)?)?).map_err(|e| e.to_string())?)));
                sub = four(s + 4)?;
            }
            let mut file = four(e + 12)?;
            while file != NONE {
                // a file: its parent, next brother, its bytes' place and number (eight bytes each), next of its hash, its name's length
                let f = files.0 + file;
                let own = name(f + 32, four(f + 28)?)?;
                if find(file_hash, files, 32, 24, at, &own)? != file {
                    return Err("a file found by its hash is another".into());
                }
                let (place, size) = (eight(f + 8)?, eight(f + 16)?);
                if place % 16 != 0 || data + place + size > b.len() {
                    return Err(format!("a file's bytes at 0x{place:X}"));
                }
                let full = format!("{path}/{}", String::from_utf8(own).map_err(|e| e.to_string())?);
                if out.insert(full, b[data + place..data + place + size].to_vec()).is_some() {
                    return Err("a file twice".into());
                }
                file = four(f + 4)?;
            }
        }
        Ok(out)
    }

    /// The files that rows [size, folder*, name] say, their names and bytes made of the numbers; None when two are one.
    fn some_files(rows: &[Vec<u64>]) -> Option<BTreeMap<String, Vec<u8>>> {
        let part = |kind: char, n: u64| format!("{kind}{n}{}", ["", "x", ".bin", "é", " and more of it", "ab"][n as usize % 6].repeat(1 + n as usize % 5));
        let mut out = BTreeMap::new();
        for r in rows {
            let [size, folders @ .., name] = &r[..] else { return None };
            if *size > 1 << 20 {
                return None;
            }
            let path = folders.iter().map(|&n| "/".to_string() + &part('d', n)).collect::<String>() + "/" + &part('f', *name);
            if out.insert(path, (0..*size).map(|k| (k * 31 + *name + size) as u8).collect()).is_some() {
                return None;
            }
        }
        Some(out)
    }

    #[test]
    fn a_romfs_read_back_is_what_was_put_in() {
        let d = scratch("nro-romfs");
        std::fs::write(d.join("e"), good_elf()).unwrap();
        std::fs::write(d.join("i"), "a picture").unwrap();
        let make = |rng: &mut Rng| {
            // (at 2 and 3, 18 and 19 entries the hash tables' sizes are chosen another way)
            let n = rng.pick(&[1, 2, 3, 4, 17, 18, 19, 20, 40]);
            let mut names = std::collections::BTreeSet::new();
            (0..n).map(|k| {
                let mut r: Vec<u64> = (0..rng.below(4)).map(|_| rng.below(4)).collect();
                let any = rng.below(1000);
                r.push(rng.pick(&[k, any]));
                if !names.insert(r.clone()) {
                    *r.last_mut().unwrap() = 1000 + k;
                }
                r.insert(0, rng.pick(&[0, 0, 1, 15, 16, 17, 100, 5000]));
                r
            }).collect()
        };
        let holds = |i: &Input| {
            let Some(want) = some_files(i).filter(|f| !f.is_empty()) else { return Ok(Tried::Dropped) };
            let list = want.iter().map(|(n, b)| (n.clone(), Source::Bytes(b.clone()))).collect();
            write(&d.join("e"), &d.join("o"), "t", "nds-nx", "1", Some(&d.join("i")), &list).map_err(|e| e.to_string())?;
            // the .nro: the program (its size at 0x18), then "ASET", a version, and three places and sizes: icon, NACP, RomFS
            let b = std::fs::read(d.join("o")).unwrap();
            let a = &b[u32::from_le_bytes(b[0x18..0x1C].try_into().unwrap()) as usize..];
            let at = |k: usize| u64::from_le_bytes(a[8 * k..8 * k + 8].try_into().unwrap()) as usize;
            if &a[..4] != b"ASET" || &a[at(1)..at(1) + at(2)] != b"a picture" || at(4) != 0x4000 || at(5) + at(6) != a.len() {
                return Err("the .nro's assets".into());
            }
            let got = read_romfs(&a[at(5)..])?;
            if got == want { Ok(Tried::Right) } else { Err(format!("{:?}, not {:?}", got.keys(), want.keys())) }
        };
        Property { name: "a_romfs_read_back_is_what_was_put_in", cases: 200, tries: 1000, make: &make, holds: &holds }.check();
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn a_romfs_of_no_file_and_the_sizes_of_the_hash_tables() {
        // switchbrew's rule for a table of n entries: 3 below 3; the next odd number below 19; else the first number
        // from n on that no prime up to 17 divides
        for (n, want) in [(0usize, 3usize), (1, 3), (2, 3), (3, 3), (4, 5), (16, 17), (18, 19), (19, 19), (20, 23), (24, 29)] {
            let rows: Vec<Vec<u64>> = (0..n as u64).map(|k| vec![k, k]).collect();
            let files = some_files(&rows).unwrap();
            let list: BTreeMap<String, Source> = files.iter().map(|(n, b)| (n.clone(), Source::Bytes(b.clone()))).collect();
            let (parts, size) = romfs(&list).unwrap();
            let mut b = Vec::new();
            for p in &parts {
                match p { Part::Bytes(v) | Part::Of(Source::Bytes(v)) => b.extend(v), Part::Of(Source::File(_)) => unreachable!() }
            }
            assert_eq!(b.len() as u64, size);
            assert_eq!(read_romfs(&b).unwrap(), files, "{n} files");
            assert_eq!(u64_at(&b, 48) as usize / 4, want, "{n} files' hash table");
        }
    }

    #[test]
    fn a_nacp_cuts_a_title_between_letters() {
        // rows: the title's letters, the author's, the version's, as Unicode has them
        let make = |rng: &mut Rng| [0x1F0, 0xF8, 12].map(|n| {
            let long = n / rng.pick(&[1, 1, 1, 2, 3, 4]) + rng.below(12);
            let kind = rng.below(5);
            (0..long).map(|_| match if kind == 4 { rng.below(4) } else { kind } {
                0 => 0x20 + rng.below(0x5F), 1 => 0x410 + rng.below(64), 2 => 0x3041 + rng.below(80), _ => 0x1F600 + rng.below(50),
            }).collect()
        }).to_vec();
        let holds = |i: &Input| {
            let Some(text) = i.iter().map(|r| r.iter().map(|&c| char::from_u32(c as u32).filter(|&c| c != '\0')).collect::<Option<String>>()).collect::<Option<Vec<String>>>()
                else { return Ok(Tried::Dropped) };
            let [title, author, version] = &text[..] else { return Ok(Tried::Dropped) };
            let b = nacp(title, author, version);
            // as many whole letters as there is room for before a zero, and nothing but zeros after them
            let want = |s: &str, room: usize| {
                let mut v = Vec::new();
                for c in s.chars() {
                    if v.len() + c.len_utf8() > room - 1 {
                        break;
                    }
                    v.extend(c.to_string().bytes());
                }
                v.resize(room, 0);
                v
            };
            for l in 0..12 {
                if b[0x300 * l..][..0x200] != want(title, 0x200) || b[0x300 * l + 0x200..][..0x100] != want(author, 0x100) {
                    return Err(format!("the title or the author of language {l}"));
                }
            }
            if b.len() != 0x4000 || b[0x3060..0x3070] != want(version, 16) { Err("the version".into()) } else { Ok(Tried::Right) }
        };
        Property { name: "a_nacp_cuts_a_title_between_letters", cases: 300, tries: 3000, make: &make, holds: &holds }.check();
    }
}
