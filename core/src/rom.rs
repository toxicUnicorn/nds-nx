//! A DS cartridge: its header, the two programs, their overlays, and the segments their code
//! runs in. Everything is read with its bounds checked: a dump cut short is an error, not a crash.
use std::fmt;

#[derive(Debug)]
pub struct Error(pub String);

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for Error {}
type Result<T> = std::result::Result<T, Error>;

fn u32_at(d: &[u8], at: usize) -> Result<u32> {
    match d.get(at..at.saturating_add(4)) {
        Some(b) => Ok(u32::from_le_bytes([b[0], b[1], b[2], b[3]])),
        None => Err(Error(format!("nothing at 0x{at:X}: the cartridge is cut short"))),
    }
}

fn part<'a>(d: &'a [u8], at: usize, end: usize, what: &str) -> Result<&'a [u8]> {
    d.get(at..end).ok_or_else(|| Error(format!("{what} lies outside the cartridge")))
}

/// Undoes the SDK's backward LZ. The last 8 bytes say how much of the end is compressed, how long this
/// footer is, and how much longer it all becomes; what lies before is stored plain.
pub fn blz(data: &[u8]) -> Result<Vec<u8>> {
    if data.len() < 8 {
        return Ok(data.to_vec());
    }
    let (sizes, extra) = (u32_at(data, data.len() - 8)?, u32_at(data, data.len() - 4)? as usize);
    if extra == 0 {
        return Ok(data.to_vec());
    }
    let bad = || Error("an overlay or program does not decompress".into());
    let (packed, footer) = ((sizes & 0xFF_FFFF) as usize, (sizes >> 24) as usize);
    if packed > data.len() || footer > data.len() || extra > 64 << 20 {
        return Err(bad());
    }
    let mut out = data.to_vec();
    out.resize(data.len() + extra, 0);
    let (mut src, mut dst, stop) = (data.len() - footer, out.len(), data.len() - packed);
    while src > stop && dst > stop {
        src -= 1;
        let mut flags = data[src];
        for _ in 0..8 {
            if src <= stop || dst <= stop {
                break;
            }
            if flags & 0x80 != 0 {
                if src < 2 {
                    return Err(bad());
                }
                src -= 2;
                let pair = (data[src + 1] as usize) << 8 | data[src] as usize;
                let (n, back) = ((pair >> 12) + 3, (pair & 0xFFF) + 3);
                for _ in 0..n.min(dst - stop) {
                    dst -= 1;
                    out[dst] = *out.get(dst + back).ok_or_else(bad)?;
                }
            } else {
                src -= 1;
                dst -= 1;
                out[dst] = data[src];
            }
            flags <<= 1;
        }
    }
    Ok(out)
}

