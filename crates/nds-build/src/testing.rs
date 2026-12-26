//! What the tests of several modules share: files made of bytes here (a cartridge, a linked program), folders of
//! their own, and how a KNOWN difference is kept in sight.
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};

pub fn le(words: &[u32]) -> Vec<u8> {
    words.iter().flat_map(|w| w.to_le_bytes()).collect()
}

pub fn sha(b: &[u8]) -> String {
    Sha256::digest(b).iter().map(|x| format!("{x:02x}")).collect()
}

/// An empty folder of this test's own.
pub fn scratch(name: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!("nds-build-test-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();
    d
}

/// Every file under `d` (its path from there, "/" between its parts) with its bytes' sum; a folder ends with "/".
pub fn tree(d: &Path) -> Vec<(String, String)> {
    fn walk(top: &Path, d: &Path, out: &mut Vec<(String, String)>) {
        for e in std::fs::read_dir(d).unwrap().flatten() {
            let p = e.path();
            let name = p.strip_prefix(top).unwrap().to_string_lossy().replace('\\', "/");
            if p.is_dir() {
                out.push((name + "/", String::new()));
                walk(top, &p, out);
            } else {
                out.push((name, sha(&std::fs::read(&p).unwrap())));
            }
        }
    }
    let mut out = vec![];
    walk(d, d, &mut out);
    out.sort();
    out
}

/// A difference that is known and not mended: `right` says what should be, and answers Err today. The test that
/// asks for it is ignored (counted as skipped, with its reason); this one, beside it, fails on the day the
/// difference is gone, so that it is not forgotten.
pub fn still_wrong(right: fn() -> Result<(), String>) {
    assert!(right().is_err(), "a KNOWN difference is gone: its test is to be run again, without #[ignore]");
}

pub const BANNER: usize = 0x5000;

/// A cartridge of our own: both programs (a function with a constant and one nothing calls), one overlay, its
/// banner ("Synthetic" by "nobody"), and 0x40 bytes that nothing uses at its end.
pub fn rom() -> Vec<u8> {
    let mut d = vec![0u8; BANNER + 0x840 + 0x40];
    let mut put = |at: usize, b: &[u8]| d[at..at + b.len()].copy_from_slice(b);
    put(0, b"SYNTH");
    put(0x0C, b"ABCE");
    // each program: where it lies, its entry, where it runs, its size
    put(0x20, &le(&[0x4000, 0x0200_0000, 0x0200_0000, 0x40, 0x4100, 0x0380_0000, 0x0380_0000, 8]));
    put(0x48, &le(&[0x4300, 8, 0x4200, 32])); // the FAT, the ARM9's overlay table
    put(0x68, &le(&[BANNER as u32]));
    put(0x15C, &[0x56, 0xCF]); // the logo's checksum: every cartridge's
    // ldr r0, [pc, #4]; bx lr; nop; 7; then mov r0, #1; bx lr, which only a log can tell of
    put(0x4000, &le(&[0xE59F_0004, 0xE12F_FF1E, 0xE1A0_0000, 7, 0xE3A0_0001, 0xE12F_FF1E]));
    put(0x4100, &le(&[0xE3A0_0002, 0xE12F_FF1E]));
    // the overlay: its id, place, size, bss, its list of initialisers (one: its function), its file, no compression
    put(0x4200, &le(&[0, 0x0210_0000, 12, 0, 0x0210_0008, 0x0210_000C, 0, 0]));
    put(0x4300, &le(&[0x4400, 0x440C]));
    put(0x4400, &le(&[0xE3A0_0003, 0xE12F_FF1E, 0x0210_0000]));
    put(BANNER + 0x20, &[0x11; 0x200]); // the icon: colour 1 everywhere
    put(BANNER + 0x222, &[0x1F, 0]); // ... which is red
    let title: Vec<u8> = "Synthetic\nnobody".encode_utf16().flat_map(|c| c.to_le_bytes()).collect();
    put(BANNER + 0x340, &title);
    d
}

/// A linked program as the Switch's linker leaves one, by the ELF64 format: three PT_LOAD segments (where each
/// runs, its bytes, how much more of zeros it has), a note with its build-id, the section table at the end.
pub fn elf(segs: &[(u64, Vec<u8>, u64)]) -> Vec<u8> {
    let phoff = 0x40u64;
    let mut at = phoff + 56 * segs.len() as u64;
    let (mut heads, mut body) = (Vec::new(), Vec::<u8>::new());
    for (va, bytes, more) in segs {
        heads.extend(le(&[1, 5])); // PT_LOAD, readable and executable
        for v in [at, *va, *va, bytes.len() as u64, bytes.len() as u64 + more, 0x1000] {
            heads.extend(v.to_le_bytes());
        }
        body.extend(bytes);
        at += bytes.len() as u64;
    }
    let note = [le(&[4, 20, 3]), b"GNU\0".to_vec(), vec![0xAB; 20]].concat();
    let (note_at, shoff) = (at, at + note.len() as u64);
    let mut out = b"\x7fELF\x02\x01\x01".to_vec();
    out.resize(16, 0);
    out.extend([3, 0, 183, 0, 1, 0, 0, 0]); // ET_DYN, AArch64
    for v in [0, phoff, shoff] {
        out.extend(v.to_le_bytes());
    }
    out.extend([0; 4]);
    for v in [64u16, 56, segs.len() as u16, 64, 1, 0] {
        out.extend(v.to_le_bytes());
    }
    out.extend(heads);
    out.extend(body);
    out.extend(&note);
    out.extend(le(&[0, 7])); // SHT_NOTE
    for v in [0, 0, note_at, note.len() as u64, 0, 4, 0] {
        out.extend(v.to_le_bytes());
    }
    out
}

/// The three segments a .nro has: code, constants, data with 0x100 more bytes of zeros.
pub fn good_elf() -> Vec<u8> {
    elf(&[(0, vec![0xC0; 0x100], 0), (0x1000, vec![0xC1; 0x20], 0), (0x2000, vec![0xC2; 0x41], 0x100)])
}
