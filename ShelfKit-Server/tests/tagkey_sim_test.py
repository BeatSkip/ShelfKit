"""A tag's side of the key exchange (common/shelfkey/tagkey.c) in SDCC's 8051 simulator.

    .venv\\Scripts\\python.exe ShelfKit-Server\\tests\\tagkey_sim_test.py

The real C code gets the messages a server (and an attacker) would send, with a fixed noise source,
so what the tag must answer can be worked out here with tagcrypto.py. Two X25519 runs on a simulated
8051 take about a minute and a half. Skipped without SDCC.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ShelfKit-Server"))
from shelfkit import tagcrypto as tc                                    # noqa: E402

SEAL, BIND, DUMP, IMG_BEGIN, IMG_CHUNK, IMG_END, WIPE, SET_ID, FW_END = 23, 24, 9, 1, 2, 3, 8, 7, 6
INFO, INFO_ALL = bytes([DUMP, 0, 0, 0x40, 26, 0]), bytes([DUMP, 0, 0, 0x40, 74, 0])


class Model:
    """What the tag draws from its (here fixed) noise source."""

    def __init__(self):
        self.pool, self.n = bytes(16), 0

    def draw(self) -> bytes:
        self.n += 1
        noise = bytes((i * 7 + self.n) & 255 for i in range(32))
        self.pool = tc.digest(0x14, self.pool + noise)
        return tc.digest(0x15, self.pool)


def seal(key, nonce, ctr, inner):
    head = ctr.to_bytes(2, "little")
    return bytes([SEAL]) + head + inner + tc.tag_mac(key, 1, nonce + head + bytes([len(inner)]) + inner)


def main() -> int:
    sdcc = shutil.which("sdcc") or r"C:\Program Files\SDCC\bin\sdcc.exe"
    if not Path(sdcc).exists():
        print("skipped, SDCC is not installed")
        return 0
    s51 = shutil.which("s51") or str(Path(sdcc).with_name("s51.exe"))

    model, script, expect = Model(), [], []

    def say(what, msg, run=0, state=None, reply=None):
        """A message; what tk_rx() must return, the state after it, and the reply."""
        script.append(bytes(msg))
        expect.append((what, run, state, reply))

    def info(state, key=None, tail=b""):
        nonce = model.draw()[:8]
        proof = tc.tag_mac(key, 4, nonce + bytes([state])) if key else bytes(8)
        return nonce, bytes([1, state]) + nonce + proof + bytes(8) + tail

    # an open tag, as before
    say("open: a factory reset is let through", [WIPE], 1, 0)
    say("open: a picture's END is let through", [IMG_END], 1, 0)
    _, want = info(0)
    say("open: the key state", INFO, 0, 0, want)

    # the binding
    house = bytes(range(40, 72))
    pks, ns = tc.x25519(house), bytes(range(200, 216))
    say("START", bytes([BIND, 1, 1]) + tc.digest(tc.H_COMMIT, pks + ns), 0, 1)
    secret = model.draw() + model.draw()
    pkt = tc.x25519(secret)
    _, want = info(1, None, pkt + bytes(16))
    say("the public key", INFO_ALL, 0, 1, want)
    say("a sealed command before there is a key", seal(bytes(16), bytes(8), 1, bytes([WIPE])), 0, 1)
    say("PART 0", bytes([BIND, 2, 0]) + pks[:16], 0, 1)
    say("PART 1", bytes([BIND, 2, 1]) + pks[16:], 0, 1)
    say("PART 2", bytes([BIND, 2, 2]) + ns, 0, 2)
    key = tc.digest(tc.H_KEY, tc.x25519(house, pkt) + pkt + pks + ns)
    nonce, want = info(2, key)
    say("the tag has the same key", INFO, 0, 2, want)
    say("waiting: a sealed reset is refused", seal(key, nonce, 1, bytes([WIPE])), 0, 2)
    say("COMMIT with a wrong key", seal(bytes(16), nonce, 2, bytes([BIND, 3])), 0, 2)
    say("COMMIT", seal(key, nonce, 2, bytes([BIND, 3])), 0, 3)

    # locked
    for name, msg in (("reset", [WIPE]), ("new id", [SET_ID, 1, 2]), ("picture's END", [IMG_END]),
                      ("firmware's END", [FW_END]), ("flash read", [DUMP, 0, 0xE0, 0, 26, 0]),
                      ("NFC read", [DUMP, 0, 0, 0x80, 26, 0]), ("interval", [13, 60, 0]),
                      ("NFC write", [14, 16, 0, 1, 2, 3, 4]), ("power mode", [15, 1]),
                      ("radio", [16, 1]), ("multicast", [17] + [1] * 9)):
        say(f"locked: a plain {name} is refused", msg, 0, 3)
    say("locked: a new binding is refused", bytes([BIND, 1, 0]) + bytes(16), 0, 3)
    say("locked: CANCEL does nothing", [BIND, 0], 0, 3)
    say("locked: a plain COMMIT / FREE does nothing", [BIND, 4], 0, 3)
    nonce, want = info(3, key, pkt + ns)
    say("locked: the key state", INFO_ALL, 0, 3, want)
    good = seal(key, nonce, 5, bytes([SET_ID, 0x34, 0x12]))
    say("a sealed new id", good, 1, 3)
    say("... the same again", good, 0, 3)
    say("... an older counter", seal(key, nonce, 4, bytes([WIPE])), 0, 3)
    say("... one bit changed", bytes([*seal(key, nonce, 6, bytes([SET_ID, 0x34, 0x12]))[:4], 0x35,
                                      *seal(key, nonce, 6, bytes([SET_ID, 0x34, 0x12]))[5:]]), 0, 3)
    pic = [bytes([IMG_CHUNK, 0, 0, 0]) + bytes(range(20)), bytes([IMG_CHUNK, 0, 20, 0]) + bytes(33)]
    end = tc.tag_mac(key, 2, b"".join(bytes([len(m)]) + m for m in pic))
    say("a picture: BEGIN", [IMG_BEGIN], 1, 3)
    say("... chunk", pic[0], 1, 3)
    say("... chunk", pic[1], 1, 3)
    say("... END", seal(key, nonce, 7, bytes([IMG_END]) + end), 1 + 2, 3)
    say("a picture: BEGIN", [IMG_BEGIN], 1, 3)
    say("... chunk", pic[0], 1, 3)
    say("... a chunk from somebody else", pic[1][:-1] + b"\x01", 1, 3)
    say("... END is refused", seal(key, nonce, 8, bytes([IMG_END]) + end), 1, 3)
    say("... a sealed END without the MAC is refused", seal(key, nonce, 9, bytes([IMG_END])), 1, 3)
    part = bytes([IMG_BEGIN, 1, 0x34, 0x12])            # a partial refresh: BEGIN counts too
    end = tc.tag_mac(key, 2, b"".join(bytes([len(m)]) + m for m in [part, *pic]))
    for at, begin, ran, what in ((10, part, 3, "a partial picture"), (11, bytes([IMG_BEGIN]), 1, "... made a full one"),
                                 (12, bytes([IMG_BEGIN, 1, 0x35, 0x12]), 1, "... with another checksum")):
        say(f"{what}: BEGIN", begin, 1, 3)
        for m in pic:
            say("... chunk", m, 1, 3)
        say("... END" + (" is refused" if ran == 1 else ""), seal(key, nonce, at, bytes([IMG_END]) + end), ran, 3)
    fresh, want = info(3, key)
    say("a new nonce", INFO, 0, 3, want)
    say("... ends the old one", seal(key, nonce, 20, bytes([WIPE])), 0, 3)
    say("restart", b"", 0, 3)
    model.pool = bytes(16)
    say("... forgets the nonce", seal(key, fresh, 1, bytes([WIPE])), 0, 3)
    nonce, want = info(3, key, pkt + ns)
    say("... but not the key", INFO_ALL, 0, 3, want)
    say("FREE", seal(key, nonce, 1, bytes([BIND, 4])), 0, 0)
    say("open again", [WIPE], 1, 0)

    blob = b"".join(bytes([len(m)]) + m for m in script)
    c = ('#include "tagkey.h"\n#include "shelflink.h"\n#include "shelfmsg.h"\n'
         "static const uint8_t __code script[] = {" + ",".join(map(str, blob)) + "};\n"
         f"#define STEPS {len(script)}\n") + r"""
