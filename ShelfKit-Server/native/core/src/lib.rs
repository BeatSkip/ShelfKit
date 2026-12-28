//! Native C-ABI helpers for ShelfKit-Server core (loaded via ctypes).
//!
//! Zero external crate dependencies so offline and cross-compiled builds stay fast and small.
//! All exported functions use plain C types and never panic across the FFI boundary.

use std::slice;

const ABI_VERSION: u32 = 1;

const BOARD_GANYMEDE: u8 = 0x13;
const AX8052_FLASH_END: u32 = 0x10000;
const GANYMEDE_APP_BASE: u32 = 0x0000_4000;
const ARM_FLASH_END: u32 = 0x0004_0000;
const ARM_SRAM_START: u32 = 0x2000_0000;
const ARM_SRAM_END: u32 = 0x2000_8000;

/// Compile-time 256-entry CRC-16/CCITT (poly 0x1021, MSB first) lookup table.
const fn make_crc16_table() -> [u16; 256] {
    let mut table = [0u16; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut crc = (i as u16) << 8;
        let mut bit = 0;
        while bit < 8 {
            if (crc & 0x8000) != 0 {
                crc = (crc << 1) ^ 0x1021;
            } else {
                crc <<= 1;
            }
            bit += 1;
        }
        table[i] = crc;
        i += 1;
    }
    table
}

static CRC16_TABLE: [u16; 256] = make_crc16_table();

#[no_mangle]
pub extern "C" fn sk_core_abi_version() -> u32 {
    ABI_VERSION
}

/// CRC-16/CCITT, poly 0x1021, MSB first — identical to `shelfkit.firmware.crc16` and `ota_crc16`.
#[no_mangle]
pub unsafe extern "C" fn sk_crc16(data: *const u8, len: usize, init: u16) -> u16 {
    if data.is_null() || len == 0 {
        return init;
    }
    let bytes = slice::from_raw_parts(data, len);
    let mut crc = init;
    for &b in bytes {
        let idx = ((crc >> 8) as u8 ^ b) as usize;
        crc = (crc << 8) ^ CRC16_TABLE[idx];
    }
    crc
}

#[repr(C)]
#[derive(Default)]
pub struct SkMarkers {
    pub has_board: u8,
    pub board_id: u8,
    pub has_fw: u8,
    pub major: u8,
    pub minor: u8,
    pub patch: u8,
    pub build: u16,
}

fn find_board_marker(image: &[u8]) -> Option<u8> {
    if image.len() < 6 {
        return None;
    }
    let mut i = 0;
    let limit = image.len() - 6;
    while i <= limit {
        if image[i] == b'S'
            && image[i + 1] == b'K'
            && image[i + 2] == b'B'
            && image[i + 3] == b'D'
            && (image[i + 4] ^ image[i + 5]) == 0xFF
        {
            return Some(image[i + 4]);
        }
        i += 1;
    }
    None
}

fn find_fw_marker(image: &[u8]) -> Option<(u8, u8, u8, u16)> {
    if image.len() < 10 {
        return None;
    }
    let mut i = 0;
    let limit = image.len() - 10;
    while i <= limit {
        if image[i] == b'S'
            && image[i + 1] == b'K'
            && image[i + 2] == b'F'
            && image[i + 3] == b'W'
        {
            let mut sum: u8 = 0;
            for &b in &image[i..i + 10] {
                sum = sum.wrapping_add(b);
            }
            if sum == 0 {
                let build = (image[i + 7] as u16) | ((image[i + 8] as u16) << 8);
                return Some((image[i + 4], image[i + 5], image[i + 6], build));
            }
        }
        i += 1;
    }
    None
}

fn scan_markers_slice(image: &[u8]) -> SkMarkers {
    let mut out = SkMarkers::default();
    if let Some(b) = find_board_marker(image) {
        out.has_board = 1;
        out.board_id = b;
    }
    if let Some((maj, min, pat, bld)) = find_fw_marker(image) {
        out.has_fw = 1;
        out.major = maj;
        out.minor = min;
        out.patch = pat;
        out.build = bld;
    }
    out
}

/// Scan a raw binary image for SKBD (board id) and SKFW (firmware version/build) markers.
#[no_mangle]
pub unsafe extern "C" fn sk_scan_markers(
    data: *const u8,
    len: usize,
    out: *mut SkMarkers,
) -> i32 {
    if out.is_null() {
        return -1;
    }
    if data.is_null() || len == 0 {
        *out = SkMarkers::default();
        return 0;
    }
    let bytes = slice::from_raw_parts(data, len);
    *out = scan_markers_slice(bytes);
    0
}

