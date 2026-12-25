#!/usr/bin/env python3
"""Tests for the references in an AI request: pasted pictures and links (ai/refs.py).

    python ShelfKit-Server/tests/airefs_test.py

No pytest, no internet: a small site on this computer, which the test allows on purpose.
"""

from __future__ import annotations

import base64
import io
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from PIL import Image  # noqa: E402
from shelfkit.ai import refs  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
        return
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def picture(size=(40, 20), mode="RGB", kind="PNG", colour="red") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, kind)
    return out.getvalue()


def refused(fn, *args) -> str | None:
    try:
        fn(*args)
    except refs.RefError as exc:
        return str(exc)
    return None


PAGE = b"""<html><head><title>Blue  kettle</title><meta property="og:image" content="/pic.png">
<meta name="description" content="A kettle."><style>p{color:red}</style></head>
<body><script>alert('no')</script><h1>Kettle</h1><p>Holds <b>1.7</b> litres.</p></body></html>"""


class Site(BaseHTTPRequestHandler):
    hits: list[str] = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Site.hits.append(self.path)
        kind, body = {"/page": ("text/html; charset=utf-8", PAGE), "/pic.png": ("image/png", picture()),
                      "/data.json": ("application/json", b'{"price": 3}'),
                      "/file.zip": ("application/zip", b"PK"),
                      "/bad-charset": ("text/plain; charset=nonsense", b"hello"),
                      "/huge": ("text/plain", b"x" * (refs.FETCH_BYTES + 10))}.get(self.path, (None, b""))
        if self.path == "/jump":
            self.send_response(302)
            self.send_header("Location", "http://home.test/page")
        else:
            self.send_response(200 if kind else 404)
            self.send_header("Content-Type", kind or "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> int:
    print("pictures")
    data = "data:image/png;base64," + base64.b64encode(picture((4000, 1000), "RGBA")).decode()
    got = refs.check_images([data])[0]
    img = Image.open(io.BytesIO(base64.b64decode(got["data"])))
    check("a big one is made smaller", img.size == (1568, 392) and got["media_type"] == "image/png", img.size)
    check("plain base64 works too", len(refs.check_images([base64.b64encode(picture(kind="JPEG")).decode()])) == 1)
    check("none is fine", refs.check_images(None) == [])
    check("not a picture", refused(refs.check_images, [base64.b64encode(b"<svg/>").decode()]))
    check("not base64", refused(refs.check_images, ["data:image/png;base64,***"]))
    check("too many", refused(refs.check_images, [data] * 6))

    print("links in a message")
    check("found, once, without the punctuation", refs.links(
        "like https://a.nl/x, (see http://b.nl/y_(z)) and https://a.nl/x.") == ["https://a.nl/x", "http://b.nl/y_(z)"],
        refs.links("like https://a.nl/x, (see http://b.nl/y_(z)) and https://a.nl/x."))
    check("a follow-up keeps the earlier ones", refs.links_of("and https://c.nl", ["https://a.nl", "https://b.nl"])
          == ["https://c.nl", "https://b.nl", "https://a.nl"])

    print("addresses")
    for url in ("http://127.0.0.1:8765/api/state", "http://localhost/", "http://[::1]/", "http://169.254.169.254/x",
                "http://0.0.0.0/", "file:///c:/x", "http://me:pw@10.0.0.1/", "http://[::ffff:127.0.0.1]/"):
        check(f"never opened: {url}", refused(refs._zone, url))
    check("home and public", refs._zone("http://192.168.1.20/") == "home" and refs._zone("http://1.1.1.1/") == "public")

    print("reading")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    real = refs._zone
    refs._zone = lambda url: "home" if "home.test" in url else "public"
    try:
        page = refs.read_link(base + "/page")
        check("a page: title, description and text", page["title"] == "Blue kettle"
              and page["text"].splitlines() == ["A kettle.", "Kettle", "Holds 1.7 litres."], page)
        check("and its preview picture", page["image"] and page["image"]["type"] == "image")
        n = len(Site.hits)
        refs.read_link(base + "/page")
        check("remembered for a follow-up", len(Site.hits) == n)
        check("a picture link", refs.read_link(base + "/pic.png")["image"] is not None)
        check("JSON", refs.read_link(base + "/data.json")["text"] == '{"price": 3}')
        check("an unknown charset", refs.read_link(base + "/bad-charset")["text"] == "hello")
        for path in ("/file.zip", "/missing", "/huge"):
            check(f"an error in words: {path}", refs.read_link(base + path)["error"])
        jump = refs.read_link(base + "/jump")
        check("a public link may not lead into the home network", "home network" in (jump["error"] or ""), jump)

        mine = refs.check_images([data])
        text, pictures, pages = refs.read([base + "/page", base + "/missing"], mine)
        check("the owner's pictures come first, the page's after", len(pictures) == 2
              and "Picture 2 belongs to this link" in text, text)
        check("a link that failed is named", "404" in text and "do not guess" in text)
        check("nothing given, nothing added", refs.read([], []) == ("", [], []))
        check("a message without pictures stays text", refs.content("hi", []) == "hi")
    finally:
        refs._zone = real
        httpd.shutdown()
        httpd.server_close()
    print(f"\n{len(FAILED)} failed: {FAILED}" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