/// Undoes the forward LZ that a game unpacks itself: a word with the kind in its lowest byte and the size of it all above,
/// then eight things to a byte of flags, a byte or "n bytes, the same as those `back` before". The kinds: 10h and 11h, which
/// the BIOS and the SDK know, and 40h, 11h's lengths in halfwords of the other order, its flags negated. None: these bytes
/// are not that, or not `size` of it, or something is left over (but for a few bytes, or any number of 00 or FF, that fill the file up).
fn lz(d: &[u8], size: usize) -> Option<Vec<u8>> {
    let (kind, says) = (*d.first()?, (u32_at(d, 0).ok()? >> 8) as usize);
    if !matches!(kind, 0x10 | 0x11 | 0x40) || says != size || size == 0 {
        return None;
    }
    let mut from = d[4..].iter().map(|&b| b as usize);
    let mut out = Vec::with_capacity(size);
    while out.len() < size {
        let mut flags = from.next()? as u8;
        if kind == 0x40 {
            flags = flags.wrapping_neg();
        }
        for bit in (0..8).rev() {
            if out.len() == size {
                break;
            }
            if flags >> bit & 1 == 0 {
                out.push(from.next()? as u8);
                continue;
            }
            let (a, b) = (from.next()?, from.next()?);
            let (n, back) = match (kind, a >> 4, b & 15) {
                (0x10, n, _) => (n + 3, ((a & 15) << 8 | b) + 1),
                (0x11, 0, _) => { let c = from.next()?; ((a << 4 | b >> 4) + 0x11, ((b & 15) << 8 | c) + 1) }
                (0x11, 1, _) => { let (c, e) = (from.next()?, from.next()?); (((a & 15) << 12 | b << 4 | c >> 4) + 0x111, ((c & 15) << 8 | e) + 1) }
                (0x11, n, _) => (n + 1, ((a & 15) << 8 | b) + 1),
                _ => {
                    let n = match a & 15 {
                        0 => from.next()? + 0x10,
                        1 => (from.next()? | from.next()? << 8) + 0x110,
                        n => n,
                    };
                    (n, b << 4 | a >> 4)
                }
            };
            if back == 0 || back > out.len() || n > size - out.len() {
                return None;
            }
            for _ in 0..n {
                out.push(out[out.len() - back]);
            }
        }
    }
    (from.len() < 8 || from.clone().all(|b| b == 0) || from.all(|b| b == 0xFF)).then_some(out)
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Cpu {
    Arm9,
    Arm7,
}

/// A CPU's program as the cartridge holds it (`data`) and decompressed (`plain`).
pub struct Code {
    pub offset: usize,
    pub entry: u32,
    pub ram: u32,
    pub data: Vec<u8>,
    pub plain: Vec<u8>,
}

impl Code {
    fn read(rom: &[u8], at: usize) -> Result<Code> {
        let offset = u32_at(rom, at)? as usize;
        let end = offset.saturating_add(u32_at(rom, at + 12)? as usize);
        let data = part(rom, offset, end, "a program")?.to_vec();
        Ok(Code { offset, entry: u32_at(rom, at + 4)?, ram: u32_at(rom, at + 8)?, plain: data.clone(), data })
    }

    pub fn compressed(&self) -> bool {
        self.data != self.plain
    }
}

/// A block the program's start copies to where it runs (the TCMs, the ARM7's WRAM).
#[derive(Clone, Copy, Debug)]
pub struct Autoload {
    pub addr: u32,
    pub size: u32,
    /// Where it lies in the program, as an address.
    pub src: u32,
}

/// The SDK's _start_ModuleParams.
pub struct Params {
    pub autoload_start: u32,
    pub autoloads: Vec<Autoload>,
    pub sdk: u32,
}

const MARK: u32 = 0xDEC0_0621;

fn params(code: &Code, at: usize) -> Result<Params> {
    let d = &code.plain;
    let (list, end, start) = (u32_at(d, at)?, u32_at(d, at + 4)?, u32_at(d, at + 8)?);
    let sdk = u32_at(d, at + 24)?;
    // the SDK's fifth version (the DSi, and cartridges enhanced for it) has four words an entry
    let step = if sdk >> 24 >= 5 && end.wrapping_sub(list) % 16 == 0 { 16 } else { 12 };
    let (mut src, mut autoloads) = (start, Vec::new());
    for p in (list..end).step_by(step) {
        let at = p.wrapping_sub(code.ram) as usize;
        let (addr, size) = (u32_at(d, at)?, u32_at(d, at + 4)?);
        autoloads.push(Autoload { addr, size, src });
        src = src.wrapping_add(size);
    }
    Ok(Params { autoload_start: start, autoloads, sdk })
}

/// The block by the two words that end it, within the program's first 16 KiB.
fn params_by_mark(code: &Code) -> Option<usize> {
    let mark = [MARK.to_le_bytes(), 0x2106_C0DEu32.to_le_bytes()].concat();
    let head = &code.data[..code.data.len().min(0x4000)];
    let at = head.windows(8).position(|w| w == mark)?;
    (at >= 28 && at % 4 == 0).then(|| at - 28)
}

fn params9(rom: &[u8], code: &mut Code) -> Result<Option<Params>> {
    let foot = code.offset + code.data.len();
    let (at, found) = match (u32_at(rom, foot), u32_at(rom, foot + 4), u32_at(rom, foot + 8)) {
        (Ok(MARK), Ok(at), Ok(_)) => (Some(at as usize), "the footer after the program"),
        _ => (params_by_mark(code), "its mark"),
    };
    let Some(at) = at.filter(|at| at.saturating_add(0x24) <= code.data.len()) else {
        return Ok(None);
    };
    let end = u32_at(&code.data, at + 0x14)?;
    if end != 0 {
        let (cut, size) = (end.wrapping_sub(code.ram) as usize, code.data.len());
        // refused, and never taken as it lies: that it does not unpack is no proof that it is unpacked already
        let refuse = |what: String| Error(format!(
            "the ARM9 program (0x{size:X} bytes at {:08X}) {what}. Its parameters, at 0x{at:X} by {found}, say that the compressed part ends at \
             {end:08X}{}. This cartridge was changed, or is damaged. If a patch was applied: see that it is meant for this \
             version of the game, and apply it to a clean copy again",
            code.ram,
            if fits_as_it_is(code, at) { ", yet their other addresses fit the program as it lies: it may be unpacked already, with this one left as it was" } else { "" },
        ));
        if cut > size {
            let place = if end < code.ram { "below the program".to_string() } else { format!("0x{:X} bytes past the program's end", cut - size) };
            return Err(refuse(format!("cannot be unpacked: the end of its compressed part lies {place}")));
        }
        let plain = blz(&code.data[..cut]).map_err(|_| refuse("does not unpack: what lies there is no compressed program".into()))?;
        code.plain = [&plain, &code.data[cut..]].concat();
    }
    params(code, at).map(Some)
}

/// The parameters' other addresses (the list of autoloads, what they copy, their sizes together) lie in the program as it
/// is in the file, in their order.
fn fits_as_it_is(code: &Code, at: usize) -> bool {
    let w = |n: usize| u32_at(&code.data, at + 4 * n).unwrap_or(0);
    let (list, stop, start, end) = (w(0), w(1), w(2), code.ram as u64 + code.data.len() as u64);
    if !(code.ram <= start && start <= list && list < stop && stop as u64 <= end && stop - list <= 16 * 16) {
        return false;
    }
    let entry = if w(6) >> 24 >= 5 && (stop - list) % 16 == 0 { 16 } else { 12 };
    if (stop - list) % entry != 0 {
        return false;
    }
    let sizes = (list..stop).step_by(entry as usize).map(|a| u32_at(&code.data, (a - code.ram) as usize + 4).unwrap_or(u32::MAX) as u64);
    start as u64 + sizes.sum::<u64>() == list as u64
}

/// The ARM7's block has no footer: by its mark, or by its shape (its list of autoloads ends the program).
fn params7(code: &Code) -> Result<Option<Params>> {
    let d = &code.data;
    let (lo, end) = (code.ram, code.ram.wrapping_add(d.len() as u32));
    let words = |at: usize| Ok((u32_at(d, at)?, u32_at(d, at + 4)?, u32_at(d, at + 8)?));
    if let Some(at) = params_by_mark(code) {
        let (list, stop, start) = words(at)?;
        if lo <= list && list < stop && stop <= end && lo <= start && start < end {
            return params(code, at).map(Some);
        }
    }
    for at in (0..d.len().min(0x2000).saturating_sub(0x1C)).step_by(4) {
        let (list, stop, start) = words(at)?;
        let shaped = stop == end && lo <= list && list < stop && (stop - list) % 12 == 0 && stop - list <= 12 * 16;
        if shaped && lo <= start && start < end {
            return params(code, at).map(Some);
        }
    }
    Ok(None)
}

pub struct Overlay {
    pub id: u32,
    pub ram: u32,
    pub ram_size: u32,
    pub sinit_start: u32,
    pub sinit_end: u32,
    file: u32,
    compressed: bool,
}

impl Overlay {
    /// Code the game puts in memory itself, at `ram` (a profile saw it run there): an overlay of no file, built
    /// from the bytes seen.
    pub fn copied(id: u32, ram: u32, size: u32) -> Overlay {
        Overlay { id, ram, ram_size: size, sinit_start: 0, sinit_end: 0, file: 0, compressed: false }
    }
}

fn overlays(rom: &[u8], at: usize) -> Result<Vec<Overlay>> {
    let (off, size) = (u32_at(rom, at)? as usize, u32_at(rom, at + 4)? as usize);
    let table = part(rom, off, off.saturating_add(size), "the overlays' table")?;
    let one = |o: usize| {
        let w = |n: usize| u32_at(table, o + 4 * n);
        Ok(Overlay {
            id: w(0)?,
            ram: w(1)?,
            ram_size: w(2)?,
            sinit_start: w(4)?,
            sinit_end: w(5)?,
            file: w(6)?,
            compressed: w(7)? & 0x0100_0000 != 0,
        })
    };
    (0..size).step_by(32).map(one).collect()
}

/// Bytes at the address they run at.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Segment {
    pub base: u32,
    pub data: Vec<u8>,
    /// The overlay's id: other overlays share its addresses.
    pub overlay: Option<u32>,
}

