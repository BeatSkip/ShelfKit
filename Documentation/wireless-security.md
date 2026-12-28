# Wireless security: whose tag is it?

Two ShelfKit systems in range of each other should not disturb each other, and nobody should be able to take over or change
your tags by radio. Two things do that, and each works without the other:

| | Does | Needs |
|---|---|---|
| **Answer only my own tags** | A hub answers the tags on your shelf and nobody else's. New tags are offered, not grabbed | hub firmware 1.2.0-91 |
| **Lock** | A tag only does what your ShelfKit tells it, with a proof on every command | tag firmware 1.2.0-92 (Europa, Callisto, Ganymede) |

Older hubs and tags keep working as they did, in any mix. A locked tag also works through an older hub: hubs only pass messages on.

**What it does not do.** Pictures are not encrypted: somebody with the right radio can read one on its way to a tag. A tag's check-ins
(battery, tap) carry no proof either, so those can be faked. Jamming cannot be stopped. Somebody who opens a tag or connects a programmer is out of scope.

## For the owner

- **A new tag.** At its first check-in a card appears: **Link** (it is mine: on the shelf, and locked if its firmware can), **Not mine** (remembered)
  or **Later** (until you open the page in a new window). Tags you passed over stay listed under the shelf.
- **Two ShelfKits of your own.** Only one may answer a tag. Two hubs that answer it differently send it to sleep in the middle of the
  other's transfer. To move a tag: unlock it on the old server, hand it over there (`POST /api/tags/release {"id": "3F2A"}`; its history
  stays, `"released": false` takes it back), then link and lock it on the new one. A hub that you **disable** is told to answer nobody. That lasts until
  it loses power, so unplug a hub you no longer use.
- **Locking.** The tag and the server exchange keys, which takes a few check-ins. The tag then shows a **4-digit code**. If the card shows the same one, press
  *Yes, the same*. If not, something else answered: press *No*, and nothing is locked. The tag's picture comes back afterwards.
  Several tags can be locked at once: each has its own card and code. When locking stops (you cancel, the codes differ, or time runs out) the server tells the tag, so it goes back to its normal picture and check-ins. A lock that did not work keeps a card with the reason and **Try again**.
- **Tags you already have** are not locked by themselves: tag › Settings › **Lock to this ShelfKit**. **Unlock** is in the same place, for giving a tag away.
- **Write down the recovery code** (Settings › General). It is one code for all your tags, now and later. Without it, a lost database means
  flashing every locked tag by cable. Whoever has it can change your tags, so the page only shows it on the computer ShelfKit runs on.
- A new battery, a restart or a firmware update keep the lock. A factory reset from your own ShelfKit removes it.

`tooling/ota-send.py`, `set-id.py` and `flash-read.py` talk to a hub without the server, so they do nothing to a locked tag.

## How the lock works

The messages are described in [`shelfmsg.h`](../ShelfKit-Firmware/common/shelflink/inc/shelfmsg.h) (`SM_OP_BIND`, `SM_OP_SEAL`, `SM_DUMP_KEY`).

| Part | Where |
|---|---|
| The rules on the tag, the same source for every board | `ShelfKit-Firmware/common/shelfkey/` |
| Flash, noise, code on the panel per board | `jupiter/europa/src/keys.c`, `jupiter/ganymede/src/keys.c` |
| The server's side | `shelfkit/tagkeys.py`, `shelfkit/tagcrypto.py`; the page's `static/locks.js` |
| Which tags are ours | `shelfkit/own_tags.py`; hub command `O` |
| Tests, no hardware | `tests/tagcrypto_test.py`, `tagkey_sim_test.py` (the tag's code on a simulated 8051), `tagkeys_test.py`, `own_tags_test.py` |

**Key exchange.** X25519. The server has one secret (the *house key*), the tag makes a fresh one each time.

1. Server: a hash of its public key and a random number (the *commitment*).
2. Tag: its public key. Only then does the server show its own public key and number, which the tag checks against the hash. So somebody in between
   cannot try numbers until both codes match; they have one guess in 10,000, and you see it fail.
3. Both work out the key and the code. After your *Yes*, a sealed message makes the tag store it.

The tag keeps the key, its public key and the server's number, and hands out the last two to anybody. With the house key the server works any tag's key out again:
that is why one recovery code is enough.

**A sealed command.** The tag gives out a fresh random number, the server sends counter, command and an 8-byte AES-CMAC over all of it. A recording is worth nothing, because the number is new each time.

| | Proof |
|---|---|
| Id, wipe, interval, power mode, radio, NFC link, reading the flash, one-off settings | on the command |
| Picture | on its last frame, over everything received, checked **before** it is drawn |
| Firmware, by multicast too | the same, checked **before** it is installed |

Chunks go as before, so a transfer costs one question and answer more (about half a second) and no throughput.

**The key's place.** Two copies, each in its own 4 KB flash sector ([tag-identity.md](tag-identity.md)). Europa, Callisto: `0xE000`, `0xF000`. Ganymede: `0xFD000`, `0xFE000`.
A flash chip that does not answer, or a damaged copy, never counts as "no key": the tag then refuses commands instead of being open to everybody. The key sectors are never read out by the flash read-back.

**Random numbers.** Europa and Callisto use the AX8052's generator. It is clocked by the slow oscillator: at the normal 640 Hz a byte takes 1.1 s, so
`tk_noise()` switches that to 10.24 kHz (72 ms per byte for a key, 9 ms for a nonce; measured). Firmware 1.2.0-91 did not, and cannot be locked. Ganymede uses its radio's noise (RAIL).
