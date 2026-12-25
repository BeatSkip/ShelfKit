# Screen sets: several tags as one view (future)

**Status: not started.** An idea of the owner's (2026-12-25), put off on purpose. This page says how it
should work, so it can be picked up later.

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

## What exists today

`tag.shared` and the app's own database are shared by all tags of an app, so an app can already split its
content by itself. What is missing is in the host (`inkservices/host.py`): `_call` redraws only the tag it
ran for, so the others wait for their own timer, and settings and data are kept per tag.
