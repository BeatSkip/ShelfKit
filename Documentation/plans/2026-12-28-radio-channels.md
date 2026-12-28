# Radio channels: a meeting channel and a work channel

**Status: the server and the page are built (2026-12-28), tested with stand-in hubs only; no tag has moved yet.** How to use it:
[radio-profiles.md](../radio-profiles.md#the-work-channel). For tags and hubs on 868/915 MHz (Europa, Callisto, Galileo). Ganymede's 2.4 GHz link is not
part of it. The channels are the ones in [radio-profiles.md](../radio-profiles.md).

## The idea

| | Channel | For | Why this one |
|---|---|---|---|
| **Meeting** | 0: 868.3 MHz, 15 dBm, 1 % | New tags, locking, old firmware, tags that lost their hub | Every tag ever made starts here, and falls back to it |
| **Work** | 1: 869.525 MHz, 15 dBm, 10 % | Locked tags: check-ins, pictures, updates | The same range, ten times the airtime |
| **Near** (optional, by hand) | 2: 869.85 MHz, 6 dBm, no limit | Tags close to a hub that change a lot | Never runs out of airtime, but reaches less far |

In the US the same numbers mean 915, 916 and 917 MHz.

**A tag moves to the work channel when it is locked**, and only then. A lock says whose tag it is, so another ShelfKit's tags stay where they are.

## Why 869.85 MHz should not be the default

- **Range.** 6 dBm instead of 15 is 9 dB less, both ways. On 2026-12-28, 18 of the 25 tags the Pi heard came in at -89 dBm or
  weaker. They would drop to -98 or lower.
- **Old tags.** A new default strands every tag that already has firmware: it starts on 868.3 MHz and falls back to it.
- **It isn't needed for meeting.** The limit counts per sender. Answering 37 tags every 5 minutes costs a hub about 2.3 s of its 36 s per hour.

What does run into the limit is sending. At an estimated 0.8 s for a 4 KB picture and 11.3 s for a 56 KB firmware update (without repeats):

| In one hour | Meeting (36 s) | Work (360 s) |
|---|---|---|
| Pictures | about 45 | about 450 |
| Firmware updates, one by one | 3 | 31 |

## The rules

1. **Lock, then move.** After a lock succeeds the server queues the channel change. It is a sealed command, so nobody else can move the tag.
2. **Never without a hub there.** The server only moves a tag if one of its hubs is open on the work channel, and not if the tag is heard
   at less than -97 dBm (by that hub if it ever heard the tag, else by the hub it has now).
3. **Finding it back is built in.** A tag that misses its hub 6 times goes to the meeting channel by itself, and back again after 6 more.
   A tag that turns up there twice in a day is left on it, with a note: its work channel doesn't work where it hangs.
4. **Giving a tag away.** Unlock removes the key and then moves the tag to the meeting channel, so the next owner can find it. In this
   order it also works with one hub, which isn't on the meeting channel.
5. **Two ShelfKits next to each other.** Each picks its own work channel: 1 by default, 5 or 6 for a second one (1 % airtime each).

**Signal.** The power is the same on 0 and 1, so range should be too. 869.525 MHz is shared with LoRaWAN gateways and Meshtastic,
which may send much louder. So the page shows the repeats per channel, and never more than three tags at a time are there without having checked in three times.

## How many hubs

A hub listens to one channel at a time.

| Hubs | Meeting | Work |
|---|---|---|
| **Two** (recommended) | hub A | hub B |
| **One** | "Look for new tags" switches it there for 10 minutes | the rest of the time |

With one hub, a tag that checks in every 5 minutes misses two check-ins during such a visit; it only starts looking elsewhere after 6. Tags with old
firmware need the meeting channel all the time, so one hub stays on it as long as there are any.

## What it took

| Part | Work |
|---|---|
| Firmware | nothing: channels, sealed change and fallback exist from 1.2.0-92 |
| Server | the rules above, a "Work channel" setting (off for existing systems), the 10-minute visit, repeats per channel |
| Page | the setting, the channel on a tag's card, "Look for new tags" |
| Later, optional | firmware: a tag that is unlocked goes to the meeting channel by itself |

## For the system at home

The PC has two Galileos: one on channel 0 and one on channel 1. The Pi has one, on channel 0. Moving the PC's channel 1 hub to the Pi
over USB gives the Pi both channels.
