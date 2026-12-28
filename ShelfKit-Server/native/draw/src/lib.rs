//! The ECO encoder of `shelfkit/eco.py`, in Rust. Same input, same bytes: the comments that say
//! why the format is as it is are there, and `tests/eco_native_test.py` compares the two.

const RING: usize = 32;

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    A, // one pixel
    B, // the same chain code as one of the last RING chains
    C, // a new chain code
}

struct Item {
    kind: Kind,
    di: u32,
    extra: u32,
}

/// One colour: its chains, and the chain codes of its C items after each other.
struct Table {
    items: Vec<Item>,
    codes: Vec<u8>,
}

#[derive(Default)]
struct Bits {
    out: Vec<u8>,
    acc: u64,
    n: u32,
}

impl Bits {
    fn put(&mut self, value: u32, n: u32) {
        self.acc = (self.acc << n) | u64::from(value);
        self.n += n;
        while self.n >= 8 {
            self.n -= 8;
            self.out.push((self.acc >> self.n) as u8);
        }
        self.acc &= (1 << self.n) - 1;
    }

    /// `value` >= 1, in digits of `alpha` bits, each after a bit that is 1 for the last one.
    fn varint(&mut self, value: u32, alpha: u32) {
        let mut digits = [0u32; 32];
        let (mut v, mut n) = (value, 0);
        while v > 0 {
            digits[n] = (v - 1) & ((1 << alpha) - 1);
            v = (v - 1 - digits[n]) >> alpha;
            n += 1;
        }
        for i in (0..n).rev() {
            self.put((u32::from(i == 0) << alpha) | digits[i], alpha + 1);
        }
    }

    fn finish(mut self) -> Vec<u8> {
        if self.n > 0 {
            self.out.push((self.acc << (8 - self.n)) as u8);
        }
        self.out
    }
}

/// eco._mtf(), _chains() and _items() for the pixels that are `colour`.
fn table(pixels: &[u8], w: usize, colour: u8) -> Table {
    let n = pixels.len();
    let mut last = false;
    let mut b: Vec<bool> = pixels
        .iter()
        .map(|&p| {
            let ink = p == colour;
            let edge = ink != last;
            last = ink;
            edge
        })
        .collect();

    let mut t = Table { items: Vec::new(), codes: Vec::new() };
    let mut ring = [(0usize, 0usize); RING]; // where in t.codes the code of a chain is
    let mut code: Vec<u8> = Vec::new();
    let mut before: Option<usize> = None;
    let mut i = 0;
    while let Some(step) = b[i..].iter().position(|&edge| edge) {
        i += step;
        b[i] = false;
        code.clear();
        let mut j = i;
        loop {
            let below = j + w;
            let next = [(below, 0), (below - 1, 1), (below + 1, 2)].into_iter().find(|&(k, _)| k < n && b[k]);
            let Some((k, symbol)) = next else { break };
            b[k] = false;
            code.push(symbol);
            j = k;
        }

        let di = before.map_or(i + 1, |p| i - p) as u32;
        before = Some(i);
        let nth = t.items.len();
        let (kind, extra) = if code.is_empty() {
            ring[nth % RING] = (0, 0);
            (Kind::A, 0)
        } else if let Some(back) = (1..=nth.min(RING)).find(|&back| {
            let (from, to) = ring[(nth - back) % RING];
            t.codes[from..to] == code[..]
        }) {
            ring[nth % RING] = ring[(nth - back) % RING];
            (Kind::B, back as u32)
        } else {
            ring[nth % RING] = (t.codes.len(), t.codes.len() + code.len());
            t.codes.extend_from_slice(&code);
            (Kind::C, code.len() as u32)
        };
        t.items.push(Item { kind, di, extra });
        i += 1;
    }
    t
}

