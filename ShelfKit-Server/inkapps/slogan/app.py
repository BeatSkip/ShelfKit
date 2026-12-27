"""slogan - an encouraging line with a symbol, a new one every hour or so.

Slogans are drawn from a shuffled bag, so none repeats until all have been shown. Nothing
changes during the quiet hours (default 22:00 to 07:00): the tag keeps the last one and
saves a refresh or nine a night.

The symbols are drawn in red. They have to be in the DejaVu fonts the server has, which
cover the classic symbols (sun, heart, star, flower, note, coffee...) but no colour emoji;
a missing one would print as a box. SYMBOLS lists the ones checked.

Settings per tag: minutes between slogans, the quiet hours, and your own slogans (separated
by |; a leading symbol from SYMBOLS is used, else one is picked), added to the built-in ones.
"""

from __future__ import annotations

import random

from shelfkit.inkservices import InkApp

app = InkApp("slogan", title="Slogan",
             description="An encouraging line with a symbol, a new one every hour or so.",
             layout="layout.xml", icon="heart", orientation="landscape")
app.config_field("minutes", label="Minutes between slogans", type="number", default="60",
                 min=5, max=1440, step=5)
app.config_field("quiet", label="Quiet hours, no changes (start-end, 24 h)", default="22-7")
app.config_field("extra", label="Your own slogans, separated by |", default="")

# Checked in DejaVu Sans (the server's font) on 2026-12-17.
SYMBOLS = "☀☁☂★☆☺♥♡❤✿❀✾❁✶✷✸✹❄♪♫♬☕⚘⚡☘✌✓✔➜➤☼☯⚑✈⌂☮❦☾☽"

SLOGANS = [
    "☀ Today is a fresh start",
    "★ You've got this",
    "♥ Be kind to yourself today",
    "✿ Small steps still move you forward",
    "☕ Breathe. Sip. Begin.",
    "✌ Progress, not perfection",
    "☺ Your smile is contagious",
    "♪ Dance like nobody's watching",
    "✔ Done is better than perfect",
    "☘ Luck favors the curious",
    "⚡ You have more energy than you think",
    "☮ Peace begins with a deep breath",
    "❀ Bloom where you're planted",
    "✈ Adventure is out there",
    "☾ Rest is productive too",
    "➜ One thing at a time",
    "♥ Someone is glad you're here",
    "★ Shine your own way",
    "☀ Look for the light",
    "✿ Grow at your own pace",
    "☺ Laugh at least once today",
    "☕ Good things are brewing",
    "✔ You've handled hard days before",
    "♫ Find your rhythm",
    "❄ Stay cool, stay kind",
    "☼ Make today count",
    "⚘ Kindness grows when shared",
    "✶ Ordinary days hold small wonders",
    "♡ You are enough, just as you are",
    "➤ Keep going, you're closer than you think",
    "☁ Every cloud passes",
    "☂ Weather the storm, then dance in the puddles",
    "★ Celebrate the small wins",
    "☀ Choose joy where you can",
    "✌ Be the calm in the room",
    "✿ Plant a good thought",
    "☺ Be someone's sunshine",
    "♪ Hum a happy tune",
    "✔ Start where you are",
    "☘ Gratitude turns enough into plenty",
    "♥ Love the people near you",
    "⚡ Do one brave thing today",
    "☮ Let it go, let it flow",
    "❀ Curiosity keeps you young",
    "✈ Dream big, start small",
    "☾ Tomorrow is another chance",
    "★ Your effort matters",
    "☕ Take a break, you've earned it",
    "☀ Good morning to the good in you",
    "✷ Make something today",
    "♡ Hug someone (or your pet)",
    "➜ Mistakes are proof you're trying",
    "✿ Slow is still moving",
    "☺ You make this home better",
    "♬ Turn it up and sing along",
    "✔ Cross one thing off the list",
    "❦ Be gentle with today",
    "☼ Light up the room",
    "✌ Share a little kindness",
    "★ Believe in your next step",
]

DEFAULT_SYMBOLS = "★♥☀✿☺♪"


def _int(value, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(float(str(value).strip()))))
    except (TypeError, ValueError):
        return default


def _quiet(text) -> tuple[int, int] | None:
    try:
        a, b = (int(x) for x in str(text).replace(" ", "").split("-"))
    except ValueError:
        return None
    return (a % 24, b % 24) if a != b else None


def is_quiet(hour: int, quiet: tuple[int, int] | None) -> bool:
    if not quiet:
        return False
    a, b = quiet
    return a <= hour < b if a < b else (hour >= a or hour < b)


def split(slogan: str, n: int = 0) -> tuple[str, str]:
    """'☀ Today...' -> ('☀', 'Today...'); without a known symbol, pick one."""
    s = slogan.strip()
    if s and s[0] in SYMBOLS:
        return s[0], s[1:].strip()
    return DEFAULT_SYMBOLS[n % len(DEFAULT_SYMBOLS)], s


def slogans(tag) -> list[str]:
    extra = [x.strip() for x in str(tag.config.get("extra") or "").split("|") if x.strip()]
    return SLOGANS + extra


def next_slogan(tag) -> str:
    """The next slogan from the shuffled bag; a new bag when it's empty or the list changed."""
    pool = slogans(tag)
    bag = [s for s in tag.data.get("bag") or [] if s in pool]
    if not bag:
        bag = pool[:]
        random.shuffle(bag)
        if len(bag) > 1 and bag[-1] == tag.data.get("text"):
            bag[0], bag[-1] = bag[-1], bag[0]       # not the same one twice in a row
    pick = bag.pop()
    tag.data["bag"] = bag
    return pick


@app.data
def data(tag):
    slogan = tag.data.get("text") or SLOGANS[0]
    symbol, text = split(slogan, len(slogan))
    short_side = min(tag.display.width, tag.display.height)
    sizes = (56, 96) if short_side >= 400 else (32, 64) if short_side >= 250 else (18, 32)
    return {"symbol": symbol, "text": text, "symbol_size": sizes[0], "text_size": sizes[1],
            "short": len(text) <= 26}


@app.every(minutes=5)
def tick(tag):
    now = tag.now.timestamp()
    every = _int(tag.config.get("minutes"), 60, 5, 24 * 60) * 60
    if tag.data.get("text") and now - float(tag.data.get("at") or 0) < every - 30:
        return
    if tag.data.get("text") and is_quiet(tag.now.hour, _quiet(tag.config.get("quiet"))):
        return
    tag.data["text"] = next_slogan(tag)
    tag.data["at"] = now
