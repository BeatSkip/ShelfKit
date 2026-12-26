#!/usr/bin/env python3
"""The browser demo's simulation (Demo/sim) in normal Python: the server with a simulated hub.

    .venv\\Scripts\\python.exe ShelfKit-Server\\tests\\demo_test.py

What a tag shows must be, bit for bit, the picture the server made for it. The parts run at the same
time, each in its own process; "basics", "models", "lock", "update",
"radio", "setup" or "again" behind it runs one.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zlib import crc32 as crc

ROOT = Path(__file__).resolve().parents[2]
START = time.monotonic()
time.monotonic = lambda real=time.monotonic: real() - START     # as in a browser, where it starts at zero
sys.path[:0] = [str(ROOT / "Demo"), str(ROOT / "ShelfKit-Server")]
from sim import turns                                                   # noqa: E402
from sim.world import World                                             # noqa: E402

FAILED: list[str] = []
LAYOUT = ('<screen orientation="landscape" padding="6"><text size="14" color="red">Kitchen</text>'
          '<text size="48">{{ data.temp }}</text></screen>')


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f"  <<< {detail}"))
    if not ok:
        FAILED.append(name)


class Demo:
    """A world and the questions the parts below ask it."""

    def __init__(self, folder: Path, standard: bool = False) -> None:
        self.folder = folder
        self.world = World("http://demo/ShelfKit/", folder, standard)
        self.app, self.pass_time = self.world.app, self.world.pass_time
        if not standard:
            self.pass_time(26)

    def get(self, path):
        status, _head, body = self.world.request("GET", path, {}, b"")
        return status, body

    def state(self):
        return json.loads(self.get("/api/state")[1])

    def post(self, path, data):
        status, _head, body = self.world.request("POST", path, {"Content-Type": "application/json"},
                                                 json.dumps(data).encode())
        return status, json.loads(body)

    def until(self, ready, seconds=90) -> bool:
        end = turns.monotonic() + seconds
        while not ready() and turns.monotonic() < end:
            self.pass_time(1)
        return bool(ready())

    def idle(self) -> bool:
        return not any(j["state"] in ("pending", "running") for j in self.app.queue)

    def template(self, display):
        made = self.post("/api/templates/save", {
            "name": f"Temp {display}", "display": display, "layout": LAYOUT,
            "variables": [{"name": "temp", "type": "text", "default": "21.4"}]})[1]
        return (made.get("template") or made)["id"]

    def right(self, tag) -> bool:
        """The glass, drawn by the server's own code, is the picture the server keeps of the push."""
        from io import BytesIO
        from PIL import Image
        from shelfkit import png2epd
        push = self.app.tag_push.get(tag.addr)
        png = push and self.app.bitmap_png(push[2], "device")
        if not png:
            return False
        want = Image.open(BytesIO(png)).convert("RGB")
        if tag.colours == 4:
            planes = png2epd.to_bwry_planes(want)
        else:
            planes = png2epd.to_planes(want.convert("RGBA"), False)
        return tuple(map(bytes, planes)) == (tag.bw, tag.red)

    def fine(self) -> None:
        check("nothing waits or failed", all(j["state"] == "done" for j in self.app.queue),
              [(j["kind"], j["state"], j.get("error")) for j in self.app.queue])
        check("nothing went wrong in a thread", not turns.errors, turns.errors)