pub struct Rom {
    data: Vec<u8>,
    pub title: String,
    pub code: String,
    pub arm9: Code,
    pub arm7: Code,
    pub params9: Option<Params>,
    pub params7: Option<Params>,
    pub overlays9: Vec<Overlay>,
    pub overlays7: Vec<Overlay>,
}

impl Rom {
    pub fn new(data: Vec<u8>) -> Result<Rom> {
        let text = |lo, hi| {
            let b = part(&data, lo, hi, "the header")?;
            Ok(b.iter().take_while(|&&c| c != 0).map(|&c| c as char).collect::<String>())
        };
        let mut arm9 = Code::read(&data, 0x20)?;
        let arm7 = Code::read(&data, 0x30)?;
        Ok(Rom {
            title: text(0, 12)?,
            code: text(12, 16)?,
            params9: params9(&data, &mut arm9)?,
            params7: params7(&arm7)?,
            overlays9: overlays(&data, 0x50)?,
            overlays7: overlays(&data, 0x58)?,
            arm9,
            arm7,
            data,
        })
    }

    pub fn program(&self, cpu: Cpu) -> &Code {
        match cpu {
            Cpu::Arm9 => &self.arm9,
            Cpu::Arm7 => &self.arm7,
        }
    }

    pub fn overlays(&self, cpu: Cpu) -> &[Overlay] {
        match cpu {
            Cpu::Arm9 => &self.overlays9,
            Cpu::Arm7 => &self.overlays7,
        }
    }

    /// A CPU's program where it runs: its main part, then its autoloads.
    pub fn segments(&self, cpu: Cpu) -> Result<Vec<Segment>> {
        let code = self.program(cpu);
        let segment = |base, data: &[u8]| Segment { base, data: data.to_vec(), overlay: None };
        let params = match cpu {
            Cpu::Arm9 => &self.params9,
            Cpu::Arm7 => &self.params7,
        };
        let Some(p) = params else {
            return Ok(vec![segment(code.ram, &code.plain)]);
        };
        let at = |a: u32| a.wrapping_sub(code.ram) as usize;
        let mut out = vec![segment(code.ram, part(&code.plain, 0, at(p.autoload_start), "the main program")?)];
        for a in &p.autoloads {
            let end = at(a.src).saturating_add(a.size as usize);
            out.push(segment(a.addr, part(&code.plain, at(a.src), end, "an autoload")?));
        }
        Ok(out)
    }