#[inline]
fn hex_nibble(b: u8) -> i32 {
    match b {
        b'0'..=b'9' => (b - b'0') as i32,
        b'a'..=b'f' => (b - b'a' + 10) as i32,
        b'A'..=b'F' => (b - b'A' + 10) as i32,
        _ => -1,
    }
}

#[inline]
fn trim_ascii(mut s: &[u8]) -> &[u8] {
    while let Some(&first) = s.first() {
        if first.is_ascii_whitespace() {
            s = &s[1..];
        } else {
            break;
        }
    }
    while let Some(&last) = s.last() {
        if last.is_ascii_whitespace() {
            s = &s[..s.len() - 1];
        } else {
            break;
        }
    }
    s
}

/// A file the Python parser has to look at: it words the error.
struct Refused;

/// Call `on_data(address, bytes)` for every data record, in file order.
fn parse_hex_records<F>(text: &[u8], mut on_data: F) -> Result<(), Refused>
where
    F: FnMut(u32, &[u8]),
{
    let mut base: u32 = 0;
    let mut has_data = false;
    let mut raw_buf = [0u8; 264];

    for raw_line in text.split(|&b| b == b'\n') {
        let line = trim_ascii(raw_line);
        if line.is_empty() {
            continue;
        }
        if line[0] != b':' {
            return Err(Refused);
        }
        let hex = &line[1..];
        if hex.len() % 2 != 0 || hex.len() < 10 || hex.len() / 2 > raw_buf.len() {
            return Err(Refused);
        }
        let nbytes = hex.len() / 2;
        let mut sum: u8 = 0;
        for i in 0..nbytes {
            let hi = hex_nibble(hex[2 * i]);
            let lo = hex_nibble(hex[2 * i + 1]);
            if hi < 0 || lo < 0 {
                return Err(Refused);
            }
            let val = ((hi << 4) | lo) as u8;
            raw_buf[i] = val;
            sum = sum.wrapping_add(val);
        }
        if sum != 0 {
            return Err(Refused);
        }
        let count = raw_buf[0] as usize;
        if 4 + count > nbytes - 1 {
            return Err(Refused);
        }
        let addr = ((raw_buf[1] as u32) << 8) | (raw_buf[2] as u32);
        let rtype = raw_buf[3];
        let payload = &raw_buf[4..4 + count];
        match rtype {
            0x00 => {
                if count > 0 {
                    has_data = true;
                    on_data(base.wrapping_add(addr), payload);
                }
            }
            0x01 => break,
            0x02 => {
                if count < 2 {
                    return Err(Refused);
                }
                base = (((payload[0] as u32) << 8) | (payload[1] as u32)) << 4;
            }
            0x04 => {
                if count < 2 {
                    return Err(Refused);
                }
                base = (((payload[0] as u32) << 8) | (payload[1] as u32)) << 16;
            }
            0x03 | 0x05 => {}
            _ => return Err(Refused),
        }
    }
    if !has_data {
        return Err(Refused);
    }
    Ok(())
}

fn looks_cortex_m(image: &[u8]) -> bool {
    if image.len() < 8 {
        return false;
    }
    let sp = u32::from_le_bytes([image[0], image[1], image[2], image[3]]);
    let reset = u32::from_le_bytes([image[4], image[5], image[6], image[7]]);
    sp >= ARM_SRAM_START
        && sp <= ARM_SRAM_END
        && (sp % 4) == 0
        && (reset & 1) == 1
        && reset < ARM_FLASH_END
}

fn is_arm(image: &[u8]) -> bool {
    find_board_marker(image) == Some(BOARD_GANYMEDE) || looks_cortex_m(image)
}

/// (lowest, highest) address of the data, or None for a file to refuse.
fn span(src: &[u8]) -> Option<(u32, u32)> {
    let (mut lowest, mut highest) = (u32::MAX, 0u32);
    parse_hex_records(src, |addr, payload| {
        lowest = lowest.min(addr);
        highest = highest.max(addr.saturating_add(payload.len() as u32 - 1));
    })
    .ok()?;
    Some((lowest, highest))
}

/// Lay the data out from `base` in `out`, holes 0xFF; what does not fit in `out` is left out.
fn fill(src: &[u8], base: u32, out: &mut [u8]) {
    out.fill(0xFF);
    let _ = parse_hex_records(src, |addr, payload| {
        let off = (addr - base) as usize;
        if off < out.len() {
            let take = payload.len().min(out.len() - off);
            out[off..off + take].copy_from_slice(&payload[..take]);
        }
    });
}

