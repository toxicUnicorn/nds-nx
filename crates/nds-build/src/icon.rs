//! The Homebrew Menu's icon of a game: the cartridge's own, as a 256x256 JPEG (the only kind the menu
//! takes). tools/icon.py's encoder, step for step, so that both write the same bytes: a baseline JPEG,
//! no subsampling (pixel art keeps its edges).
pub const SIZE: usize = 256;
const SCALE: usize = 7; // 32 x 7 = 224, 16 around
const BACK: [u8; 3] = [0x2D, 0x2D, 0x2D];

// The standard's example tables (Annex K)
const LUMA: [i32; 64] = [
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112,
    100, 103, 99,
];
const DC_BITS: [u8; 16] = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0];
const AC_BITS: [u8; 16] = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D];
const AC_VALS: &str = "01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738\
393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5\
a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9fa";

fn hex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}

fn zigzag() -> [usize; 64] {
    let mut z: Vec<usize> = (0..64).collect();
    z.sort_by_key(|&i| (i / 8 + i % 8, if (i / 8 + i % 8) & 1 == 1 { i / 8 } else { i % 8 }));
    z.try_into().unwrap()
}

/// {value: (code, length)}
fn codes(bits: &[u8; 16], vals: &[u8]) -> [(u32, u32); 256] {
    let mut out = [(0, 0); 256];
    let (mut code, mut k) = (0u32, 0usize);
    for (n, &count) in bits.iter().enumerate() {
        for _ in 0..count {
            out[vals[k] as usize] = (code, n as u32 + 1);
            code += 1;
            k += 1;
        }
        code <<= 1;
    }
    out
}

fn cosines() -> [[f64; 8]; 8] {
    let mut c = [[0.0; 8]; 8];
    for (u, row) in c.iter_mut().enumerate() {
        for (x, v) in row.iter_mut().enumerate() {
            let k = if u == 0 { (1.0f64 / 8.0).sqrt() } else { 0.5 };
            *v = k * ((2 * x + 1) as f64 * u as f64 * std::f64::consts::PI / 16.0).cos();
        }
    }
    c
}

/// Python's sum() of floats (3.12 on): Neumaier's compensated sum, as CPython does it.
fn psum(xs: impl Iterator<Item = f64>) -> f64 {
    let (mut s, mut c) = (0.0f64, 0.0f64);
    for x in xs {
        let t = s + x;
        if s.abs() >= x.abs() {
            c += (s - t) + x;
        } else {
            c += (x - t) + s;
        }
        s = t;
    }
    if c != 0.0 && c.is_finite() {
        s += c;
    }
    s
}

fn dct(b: &[f64; 64], cos: &[[f64; 8]; 8]) -> [f64; 64] {
    let mut rows = [[0.0f64; 8]; 8];
    for y in 0..8 {
        for u in 0..8 {
            rows[y][u] = psum((0..8).map(|x| cos[u][x] * b[y * 8 + x]));
        }
    }
    let mut out = [0.0; 64];
    for v in 0..8 {
        for u in 0..8 {
            out[v * 8 + u] = psum((0..8).map(|y| cos[v][y] * rows[y][u]));
        }
    }
    out
}

struct Bits {
    acc: u64,
    n: u32,
    data: Vec<u8>,
}

impl Bits {
    fn put(&mut self, (code, size): (u32, u32)) {
        self.acc = self.acc << size | code as u64;
        self.n += size;
        while self.n >= 8 {
            let v = (self.acc >> (self.n - 8)) as u8;
            self.data.push(v);
            if v == 255 {
                self.data.push(0);
            }
            self.n -= 8;
            self.acc &= (1u64 << self.n) - 1;
        }
    }
    fn value(&mut self, v: i32, size: u32) {
        if size > 0 {
            let c = if v > 0 { v } else { v + (1 << size) - 1 };
            self.put((c as u32, size));
        }
    }
}

fn bit_length(v: i32) -> u32 {
    32 - v.unsigned_abs().leading_zeros()
}

