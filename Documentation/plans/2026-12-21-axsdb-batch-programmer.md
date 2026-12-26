# AXSDB Batch Programmer Implementation Plan

> **Replaced on 2026-12-23 by bulk mode**, which finds boards by itself instead of waiting for the BOOT
> button. See [Bulk flashing](../../ShelfKit-Firmware/telescopes/axsdb/README.md#bulk-flashing).
> This plan was not carried out.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Load an AX8052 image into the RP2350's RAM once, then flash board after board with the BOOT button and read the result from the LED.

**Architecture:** The PC sends a complete 64,512-byte image over the existing binary USB protocol. On a button press the RP2350 runs connect, erase, program, verify and start by itself, using the existing `transport_*` functions. A repeating timer draws the LED patterns, so they keep moving while a flash is running.

**Tech Stack:** C11, Pico SDK 2.x (RP2350), TinyUSB; Python 3 host tool with `unittest`.

**Spec:** the Design section below. Status: design agreed 2026-12-21, replaced by bulk mode, see the top.

## Design

- **Load:** `axsdb.py --port COM16 batch load <full.hex>`, `batch status`, `batch clear`.
- **RAM only.** The image is gone after a power loss or adapter reset; load it again. (Storing it in the RP2350's flash was considered and dropped by the owner.)
- **One press** = connect, erase, program, read back everything, check that the calibration page is unchanged, reset and start the board.
- **"Pass" means the flash contents are right.** It does not prove that the app runs: a board with a dead crystal passes.
- A press is ignored while no image is loaded or while the PC has a debug session open.
- The result stays on the LED until the next press. Pass and fail counts are kept until `batch load` or `batch clear`.

| State | Onboard LED | GP6 green / GP7 red |
|---|---|---|
| No image | off | off / off |
| Ready | 50 ms on every 2 s | off / off |
| Busy | 50 ms on, 50 ms off | on / on |
| Pass | solid | on / off |
| No contact (could not connect, unlock or halt) | 2 blinks, pause | off / on |
| Write failed (erase or program) | 3 blinks, pause | off / on |
| Verify failed (readback or calibration page) | 4 blinks, pause | off / on |

Blinks are 150 ms on, 250 ms off; the pause adds 1200 ms.

## Global Constraints

- Image size is exactly `0xFC00` (64,512) bytes. The calibration page `0xFC00..0xFFFF` is never erased or written.
- Only full images: data at `0x0000`, data at or above `0xD800` (bootloader), and a jump vector at `0xD7FE` that is not `FFFF`.
- Debug key is eight `FF` bytes. No bulk erase and no key bypass.
- Existing protocol opcodes, ASCII commands and `V` reply stay as they are.
- Repository rules: test builds use `--no-record --out <folder>`; never restore `version.json` or `build-log.md`; flash hardware only when the owner asks. **Commit only when the owner asks**, so the tasks have no commit steps.

## Review Focus

- The target is an already programmed tag that is asleep: it must still flash (Task 3, hardware step).
- The pins lift during a flash: a failure pattern, never "pass", and the next press works (Task 3).
- The button is held down: one flash only, no repeat until it is released (Task 3).
- A load is interrupted halfway: the adapter holds no image and ignores the button (Tasks 1 and 2).
- An older adapter without batch support: a clear "update the adapter firmware" error (Task 1).

## Before starting

- [ ] **Uncross GP2 and GP3 on the bench.** GP2 must go to `RESET_N` and GP3 to `DBG_EN`; they were swapped on 2026-12-21. With them crossed the board is held in reset after every flash. See [the board notes](2026-12-21-no-crystal-board-notes.md).
- [ ] The boards need their own supply. The adapter gives no power.

## Files

| File (`ShelfKit-Firmware/`) | Job |
|---|---|
| `tooling/axsdb_tool/protocol.py`, `serial_transport.py`, `image.py`, `cli.py` | opcodes, load/status/clear, full-image check, commands |
| `telescopes/axsdb/src/batch.c`, `include/batch.h` (new) | image buffer, flash sequence, counters |
| `telescopes/axsdb/src/batch_ui.c`, `include/batch_ui.h` (new) | BOOT button and LED patterns |
| `telescopes/axsdb/src/main.c`, `include/board_config.h`, `CMakeLists.txt` | opcodes, main loop, build list |

---

### Task 1: Host tool

**Files:** modify the four `axsdb_tool` files above; test in `tests/axsdb_image_test.py`, `tests/axsdb_serial_test.py`, `tests/axsdb_cli_test.py`.

**Interfaces, produced:**

| Opcode | Value | Payload | Reply |
|---|---|---|---|
| `BIN_OP_BATCH_CLEAR` | `0x30` | none | none |
| `BIN_OP_BATCH_DATA` | `0x31` | offset u16 LE + 1..1024 bytes | none |
| `BIN_OP_BATCH_COMMIT` | `0x32` | CRC-32 u32 LE (`zlib.crc32` of the whole image) | none |
| `BIN_OP_BATCH_STATUS` | `0x33` | none | `struct "<BBHHIH"` + error text |

Status fields: `state` (0 empty, 1 ready), `result` (0 none, 1 pass, 2 no contact, 3 write failed, 4 verify failed), `passed`, `failed`, `crc`, `duration_ms`, then the last error as UTF-8.

- `image.full_image(sparse: Mapping[int, int]) -> bytes` (gaps are `0xFF`; raises `ImageError`)
- `SerialTransport.batch_load(data: bytes) -> int` (returns the CRC), `batch_clear() -> None`, `batch_status() -> BatchStatus` (a `NamedTuple` with the fields above plus `error: str`)

- [ ] **Step 1: Write failing tests**
  - `test_full_image_fills_gaps`: result has length `0xFC00`, a gap byte is `0xFF`, and `[0xD7FE:0xD800] == b"\xE4\x01"` for a sample with that vector.
  - `test_full_image_rejects_partial`: missing data at 0, missing bootloader, an `FFFF` vector and any byte at `0xFC00` each raise `ImageError`.
  - `test_batch_load_frames`: writes are CLEAR, then 63 DATA frames with offsets `0, 0x400 … 0xF800` and 1024 bytes each, then COMMIT with `zlib.crc32(data)`.
  - `test_batch_load_stops_on_error`: an ERR reply to the third DATA frame raises `DebugError` and no COMMIT is written.
  - `test_batch_status_decodes`: payload `struct.pack("<BBHHIH", 1, 3, 12, 1, 0x1234, 2510) + b"boom"` gives those values and `error == "boom"`.
  - `test_batch_needs_new_firmware`: an ERR reply `unknown binary command` raises `DebugError` containing `update the adapter firmware`.
  - `test_cli_batch_does_not_touch_the_target`: `batch load`, `status` and `clear` exit 0 and create no client (`FakeClient.instances == []`). Extend `FakeTransport` with the three methods.
- [ ] **Step 2: Run the three test files.** Expected: the new tests fail, the old ones pass.
- [ ] **Step 3: Implement.** `batch` is a subcommand with its own `load <image>`, `status` and `clear`. Handle it in `main` before `AxdbgClient` is created. Output: `loaded <name>, crc <8 hex>, press BOOT to flash`; and `ready, crc <8 hex>, 12 passed, 1 failed, last: write failed (boom), 2510 ms` or `no image loaded`.
- [ ] **Step 4: Run every `tests/axsdb_*_test.py` and `ShelfKit-Server/tests/rp2350_test.py`.** Expected: all pass.

### Task 2: Image buffer in the firmware

**Files:** create `batch.h`, `batch.c`; modify `board_config.h` (`AXSDB_BIN_OP_BATCH_*` = `0x30..0x33`, `AXSDB_BATCH_IMAGE_SIZE 0xFC00u`), `main.c` (four cases in `handle_binary`), `CMakeLists.txt`.

**Interfaces:**
- Consumes: the opcode table from Task 1.
- Produces, in `batch.h`:

```c
typedef enum { BATCH_NONE, BATCH_PASS, BATCH_NO_CONTACT, BATCH_WRITE_FAILED, BATCH_VERIFY_FAILED } batch_result_t;
void batch_clear(void);                                              /* also zeroes result and counters */
const char *batch_data(uint16_t offset, const uint8_t *data, uint16_t length);
const char *batch_commit(uint32_t crc);
bool batch_ready(void);
size_t batch_status(uint8_t *out, size_t capacity);
```

- [ ] **Step 1: Implement.** Static 64,512-byte buffer. `batch_clear` fills it with `0xFF` and drops the ready flag. `batch_data` drops the ready flag and rejects a range past the end. `batch_commit` sets ready only when its CRC-32 (reflected, polynomial `0xEDB88320`, same as zlib) matches, otherwise returns `batch image CRC mismatch`.
- [ ] **Step 2: Build** with `build-all.py --targets axsdb --no-record --out <folder>`. Expected: no warnings; RAM grows by about 64 KB.
- [ ] **Step 3: Check on the adapter** (owner's go-ahead): `batch status` says `no image loaded`; `batch load Release/shelfkit-europa-full-latest.hex` succeeds; status then shows the same CRC. Stop a load halfway: status says `no image loaded`. The normal `info` command still works.

### Task 3: Button, flash sequence and LEDs

**Files:** modify `batch.c`, `batch.h`, `main.c`, `CMakeLists.txt`; create `batch_ui.h`, `batch_ui.c`.

**Interfaces, produced:**

```c
batch_result_t batch_run(void);            /* batch.h: flashes one board, updates counters */
void batch_ui_init(void);                  /* batch_ui.h: starts the 50 ms repeating timer */
void batch_ui_show(batch_ui_state_t state);/* UI_HOST, UI_EMPTY, UI_READY, UI_BUSY, UI_PASS, UI_NO_CONTACT, UI_WRITE_FAILED, UI_VERIFY_FAILED */
bool batch_ui_pressed(void);               /* true once per press */
```

- [ ] **Step 1: Implement `batch_run`** in this order. Any error ends the run with the result named for that stage, saves the error text, and calls `transport_disconnect()`.

| Stage | What | On error |
|---|---|---|
| Reset | mask `DBG_EN \| DATA_PULL \| PB3` (reset low) for 10 ms, then add `RST_N` | no contact |
| Connect | same bytes and order as `AxdbgClient.connect()` from its PB3 pulse on: idle 15000, sixteen `FF`, idle 128 high, 32-clock read that must be idle, status, `3A` + key, status bit `0x20` set | no contact |
| Halt | `56`, poll status bit `0x02` for 500 ms, then `F6` and poll again | no contact |
| Calibration | read `0xFC00..0xFFFF` and keep it | no contact |
| Erase, program | all 63 pages: `transport_flash_erase_page`, then `transport_flash_program` with 1024 bytes | write failed |
| Verify | read all 63 pages and the calibration page, compare | verify failed |
| Start | reset low with `DBG_EN` low (mask `PB3`) for 10 ms, then `transport_disconnect()` | write failed |

  The reset at the start matters: on 2026-12-21 a chip that had gone idle with `DBG_EN` low could not be halted afterwards (`target reply timeout`).

- [ ] **Step 2: Implement `batch_ui`.** Read BOOT the way the Pico SDK `bootsel_button` example does: a function in RAM, interrupts off, QSPI SS output disabled, read `SIO_GPIO_HI_IN_QSPI_CSN_BITS`, restore. Sample every 10 ms; a press is three equal samples after a release. The timer callback draws the Design table on `PICO_DEFAULT_LED_PIN`, GP6 and GP7. In `UI_HOST` it leaves GP6 and GP7 alone, because the host's `P` mask drives them.
- [ ] **Step 3: Connect it in `main.c`.** A PC session is active from a `P` mask with `DBG_EN` set until `D` or until USB CDC disconnects; show `UI_HOST` then and do not sample the button. Otherwise, on a press with `batch_ready()`, show busy, call `batch_run`, show the result. A new load shows ready again, a clear shows empty.
- [ ] **Step 4: Build** as in Task 2. Expected: no warnings.
- [ ] **Step 5: Check on hardware** (owner's go-ahead; use spare boards):

| Do | Expect |
|---|---|
| Load an image, press BOOT with nothing connected | 2 blinks, failed count 1 |
| Press on a good board | flicker about 3 s, solid; `axsdb.py verify --full` passes afterwards |
| Unplug the debug pins after a pass | the board boots by itself and shows up on the hub |
| Press on a tag that is already running and asleep | passes |
| Lift the pins halfway, then reconnect and press again | a failure pattern, then a pass |
| Hold BOOT for 10 s | one flash only |
| Press BOOT while `axsdb.py` or the server is using the adapter | nothing happens |
| Ten boards or ten repeats in a row | ten passes in `batch status` |
| Unplug USB, plug in, press BOOT | LED off, nothing happens |
| Hold BOOT while plugging in USB | still enters update mode |

### Task 4: Documentation

**Files:** modify `telescopes/axsdb/README.md` and `Documentation/fleet/axsdb.md`.

- [ ] **Step 1:** Add a "Batch programming" section to the README: the three commands, the LED table, RAM only, target power, and what "pass" does not prove. Add the four opcodes to the protocol table.
- [ ] **Step 2:** On the fleet page, add the onboard LED and BOOT button to the pin table, and update the status with the measured time per board and only the checks that were really done.
- [ ] **Step 3:** Run all host tests again. Make a recorded build only when the owner wants to release it.
