//! What a cartridge says of itself: its code, title, maker and icon (tools/rominfo.py, the same answers).
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

pub struct RomInfo {
    pub code: String,
    pub title: String,
    pub maker: String,
    /// 32x32 RGBA, or None when the cartridge has none
    pub icon: Option<Vec<u8>>,
}

fn ascii(b: &[u8]) -> String {
    b.iter().map(|&c| if c < 0x80 { c as char } else { '\u{FFFD}' }).collect()
}

/// Err when it is no DS cartridge (or cannot be read).
pub fn read(path: &Path) -> std::io::Result<RomInfo> {
    let bad = || std::io::Error::new(std::io::ErrorKind::InvalidData, "not a DS cartridge");
    let mut f = std::fs::File::open(path)?;
    let mut head = vec![0u8; 0x200];
    if f.read(&mut head)? < 0x200 {
        // (a short read of a real file is its end)
        return Err(bad());
    }
    if u16::from_le_bytes([head[0x15C], head[0x15D]]) != 0xCF56 {
        return Err(bad()); // the logo's checksum
    }
    let at = u32::from_le_bytes(head[0x68..0x6C].try_into().unwrap());
    let mut b = Vec::new();
    if at != 0 {
        f.seek(SeekFrom::Start(at as u64))?;
        f.take(0x840).read_to_end(&mut b)?;
    }
    let title0 = head[..12].iter().rposition(|&c| c != 0).map_or(&head[..0], |e| &head[..=e]);
    let mut out = RomInfo { code: ascii(&head[0x0C..0x10]), title: ascii(title0), maker: String::new(), icon: None };
    if b.len() < 0x840 {
        return Ok(out);
    }
    let units: Vec<u16> = b[0x340..0x440].chunks(2).map(|p| u16::from_le_bytes([p[0], p[1]])).collect();
    let text = String::from_utf16_lossy(&units);
    let first = text.split('\0').next().unwrap_or("");
    let mut lines: Vec<String> = first.split('\n').map(|x| x.trim().to_string()).filter(|x| !x.is_empty()).collect();
    if lines.len() > 1 {
        out.maker = lines.pop().unwrap();
    }
    if !lines.is_empty() {
        out.title = lines.join(" ");
    }
    let pal: Vec<u16> = (0..16).map(|i| u16::from_le_bytes([b[0x220 + 2 * i], b[0x221 + 2 * i]])).collect();
    let mut icon = vec![0u8; 32 * 32 * 4];
    for y in 0..32 {
        for x in 0..32 {
            let o = 0x20 + ((y / 8) * 4 + x / 8) * 32 + (y % 8) * 4 + (x % 8) / 2;
            let n = (b[o] >> (4 * (x & 1))) & 15;
            if n != 0 {
                let c = pal[n as usize];
                let p = &mut icon[(y * 32 + x) * 4..][..4];
                for (k, s) in [0, 5, 10].into_iter().enumerate() {
                    let v = ((c >> s) & 31) as u8;
                    p[k] = v << 3 | v >> 2;
                }
                p[3] = 255;
            }
        }
    }
    out.icon = Some(icon);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{rom, scratch, BANNER};

    #[test]
    fn a_dump_cut_short_or_no_dump_is_told_apart() {
        let d = scratch("rominfo");
        let at = |b: &[u8]| {
            let p = d.join("x.nds");
            std::fs::write(&p, b).unwrap();
            read(&p)
        };
        let good = rom();
        let r = at(&good).unwrap();
        assert_eq!((r.code.as_str(), r.title.as_str(), r.maker.as_str()), ("ABCE", "Synthetic", "nobody"));
        // (colour 1 of its palette, 0x001F: red at its fullest)
        assert!(r.icon.unwrap().chunks(4).all(|p| p == [255, 0, 0, 255]));

        // a header alone is still one (its banner lies past the end); a byte less is none, nor is another checksum
        assert_eq!(at(&good[..0x200]).unwrap().code, "ABCE");
        let mut other = good.clone();
        other[0x15C] ^= 1;
        for bad in [&good[..0x1FF], &good[..0], &other[..]] {
            assert_eq!(at(bad).err().unwrap().to_string(), "not a DS cartridge", "{} bytes", bad.len());
        }

        // the banner is read whole or not at all: the header's own title is left
        assert!(at(&good[..BANNER + 0x840]).unwrap().icon.is_some());
        for cut in [BANNER + 0x83F, BANNER + 0x220, BANNER + 1, BANNER] {
            let r = at(&good[..cut]).unwrap();
            assert_eq!((r.code.as_str(), r.title.as_str(), r.maker.as_str(), r.icon), ("ABCE", "SYNTH", "", None), "cut at 0x{cut:X}");
        }
        let mut far = good.clone();
        far[0x68..0x6C].fill(0xFF);
        assert!(at(&far).unwrap().icon.is_none(), "a banner said to be past the end");
        std::fs::remove_dir_all(&d).unwrap();
    }
}
