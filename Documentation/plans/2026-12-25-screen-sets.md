# Screen sets: several tags as one view

**Status: built on 2026-12-27, in ShelfKit 1.4.0.** Not yet used on real tags. What was decided on the way:

- **Settings and data belong to the set**, kept in the app's own database under a key of the set, not of
  a tag. A new set starts with those of its first tag. A tag that leaves takes a copy, so any tag can
  leave, also the first, and unlinking loses nothing.
- **For the app a set is one tag:** `tag.hex_id` and the name are the first tag's on all of them.
  `tag.screen_index`, `tag.screen_count` and `tag.screens` (every display, in order) say which part to draw.
- **A smart home event** comes from the set's first tag, once. Sensors are the same on every tag of it.
- **A tag out of reach keeps its place.** The app's page says it is silent and may show an old part.
  Moving its content to the others would cost pictures each time a tag is away for a while.
- **An app says `spreads=True`** when it divides its content. Any other app shows the same on every tag of a set.
- In the code: `set_sets`, `_set_of` and `_leave_set` in `inkservices/host.py`, `_spread` in
  `inkapps/meds/app.py`, *Link tags* in `static/apps.js`, tests in `test_sets` (`tests/inkservices_test.py`).

The rest of this page is the plan as it was written.

## What it is

Two or more tags work as one view of one app, and the next tag takes what doesn't fit on the first.
Example: `meds` on a 2.2" tag with more medicines due than it can hold continues on the tag beside it.

## How it should work

- **Setup.** On the app's page the owner links tags into an ordered set ("Kitchen 1", then "Kitchen 2").
  The tags of a set run the same app and share one set of settings and one data document. A tag is in at
  most one set. Panels may differ in size.
- **Drawing.** The app is told which screen it draws and how many there are (say `tag.screen_index` and
  `tag.screen_count`; 0 and 1 for a tag on its own, so existing apps keep working). The app decides what
  goes where.
- **Taps and buttons.** Any tag of the set counts for the whole set. After a callback the host redraws
  every tag of the set, and queues only pictures that changed, as it does now.
- **Timers** run once per set, not once per tag.
- **Unlinking** a tag, or giving it another app, leaves the rest of the set working with one screen less.

## `meds` as the first app to use it

Fill the first tag, continue on the next, and say "+2 more" only when every tag of the set is full.
`_variants` in `inkapps/meds/app.py` already chooses what fits on one screen; that is the place to extend.

## What to watch

- **The tags don't change together.** Each picks up its picture at its own check-in, so one can be minutes
  behind (up to about 5 when idle). After a tap only the tapped tag polls at once. The first tag should
  say that there is more ("1/2" or "continues on the next tag"), so an old second tag misleads nobody.
- **Battery.** Every tag of the set gets a picture when its part changes. Keep content from moving between
  the tags without need.
- **A tag that is out of reach or has an empty battery** hides part of the view. Decide whether the set
  should then draw as if that tag were not there.

## What existed before

`tag.shared` and the app's own database are shared by all tags of an app, so an app can already split its
content by itself. What is missing is in the host (`inkservices/host.py`): `_call` redraws only the tag it
ran for, so the others wait for their own timer, and settings and data are kept per tag.
