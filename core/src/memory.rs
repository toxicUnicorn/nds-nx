//! A program's segments at the addresses they run at, and marks on those addresses.
use crate::arm::{decode_arm, decode_thumb, Arch, Insn};
use crate::rom::Segment;
use std::collections::{HashMap, HashSet};
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Arc, OnceLock};

/// A hasher for addresses: they need spreading, not protection.
#[derive(Default)]
pub struct Spread(u64);

impl Hasher for Spread {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.write_u32(b as u32);
        }
    }
    fn write_u8(&mut self, v: u8) {
        self.write_u32(v as u32);
    }
    fn write_u32(&mut self, v: u32) {
        self.0 = (self.0.rotate_left(5) ^ v as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15).rotate_left(26);
    }
}

pub type Map<K, V> = HashMap<K, V, BuildHasherDefault<Spread>>;
pub type Set<K> = HashSet<K, BuildHasherDefault<Spread>>;

/// A segment, with the words of it worth looking at found once for every run that has it.
pub struct Loaded {
    pub seg: Segment,
    words: OnceLock<Vec<(u32, u32)>>,
    pushes: OnceLock<Vec<u32>>,
}

impl Loaded {
    pub fn new(seg: Segment) -> Arc<Loaded> {
        Arc::new(Loaded { seg, words: OnceLock::new(), pushes: OnceLock::new() })
    }

    pub fn end(&self) -> u32 {
        self.seg.base.wrapping_add(self.seg.data.len() as u32)
    }

    fn all_words(&self) -> impl Iterator<Item = (u32, u32)> + '_ {
        let words = self.seg.data.as_chunks::<4>().0.iter().map(|b| u32::from_le_bytes(*b));
        (self.seg.base..).step_by(4).zip(words)
    }

    /// (address, word) of the aligned words that may point at code: odd (Thumb) or word-aligned, and an
    /// address of the DS's memory or its BIOS.
    pub fn words(&self) -> &[(u32, u32)] {
        let points = |v: u32| !(0x0800_0000..0xFFFF_0000).contains(&v) && (v & 1 != 0 || v & 3 == 0);
        self.words.get_or_init(|| self.all_words().filter(|&(_, v)| points(v)).collect())
    }

    /// The aligned words that read as ARM's `stmdb sp!, {...}`.
    pub fn pushes(&self) -> &[u32] {
        let push = |v: u32| v & 0xFFBF_0000 == 0xE92D_0000;
        self.pushes.get_or_init(|| self.all_words().filter(|&(_, v)| push(v)).map(|(a, _)| a).collect())
    }
}

pub struct Memory {
    /// By address; where one begins inside another, it hides the rest of that one.
    pub segs: Vec<Arc<Loaded>>,
    /// Where each segment's marks begin in a `Marks`.
    places: Vec<usize>,
    size: usize,
    pub arch: Arch,
    /// Something outside every segment was asked for: an answer another overlay's run would not get.
    missed: AtomicBool,
}

impl Memory {
    pub fn new(segs: &[Arc<Loaded>], arch: Arch) -> Memory {
        let mut segs = segs.to_vec();
        segs.sort_by_key(|s| s.seg.base);
        let (mut size, mut places) = (0, Vec::new());
        for s in &segs {
            places.push(size);
            size += s.seg.data.len();
        }
        Memory { segs, places, size, arch, missed: AtomicBool::new(false) }
    }

    fn index(&self, a: u32) -> Option<usize> {
        let i = self.segs.partition_point(|s| s.seg.base <= a).checked_sub(1)?;
        (a < self.segs[i].end()).then_some(i)
    }

    fn find(&self, a: u32) -> Option<usize> {
        let i = self.index(a);
        if i.is_none() {
            self.set_missed(true);
        }
        i
    }

    pub fn missed(&self) -> bool {
        self.missed.load(Relaxed)
    }

    pub fn set_missed(&self, v: bool) {
        self.missed.store(v, Relaxed);
    }

    pub fn seg(&self, a: u32) -> Option<&Arc<Loaded>> {
        self.find(a).map(|i| &self.segs[i])
    }

    pub fn inside(&self, a: u32, n: u32) -> bool {
        self.seg(a).is_some_and(|s| a.wrapping_add(n) <= s.end())
    }

    /// `to` lies in an overlay and `from` outside it: what `from` reaches there may be another overlay's,
    /// loaded at the same address.
    pub fn crosses(&self, from: u32, to: u32) -> bool {
        self.find(to).is_some_and(|i| self.segs[i].seg.overlay.is_some() && self.find(from) != Some(i))
    }