uint8_t __xdata __at(0x3000) out[8192];     /* per step 80 bytes: result, state, n, reply */
uint8_t __xdata __at(0x5100) flash[2][TK_SLOT_BYTES];
static uint8_t __xdata msg[140];
static uint8_t __xdata noise_n, w, result, got, j;
static uint16_t __xdata at, o, i;
static uint8_t __xdata * __xdata row;
uint8_t sl_busy(void) { return 0; }
uint8_t sl_send(uint16_t dst, uint8_t type, const uint8_t __xdata *p, uint8_t len) {
    uint8_t k; dst; type;
    for (k = 5; k < len; k++) row[3 + p[1] + k - 5] = p[k];
    got += p[4];
    return SL_OK;
}
uint8_t tk_flash_alive(void) { return 1; }
void tk_slot_read(uint8_t which) { uint8_t k; for (k = 0; k < TK_SLOT_BYTES; k++) tk_slot[k] = flash[which][k]; }
uint8_t tk_slot_write(uint8_t which) { uint8_t k; for (k = 0; k < TK_SLOT_BYTES; k++) flash[which][k] = tk_slot[k]; return 1; }
uint8_t tk_slot_erase(uint8_t which) { uint8_t k; for (k = 0; k < TK_SLOT_BYTES; k++) flash[which][k] = 0xFF; return 1; }
uint8_t tk_noise(uint8_t best) { uint8_t k; best; noise_n++; for (k = 0; k < 32; k++) tk_noise_buf[k] = k * 7 + noise_n; return 1; }
uint8_t tk_quiet(void) { return 1; }
void tk_hurry(void) {}
void tk_show_code(void) { for (w = 0; w < 4; w++) out[8000 + w] = tk_code[w]; out[8004] = 1; }
void tk_log(const char *t) { t; }
void main(void) {
    tk_forget();
    tk_boot();
    noise_n = 0; at = 0; o = 0;
    for (j = 0; j < STEPS; j++) {
        row = out + o;
        tk_len = script[at++];
        for (i = 0; i < tk_len; i++) msg[i] = script[at++];
        got = 0;
        if (tk_len == 0) {
            tk_boot();
            result = 0;
        } else {
            tk_m = msg;
            result = tk_rx();
            if (result && tk_m[0] == SM_OP_IMG_BEGIN) { tk_img_start(); if (tk_len > 1) tk_img_add(); }
            if (result && tk_m[0] == SM_OP_IMG_CHUNK) tk_img_add();
            if (result && tk_m[0] == SM_OP_IMG_END && tk_locked() && tk_img_ok()) result = 3;
        }
        while (tk_busy()) { tk_step(); tk_done(SL_OK); }
        row[0] = result; row[1] = tk_state; row[2] = got;
        o += 80;
    }
    out[8191] = 0xA5;
    for (;;) ;
}
"""
    src = ROOT / "ShelfKit-Firmware" / "common"
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "main.c").write_text(c)
        (tmp / "libmftypes.h").write_text("#include <stdint.h>\n")
        (tmp / "libmfwtimer.h").write_text("")
        opts = ["-mmcs51", "--model-small", "--std-sdcc99", "--opt-code-size", "-I", str(tmp),
                "-I", str(src / "shelfkey" / "inc"), "-I", str(src / "shelflink" / "inc")]
        names = [tmp / "main.c"] + [src / "shelfkey" / f for f in ("sk_aes.c", "sk_x25519.c", "tagkey.c")]
        for f in names:
            r = subprocess.run([sdcc, *opts, "-c", str(f), "-o", str(tmp / (f.stem + ".rel"))],
                               capture_output=True, text=True)
            if r.returncode or "warning" in r.stderr:
                print(r.stderr)
            if r.returncode:
                return 1
        area = re.findall(r"^A (CSEG|CONST|XSEG|DSEG|OSEG) size (\w+)", (tmp / "tagkey.rel").read_text(), re.M)
        print("  tagkey.c: " + ", ".join(f"{a} {int(n, 16)}" for a, n in area))
        r = subprocess.run([sdcc, "-mmcs51", "--model-small", *(f.stem + ".rel" for f in names),
                            "-o", "t.ihx"], cwd=tmp, capture_output=True, text=True)
        if r.returncode:
            print(r.stdout + r.stderr)
            return 1
        r = subprocess.run([s51, "-t", "8052", "-X", "20M", "t.ihx"], cwd=tmp, capture_output=True, text=True,
                           input="break xram w 0x4fff\nrun\nstep\nstate\ndump xram 0x3000 0x4fff\nquit\n")
    mem = bytearray(8192)
    for line in r.stdout.splitlines():
        got = re.search(r"0x([34][0-9a-f]{3})((?: [0-9a-f]{2}){1,16})", line)
        if got:
            for i, v in enumerate(got[2].split()):
                mem[int(got[1], 16) - 0x3000 + i] = int(v, 16)
    failed = 0
    if mem[8191] != 0xA5:
        print("the simulator did not finish\n" + r.stdout[-1500:])
        return 1
    for n, (what, run, state, reply) in enumerate(expect):
        row = mem[n * 80:n * 80 + 80]
        ok = row[0] == run and row[1] == state and bytes(row[3:3 + row[2]]) == (reply or b"")
        failed += not ok
        print(("  ok    " if ok else "  FAIL  ") + what)
        if not ok:
            print(f"        got result {row[0]} state {row[1]} reply {bytes(row[3:3 + row[2]]).hex()}\n"
                  f"        want       {run}       {state}       {(reply or b'').hex()}")
    code = [b % 10 for b in tc.digest(tc.H_CODE, pkt + pks + ns)[:4]]
    ok = list(mem[8000:8005]) == code + [1]
    failed += not ok
    print(("  ok    " if ok else "  FAIL  ") + f"both show the same code {code}")
    print("all passed" if not failed else f"{failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