    /// An overlay's code as it is loaded.
    pub fn overlay(&self, o: &Overlay) -> Result<Segment> {
        let fat = u32_at(&self.data, 0x48)? as usize + 8 * o.file as usize;
        let (start, end) = (u32_at(&self.data, fat)? as usize, u32_at(&self.data, fat + 4)? as usize);
        let d = part(&self.data, start, end, "an overlay's file")?;
        let size = o.ram_size as usize;
        // (a file of another size than the overlay, which the table does not call compressed: the game may unpack it itself)
        let own = if o.compressed || d.len() == size { None } else { lz(d, size) };
        let data = if o.compressed { blz(d)? } else { own.unwrap_or_else(|| d[..d.len().min(size)].to_vec()) };
        Ok(Segment { base: o.ram, data, overlay: Some(o.id) })
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::prop::{Input, Property, Rng, Tried};

    fn le(words: &[u32]) -> Vec<u8> {
        words.iter().flat_map(|w| w.to_le_bytes()).collect()
    }

    #[test]
    fn blz_undoes_a_match() {
        // read from the end: A, B, C plain, then a match of 14 bytes 3 on, over what it writes itself
        let mut d = b"keep".to_vec();
        d.extend([0x00, 0xB0, b'C', b'B', b'A', 0x10]); // flags 0001_0000: three plain, then the pair
        d.extend(le(&[8 << 24 | 14, 3])); // 8 bytes of footer, 14 packed; 3 longer than it was
        let out = blz(&d).unwrap();
        assert_eq!(out.len(), d.len() + 3);
        assert_eq!(&out[..4], b"keep");
        assert!(out[4..].iter().rev().zip(b"ABC".iter().cycle()).all(|(a, b)| a == b), "{out:?}");
    }

    #[test]
    fn blz_ends_where_its_data_does() {
        // all of it packed, and nothing before its footer: as much room as it asks for, up to 64 MB, and no more
        let asks = |extra: u32| [8u32 | 8 << 24, extra].iter().flat_map(|w| w.to_le_bytes()).collect::<Vec<u8>>();
        assert_eq!(blz(&asks(64 << 20)).unwrap().len(), 8 + (64 << 20));
        assert!(blz(&asks((64 << 20) + 1)).is_err());
    }

    #[test]
    fn blz_leaves_plain_data_and_refuses_nonsense() {
        assert_eq!(blz(b"abc").unwrap(), b"abc");
        assert_eq!(blz(&[7; 4].iter().copied().chain(le(&[0, 0])).collect::<Vec<u8>>()).unwrap().len(), 12);
        assert!(blz(&le(&[0, 0xFFFF_FFFF, 1])).is_err());
        assert!(blz(&le(&[0, 8 << 24 | 0xFF, 1])).is_err());
        assert!(blz(&le(&[0, 0, 0xFFFF_FFFF])).is_err());
    }

    #[test]
    fn a_cut_cartridge_is_an_error() {
        assert!(Rom::new(Vec::new()).is_err());
        assert!(Rom::new(vec![0; 0x30]).is_err());
        let mut d = vec![0u8; 0x200];
        d[0x20..0x30].copy_from_slice(&le(&[0x4000, 0x0200_0000, 0x0200_0000, 0x100]));
        assert!(Rom::new(d).is_err());
    }

    /// ARM9: 0x20 bytes, its parameters at 0x20, 8 bytes for the ITCM, the list.
    fn cartridge() -> Vec<u8> {
        let base = 0x0200_0000;
        let mut p = vec![0xE1A0_0000u32; 8];
        p.extend([base + 0x4C, base + 0x58, base + 0x44, 0, 0, 0, 0x0400_0000, 0, 0]);
        p.extend([0x1111_1111, 0x2222_2222]);
        p.extend([0x01FF_8000, 8, 0]);
        let arm9 = le(&p);
        let mut d = vec![0u8; 0x4000];
        d[..4].copy_from_slice(b"TEST");
        d[12..16].copy_from_slice(b"ABCE");
        d[0x20..0x40].copy_from_slice(&le(&[0x4000, base, base, arm9.len() as u32, 0x4100, 0x0380_0000, 0x0380_0000, 8]));
        d.extend(&arm9);
        d.extend(le(&[0xDEC0_0621, 0x20, 0]));
        d.resize(0x4200, 0);
        d
    }

    /// A program whose compressed part cannot be as its parameters say is refused, each time with what is wrong.
    #[test]
    fn a_changed_program_is_refused_with_its_reason() {
        let why = |end: u32, more: &dyn Fn(&mut Vec<u8>)| {
            let mut d = cartridge();
            d[0x4034..0x4038].copy_from_slice(&end.to_le_bytes());
            more(&mut d);
            Rom::new(d).err().map(|e| e.0)
        };
        let has = |e: Option<String>, parts: &[&str], not: &[&str]| {
            let e = e.expect("taken");
            assert!(parts.iter().all(|p| e.contains(p)) && !not.iter().any(|p| e.contains(p)), "{e}");
        };
        let nothing = |_: &mut Vec<u8>| {};
        let unpacked = "may be unpacked already";
        has(why(0x0200_1000, &nothing), &["(0x58 bytes at 02000000)", "lies 0xFA8 bytes past the program's end", "ends at 02001000", "at 0x20 by the footer", unpacked, "patch"], &["below"]);
        has(why(0x01FF_FFFC, &nothing), &["lies below the program", "ends at 01FFFFFC", unpacked], &["past"]);
        // 0x40 bytes that say they are compressed, all 0xFFFFFF of them
        let nonsense = |d: &mut Vec<u8>| d[0x4038..0x4040].copy_from_slice(&le(&[0x08FF_FFFF, 0x100]));
        has(why(0x0200_0040, &nonsense), &["does not unpack", "ends at 02000040"], &["lies below", "past"]);
        // the other addresses do not fit either: nothing is said of it being unpacked
        for (at, v) in [(0x4020, 0x0210_0000u32), (0x4024, 0x0200_0054), (0x4028, 0x0200_0040), (0x4050, 12)] {
            has(why(0x0200_1000, &|d| d[at..at + 4].copy_from_slice(&v.to_le_bytes())), &["past the program's end"], &[unpacked]);
        }
        // found by the mark, with no footer
        let marked = |d: &mut Vec<u8>| {
            d[0x4058..0x405C].fill(0);
            d[0x403C..0x4044].copy_from_slice(&le(&[MARK, MARK.swap_bytes()]));
        };
        has(why(0x0200_1000, &marked), &["at 0x20 by its mark"], &["footer"]);
        assert_eq!(why(0, &nothing), None);
    }

    #[test]
    fn autoloads_lie_where_they_run() {
        let rom = Rom::new(cartridge()).unwrap();
        assert_eq!((rom.title.as_str(), rom.code.as_str()), ("TEST", "ABCE"));
        let s = rom.segments(Cpu::Arm9).unwrap();
        assert_eq!(s.iter().map(|s| (s.base, s.data.len())).collect::<Vec<_>>(), [(0x0200_0000, 0x44), (0x01FF_8000, 8)]);
        assert_eq!(s[1].data, le(&[0x1111_1111, 0x2222_2222]));
        assert_eq!(rom.segments(Cpu::Arm7).unwrap().len(), 1);
    }

    /// cartridge() with one overlay for the ARM9: its table at 0x4100, the FAT at 0x4140, its file at 0x4180.
    pub(crate) fn with_overlay() -> Vec<u8> {
        let mut d = cartridge();
        d[0x48..0x58].copy_from_slice(&le(&[0x4140, 8, 0x4100, 32]));
        d[0x34..0x40].copy_from_slice(&le(&[0x0380_0000, 0x0380_0000, 0]));
        d[0x4100..0x4120].copy_from_slice(&le(&[5, 0x0210_0000, 8, 0, 0, 0, 0, 0]));
        d[0x4140..0x4148].copy_from_slice(&le(&[0x4180, 0x4188]));
        d[0x4180..0x4188].copy_from_slice(b"overlay!");
        d
    }

    #[test]
    fn an_overlay_is_read_within_the_file_or_refused() {
        // the first overlay of the cartridge with these words put in it
        let with = |words: &[(usize, u32)], cut: usize| {
            let mut d = with_overlay();
            words.iter().for_each(|&(at, w)| d[at..at + 4].copy_from_slice(&w.to_le_bytes()));
            d.truncate(cut);
            let rom = Rom::new(d)?;
            rom.overlay(rom.overlays9.first().ok_or(Error("none".into()))?)
        };
        let good = Segment { base: 0x0210_0000, data: b"overlay!".to_vec(), overlay: Some(5) };
        assert_eq!(with(&[], 0x4200).unwrap(), good);
        // each of these ends at the file's very end, and is whole there
        assert_eq!(with(&[], 0x4188).unwrap(), good);
        let why = |words: &[(usize, u32)], cut: usize| with(words, cut).unwrap_err().0;
        for (what, words) in [
            ("a table that begins past the end", [(0x50, 0x4201), (0x54, 32)]), ("one that ends a byte past it", [(0x50, 0x41E1), (0x54, 32)]),
            ("one of 4 GB", [(0x50, 0x4100), (0x54, !31)]), ("one at the end of all", [(0x50, !0), (0x54, !0)]),
        ] {
            assert_eq!(why(&words, 0x4200), "the overlays' table lies outside the cartridge", "{what}");
        }
        for size in [1, 28, 31, 33, 63] {
            assert!(why(&[(0x54, size)], 0x4200).ends_with("the cartridge is cut short"), "a table of {size} bytes, not of 32 each");
        }
        for (what, words) in [("a FAT past the end", (0x48, 0x4200)), ("one cut in its second word", (0x48, 0x41FC)), ("a file's number past the FAT", (0x4118, !0))] {
            assert!(why(&[words], 0x4200).ends_with("the cartridge is cut short"), "{what}");
        }
        for (what, words, cut) in [
            ("a file that ends past the end", vec![(0x4144, 0x4201)], 0x4200), ("one that begins there", vec![(0x4140, 0x4201), (0x4144, 0x4202)], 0x4200),
            ("one that ends before it begins", vec![(0x4144, 0x417F)], 0x4200), ("the cartridge cut in it", vec![], 0x4187),
        ] {
            assert_eq!(why(&words, cut), "an overlay's file lies outside the cartridge", "{what}");
        }
    }

    /// `x` as one of the three forward LZs, from what lz()'s comment says: the longest match among the last `far` bytes.
    fn forward(x: &[u8], kind: u8, far: usize) -> Vec<u8> {
        let mut out = ((x.len() as u32) << 8 | kind as u32).to_le_bytes().to_vec();
        let mut at = 0;
        while at < x.len() {
            let (mut flags, mut things) = (0u8, vec![]);
            for bit in (0..8).rev() {
                if at == x.len() {
                    break;
                }
                let most = if kind == 0x10 { 18 } else { 0x1_0000 };
                let same = |back: usize| (0..most.min(x.len() - at)).take_while(|&i| x[at + i] == x[at + i - back]).count();
                let (n, back) = (1..=far.min(at)).map(|b| (same(b), b)).max_by_key(|&(n, b)| (n, !b)).unwrap_or((0, 0));
                if n < 3 {
                    things.push(x[at]);
                    at += 1;
                    continue;
                }
                flags |= 1 << bit;
                at += n;
                let b = back - 1;
                match (kind, n) {
                    (0x10, _) => things.extend([((n - 3) << 4 | b >> 8) as u8, b as u8]),
                    (0x11, ..=0x10) => things.extend([((n - 1) << 4 | b >> 8) as u8, b as u8]),
                    (0x11, ..=0x110) => things.extend([((n - 0x11) >> 4) as u8, ((n - 0x11) << 4 | b >> 8) as u8, b as u8]),
                    (0x11, _) => things.extend([(0x10 | (n - 0x111) >> 12) as u8, ((n - 0x111) >> 4) as u8, ((n - 0x111) << 4 | b >> 8) as u8, b as u8]),
                    (_, ..=0xF) => things.extend(((back << 4 | n) as u16).to_le_bytes()),
                    (_, ..=0x10F) => { things.extend(((back << 4) as u16).to_le_bytes()); things.push((n - 0x10) as u8) }
                    _ => { things.extend(((back << 4 | 1) as u16).to_le_bytes()); things.extend(((n - 0x110) as u16).to_le_bytes()) }
                }
            }
            out.push(if kind == 0x40 { flags.wrapping_neg() } else { flags });
            out.extend(things);
        }
        out
    }

    #[test]
    fn an_overlay_that_the_game_unpacks_itself() {
        let mut seed = 7u32;
        let mut any = || { seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345); (seed >> 16) as usize };
        let mut plain: Vec<u8> = (0..200).map(|_| any() as u8).collect();
        plain.extend([7; 40]);                                  // (each kind of length: a few, some tens, hundreds)
        plain.extend([9; 900]);
        plain.extend(plain[20..150].to_vec());
        plain.extend(b"the end");
        let overlay = |file: &[u8], size: usize, flags: u32| {
            let mut d = with_overlay();
            d.truncate(0x4180);
            d.extend(file);
            d[0x4108..0x410C].copy_from_slice(&(size as u32).to_le_bytes());
            d[0x411C..0x4120].copy_from_slice(&flags.to_le_bytes());
            d[0x4144..0x4148].copy_from_slice(&(0x4180 + file.len() as u32).to_le_bytes());
            let rom = Rom::new(d).unwrap();
            rom.overlay(&rom.overlays9[0]).unwrap().data
        };
        for kind in [0x10, 0x11, 0x40] {
            for far in [1, 300, 0xFFF] {
                let packed = forward(&plain, kind, far);
                assert!(packed.len() < plain.len(), "{kind:X}: smaller");
                assert_eq!(overlay(&packed, plain.len(), 0), plain, "{kind:X}, {far} back");
                assert_eq!(overlay(&[&packed[..], &[0; 3]].concat(), plain.len(), 0), plain, "{kind:X}: the file filled up");
                assert_eq!(overlay(&[&packed[..], &[0xFF; 40]].concat(), plain.len(), 0), plain, "{kind:X}: ... by more");
            }
            let packed = forward(&plain, kind, 0xFFF);
            let as_it_is = |file: &[u8], size: usize| assert_eq!(overlay(file, size, 0), file[..file.len().min(size)], "{kind:X}: the file as it is");
            as_it_is(&packed, plain.len() + 1);                 // (another size than its word says)
            as_it_is(&packed[..packed.len() - 1], plain.len()); // (cut short)
            as_it_is(&[&packed[..], &[1; 8]].concat(), plain.len());      // (more behind it than fills it up)
            let mut other = packed.clone();
            other[0] = 0x24;
            as_it_is(&other, plain.len());                      // (a kind not known)
            let mut far = (0x0000_0800 | kind as u32).to_le_bytes().to_vec();
            far.extend([0x80, 0x52, 0x34, 0, 0, 0]);
            as_it_is(&far, 8);                                  // (from before its beginning)
            for _ in 0..2000 {                                  // whatever its bytes are: the overlay's size, or the file's
                let mut d = packed.clone();
                for _ in 0..1 + any() % 3 {
                    let at = 4 + any() % (d.len() - 4);
                    d[at] = any() as u8;
                }
                d.truncate(d.len() - any() % 4);
                let n = overlay(&d, plain.len(), 0).len();
                assert!(n == plain.len() || n == d.len(), "{kind:X}: {n}");
            }
        }
        // a file of the overlay's own size is code, whatever its first word looks like
        let code = le(&[0x0000_0840, 0xE12F_FF1E]);
        assert_eq!(overlay(&code, 8, 0), code);
    }

