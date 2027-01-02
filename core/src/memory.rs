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
    threads: OnceLock<Vec<u32>>,
}

impl Loaded {
    pub fn new(seg: Segment) -> Arc<Loaded> {
        Arc::new(Loaded { seg, words: OnceLock::new(), pushes: OnceLock::new(), threads: OnceLock::new() })
    }

    /// The address after its last byte: 1 << 32 where it goes up to the end of all addresses.
    pub fn end(&self) -> u64 {
        self.seg.base as u64 + self.seg.data.len() as u64
    }

    pub fn holds(&self, a: u32) -> bool {
        self.seg.base <= a && (a as u64) < self.end()
    }

    fn all_words(&self) -> impl Iterator<Item = (u32, u32)> + '_ {
        // (by their places: no address is counted past the last word, which may be the last of all)
        self.seg.data.as_chunks::<4>().0.iter().enumerate().map(|(k, b)| (self.seg.base + 4 * k as u32, u32::from_le_bytes(*b)))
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

    /// The aligned words that read as ARM's `ldm rL!, {..., pc}`, `ldr pc, [rL], #4` or `ldr pc, [rL, rI, lsl #2]`, rL not sp or pc.
    pub fn threads(&self) -> &[u32] {
        let next = |v: u32| v >> 28 != 15 && !matches!(v >> 16 & 15, 13 | 15) && (v & 0x0FF0_8000 == 0x08B0_8000 || v & 0x0FF0_FFFF == 0x0490_F004 || v & 0x0FF0_FFF0 == 0x0790_F100);
        self.threads.get_or_init(|| self.all_words().filter(|&(_, v)| next(v)).map(|(a, _)| a).collect())
    }
}