/// `rgb`: w*h pixels; w and h multiples of 8.
pub fn jpeg(w: usize, h: usize, rgb: &[[u8; 3]], quality: i32) -> Vec<u8> {
    let s = if quality >= 50 { 200 - 2 * quality } else { 5000 / quality };
    let q: Vec<i32> = LUMA.iter().map(|&v| ((v * s + 50) / 100).clamp(1, 255)).collect();
    let dcv: Vec<u8> = (0..12).collect();
    let acv = hex(AC_VALS);
    let (dc, ac) = (codes(&DC_BITS, &dcv), codes(&AC_BITS, &acv));
    let zz = zigzag();
    let cos = cosines();
    let planes: [Vec<f64>; 3] = [
        rgb.iter().map(|p| { let (r, g, b) = (p[0] as f64, p[1] as f64, p[2] as f64); 0.299 * r + 0.587 * g + 0.114 * b - 128.0 }).collect(),
        rgb.iter().map(|p| { let (r, g, b) = (p[0] as f64, p[1] as f64, p[2] as f64); -0.168736 * r - 0.331264 * g + 0.5 * b }).collect(),
        rgb.iter().map(|p| { let (r, g, b) = (p[0] as f64, p[1] as f64, p[2] as f64); 0.5 * r - 0.418688 * g - 0.081312 * b }).collect(),
    ];
    let mut out = Bits { acc: 0, n: 0, data: Vec::new() };
    let mut last = [0i32; 3];
    let mut seen: std::collections::HashMap<[u64; 64], [i32; 64]> = std::collections::HashMap::new(); // an icon repeats its blocks
    for by in (0..h).step_by(8) {
        for bx in (0..w).step_by(8) {
            for (i, p) in planes.iter().enumerate() {
                let mut b = [0.0f64; 64];
                for y in 0..8 {
                    b[y * 8..y * 8 + 8].copy_from_slice(&p[(by + y) * w + bx..][..8]);
                }
                let key: [u64; 64] = b.map(|v| v.to_bits());
                let z = *seen.entry(key).or_insert_with(|| {
                    let f = dct(&b, &cos);
                    let mut z = [0i32; 64];
                    for k in 0..64 {
                        z[k] = (f[zz[k]] / q[zz[k]] as f64).round_ties_even() as i32;
                    }
                    z
                });
                let d = z[0] - last[i];
                last[i] = z[0];
                let size = bit_length(d);
                out.put(dc[size as usize]);
                out.value(d, size);
                let end = (1..64).rev().find(|&k| z[k] != 0).unwrap_or(0);
                let mut run = 0;
                for k in 1..=end {
                    if z[k] == 0 {
                        run += 1;
                        continue;
                    }
                    while run > 15 {
                        out.put(ac[0xF0]);
                        run -= 16;
                    }
                    let size = bit_length(z[k]);
                    out.put(ac[(run << 4 | size) as usize]);
                    out.value(z[k], size);
                    run = 0;
                }
                if end < 63 {
                    out.put(ac[0]);
                }
            }
        }
    }
    if out.n > 0 {
        let pad = 8 - out.n;
        out.put(((1u32 << pad) - 1, pad));
    }
    fn part(mark: u8, body: &[u8]) -> Vec<u8> {
        let mut v = vec![255, mark];
        v.extend_from_slice(&((body.len() + 2) as u16).to_be_bytes());
        v.extend_from_slice(body);
        v
    }
    let mut j = vec![0xFF, 0xD8];
    j.extend(part(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0"));
    let mut dqt = vec![0u8];
    dqt.extend(zz.iter().map(|&k| q[k] as u8));
    j.extend(part(0xDB, &dqt));
    let mut sof = vec![8];
    sof.extend((h as u16).to_be_bytes());
    sof.extend((w as u16).to_be_bytes());
    sof.extend([3, 1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0]);
    j.extend(part(0xC0, &sof));
    let mut dht = vec![0u8];
    dht.extend(DC_BITS);
    dht.extend(&dcv);
    j.extend(part(0xC4, &dht));
    let mut dht = vec![0x10u8];
    dht.extend(AC_BITS);
    dht.extend(&acv);
    j.extend(part(0xC4, &dht));
    j.extend(part(0xDA, &[3, 1, 0, 2, 0, 3, 0, 0, 63, 0]));
    j.extend(out.data);
    j.extend([0xFF, 0xD9]);
    j
}

/// The cartridge's 32x32 RGBA enlarged by whole pixels, on the program's grey.
pub fn picture(icon: &[u8]) -> Vec<[u8; 3]> {
    let edge = (SIZE - 32 * SCALE) / 2;
    let mut out = vec![BACK; SIZE * SIZE];
    for y in 0..32 * SCALE {
        for x in 0..32 * SCALE {
            let o = (y / SCALE * 32 + x / SCALE) * 4;
            if icon[o + 3] != 0 {
                out[(y + edge) * SIZE + x + edge] = [icon[o], icon[o + 1], icon[o + 2]];
            }
        }
    }
    out
}