    // ---- properties (prop.rs) ----

    /// `x` as the SDK's compressor would leave it, from what the comment at blz() says and nothing of blz() itself:
    /// the first `plain` bytes as they are, then all that follows read from its end, eight things to a byte of flags
    /// (highest bit first): a byte, or a pair saying "n bytes, the same as those `back` before". `far` takes the
    /// farthest match rather than the nearest. None when it comes out no shorter.
    fn pack(x: &[u8], plain: usize, pad: usize, far: bool) -> Option<Vec<u8>> {
        let r: Vec<u8> = x.get(plain..)?.iter().rev().copied().collect();
        let mut places: std::collections::HashMap<&[u8], Vec<usize>> = Default::default();
        let (mut out, mut i, mut known) = (Vec::new(), 0, 0);
        while i < r.len() {
            let flags = out.len();
            out.push(0u8);
            for bit in (0..8).rev() {
                if i == r.len() {
                    break;
                }
                while known + 3 <= i {
                    places.entry(&r[known..known + 3]).or_default().push(known);
                    known += 1;
                }
                let same = |p: usize| (0..18).take_while(|&k| i + k < r.len() && r[p + k] == r[i + k]).count();
                let found = places.get(r.get(i..i + 3).unwrap_or(&[])).map_or(&[][..], |v| v);
                let near = found.iter().copied().filter(|p| i - p <= 0xFFF + 3);
                let best = if far { near.take(1).last() } else { near.rev().take(16).max_by_key(|&p| same(p)) };
                match best {
                    Some(p) => {
                        let n = same(p);
                        let pair = (n - 3) << 12 | (i - p - 3);
                        out.extend([(pair >> 8) as u8, pair as u8]);
                        out[flags] |= 1 << bit;
                        i += n;
                    }
                    None => {
                        out.push(r[i]);
                        i += 1;
                    }
                }
            }
        }
        out.reverse();
        let (packed, footer) = (out.len() + pad + 8, pad + 8);
        let longer = x.len().checked_sub(plain + packed).filter(|&n| n > 0)?;
        let mut d = x[..plain].to_vec();
        d.extend(out);
        d.resize(d.len() + pad, 0xFF);
        d.extend(le(&[(footer << 24 | packed) as u32, longer as u32]));
        Some(d)
    }