def basics(d: Demo) -> None:
    app, kitchen, desk = d.app, d.world.tag(0xB0CD), d.world.tag(0x4F97)
    state = d.state()
    check("three hubs are open and answer", sum(p["open"] and p["is_hub"] and p["heartbeat"]["state"] == "ok"
                                                for p in state["panes"]) == 3, state["panes"])
    check("all our tags checked in", len(state["tags"]) == 11 and all(t.up > 5 for t in d.world.tags), state["tags"])
    for path in ("/api/poll?c=&e=0", "/api/inkapps", "/api/templates", "/api/integrations", "/api/log",
                 "/api/diag/fleet?since=0&until=9999999999", "/api/ai", "/tag/B0CD/view"):
        check(f"GET {path.split('?')[0]}", d.get(path)[0] == 200, d.get(path))
    made = d.template("vusion-2.6-bwr")
    d.post("/api/templates/apply", {"tags": ["B0CD"], "id": made})
    check("a template waits for the tag", kitchen.drawn == 0 and not d.idle())
    d.until(d.idle)
    check("on the glass, in full", (kitchen.drawn, kitchen.how) == (1, "full"), (kitchen.drawn, kitchen.how))
    check("exactly what the server made", d.right(kitchen) and kitchen.bw != desk.bw)
    d.post("/api/templates/values", {"tags": ["B0CD"], "values": {"temp": "21.7"}})
    d.until(d.idle)
    check("a small change is a quick refresh", (kitchen.drawn, kitchen.how) == (2, "quick"), (kitchen.drawn, kitchen.how))
    check("still exactly right", d.right(kitchen))
    status, bound = d.post("/api/inkapps/bind", {"tag": "4F97", "app": "pill"})
    check("an app is bound", status == 200 and bound.get("ok"), bound)
    d.until(d.idle)
    check("on the glass", desk.drawn == 1 and d.right(desk))
    status, head, _ = d.world.request("GET", "/tag/4F97", {}, b"")
    check("a tap goes on to the phone page", status == 303 and "view" in head.get("Location", ""), (status, head))
    d.post("/api/tags/B0CD/interval", {"seconds": 1800})
    d.until(d.idle)
    check("the tag has the new interval", kitchen.poll_s == 1800, kitchen.poll_s)
    d.post("/api/tags/B0CD/nfc", {})
    d.until(d.idle)
    from shelfkit import nfclink
    check("its NFC chip opens its page", nfclink.read_url(bytes(kitchen.nfc[nfclink.CC_ADDR:]))
          == "http://demo/ShelfKit/tag/B0CD", bytes(kitchen.nfc[:60]))


def models(d: Demo) -> None:
    fruit, office = d.world.tag(0x3BD7), d.world.tag(0x71E4)
    check("their boards are known", {d.app._board_of(t.addr) for t in d.world.tags[:11]} == {0x11, 0x13, 0x14})
    hubs = {d.app.hub_key_for(t.addr) for t in d.world.tags[:11]}
    check("each kind has its own hub", len(hubs) == 3, hubs)
    for tag, display in ((fruit, "vusion-2.2-bwr"), (office, "vusion-7.4-bwry")):
        d.post("/api/templates/apply", {"tags": [f"{tag.addr:04X}"], "id": d.template(display)})
        d.until(d.idle)
        check(f"a template on {display}", tag.drawn == 1 and d.right(tag), (tag.drawn, tag.status))
    d.post("/api/inkapps/bind", {"tag": "71E4", "app": "pill"})
    d.until(d.idle)
    check("an app on the big one", office.drawn == 2 and d.right(office), (office.drawn, office.status))
    check("the empty battery shows", d.app.tag_vdd[0x2A31][0] / 256 < 2.5)


def lock(d: Demo) -> None:
    from shelfkit import tagkeys
    desk, new = d.world.tag(0x4F97), d.world.tag(0xD15C)
    others = d.state()["others"]
    check("an unknown tag is offered", [o["id"] for o in others] == ["D15C"] and others[0]["lockable"], others)
    check("ours, says the owner", d.post("/api/tags/add", {"id": "D15C"})[0] == 200)
    for tag in (desk, new):
        check(f"{tag.addr:04X} starts locking", d.app.tagkeys.queue(tag.addr)["ok"])
    keys = d.app.tagkeys
    check("both show a code to compare", d.until(lambda: all(keys.view(t.addr)["code"] for t in (desk, new)), 180),
          [keys.view(t.addr) for t in (desk, new)])
    check("the code is on the glass", desk.drawn == 1 and desk.bw != desk._white()[0])
    for tag in (desk, new):
        keys.confirm(tag.addr, True)
    check("locked", d.until(lambda: all(t.lock.state == tagkeys.LOCKED for t in (desk, new)) and d.idle(), 120),
          [(t.lock.state, keys.view(t.addr)) for t in (desk, new)])
    d.post("/api/inkapps/bind", {"tag": "4F97", "app": "hello"})
    d.until(d.idle)
    check("a sealed picture arrives", d.right(desk))
    before = desk.poll_s
    desk.take(bytes([13, 60, 0]))
    check("a stranger's command does nothing", desk.poll_s == before)
    d.app.enqueue("unlock", 0x4F97, "unlock")
    check("and open again", d.until(lambda: desk.lock.state == tagkeys.FREE and d.idle()), desk.lock.state)


