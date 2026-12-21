# Notes: the Europa board whose 32 kHz crystal does not start (2026-12-21)

One bench board, meant to become a second Galileo hub. **Decision: the shared firmware stays clean.** The workaround is
not in the source tree; it is kept as [hub-no-crystal.patch](hub-no-crystal.patch) in case it is ever needed.

## Where it stands

- The board holds a one-off Galileo build that does not need the crystal. It was flashed and verified, and ran
  standalone with its radio listening. Its serial port was never tested.
- It has the same hub address and radio channel as the Galileo on COM3. Do not leave both on for long.
- The images are in `Release/hub-no-crystal/` (not in git). **Only for this board, never for the fleet.**
- A standard Europa, Galileo or bootloader image hangs on this board, in the bootloader.

## Two separate faults

**1. Crossed wires on the bench (not the board).** The adapter's GP2 goes to `DBG_EN` and GP3 to `RESET_N`; it should be
the other way round. Each time the debugger let go, the board was held in reset. Fix the wiring first.

**2. The 32 kHz crystal (LPXOSC, PA3/PA4) does not start.** This is not caused by the crossed wires:

| Test | Result |
|---|---|
| LPXOSC forced on, five drive settings, 1.5 to 5 s each | runs = 1, ready = 0, counter stays at 0 |
| Same counter on the internal LPOSC and FRC | counts normally, so the test works |
| `ANALOGA`, `MISCCTRL` | correct (`0x3F`, `0x00`) |
| Standard Galileo, reset released, 50 s | stuck at PC `0xEDF9`, the bootloader's calibration wait |
| Standard Europa, debug off, 45 s | no app memory written, never seen by the hub |
| No-crystal hub, same method, 12 s | 6,885 bytes written, so the method works |

PA3 and PA4 are not shorted to ground, supply or each other. When floating, PA3 drains in under 0.5 ms and PA4 in about
46 ms. That may point to leakage at PA3, but there is no good board to compare with.

## Also seen

- The factory calibration page (`0xFC00..0xFFFF`) reads all `FF`. The ADC and temperature trims are lost, so voltage and
  temperature readings on this board cannot be trusted. It is unknown when that happened.
- The board's own tag id was never read. Tag `5F6C` was last heard on 2026-12-20 at 23:13, the evening this work started.
  If this is that board, its crystal worked until then, which would make recent damage or a bad joint likely. Not checked.
- The bootloader has a timeout for a missing crystal, but it cannot work: it waits in Standby for an interrupt that only
  the crystal causes. Harmless on good boards. Not changed.
- A chip that went idle with `DBG_EN` low could not be halted afterwards (`target reply timeout`) until it was reset.
  Once the wires are right, `axsdb.py` may fail on a sleeping tag for this reason; it does not pulse `RESET_N` itself.
  The batch programmer plan handles this.

## Next steps

1. Uncross GP2 and GP3.
2. Look at the crystal and its joints at PA3/PA4. Reflow or replace it, and compare PA3 with a good board.
3. Flash the standard image: `axsdb.py --port COM16 flash --full Release/shelfkit-europa-full-latest.hex`. If the tag
   shows up on the hub, the board is fixed and the patch and `Release/hub-no-crystal/` can be deleted.
4. If it cannot be repaired, retire the board or use another one as the hub. Use the patch only if this board must be one.

## The patch

It calibrates the CPU clock from the radio's 26 MHz crystal (`SHELF_HUB_NO_LPXOSC=1`, with `BOOTLDR_CALFRCOSC=0` for the
bootloader). Measured result: 20.0 to 20.2 MHz. It is off by default, and with it off the Europa, Galileo and bootloader
code came out identical. Apply it with `git apply Documentation/plans/hub-no-crystal.patch`; the build command is in the patch's
`galileo.md` section.

## Still uncommitted, and worth keeping

`telescopes/axsdb/src/transport.c`: the adapter no longer pulls PB3 (the boot pin) low while disconnected. It is on the
adapter as 1.1.1-81, with its `version.json` and `build-log.md` entries. This is a general fix, unrelated to this board.