    fn numbers(b: &[u8]) -> Vec<u64> {
        b.iter().map(|&b| b as u64).collect()
    }

    /// Bytes: pieces that are new, one byte over and over, or a copy of what lies some way before.
    fn bytes(rng: &mut Rng, most: u64) -> Vec<u8> {
        let (len, mut x) = (rng.below(most) as usize, Vec::new());
        while x.len() < len {
            let n = rng.below(40) as usize + 1;
            match rng.below(4) {
                0 => x.extend((0..n).map(|_| rng.next() as u8)),
                1 => x.extend(vec![rng.next() as u8; n]),
                _ => {
                    let any = 1 + rng.below(300);
                    let back = rng.pick(&[1, 2, 3, 4, 17, 18, 19, 0xFFF + 2, 0xFFF + 3, 0xFFF + 4, any]) as usize;
                    (0..n).for_each(|_| x.push(x.len().checked_sub(back).map_or(back as u8, |p| x[p])));
                }
            }
        }
        x
    }

    #[test]
    fn blz_gives_back_what_was_packed() {
        // rows: [plain, pad, far], the bytes
        let make = |rng: &mut Rng| {
            let most = rng.pick(&[60, 300, 300, 300, 300, 300, 300, 300, 300, 6000]);
            let x = bytes(rng, most);
            vec![vec![rng.below(2) * rng.below(40), rng.below(4), rng.below(2)], numbers(&x)]
        };
        let holds = |i: &Input| {
            let ([plain, pad, far], x) = (match i.first().map(|r| &r[..]) { Some(&[a, b, c]) => [a as usize, b as usize, c as usize], _ => return Ok(Tried::Dropped) },
                                          i[1..].concat().iter().map(|&b| b as u8).collect::<Vec<u8>>());
            let Some(d) = (pad < 4).then(|| pack(&x, plain, pad, far != 0)).flatten() else { return Ok(Tried::Dropped) };
            match blz(&d) {
                Ok(y) if y == x => Ok(Tried::Right),
                Ok(y) => Err(format!("{} bytes come back as {}, the first other one at {:?}", x.len(), y.len(), x.iter().zip(&y).position(|(a, b)| a != b))),
                Err(e) => Err(e.0),
            }
        };
        Property { name: "blz_gives_back_what_was_packed", cases: 300, tries: 3000, make: &make, holds: &holds }.check();
    }