    fn bytes<const N: usize>(&self, a: u32) -> Option<[u8; N]> {
        let s = &self.seg(a)?.seg;
        let o = (a - s.base) as usize;
        s.data.get(o..o + N)?.try_into().ok()
    }

    pub fn u32(&self, a: u32) -> Option<u32> {
        self.bytes(a).map(u32::from_le_bytes)
    }

    pub fn u16(&self, a: u32) -> Option<u16> {
        self.bytes(a).map(u16::from_le_bytes)
    }

    pub fn insn(&self, pc: u32, thumb: bool) -> Option<Insn> {
        if thumb {
            let h = self.u16(pc)?;
            // only a BL's first half asks what comes after it: at a segment's very end that is another overlay's
            let next = self.u16(pc.wrapping_add(2));
            return Some(decode_thumb(h, pc, next, self.arch));
        }
        Some(decode_arm(self.u32(pc)?, pc, self.arch))
    }

    /// The bytes of [lo, hi), a range that may run from one segment into the next.
    pub fn slice(&self, mut lo: u32, hi: u32, out: &mut Vec<u8>) {
        while lo < hi {
            let Some(s) = self.seg(lo) else { return };
            let n = hi.min(s.end());
            out.extend_from_slice(&s.seg.data[(lo - s.seg.base) as usize..(n - s.seg.base) as usize]);
            lo = n;
        }
    }
}

/// A byte for each address of a memory, 0 at first; the few asked for outside it are kept aside.
pub struct Marks {
    at: Vec<u8>,
    outside: Map<u32, u8>,
}

impl Marks {
    pub fn new(mem: &Memory) -> Marks {
        Marks { at: vec![0; mem.size], outside: Map::default() }
    }

    pub fn clear(&mut self) {
        self.at.fill(0);
        self.outside.clear();
    }

    pub fn get(&self, mem: &Memory, a: u32) -> u8 {
        match mem.index(a) {
            Some(i) => self.at[mem.places[i] + (a - mem.segs[i].seg.base) as usize],
            None => self.outside.get(&a).copied().unwrap_or(0),
        }
    }

    pub fn of(&mut self, mem: &Memory, a: u32) -> &mut u8 {
        match mem.index(a) {
            Some(i) => &mut self.at[mem.places[i] + (a - mem.segs[i].seg.base) as usize],
            None => self.outside.entry(a).or_insert(0),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seg(base: u32, data: &[u8], overlay: Option<u32>) -> Arc<Loaded> {
        Loaded::new(Segment { base, data: data.to_vec(), overlay })
    }

    #[test]
    fn reads_stay_in_their_segment() {
        let m = Memory::new(&[seg(0x108, &[9; 4], Some(1)), seg(0x100, &[1, 2, 3, 4, 5, 6, 7, 8], None)], Arch::V4T);
        assert_eq!(m.u32(0x100), Some(0x0403_0201));
        assert_eq!(m.u32(0x101), Some(0x0504_0302));
        assert_eq!(m.u32(0x106), None); // half of it is the next one's
        assert_eq!(m.u16(0x10A), Some(0x0909));
        assert_eq!((m.u16(0xFF), m.u32(0x10C)), (None, None));
        assert!(m.inside(0x104, 4) && !m.inside(0x104, 5));
        let mut out = Vec::new();
        m.slice(0x106, 0x10A, &mut out);
        assert_eq!(out, [7, 8, 9, 9]);
    }

    #[test]
    fn asking_outside_is_noted_and_crossing_is_seen() {
        let m = Memory::new(&[seg(0x100, &[0; 8], None), seg(0x200, &[0; 8], Some(3))], Arch::V4T);
        assert!(m.crosses(0x100, 0x200) && !m.crosses(0x200, 0x204) && !m.crosses(0x200, 0x100));
        assert!(!m.missed());
        assert!(m.seg(0x180).is_none());
        assert!(m.missed());
    }

    #[test]
    fn marks_hold_outside_too() {
        let m = Memory::new(&[seg(0x100, &[0; 4], None), seg(0x200, &[0; 4], None)], Arch::V4T);
        let mut k = Marks::new(&m);
        for a in [0x103, 0x200, 0x500] {
            *k.of(&m, a) |= 2;
        }
        assert_eq!([0x102, 0x103, 0x200, 0x201, 0x500, 0x501].map(|a| k.get(&m, a)), [0, 2, 2, 0, 2, 0]);
        k.clear();
        assert_eq!([0x103, 0x500].map(|a| k.get(&m, a)), [0, 0]);
    }
}
