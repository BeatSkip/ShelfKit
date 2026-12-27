# Greys on Europa: the plan

**Status: step 1 is done and the panel can do it: three clearly separate greys on AC09 ([results](#results-of-step-1)).
Steps 2 to 5 are not built, and no released firmware has greys.** The partial refresh tests
([partial-refresh.md](../partial-refresh.md)) showed that a shorter push leaves a pixel between white and
black. This is how to turn that into greys that look the same every time.

**Goal:** white, three greys, black and red on the 2.6" panel. Pictures without grey stay exactly as they are.

## How it works

The panel's controller has four waveform tables. Two bits per pixel, one from each picture plane, pick the table.
In a normal refresh they mean black, white and red. With our own tables loaded they can mean anything, so a grey
picture takes two passes:

| Pass | What | Waveform |
|---|---|---|
| 1 | White, black and red; the pixels that become grey are left white | The panel's own, as today: about 15 s, corrected for temperature |
| 2 | Three greys at once: *leave alone*, *light*, *middle*, *dark* | Ours: a push to black of three lengths, and nothing for the rest |

Black and red never depend on our waveform, so they stay as good as they are now.

The same idea is proven on black/white panels with this controller family:
[antirez's driver](https://github.com/antirez/uc8151_micropython) shows 4 to 32 greys, three per pass, with
the fourth table for the pixels to leave alone. **We found nobody who did it on a black/white/red panel**, which is
why step 1 is an experiment with a point where we stop.

## Compression and ordinary pictures

- **ECO still works, encoder and decoder unchanged.** It packs one plane at a time and does not care what a plane means.
  Grey adds two planes. Measured with the real encoder:

  | Picture | Dithered today, black plane | Black + two grey planes |
  |---|---|---|
  | Label with grey shapes | 2,065 B | 272 + 479 + 454 = 1,205 B |
  | Four photos | 7.9 to 10.1 KB, so sent raw (5,624 B) | 4.3 to 9.0 KB in total |

  A plane over the tag's 2,560 B buffer goes raw, as now. The code for the three greys should be chosen so that
  neighbouring greys differ in one plane: fewer edges, smaller planes.
- **A picture without grey is not affected:** same messages, same full refresh, same 2 s partial refresh.
- **A partial refresh after a grey picture is refused on both sides.** The server forgets what the glass shows, and the tag
  drops its checksums, so even an older server gets `img=5` and sends the whole picture.

## Risks, the largest first

| Risk | What we do about it |
|---|---|
| **Temperature.** The ink moves slower in the cold, so the same push gives a lighter grey | A table of push lengths per temperature. The tag already reports its chip temperature with each poll |
| **Red tint.** Long pushes to black pulled red along in our tests | Keep pushes short, use a low voltage, and set the darkest grey below the point where red appears |
| **Tags differ** | Measure on three tags. If needed, one correction number per tag, in its identity record |
| **Wear.** antirez warns that pushing pixels one way only, again and again, can leave a lasting image | Try a balanced push first: as long to white (the pixel already is) as to black, so the sum is zero |
| **Half a picture** when the radio link drops between the passes | Store all four planes in the external flash and check them before drawing anything |
| **Uneven areas and ghosts** of the previous picture | Pass 1 is always a full refresh. Prefer patterns for large areas if flat grey looks blotchy |

## Steps

### 1. Can this panel do it? One test tag, no release

- A test build (`--no-record`) that takes the waveform from the message, so many can be tried without flashing again.
- A chart of 24 patches with rising push lengths, next to today's dot patterns, with white, black and red.
- Try plain and balanced pushes, and two voltages. Photograph each beside a printed grey card in the same light, and read
  the lightness (L\*, 0 to 100) from the photos.
- **Go on if** three greys are at least 10 L\* apart, none looks red, and five repeats stay within 4 L\*.
- **Otherwise** try two greys, or one. If one grey is not better than dots, stop here and write down why.

#### Results of step 1

2026-12-27, tag AC09 (Europa), room temperature, firmware 1.3.0-95 built with `SHELF_GREY_TEST`, 11 V pushes. L\* is read from
hand-held phone photos in warm, uneven light, with the panel's own white and black as the references.

| Push to black, after a short push to white | L\* in chart 1 | L\* in chart 2, three patches |
|---|---|---|
| 16 frames, light | 77 to 81 | 75, 88, 79 |
| 32 frames, middle | 58 to 64 | 57, 51, 59 |
| 44 frames, dark | 35 to 37 | 43, 38, 35 |
| The panel's own black | 14 | |

- **Three greys, at least 10 apart: yes**, in every patch. In between works too: 20, 28 and 38 frames gave 66, 57 and 47.
- **Not red: yes**, but only with the push to white (13 to 18 frames) first. Without it, pushes over about 25 frames turn purple.
  That push also makes the wave more balanced. 7 V was worse: redder, and sooner.
- **Repeats within 4 L\*: not shown.** They differ by up to 13, and a hand-held photo can't tell the panel from the light. This needs
  the grey card and even light of the plan, or a scanner.
- **Shades of red: no.** The red voltage alone, 40 to 600 frames, left the pixels white. Followed by 6 to 24 frames of black it gave
  only a slight purple. Perhaps the controller does not drive red in the black/white mode used here; its three-colour mode with
  our own waveform has not been tried. Solid red beside greys works, and pink can be drawn as red dots.

The test: `POST /api/tags/<id>/greytest`. Only a test build understands it; other firmware draws the planes as an ordinary
picture. The code is under `#ifdef SHELF_GREY_TEST` in
`ShelfKit-Firmware/jupiter/europa/src/`.

### 2. The same grey everywhere

- Three tags at about 5, 12, 20, 28 and 35 °C (fridge, cool room, room, warm spot). Fit the push length per grey.
- Then 50 pictures in a row on one tag, and one grey picture left for a week, followed by a full white refresh. Look for ghosts.
- **Go on if** every tag stays within 5 L\* of the target from 5 to 35 °C. Outside that range the server sends dots.
- Measure one grey picture with Hubble. A full refresh is about 118 mAs; the second pass should add a small part of that.

### 3. Firmware

- A new kind of BEGIN beside `SM_IMG_PARTIAL`, with two more planes, a checksum over each plane, and the temperature step.
- Planes go to the external flash as they arrive, still compressed. At END: check all, pass 1, pass 2. The radio sleeps meanwhile.
- First confirm the flash size on the tags in use, and that this area can't overlap a waiting firmware update.
- About 4 KB of program space is left within what an update can carry. If this needs more than 2 KB, look again before going on.
- The tag says it can do this in its full report. Locked tags need nothing new: the seal on END already covers BEGIN and the planes.
- `Documentation/fleet/europa.md` and the `axsem-expert` skill get the waveform and the numbers.

### 4. Server

- `displays.py`: Europa gets `greys: 3`, used only for a tag that reports it can.
- InkLayout: `color="gray"`, `lightgray` and `darkgray`. On a panel without greys they become the dot patterns there are now,
  with the usual stand-in message, so one layout works everywhere.
- Photos: dither between the five levels instead of two. Text stays pure black, red or white, so it stays sharp.
- Preview, virtual tag and the demo's simulated tags show the greys as measured, not as ideal ones.
- A switch in Settings, like the one for partial refresh.

### 5. Prove it, then release

- One unlocked and one locked tag for a week with daily pictures, then all Europas over the air.
- Tests: the planes for each grey, a lost link at every stage, partial after grey, an old tag with a new server and the other way round.

## Not in this plan

- **More than three greys.** Each extra three cost another pass; with dithering, three already give smooth photos.
- **Callisto and Ganymede.** Other controllers; they need their own step 1.

## Needed from the owner

One tag for step 1 that may show odd pictures for a while (AC09 did the partial refresh tests), and photos of it in even light.
