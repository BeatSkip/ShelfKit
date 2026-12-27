# Why e-paper panels lose contrast, and what to do about it

> **Done since** (2026-12-27): action 1, a full redraw after 7 days (Settings › Screen updates, `shelfkit/redraw.py`), and action 2,
> Callisto's real temperature (in the source, not in a released build and not tried on a panel). The rest is as described here.

Desk research and a code reading, 2026-12-27. **No tag was measured for this page.**

Where a statement comes from: a link or **[S]** = a source says it, **[C]** = read in our code,
**[I]** = our inference, not proven. Line numbers are those of 2026-12-27.

## Short answer

**No, it cannot definitely be prevented.** There are three kinds of loss:

| Kind | Can it be stopped? |
|---|---|
| The picture drifts to grey between refreshes | Not stopped, but a full refresh puts it back. Refresh often enough and nobody sees it |
| A weak refresh: wrong temperature, weak cell, wrong voltages | Largely preventable |
| Ageing of the ink, glue and seal by moisture, heat, light and years | Only slowed. What is lost stays lost |

Two makers design for about 5 years: Good Display gives
"1000000 times or 5 years" ([our panel's datasheet](GDEW026Z39-1.pdf), 6.1) and Pervasive Displays 5 years at
25 °C and 50 % humidity ([E2154CS0C1, 2.3](https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/7559/1P2550002E2154CS0C120201221.pdf)).
Second-hand labels may have used up part of that, or all of it **[I]**.

## 1. The mechanisms

Evidence: **strong** = a maker's datasheet or measured data; **medium** = a patent or a maker's FAQ;
**weak** = forum reports or reasoning.

### Between refreshes

| Mechanism | How it looks | Reversible? | How fast | Evidence |
|---|---|---|---|---|
| **Kickback** right after the drive stops: charge left in the layers pushes the ink back | Black turns dark grey, white dulls | Yes, by a new refresh; it comes back each time if the cause stays | Seconds | Medium: [E Ink, US11935495](https://patents.google.com/patent/US11935495B2/en), [Seiko Epson, US8749477](https://patents.google.com/patent/US8749477B2/en) |
| **Drift** (limited bistability) | White turns light grey, black turns dark grey, evenly | Yes | Starts in minutes to hours ([E Ink, US11557260](https://patents.google.com/patent/US11557260B2/en)). Our panel is allowed 3 L\* in 24 hours ([datasheet](GDEW026Z39-1.pdf), 6.4) | Strong that it happens; we found **no** measured curve over weeks or months |
| Heat motion and nearby fields, left unpowered for long | Lower contrast | Yes, by showing the picture again | "A long time", no number | Medium: [US8106900](https://patents.google.com/patent/US8106900B2/en) |
| **Image sticking**: one picture for too long | A ghost of the old picture in the new one | Usually; Waveshare warns it can become [difficult to repair](https://www.waveshare.com/wiki/Template:E-paper_Hat_FAQ) | Faster when hot: hours at about 70 °C ([US8797259](https://patents.google.com/patent/US8797259B2/en)) | Strong as a warning in datasheets, medium on speed |

### During the refresh

| Mechanism | How it looks | Reversible? | Evidence |
|---|---|---|---|
| **Cold or hot during the refresh.** Ink moves slower in the cold; one patent needs [five times as long at 0 °C as at 25 °C](https://patents.google.com/patent/US7623113B2/en) | Cold: weak black and red, ghosts. Hot: [reddish edges on black](https://mouser.com/datasheet/2/1089/Pervasive_display_6_3_2024_E2271JS0C1_R2_0_2c8451D-3455375.pdf) | Yes, refresh at room temperature | Strong |
| **Wrong temperature compensation**: the waveform for another temperature is used | As above, on every refresh | Yes | Strong that the waveform depends on it; the size on our panels is unknown |
| **Weak cell or booster** | Pale all over, or fading seconds after the refresh | Yes, with a good supply | Weak: forum cases [blaming](https://forum.arduino.cc/t/issue-with-e-ink-display-contrast-fading-after-refresh-gxepd2-xiaoesp32-s3-gdey075t7/1368106) [the booster](https://forum.arduino.cc/t/gxepd2-loss-of-contrast-waveshare-e-paper-driver-hat-rev2-3/1190325), neither confirmed. The 2.3 V supply minimum is in the datasheet |
| **VCOM does not match the panel** | Weaker black or white, more ghosting | At first; a lasting imbalance ages the panel | Medium: the datasheet wants it within 0.1 V of the assigned value |
| **Unequal push to black and white (DC imbalance)** | First ghosts and kickback, later lasting loss | First part yes, wear no | Medium: [US10475396](https://patents.google.com/patent/US10475396B2/en), US11935495 |
| **Partial refreshes** | Ghosts that add up | Yes, by a full refresh | Strong; Good Display says a full one [after 5](https://www.good-display.com/news/238.html) |
| **Power cut during the waveform** | A half-made picture, grey or blotchy | Yes | Medium: [Waveshare](https://docs.waveshare.com/ESP32-Peripheral-Tutorials/Display/E-Paper) |
| **High voltage left on after the refresh** | Damage | No | Medium: Waveshare warns of damage ["beyond repair"](https://www.waveshare.com/wiki/Template:E-paper_Hat_FAQ) |

How the drive ends is a compromise. E Ink writes (US11935495) that shorting the pixels at the end causes
kickback, while letting them float avoids it but leaves charge that may harm the panel over time. The best end
is part of the waveform design, so the maker's sequence is the safest choice **[I]**.

**The border** is a separate electrode around the picture. A wrong setting gives a grey or coloured
edge. We found nothing that links it to fading of the picture itself.

### Permanent ageing

| Mechanism | How it looks | How fast | Evidence |
|---|---|---|---|
| **Moisture through the edge and front film** | Uneven patches, first at the edge | Edge patches after about 1 to 2 years in use. At 60 °C and 80 % humidity: failure after 312 h with a plastic front, 1,128 h with glass | Strong: [Crystals 2021](https://www.mdpi.com/2073-4352/11/10/1259) |
| **Ageing of the glue layer** | Duller white, slow or incomplete switching, worst at 10 °C or below | Hundreds of hours with early glues; newer ones were made to avoid this | Medium: [E Ink, US7843626](https://patents.google.com/patent/US7843626B2/en) |
| **Sunlight and UV** | Loss of white; in the end no refresh at all | No number for our film. The panel passes 168 h at 765 W/m² (datasheet, 2.2) | Medium: Good Display calls it [irreversible](https://www.good-display.com/news/238.html) |
| **Heat and damp in storage** | As above, sooner | Datasheet: -25 to 60 °C, 40 to 70 % humidity. Pervasive's optimum for a sister panel: [-10 to 35 °C, 45 to 65 %](https://mouser.com/datasheet/2/1089/Pervasive_display_6_3_2024_E2271JS0C1_R2_0_2c8451D-3455375.pdf) | Strong |
| **Pressure, bending** | Local spots or lines | At once | Medium: the datasheet forbids pressure |

### Temperature: during or afterwards?

**During the refresh matters most.** E Ink drove test displays to black, grey and white at 25 °C, then left them
unpowered between 0 and 50 °C: [substantially no effect](https://patents.google.com/patent/US8390918B2/en).
That was a black/white test film, not our red one. Long heat afterwards still speeds up sticking and ageing.

Good Display promises its best quality for refreshes at 5 to 30 °C, less at 0 to 5 and 30 to 40 °C, and
advises letting the panel settle for 4 hours at 25 °C first (datasheet, 2.2).

## 2. Why one tag loses more than another

All **[I]**, built on the mechanisms above, most likely first:

1. **Its past.** Years in a shop, near a freezer, in a window or in a hot van. Nobody can see this from outside.
2. **Time since its last full refresh.** An app that changes daily hides drift; a fixed label shows it.
3. **Where it was refreshed**: a cold hall or a warm shelf over a radiator.
4. **Its cell.** An old CR2450 sags more under the booster.
5. **Its make.** Film batches differ and need different voltages
   ([Waveshare](https://www.waveshare.com/wiki/Template:E-paper_Hat_FAQ)).
6. **What it shows.** Large black or red areas make a small loss easier to see.

## 3. What can be prevented

| Preventable | Only slowed | Not preventable |
|---|---|---|
| Visible drift, by a regular full refresh | Moisture getting in | The panel's age and past |
| Ghosts of partial refreshes | Light damage, by keeping it out of the sun | Differences between film batches |
| Weak pictures from cold, heat or a weak cell | Ageing of ink and glue, by a cool, dry place | A few L\* of drift after each refresh |
| Damage from high voltage left on | Wear from refreshing | |

More refreshing is not always better: each one costs battery, and the datasheet asks for at least 180 s
between them. Wear is no concern at one a day: 5 years is 1,825 refreshes of the million promised.

## 4. Our firmware against good practice

### Problems

| # | What | Where | Certain? |
|---|---|---|---|
| 1 | **Callisto always tells its panel that it is 25 °C.** Pervasive's library puts the [real temperature](https://github.com/PervasiveDisplays/PDLS_EXT3_Basic_Global/blob/main/src/Screen_EPD_EXT3.cpp) there. In a cold or hot place it gets the wrong waveform. The tag does have a temperature reading (`main.c:105`) | `jupiter/europa/src/panels/e2213js0.h:47-50` | The fixed value: yes. How much contrast it costs: unknown |
| 2 | **Nothing ever refreshes a picture that does not change.** The 24 hours in `partial.py` only decide whether the *next* picture may be partial, and apps skip an unchanged screen. So there is **no maximum time without a full refresh**. The datasheet advises one every 24 hours, and at least every 10 days | `ShelfKit-Server/shelfkit/partial.py:22,73`, `inkservices/host.py:917` | Yes |
| 3 | **Partial refresh ignores temperature.** It has one fixed waveform, and the server does not look at the temperature the tag reports. Good Display says partial works best above 20 °C, needs more time below that, and is [not supported below 0 °C](https://www.good-display.com/news/238.html) | `panels/gdew026z39.h:34-35`, `partial.py:68-75` | Yes; the effect is unmeasured |
| 4 | **No battery check before a refresh.** The dip is measured 5 s into the waveform and only reported. The panel needs 2.3 V, and its controller calls [less than 2.5 V low](https://raw.githubusercontent.com/andrei-tatar/imagotag-hack/master/doc/IL0373.pdf) | `img_rx.c:287-289`; the low-battery limit is only used for a warning, `integrations/service.py:713` | Yes; whether it has hurt a tag is unknown |
| 5 | **Europa's booster runs during the whole transfer.** Power-on comes at BEGIN, before the picture arrives. Good Display warns that [a long delay may damage the panel](https://www.good-display.com/news/238.html). The maker's own order is the same, but assumes a fast transfer | `img_rx.c:129`, `panels/gdew026z39.h:92` | The order: yes. Harm: a guess |
| 6 | **The border is not set to floating after a full refresh.** The datasheet does this before power-off (4.2-2, note 1). Partial refreshes already float it | `gdew026z39.h:105-106`, `epd.c:138-150` | Yes. Expect an effect on the edge only |
| 7 | **The power-on result is thrown away**, so a booster that did not start is not noticed. "busy=1" says the waveform ran, not that the voltage was right | `gdew026z39.h:63,92` | Yes |
| 8 | **After a timeout or no reaction the panel stays powered until a later poll** | `img_rx.c:258-265,484-488` | Yes, but rare |

### Checked and fine

- **Temperature on Europa's full refresh.** The internal sensor is on by default and we never change that. The
  controller measures once at every power-on, before the booster starts (datasheet, commands `0x04` and `0x41`).
  We reset and power on for each picture (`epd.c:115-121`, `gdew026z39.h:92`), so **the first measurement comes
  before the waveform starts**. It is taken at BEGIN, so it is as old as the transfer is long. We never read it back.
- **Power-off order on Europa**: wait for BUSY, power off, wait, deep sleep, then cut the supply
  (`img_rx.c:258-262`, `epd.c:138-150`, `img_rx.c:75-86`). This is the maker's order. The supply goes at once after
  the deep sleep command. The controller asks for more than 10 µs after power-off, and the wait covers that.
  No source says that cutting the supply then costs contrast.
- **Callisto's power-off** matches Pervasive's library: `0x02`, then wait. Our extra deep sleep command is not in it;
  probably harmless **[I]**.
- **Ganymede** passes the real temperature (`jupiter/ganymede/src/main.c:126-132`, `epd_bwry.c:324`) and does a full
  discharge, also after a failed step (`epd_bwry.c:353-372,201-219`).
- **Booster settings** `17 17 17` are the maker's.
- **VCOM.** For a full refresh we set none, as in the maker's sequence. We assume the panel's own memory supplies it **[I]**.
  Partial refreshes use -1.0 V (`gdew026z39.h:72-73`), the datasheet's example value; the value
  *assigned* to each panel is not known to us.
- **Partial waveform balance.** The four flips cancel out, the last 120 frames do not. Black and then white again
  cancels, so a pixel is at most one push out of balance **[I]**. Ten in a row is twice what Good Display advises.

## 5. What to do, in order

Battery: a full refresh is 118 mAs and sending the picture again makes it about 195 mAs (`app.py:222-237`). The panel
has no memory once its supply is cut, so a redraw always needs the transfer. Per year, from a 600 mAh cell:

| Redraw every | Refresh only | With transfer | Share of the cell |
|---|---|---|---|
| day | 12 mAh | 20 mAh | 3.3 % |
| week | 1.7 mAh | 2.8 mAh | 0.5 % |
| 10 days | 1.2 mAh | 2.0 mAh | 0.3 % |

| # | Action | Expected effect | Battery | Effort | How to test |
|---|---|---|---|---|---|
| 1 | **Redraw a tag that had no full refresh for 7 days** (a setting: off, 1, 7 or 10 days). Spread the tags, prefer 15 to 28 °C, skip weak cells | Large on fixed labels: ends visible drift | 2.8 mAh a year | Small, server only: `send_last_again` exists (`app.py:4071`) | Two similar tags, same picture. One redrawn weekly, one never. Photograph both every week for 6 weeks |
| 2 | **Give Callisto its real temperature**, limited to 0 to 40 °C | Large below about 15 °C and above 30 °C, none at 25 °C | None, or a longer refresh in the cold | Small, firmware | Same tag at about 8 °C after 4 hours there, old and new firmware, photographed at room temperature |
| 3 | **Diagnose the faded tags first** (section 6) | Shows which tags can be saved | 1 to 3 refreshes each | None | Section 6 |
| 4 | **Partial refresh only at 18 to 30 °C**, and try 5 in a row instead of 10 | Fewer ghosts in cool rooms | Some more full refreshes, 118 instead of a few tens of mAs | Small, server only | 10 partials at 10, 20 and 28 °C beside a tag that got full ones |
| 5 | **Warn or wait when the cell is weak**: below 2.5 V at rest, or an expected dip below 2.4 V | Prevents pale pictures at the end of a cell | None | Small | A worn cell and a new one in the same tag, same picture |
| 6 | **Keep tags out of sun, heat and damp**; store spares white, at -10 to 35 °C and 45 to 65 % humidity | The only thing that slows permanent ageing | None | None | Not testable in weeks |
| 7 | **Start Europa's booster after the transfer**, as Callisto does. Gives a fresh temperature too | Less stress; probably no visible change | Perhaps slightly less | Medium: another order than the maker's | One test tag, 50 pictures, compare contrast and Hubble's reading |
| 8 | **Float the border before power-off** (`0x50` = `0xF7`) | Cleaner edge only | None | Very small | Photograph the edge after a week |

The limits in 4 and 5 are proposals, not measured values. Start with 1 and 3: no firmware is needed.

**Not advised:** a stronger or longer waveform of our own to make up for a faded panel. It risks imbalance
and more wear for a gain nobody has shown.

## 6. Is this tag drifting or worn out?

**You need:** the faded tag, a good tag of the same model, a printed grey card with a white and a black patch, a phone.

**Photos:** same place and light, no flash, no sun. Tags and card side by side in one photo. Lock
focus and exposure on the card. Compare each tag with the card *in the same photo*, never between photos.
Treat differences under about 3 L\* as noise **[I]**.

1. Leave both tags at 20 to 25 °C for 4 hours. Take **photo 1**.
2. Send both the picture they already show. The server then always does a full refresh.
3. Take **photo 2** within a minute after the refresh, **photo 3** after 10 minutes, **photo 4** after 24 hours
   and **photo 5** after a week.

| What you see | Most likely | Do |
|---|---|---|
| As good as the good tag, and still good after a day | Drift. **Reversible** | Regular redraw (action 1) |
| Good, but clearly weaker within 10 minutes | Kickback or a weak supply | New cell, repeat. If it stays: charge or an aged glue layer |
| Better, but a ghost of the old picture | Image sticking | Full white, full black, full white, 3 minutes or more apart. Then repeat |
| Pale at once, all over | Weak cell, wrong temperature or wear | New cell at 20 to 25 °C, repeat. **Still pale: permanent** |
| Patches, or worse along the edge | Moisture. **Permanent** | Replace, or use it where it matters less |
| Good after the refresh, but weaker than the good tag after a week | Poor bistability of this panel | Redraw more often |

Write down for each tag: cell voltage, panel dip, temperature and refresh time (all in the tag's hourly report). After
ten tags the pattern should show which cause dominates here.

## What we could not find out

- How far these films drift over weeks or months. Action 1's test would tell.
- The datasheet of Callisto's exact panel (the download was blocked; a sister panel of the same series was used)
  and that of Ganymede's.
- The VCOM assigned to each panel, and whether the maker's waveform is balanced.
- Why a refresh took 21.6 s on Hubble ([study](power-study-hubble-2026-12-15.md)), against 12 to 15 s at 25 °C in the
  datasheet. A colder waveform step is possible **[I]**; the study does not give the temperature.