    #[test]
    fn blz_answers_for_any_bytes() {
        // rows: the bytes, [packed, footer, extra]: the last eight bytes, made likely
        let make = |rng: &mut Rng| {
            let most = rng.pick(&[12, 200]);
            let x = bytes(rng, most);
            let n = x.len() as u64 + 8;
            let near = |rng: &mut Rng| {
                let any = rng.below(n);
                rng.pick(&[0, 1, 2, 7, 8, 9, n - 1, n, n + 1, any, 0xFF, 0xFF_FFFF])
            };
            let extra = if rng.below(8) == 0 { rng.pick(&[(64 << 20) + 1, 0xFFFF_FFFF, 0x8000_0000]) } else { near(rng) & 0xFFFF };
            // (often all of it packed, with a footer as it should be: only then does it come to the data's very beginning)
            let (packed, footer) = if rng.below(2) == 0 { (n, 8) } else { (near(rng), near(rng)) };
            vec![numbers(&x), vec![packed & 0xFF_FFFF, footer & 0xFF, extra]]
        };
        let holds = |i: &Input| {
            let [x, tail] = &i[..] else { return Ok(Tried::Dropped) };
            let &[packed, footer, extra] = &tail[..] else { return Ok(Tried::Dropped) };
            let mut d: Vec<u8> = x.iter().map(|&b| b as u8).collect();
            d.extend(le(&[(footer << 24 | packed) as u32, extra as u32]));
            let n = d.len() as u64;
            match blz(&d) {
                Ok(y) if extra == 0 => if y == d { Ok(Tried::Right) } else { Err("plain data changed".into()) },
                Ok(_) if packed > n || footer > n || extra > 64 << 20 => Err("a footer that cannot be is taken".into()),
                Ok(y) if y.len() as u64 != n + extra => Err(format!("{} bytes, not {}", y.len(), n + extra)),
                Ok(y) if y[..(n - packed) as usize] != d[..(n - packed) as usize] => Err("the plain part changed".into()),
                Ok(_) | Err(_) => Ok(Tried::Right),
            }
        };
        Property { name: "blz_answers_for_any_bytes", cases: 1000, tries: 3000, make: &make, holds: &holds }.check();
        // the most that is made longer: 64 MB, and not a byte more
        let last = |extra| blz(&le(&[0, 8 << 24 | 8, extra]));
        assert_eq!(last(64 << 20).unwrap().len(), 12 + (64 << 20));
        assert!(last((64 << 20) + 1).is_err());
    }