def update(d: Demo) -> None:
    files = {f["name"]: f for f in d.state()["firmware"]}
    check("there is firmware for each model", {f["board_name"] for f in files.values()} == {"Europa", "Callisto", "Ganymede"}
          and all(f["build"] == "1.3.0-93" and f["ok"] for f in files.values()), files)
    garage, office = d.world.tag(0x5E08), d.world.tag(0x71E4)
    wrong = d.app.flash_firmware(garage.addr, files["shelfkit-ganymede-1.3.0-93.hex"]["path"])
    check("another model's is refused", not wrong["ok"], wrong)
    office.fw, office.report = "1.2.0-91", True
    d.pass_time(25)
    for tag, name in ((garage, "europa"), (office, "ganymede")):
        d.app.enqueue("firmware", tag.addr, "update", path=files[f"shelfkit-{name}-1.3.0-93.hex"]["path"])
    d.until(lambda: d.idle() and garage.fw == office.fw == "1.3.0-93", 240)
    d.pass_time(25)
    check("both run the new version", garage.fw == office.fw == "1.3.0-93", (garage.fw, office.fw))
    check("and the server knows", all(d.app.tag_fw[t.addr]["build"] == 93 for t in (garage, office)))


def radio(d: Demo) -> None:
    desk = d.world.tag(0x4F97)
    d.app.assign_id(0x4F97, "0100")
    d.until(d.idle)
    check("a new id", desk.addr == 0x100 and 0x100 in d.app.tags and 0x4F97 not in d.app.tags, f"{desk.addr:04x}")
    d.app.enqueue("wipe", 0x100, "factory reset")
    d.until(d.idle)
    check("a factory reset makes it a stranger", d.until(lambda: f"{desk.addr:04X}" in
          [o["id"] for o in d.state()["others"]]), f"{desk.addr:04x}")
    kitchen = d.world.tag(0xB0CD)
    d.app.queue_tag_radio(0xB0CD, 1)
    d.until(d.idle)
    check("another radio profile", kitchen.radio == 1)
    seen = d.app.tag_seen[0xB0CD]
    d.pass_time(60)
    check("its hub no longer hears it", d.app.tag_seen[0xB0CD] == seen, d.app.tag_seen[0xB0CD] - seen)
    check("until it tries the old one", d.until(lambda: d.app.tag_seen[0xB0CD] > seen, 150))
    kitchen.away = True
    seen = d.app.tag_seen[0xB0CD]
    d.pass_time(60)
    check("taken away: not heard", d.app.tag_seen[0xB0CD] == seen)


def setup(d: Demo) -> None:
    w, state = d.world, d.state()
    shed = w.tag(0x18F3)
    check("every tag of ours shows its picture", all(t.drawn == 1 and d.right(t) for t in w.tags[:-1] if t is not shed)
          and shed.drawn == 1, [(t.name, t.drawn) for t in w.tags])
    check("the pills are locked", w.tag(0x4F97).lock.state == 3)
    waits = [(j["addr"], j["state"]) for j in d.app.queue if j["state"] != "done"]
    check("a command waits for the shed", waits == [(0x18F3, "pending")], waits)
    now = turns.wall()
    seen = {t.name: now - d.app.tag_seen[t.addr] for t in w.tags[:-1]}
    check("not heard for two days", 1.9 * 86400 < seen.pop("Shed") < 2.1 * 86400)
    check("the others just now", max(seen.values()) < 900, seen)
    check("the clock is right again", abs(now - __import__("datetime").datetime.now().timestamp()) < 5)
    check("the new tag is not ours", [o["id"] for o in state["others"]] == ["D15C"], state["others"])
    check("shelves have names", state["prefs"]["shelf_names"].get("1") == "Home", state.get("prefs"))
    points = json.loads(d.get(f"/api/voltage?tag=B0CD&since={now - 31 * 86400}&until={now}")[1])
    check("a month of history", len(json.dumps(points)) > 3000, points)
    w.carry(0x18F3, False)
    d.pass_time(30)
    check("back in reach, the shed gets it", shed.drawn == 2 and d.right(shed), shed.drawn)
    for path, body in (("/api/ai/account", {"key": "x"}), ("/api/integrations/mqtt", {}), ("/api/inkapps/install", {})):
        status, said = d.post(path, body)
        check(f"{path} says why not", status == 400 and "demo" in said["error"], said)
    d.app.queue[:] = [j for j in d.app.queue if j["state"] != "pending"]