/// eco._encode_cc(): runs of more than alpha + 3 zeros become R + VarInt.
fn put_codes(bits: &mut Bits, codes: &[u8], alpha: u32) {
    #[derive(PartialEq)]
    enum After {
        Zero,
        Run,
        Other,
    }
    let longest = (alpha + 3) as usize;
    let mut after = After::Other;
    let mut i = 0;
    while i < codes.len() {
        let symbol = codes[i];
        if symbol == 0 && after == After::Other {
            let run = codes[i..].iter().take_while(|&&s| s == 0).count();
            if run > longest {
                bits.put(0b10, 2);
                bits.varint((run - longest) as u32, alpha);
                after = After::Run;
                i += run;
                continue;
            }
        }
        match (&after, symbol) {
            (After::Run, s) => bits.put(u32::from(s != 1), 1),
            (_, 0) => bits.put(0, 1),
            (After::Zero, s) => bits.put(0b10 + u32::from(s != 1), 2),
            (After::Other, s) => bits.put(0b110 + u32::from(s != 1), 3),
        }
        after = if symbol == 0 { After::Zero } else { After::Other };
        i += 1;
    }
}

fn encode(tables: &[Table], alpha: u32, w: u32, h: u32) -> Vec<u8> {
    let mut bits = Bits::default();
    bits.put(alpha - 1, 2);
    bits.varint(w, alpha);
    bits.varint(h, alpha);
    let count = |kind| tables.iter().flat_map(|t| &t.items).filter(|item| item.kind == kind).count();
    let (a, b, c) = (count(Kind::A), count(Kind::B), count(Kind::C));
    // the most used kind gets one bit; A before B before C when there are as many
    let (most, order) = if a >= b && a >= c {
        ((0b0, 1), [Kind::A, Kind::B, Kind::C])
    } else if b >= c {
        ((0b10, 2), [Kind::B, Kind::A, Kind::C])
    } else {
        ((0b11, 2), [Kind::C, Kind::A, Kind::B])
    };
    bits.put(most.0, most.1);
    bits.varint(tables.len() as u32, alpha);
    for t in tables {
        bits.varint(t.items.len() as u32 + 1, alpha);
    }
    for item in tables.iter().flat_map(|t| &t.items) {
        if item.kind == order[0] {
            bits.put(0b0, 1);
        } else {
            bits.put(0b10 + u32::from(item.kind == order[2]), 2);
        }
        bits.varint(item.di, alpha);
        if item.kind != Kind::A {
            bits.varint(item.extra, alpha);
        }
    }
    for t in tables {
        put_codes(&mut bits, &t.codes, alpha);
    }
    bits.finish()
}

/// The version of the C interface; eco.py names the one it was written for.
#[no_mangle]
pub extern "C" fn sk_draw_abi_version() -> u32 {
    1
}

/// Compress a `w` x `h` picture of one byte per pixel into `out`: `colours[0]` is the value of the
/// pixels in the file's first colour, and so on; any other value is white. Returns the length of the
/// file, or -1 when an argument is wrong or it does not fit in `room` bytes.
///
/// # Safety
/// `pixels` must have w * h bytes, `colours` n_colours and `out` `room`.
#[no_mangle]
pub unsafe extern "C" fn sk_eco_compress(
    pixels: *const u8,
    w: u32,
    h: u32,
    colours: *const u8,
    n_colours: u32,
    out: *mut u8,
    room: usize,
) -> i32 {
    let size = u64::from(w) * u64::from(h);
    if pixels.is_null() || colours.is_null() || out.is_null() || n_colours == 0 || size == 0 || size > 1 << 28 {
        return -1;
    }
    let pixels = std::slice::from_raw_parts(pixels, size as usize);
    let colours = std::slice::from_raw_parts(colours, n_colours as usize);
    let tables: Vec<Table> = colours.iter().map(|&colour| table(pixels, w as usize, colour)).collect();
    // the first of the smallest, as min() in eco._smallest()
    let file = (1..=4).map(|alpha| encode(&tables, alpha, w, h)).min_by_key(Vec::len).unwrap_or_default();
    if file.len() > room {
        return -1;
    }
    std::ptr::copy_nonoverlapping(file.as_ptr(), out, file.len());
    file.len() as i32
}
