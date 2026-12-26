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
    let at = match (u32_at(rom, foot), u32_at(rom, foot + 4), u32_at(rom, foot + 8)) {
        (Ok(MARK), Ok(at), Ok(_)) => Some(at as usize),
        _ => params_by_mark(code),
    };
    let Some(at) = at.filter(|at| at + 0x24 <= code.data.len()) else {
        return Ok(None);
    };
    let end = u32_at(&code.data, at + 0x14)?;
    if end != 0 {
        let cut = end.wrapping_sub(code.ram) as usize;
        let packed = part(&code.data, 0, cut, "the program's compressed part")?;
        code.plain = [&blz(packed)?, &code.data[cut..]].concat();
    }
    params(code, at).map(Some)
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
        let data = if o.compressed { blz(d)? } else { d[..d.len().min(o.ram_size as usize)].to_vec() };
        Ok(Segment { base: o.ram, data, overlay: Some(o.id) })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
    fn with_overlay() -> Vec<u8> {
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
}
