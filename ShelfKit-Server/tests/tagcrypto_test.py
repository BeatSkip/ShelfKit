"""The key arithmetic: the server's (tagcrypto.py) and the tag's (common/shelfkey).

    .venv\\Scripts\\python.exe ShelfKit-Server\\tests\\tagcrypto_test.py [--slow]

The tag's C code is compiled for the 8051 with SDCC and run in SDCC's simulator, against the
published test vectors. Without SDCC only the server's half is tested. --slow adds X25519 on the
simulated 8051, which takes minutes.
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

failed = 0


def check(what, ok, more=""):
    global failed
    failed += not ok
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  {more}" if more and not ok else ""))


H = bytes.fromhex
K = H("2b7e151628aed2a6abf7158809cf4f3c")
MSG = H("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51"
        "30c81c46a35ce411e5fbc1191a0a52eff69f2445df4f9b17ad2b417be66c3710")
CMACS = {0: "bb1d6929e95937287fa37d129b756746", 16: "070a16b46b4d4144f79bdd9dd04a287c",
         40: "dfa66747de9ae63030ca32611497c827", 64: "51f0bebf7e3b9d92fc49741779363cfe"}
XK = H("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4")
XU = H("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c")
XR = H("c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552")


def server_side():
    print("the server's copy")
    check("AES-128 (FIPS 197)", tc.AES128(bytes(range(16))).encrypt(
        H("00112233445566778899aabbccddeeff")) == H("69c4e0d86a7b0430d8cdb78070b4c55a"))
    for n, want in CMACS.items():
        check(f"CMAC of {n} bytes (RFC 4493)", tc.cmac(K, MSG[:n]) == H(want))
    check("X25519 (RFC 7748)", tc.x25519(XK, XU) == XR)
    check("X25519, one step from 9 (RFC 7748)", tc.x25519(tc.BASE, tc.BASE) == H(
        "422c8e7a6227d7bca1350b3e2bb7279f7897b87bb6854b783c60e80311ae3079"))
    b = H("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
    check("a public key (RFC 7748)", tc.x25519(b) == H(
        "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f"))
    a = XK
    check("X25519, both ends agree", tc.x25519(a, tc.x25519(b)) == tc.x25519(b, tc.x25519(a)))
    check("an all-zero point gives zero", tc.x25519(a, bytes(32)) == bytes(32))


def c_array(name, data):
    return f"static const uint8_t __code {name}[] = {{{','.join(map(str, data))}}};\n"


def tag_side(slow):
    sdcc = shutil.which("sdcc") or r"C:\Program Files\SDCC\bin\sdcc.exe"
    if not Path(sdcc).exists():
        print("the tag's copy: skipped, SDCC is not installed")
        return
    s51 = shutil.which("s51") or str(Path(sdcc).with_name("s51.exe"))
    print("the tag's copy, in the 8051 simulator")
    src = ROOT / "ShelfKit-Firmware" / "common" / "shelfkey"
    lens = sorted(CMACS) + [15, 17, 33]
    main = '#include "shelfkey.h"\n__sfr __at(0x87) PCON;\n'
    main += c_array("k", K) + c_array("msg", MSG) + c_array("xk", XK) + c_array("xu", XU)
    main += c_array("lens", lens)
    main += """
uint8_t __xdata __at(0x2000) out[512];
uint8_t __xdata buf[64];
struct sk_mac __xdata m;
static uint8_t __xdata j;
static void copy(uint8_t at) { uint8_t i; for (i = 0; i < 16; i++) out[at * 16 + i] = sk_st[i]; }
void main(void) {
    uint8_t i;
    for (i = 0; i < 16; i++) { sk_rk[i] = i; sk_st[i] = i * 0x11; sk_key[i] = k[i]; }
    sk_aes(); copy(0);
    for (i = 0; i < 64; i++) buf[i] = msg[i];
    sk_m = &m;
    for (j = 0; j < sizeof(lens); j++) {
        sk_mac_start(7); sk_p = buf; sk_n = lens[j]; sk_mac_add(); sk_mac_end(); copy(1 + j);
        sk_hash_start(9); sk_p = buf; sk_n = lens[j]; sk_hash_add(); sk_hash_end();
        for (i = 0; i < 16; i++) sk_st[i] = sk_h[i];
        copy(8 + j);
    }
#ifdef SLOW
    for (i = 0; i < 32; i++) { sk_x.scalar[i] = xk[i]; sk_x.point[i] = xu[i]; }
    sk_x25519();
    for (i = 0; i < 32; i++) out[256 + i] = sk_x.out[i];
#endif
    out[511] = 0xA5;
    for (;;) ;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "main.c").write_text(main)
        (tmp / "libmftypes.h").write_text("#include <stdint.h>\n")
        opts = ["-mmcs51", "--model-small", "--std-sdcc99", "--opt-code-size", "-I", str(tmp),
                "-I", str(src / "inc")]
        if slow:
            opts.append("-DSLOW")
        for f in (tmp / "main.c", src / "sk_aes.c", src / "sk_x25519.c"):
            r = subprocess.run([sdcc, *opts, "-c", str(f), "-o", str(tmp / (f.stem + ".rel"))],
                               capture_output=True, text=True)
            if r.returncode:
                check(f"{f.name} compiles", False, r.stderr)
                return
        r = subprocess.run([sdcc, "-mmcs51", "--model-small", "--xram-size", "8192", "main.rel",
                            "sk_aes.rel", "sk_x25519.rel", "-o", "t.ihx"],
                           cwd=tmp, capture_output=True, text=True)
        check("links", r.returncode == 0, r.stdout + r.stderr)
        for f in ("sk_aes", "sk_x25519"):
            area = re.findall(r"^A (CSEG|CONST|XSEG|DSEG) size (\w+)", (tmp / f"{f}.rel").read_text(), re.M)
            print(f"        {f}: " + ", ".join(f"{a} {int(n, 16)}" for a, n in area))
        # stop where the last loop is: the only `sjmp .` in main
        steps = "break xram w 0x21ff\nrun\nstep\nstate\ndump xram 0x2000 0x21ff\nquit\n"
        r = subprocess.run([s51, "-t", "8052", "-X", "20M", "t.ihx"], input=steps, cwd=tmp,
                           capture_output=True, text=True, timeout=3000)
        mem = {}
        for line in r.stdout.splitlines():
            got = re.search(r"0x(2[01][0-9a-f]{2})((?: [0-9a-f]{2}){1,16})", line)
            if got:
                for i, v in enumerate(got[2].split()):
                    mem[int(got[1], 16) - 0x2000 + i] = int(v, 16)
        out = bytes(mem.get(i, 0) for i in range(512))
        if not any(out):
            check("the simulator ran", False, r.stdout[-1500:] + r.stderr[-500:])
            return
        check("AES-128", out[:16] == H("69c4e0d86a7b0430d8cdb78070b4c55a"), out[:16].hex())
        for j, n in enumerate(lens):
            got = out[16 * (1 + j):][:16]
            check(f"CMAC of {n} bytes", got == tc.cmac(K, b"\x07" + MSG[:n]), got.hex())
            got = out[16 * (8 + j):][:16]
            check(f"hash of {n} bytes", got == tc.digest(9, MSG[:n]), got.hex())
        if slow:
            check("X25519 (RFC 7748)", out[256:288] == XR, out[256:288].hex())
        print("        " + " ".join(re.findall(r"Total time.*", r.stdout)[:1]))


server_side()
tag_side("--slow" in sys.argv)
print("all passed" if not failed else f"{failed} failed")
sys.exit(1 if failed else 0)