pub struct Memory {
    /// By address; where one begins inside another, it hides the rest of that one.
    pub segs: Vec<Arc<Loaded>>,
    /// Where what is seen of each segment ends: at its end, or where the next one begins.
    tops: Vec<u64>,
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
        let next = segs.iter().skip(1).map(|s| s.seg.base as u64).chain([u64::MAX]);
        let tops = segs.iter().zip(next).map(|(s, next)| s.end().min(next)).collect();
        Memory { segs, tops, places, size, arch, missed: AtomicBool::new(false) }
    }

    fn index(&self, a: u32) -> Option<usize> {
        let i = self.segs.partition_point(|s| s.seg.base <= a).checked_sub(1)?;
        ((a as u64) < self.tops[i]).then_some(i)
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
        self.find(a).is_some_and(|i| a as u64 + n as u64 <= self.tops[i])
    }

    /// `to` lies in an overlay and `from` outside it: what `from` reaches there may be another overlay's,
    /// loaded at the same address.
    pub fn crosses(&self, from: u32, to: u32) -> bool {
        self.find(to).is_some_and(|i| self.segs[i].seg.overlay.is_some() && self.find(from) != Some(i))
    }

    fn bytes<const N: usize>(&self, a: u32) -> Option<[u8; N]> {
        let i = self.find(a)?;
        if a as u64 + N as u64 > self.tops[i] {
            return None; // (a part of it is the next one's, or no one's)
        }
        let s = &self.segs[i].seg;
        let o = (a - s.base) as usize;
        s.data[o..o + N].try_into().ok()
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
            let Some(i) = self.find(lo) else { return };
            let (s, n) = (&self.segs[i].seg, (hi as u64).min(self.tops[i]) as u32); // (no more than hi)
            out.extend_from_slice(&s.data[(lo - s.base) as usize..(n - s.base) as usize]);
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
    use crate::prop::{Input, Property, Rng, Tried};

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

    // ---- properties (prop.rs) ----

    /// A segment of the model: its base, its bytes.
    type Plain = (u64, Vec<u8>);

    /// The segments that rows [base, length, first byte] say: each byte another than the one before it. None when they
    /// are not for these properties: two of one base (which of them hides the other is the order's affair), or one
    /// that ends past 4 GB.
    fn segments(rows: &[Vec<u64>]) -> Option<Vec<Plain>> {
        let mut out: Vec<Plain> = vec![];
        for r in rows {
            let &[base, len, first] = &r[..] else { return None };
            if len > 0x1000 || base + len > 1 << 32 || out.iter().any(|s| s.0 == base) {
                return None;
            }
            out.push((base, (0..len).map(|k| (first + k * 7) as u8).collect()));
        }
        Some(out)
    }

    fn memory(segs: &[Plain]) -> Memory {
        let list: Vec<_> = segs.iter().map(|(b, d)| seg(*b as u32, d, None)).collect();
        Memory::new(&list, Arch::V4T)
    }

    /// The segment an address lies in, looked for one by one: that of the highest base not above it, if it reaches so far.
    fn holder(segs: &[Plain], a: u64) -> Option<&Plain> {
        segs.iter().filter(|s| s.0 <= a).max_by_key(|s| s.0).filter(|s| a < s.0 + s.1.len() as u64)
    }

    /// n bytes from a, all of them within the segment that holds the first.
    fn read(segs: &[Plain], a: u64, n: u64) -> Option<Vec<u8>> {
        let s = holder(segs, a)?;
        // (another that begins within them, be it empty, hides the rest)
        if (a..a + n).any(|b| holder(segs, b).is_none_or(|t| t.0 != s.0)) {
            return None;
        }
        s.1.get((a - s.0) as usize..(a - s.0 + n) as usize).map(<[u8]>::to_vec)
    }

    fn some_segments(rng: &mut Rng) -> Input {
        let near = rng.pick(&[0, 0x100, 0x0200_0000, 0xFFFF_FE00]);
        (0..1 + rng.below(5)).map(|_| {
            let len = rng.pick(&[0, 1, 2, 3, 4, 5, 8, 31, 64]);
            vec![near + rng.below(0x100), len, rng.below(256)]
        }).collect()
    }

    /// An address at some segment's beginning or end, or by it.
    fn by(rng: &mut Rng, segs: &Input) -> u64 {
        let s = &segs[rng.below(segs.len() as u64) as usize];
        (s[0] + rng.pick(&[0, s[1]]) + rng.below(9)).saturating_sub(4).min(0xFFFF_FFFF)
    }

    #[test]
    fn memory_reads_as_the_simple_search_does() {
        // rows: [base, length, first byte] of each segment, then [address, bytes] of each question
        let make = |rng: &mut Rng| {
            let mut i = some_segments(rng);
            let segs = i.clone();
            i.extend((0..20).map(|_| vec![by(rng, &segs), rng.below(12)]));
            i
        };
        let holds = |i: &Input| {
            let split = i.iter().position(|r| r.len() != 3).unwrap_or(i.len());
            let Some(segs) = segments(&i[..split]) else { return Ok(Tried::Dropped) };
            let (mem, mut asked) = (memory(&segs), 0);
            for r in &i[split..] {
                let &[a, n] = &r[..] else { return Ok(Tried::Dropped) };
                if a + n > 0xFFFF_FFFF {
                    continue; // (slice's end is an address: what lies past it has a test of its own)
                }
                let at = a as u32;
                let differs = |what: &str, got: String, want: String| Err(format!("{what} at 0x{a:X}, {n}: {got}, not {want}"));
                asked += 1;
                // (which segment, of every address in question, first: a wrong one can keep slice() going for ever)
                for b in a..=a + n {
                    let (got, want) = (mem.seg(b as u32).map(|s| s.seg.base as u64), holder(&segs, b).map(|s| s.0));
                    if got != want {
                        return differs(&format!("the segment of 0x{b:X}"), format!("{got:X?}"), format!("{want:X?}"));
                    }
                }
                let want = read(&segs, a, n).is_some();
                if mem.inside(at, n as u32) != want {
                    return differs("inside", format!("{}", !want), format!("{want}"));
                }
                let (got, want) = (mem.u16(at), read(&segs, a, 2).map(|b| u16::from_le_bytes([b[0], b[1]])));
                if got != want {
                    return differs("u16", format!("{got:X?}"), format!("{want:X?}"));
                }
                let (got, want) = (mem.u32(at), read(&segs, a, 4).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]])));
                if got != want {
                    return differs("u32", format!("{got:X?}"), format!("{want:X?}"));
                }
                // slice: byte after byte while there is one
                let want: Vec<u8> = (a..a + n).map_while(|b| read(&segs, b, 1)).flatten().collect();
                let mut got = vec![];
                mem.slice(at, (a + n) as u32, &mut got);
                if got != want {
                    return differs("slice", format!("{got:X?}"), format!("{want:X?}"));
                }
            }
            Ok(if asked > 0 { Tried::Right } else { Tried::Dropped })
        };
        Property { name: "memory_reads_as_the_simple_search_does", cases: 1000, tries: 3000, make: &make, holds: &holds }.check();
    }

    #[test]
    fn marks_are_a_dictionary() {
        // rows: [base, length, first byte] of each segment, then [what, address, value, 0]: 0 or-ed in, 1 put, 2 asked, 3 all cleared
        let make = |rng: &mut Rng| {
            let segs = some_segments(rng);
            let mut i = segs.clone();
            i.extend((0..40).map(|_| {
                let what = rng.pick(&[0, 0, 0, 0, 0, 0, 1, 1, 1, 2, 2, 2, 2, 2, 3]);
                vec![what, by(rng, &segs), rng.below(256), 0]
            }));
            i
        };
        let holds = |i: &Input| {
            let split = i.iter().position(|r| r.len() != 3).unwrap_or(i.len());
            let Some(segs) = segments(&i[..split]) else { return Ok(Tried::Dropped) };
            let mem = memory(&segs);
            let (mut marks, mut model) = (Marks::new(&mem), std::collections::BTreeMap::<u32, u8>::new());
            for r in &i[split..] {
                let &[what, a, v, _] = &r[..] else { return Ok(Tried::Dropped) };
                let (a, v) = (a as u32, v as u8);
                match what {
                    0 => { *marks.of(&mem, a) |= v; *model.entry(a).or_default() |= v; }
                    1 => { *marks.of(&mem, a) = v; model.insert(a, v); }
                    2 => {}
                    3 => { marks.clear(); model.clear(); }
                    _ => return Ok(Tried::Dropped),
                }
                // the one asked for, those by it, and all that were ever put
                for b in (a.saturating_sub(2)..=a.saturating_add(2)).chain(model.keys().copied()) {
                    let (got, want) = (marks.get(&mem, b), model.get(&b).copied().unwrap_or(0));
                    if got != want {
                        return Err(format!("0x{b:X} has {got}, not {want}"));
                    }
                }
            }
            Ok(if split < i.len() { Tried::Right } else { Tried::Dropped })
        };
        Property { name: "marks_are_a_dictionary", cases: 1000, tries: 3000, make: &make, holds: &holds }.check();
    }

    #[test]
    fn the_last_of_two_segments_of_one_base_is_read() {
        // (recorded, not a rule of the format: Memory::new keeps the order they are given in, and an overlay is given
        // after its program. The shorter one hides all of the longer.)
        let m = Memory::new(&[seg(0x100, &[1; 8], None), seg(0x100, &[2; 4], Some(1))], Arch::V4T);
        assert_eq!((m.u16(0x100), m.u16(0x104)), (Some(0x0202), None));
        let m = Memory::new(&[seg(0x100, &[2; 4], Some(1)), seg(0x100, &[1; 8], None)], Arch::V4T);
        assert_eq!((m.u16(0x100), m.u16(0x104)), (Some(0x0101), Some(0x0101)));
    }

    /// "Where one begins inside another, it hides the rest of that one" (Memory::segs), for every byte of a read.
    #[test]
    fn a_read_that_runs_into_a_segment_lying_over_another_gets_nothing_hidden() {
        let m = Memory::new(&[seg(0x100, &[1; 8], None), seg(0x104, &[2; 4], Some(1))], Arch::V4T);
        let mut b = Vec::new();
        m.slice(0x102, 0x106, &mut b);
        assert_eq!(b, [1, 1, 2, 2]);
        assert_eq!((m.u32(0x102), m.u16(0x103), m.u16(0x102)), (None, None, Some(0x0101)));
        assert!(m.inside(0x100, 4) && !m.inside(0x100, 5));
        // past the end of the one that hides, the other is hidden still
        let m = Memory::new(&[seg(0x100, &[1; 16], None), seg(0x104, &[2; 4], Some(1))], Arch::V4T);
        assert_eq!((m.u16(0x106), m.u16(0x108)), (Some(0x0202), None));
    }

    #[test]
    fn a_range_past_the_end_of_all_is_inside_nothing() {
        let m = Memory::new(&[seg(0x0200_0000, &[0; 16], None)], Arch::V4T);
        assert!(m.inside(0x0200_0004, 12));
        assert!(!m.inside(0x0200_0004, 0xFFFF_FFFC) && !m.inside(0x0200_0004, u32::MAX));
    }

    #[test]
    fn a_segment_may_end_at_4_gb() {
        let l = seg(0xFFFF_FFF0, &[7; 16], None);
        assert!(l.end() == 1 << 32 && l.holds(0xFFFF_FFFF) && l.holds(0xFFFF_FFF0) && !l.holds(0xFFFF_FFEF) && !l.holds(0));
        let m = Memory::new(&[l], Arch::V4T);
        assert_eq!((m.u16(0xFFFF_FFF0), m.u32(0xFFFF_FFFC), m.u32(0xFFFF_FFFD), m.u16(0xFFFF_FFFF)), (Some(0x0707), Some(0x0707_0707), None, None));
        assert!(m.inside(0xFFFF_FFF0, 16) && !m.inside(0xFFFF_FFF0, 17) && m.seg(0).is_none());
        let mut b = vec![];
        m.slice(0xFFFF_FFEC, 0xFFFF_FFFF, &mut b);
        assert!(b.is_empty(), "nothing is there at its beginning");
        m.slice(0xFFFF_FFFC, 0xFFFF_FFFF, &mut b);
        assert_eq!(b, [7; 3]);
        assert!(m.insn(0xFFFF_FFFE, true).is_some(), "the last halfword of all");
    }
}