    /// with_overlay() with more to go wrong: the ARM7 has an autoload as well, and there are three overlays, the
    /// last one compressed. Its file ends the cartridge.
    fn busy_cartridge() -> Vec<u8> {
        let mut d = cartridge();
        let base = 0x0380_0000;
        let mut p = vec![0xE1A0_0000u32; 8];
        p.extend([base + 0x4C, base + 0x58, base + 0x44, 0, 0, 0, 0x0400_0000, 0, 0, 0x3333_3333, 0x4444_4444, 0x0380_8000, 8, 0]);
        d[0x30..0x40].copy_from_slice(&le(&[0x4100, base, base, 0x58]));
        d[0x4100..0x4158].copy_from_slice(&le(&p));
        let packed = pack(&[b"an overlay ".repeat(20), b"plain".to_vec()].concat(), 4, 0, false).unwrap();
        let end = 0x4300 + packed.len() as u32;
        d[0x48..0x58].copy_from_slice(&le(&[0x4280, 24, 0x4200, 96]));
        d.resize(0x4300, 0);
        let over = |id, ram, size, file, flags| le(&[id, ram, size, 0, 0, 0, file, flags]);
        d[0x4200..0x4260].copy_from_slice(&[over(0, 0x0210_0000, 8, 0, 0), over(1, 0x0210_0000, 6, 1, 0), over(2, 0x0211_0000, 225, 2, 0x0100_0000)].concat());
        d[0x4280..0x4298].copy_from_slice(&le(&[0x42A0, 0x42A8, 0x42A8, 0x42B0, 0x4300, end]));
        d[0x42A0..0x42B0].copy_from_slice(b"overlay0overlay1");
        d.extend(packed);
        d
    }

    #[test]
    fn changed_tables_are_read_within_the_file() {
        let good = busy_cartridge();
        let rom = Rom::new(good.clone()).unwrap();
        assert_eq!([Cpu::Arm9, Cpu::Arm7].map(|c| rom.segments(c).unwrap().len()), [2, 2]);
        assert_eq!(rom.overlays9.iter().map(|o| rom.overlay(o).unwrap().data.len()).collect::<Vec<_>>(), [8, 6, 225]);
        // rows: [a word's place, its value], and [the cartridge's length] where it is cut
        let places: Vec<u64> = [(0x20, 0x60), (0x4020, 0x4064), (0x4120, 0x4158), (0x4200, 0x4298), (good.len() as u64 - 8, good.len() as u64)]
            .iter().flat_map(|&(a, b)| (a..b).step_by(4)).collect();
        let n = good.len() as u64;
        let make = |rng: &mut Rng| {
            let mut i: Input = (0..1 + rng.below(4)).map(|_| {
                let at = rng.pick(&places);
                let was = u32_at(&good, at as usize).unwrap() as u64;
                let (any, bit) = (rng.next(), rng.below(32));
                let v = rng.pick(&[0, 1, was + 1, was.wrapping_sub(1), was + 4, was ^ 1 << bit, was + 0x1000, n - 1, n, n + 1, 0xFFFF_FFFF, 0xFFFF_FFFC,
                                   0x8000_0000, 0x0200_0000, 0x0380_0000, 0x4200, any]);
                vec![at, v & 0xFFFF_FFFF]
            }).collect();
            if rng.below(4) == 0 {
                i.push(vec![rng.below(n)]);
            }
            i
        };
        let holds = |i: &Input| {
            let mut d = good.clone();
            for r in i {
                match r[..] {
                    [at, v] if at + 4 <= d.len() as u64 && v <= 0xFFFF_FFFF => d[at as usize..at as usize + 4].copy_from_slice(&(v as u32).to_le_bytes()),
                    [len] => d.truncate(len as usize),
                    _ => return Ok(Tried::Dropped),
                }
            }
            let Ok(rom) = Rom::new(d.clone()) else { return Ok(Tried::Right) };
            // what is read of the file is the file's own bytes, where its tables say
            let word = |at: usize| d.get(at..at + 4).map(|b| u32::from_le_bytes(b.try_into().unwrap()) as usize);
            for cpu in [Cpu::Arm9, Cpu::Arm7] {
                if let Ok(s) = rom.segments(cpu) {
                    let most = rom.program(cpu).plain.len();
                    if s.is_empty() || s.iter().any(|s| s.data.len() > most) {
                        return Err("a segment longer than its program".into());
                    }
                }
                for (k, o) in rom.overlays(cpu).iter().enumerate() {
                    let Ok(s) = rom.overlay(o) else { continue };
                    let entry = word(if cpu == Cpu::Arm9 { 0x50 } else { 0x58 }).unwrap() + 32 * k;
                    let (size, file, flags) = (word(entry + 8).unwrap(), word(entry + 24).unwrap(), word(entry + 28).unwrap());
                    let fat = word(0x48).unwrap() + 8 * file;
                    let there = &d[word(fat).unwrap()..word(fat + 4).unwrap()];
                    if flags & 0x0100_0000 == 0 && s.data != there[..there.len().min(size)] {
                        return Err(format!("overlay {k} is not its file"));
                    }
                }
            }
            Ok(Tried::Right)
        };
        Property { name: "changed_tables_are_read_within_the_file", cases: 2000, tries: 3000, make: &make, holds: &holds }.check();
    }
}