/// Intel HEX -> flat image from `base_addr`, as `firmware.hex_to_binary`. 0, or -1 when that has
/// to look at the file itself (it is refused there, or larger than `out_cap`).
#[no_mangle]
pub unsafe extern "C" fn sk_hex_to_binary(
    text: *const u8,
    text_len: usize,
    base_addr: u32,
    max_addr: u32,
    out_buf: *mut u8,
    out_cap: usize,
    out_len: *mut usize,
) -> i32 {
    if text.is_null() || out_buf.is_null() || out_len.is_null() {
        return -1;
    }
    let src = slice::from_raw_parts(text, text_len);
    let Some((lowest, highest)) = span(src) else {
        return -1;
    };
    if highest >= max_addr || lowest < base_addr || (highest - base_addr) as usize >= out_cap {
        return -1;
    }
    let need = (highest - base_addr) as usize + 1;
    fill(src, base_addr, slice::from_raw_parts_mut(out_buf, need));
    *out_len = need;
    0
}

/// `firmware.load_image_at` for a .hex file: an AX8052 image from address 0, or a Ganymede one
/// from where it starts. `out_cap` is at least ARM_FLASH_END. 0, or -1 as above.
#[no_mangle]
pub unsafe extern "C" fn sk_load_hex_image(
    text: *const u8,
    text_len: usize,
    out_buf: *mut u8,
    out_cap: usize,
    out_base: *mut u32,
    out_len: *mut usize,
) -> i32 {
    if text.is_null() || out_buf.is_null() || out_base.is_null() || out_len.is_null() {
        return -1;
    }
    let src = slice::from_raw_parts(text, text_len);
    let Some((lowest, highest)) = span(src) else {
        return -1;
    };
    if highest >= ARM_FLASH_END || highest as usize >= out_cap {
        return -1;
    }
    let out = slice::from_raw_parts_mut(out_buf, highest as usize + 1);
    let probe = &mut out[..(highest - lowest) as usize + 1];
    fill(src, lowest, probe);
    let arm = is_arm(probe);
    if !arm && highest >= AX8052_FLASH_END {
        return -1;
    }
    let base = if arm && lowest >= GANYMEDE_APP_BASE { GANYMEDE_APP_BASE } else { 0 };
    let need = (highest - base) as usize + 1;
    if base != lowest {
        fill(src, base, &mut out[..need]);
    }
    *out_base = base;
    *out_len = need;
    0
}

/// Inspect an Intel HEX file for both SKBD board id and SKFW build version in one fast call.
/// Matches `firmware.file_board` + `firmware.file_info`, including the fallback raw-record scan
/// for images outside the 64 KB / 256 KB windows (e.g. RP2350 at 0x10000000).
/// `out_is_valid_image` is set to 1 if `load_image` would succeed (so `file_info` is valid), else 0.
#[no_mangle]
pub unsafe extern "C" fn sk_inspect_hex(
    text: *const u8,
    text_len: usize,
    out: *mut SkMarkers,
    out_is_valid_image: *mut u8,
) -> i32 {
    if text.is_null() || out.is_null() || out_is_valid_image.is_null() {
        return -1;
    }
    let src = slice::from_raw_parts(text, text_len);
    let mut img = vec![0u8; ARM_FLASH_END as usize];
    let mut base: u32 = 0;
    let mut len: usize = 0;
    let rc = sk_load_hex_image(
        src.as_ptr(),
        src.len(),
        img.as_mut_ptr(),
        img.len(),
        &mut base,
        &mut len,
    );
    if rc == 0 {
        *out = scan_markers_slice(&img[..len]);
        *out_is_valid_image = 1;
        return 0;
    }

    // Fallback matching firmware._read_board: scan data record payloads (type 00) in file order
    *out_is_valid_image = 0;
    let mut raw_data = Vec::with_capacity(src.len() / 2);
    for raw_line in src.split(|&b| b == b'\n') {
        let line = trim_ascii(raw_line);
        if line.len() >= 11 && line[0] == b':' && line[7] == b'0' && line[8] == b'0' {
            let hi = hex_nibble(line[1]);
            let lo = hex_nibble(line[2]);
            if hi < 0 || lo < 0 {
                continue;
            }
            let count = ((hi << 4) | lo) as usize;
            let end = 9 + 2 * count;
            if end > line.len() {
                continue;
            }
            let mut ok = true;
            let start_len = raw_data.len();
            for i in 0..count {
                let bh = hex_nibble(line[9 + 2 * i]);
                let bl = hex_nibble(line[9 + 2 * i + 1]);
                if bh < 0 || bl < 0 {
                    ok = false;
                    break;
                }
                raw_data.push(((bh << 4) | bl) as u8);
            }
            if !ok {
                raw_data.truncate(start_len);
            }
        }
    }
    let mut markers = SkMarkers::default();
    if let Some(b) = find_board_marker(&raw_data) {
        markers.has_board = 1;
        markers.board_id = b;
    }
    *out = markers;
    0
}