def again(d: Demo) -> None:
    """A second visit: what changes() gave is put back in a fresh demo, in a new process."""
    keep = d.folder / "kept"
    saved = {}

    def save():
        saved.update(d.world.changes())
    save()
    check("nothing new, nothing to save", not set(d.world.changes()) - {"ShelfKit-Server/data/tags.json"})
    code = d.world.apps / "hello" / "app.py"
    code.write_text(code.read_text(encoding="utf8") + "# mine\n", encoding="utf8")
    shutil.rmtree(d.world.apps / "trash_day")
    d.post("/api/templates/values", {"tags": ["B0CD"], "values": {"temp": "25.0"}})
    d.pass_time(30)
    save()
    check("only what changed", "ShelfKit-Server/inkapps/hello/app.py" in saved
          and not any("slogan/app.py" in n for n in saved), sorted(saved))
    glass = {t.addr: (t.drawn, crc(t.bw), crc(t.red)) for t in d.world.tags}
    World.unpack_apps(keep)
    for name, data in saved.items():
        World.put_back(keep, name, data)
    (keep / "expect.json").write_text(json.dumps(glass))
    run = subprocess.run([sys.executable, __file__, "visit", str(keep)], capture_output=True, text=True)
    print(run.stdout, run.stderr, end="")
    check("the second visit", run.returncode == 0)


def visit(folder: Path) -> int:
    d = Demo(folder, True)
    want = {int(k): tuple(v) for k, v in json.loads((folder / "expect.json").read_text()).items()}
    check("  the same pictures on the glass", want == {t.addr: (t.drawn, crc(t.bw), crc(t.red)) for t in d.world.tags})
    check("  still locked", d.world.tag(0x4F97).lock.state == 3)
    check("  the app I removed is gone", "trash_day" not in d.world.host.loaded, list(d.world.host.loaded))
    check("  my own app code", "# mine" in (d.world.apps / "hello" / "app.py").read_text(encoding="utf8"))
    waits = [j["addr"] for j in d.app.queue if j["state"] == "pending"]
    check("  the shed's command still waits", waits == [0x18F3], waits)
    d.pass_time(60)
    check("  everybody checks in again", all(turns.wall() - d.app.tag_seen.get(t.addr, 0) < 60
                                             for t in d.world.tags[:-1] if not t.away))
    d.post("/api/inkapps/action", {"tag": "4F97", "action": "taken"})
    d.pass_time(30)
    check("  the locked one takes a new picture", d.world.tag(0x4F97).drawn == want[0x4F97][0] + 1
          and d.right(d.world.tag(0x4F97)), d.world.tag(0x4F97).drawn)
    d.world.carry(0x18F3, False)
    d.pass_time(30)
    check("  and the shed gets its picture", d.right(d.world.tag(0x18F3)) and d.world.tag(0x18F3).drawn == 2)
    d.fine()
    return 1 if FAILED else 0


def real_data() -> dict:
    """The owner's own files, which a demo has nothing to do with."""
    server = ROOT / "ShelfKit-Server"
    files = [f for folder in [server / "data" / "service", *server.glob("inkapps/*/data")]
             for f in folder.glob("*") if f.is_file() and not f.name.endswith("-shm")]
    return {str(f): (f.stat().st_mtime_ns, f.stat().st_size) for f in files}


PARTS = {"basics": basics, "models": models, "lock": lock, "update": update, "radio": radio, "setup": setup, "again": again}


def main() -> int:
    if len(sys.argv) < 2:
        before = real_data()
        runs = [(name, subprocess.Popen([sys.executable, __file__, name], stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True)) for name in PARTS]
        bad = 0
        for name, run in runs:
            out, _ = run.communicate()
            print(f"{name}\n{out}", end="")
            bad += run.returncode != 0
        if real_data() != before:
            print("the demo wrote to the real server's data")
            bad += 1
        print(f"\n{bad} part(s) FAILED" if bad else "\nall passed")
        return 1 if bad else 0
    if sys.argv[1] == "visit":
        return visit(Path(sys.argv[2]))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        demo = Demo(Path(folder), sys.argv[1] in ("setup", "again"))
        PARTS[sys.argv[1]](demo)
        if sys.argv[1] != "again":          # there a command is left waiting
            demo.fine()
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
