"""Images you attach (#88): only PNG and JPEG by their bytes, sent exactly as the file is, only to an endpoint
marked as taking them, kept out of compaction and the trace. Run: python3 -m unittest tests.test_images"""

import json
import os
import struct
import subprocess
import threading
import sys
import unittest
import zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(w=4, h=3, extra=b"", after=b""):
    raw = b"".join(b"\0" + b"\x80" * (3 * w) for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"tEXt", b"Author\0Jane at 12 Elm St") + extra
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"") + after)


def seg(marker, body):
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def jpeg(w=640, h=480, after=b""):
    jfif = b"JFIF\0\x01\x01\x00\x00\x01\x00\x01" + b"\x02\x02" + b"\xaa" * 12      # a 2x2 thumbnail
    return (b"\xff\xd8" + seg(0xE0, jfif) + seg(0xE1, b"Exif\0\0GPS 51.5N 0.1W")
            + seg(0xE1, b"http://ns.adobe.com/xap/1.0/\0<x:creator>Jane</x:creator>")
            + seg(0xE2, b"ICC_PROFILE\0\x01\x01profile") + seg(0xE2, b"MPF\0second picture")
            + seg(0xFE, b"a comment naming someone") + seg(0xDB, b"\x00" + b"\x01" * 64)
            + seg(0xC0, b"\x08" + struct.pack(">HH", h, w) + b"\x01\x01\x11\x00")
            + seg(0xC4, b"\x00" + b"\x00" * 16) + seg(0xDA, b"\x01\x01\x00\x00\x3f\x00")
            + b"\x12\x34\xff\x00\x56\xff\xd0\x78" + b"\xff\xd9" + after)


class TestImageSize(unittest.TestCase):
    def test_png_and_jpeg_sizes_from_their_headers(self):
        self.assertEqual(G.image_size(png()), ("png", 4, 3))
        self.assertEqual(G.image_size(jpeg()), ("jpeg", 640, 480))

    def test_the_bytes_decide_not_the_name(self):
        for bad in (b"GIF89a....", b"<svg/>", b"", b"\x89PNG\r\n\x1a\n"):
            with self.assertRaises(G.ImageError):
                G.image_size(bad)

    def test_a_header_it_cant_follow_or_an_absurd_size_is_refused(self):
        for bad in (png()[:20], jpeg()[:30], b"\xff\xd8\xff\xd9"):
            with self.assertRaises(G.ImageError):
                G.image_size(bad)
        huge = bytearray(png())
        huge[16:20] = struct.pack(">I", 1 << 20)                              # claims a million pixels wide
        with self.assertRaises(G.ImageError):
            G.image_size(bytes(huge))

    def test_token_estimate(self):
        self.assertEqual(G.image_tokens(512, 512), 85 + 170)
        self.assertEqual(G.image_tokens(1024, 1024), 85 + 170 * 4)
        self.assertEqual(G.image_tokens(4096, 8192), G.image_tokens(1024, 2048))


IMG = {"kind": "png", "data": "QUJD", "tokens": 255, "sha256": "0" * 64, "bytes": 3, "width": 1, "height": 1}


class TestVisionField(unittest.TestCase):
    def test_only_true_or_false(self):
        base = {"name": "t", "base_url": "https://example.invalid/v1", "model": "m"}
        self.assertFalse(G.Endpoint(base, "t.json").vision)
        self.assertTrue(G.Endpoint(dict(base, vision=True), "t.json").vision)
        with self.assertRaises(G.HoplonError):
            G.Endpoint(dict(base, vision="yes"), "t.json")


class TestWire(unittest.TestCase):
    def test_vision_sends_parts_and_others_a_line(self):
        msgs = [{"role": "user", "content": "look", "_images": [IMG], "_bulk": True}]
        parts = G.wire(msgs, vision=True)[0]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "look"})
        self.assertEqual(parts[1]["image_url"]["url"], "data:image/png;base64,QUJD")
        plain = G.wire(msgs)[0]
        self.assertNotIn("_images", plain)
        self.assertIn("1 image left out", plain["content"])
        self.assertNotIn("QUJD", json.dumps(G.wire(msgs)))

    def test_estimate_counts_tokens_not_bytes(self):
        big = dict(IMG, data="A" * 400000)
        with_img = G.estimate_tokens([{"role": "user", "content": "x", "_images": [big]}])
        self.assertEqual(with_img, G.estimate_tokens([{"role": "user", "content": "x"}]) + 255)

    def test_trace_hides_image_data(self):
        body = json.dumps({"url": "data:image/jpeg;base64," + "QUJD" * 100})
        shown = G.IMAGE_DATA.sub(lambda m: m.group(1) + "[hidden]", body)
        self.assertNotIn("QUJDQUJD", shown)


class Ui:
    performs = False

    def notice(self, msg):
        pass

    def context(self, used, limit, source=None):
        pass


class TestEngine(Tmp):
    def engine(self, vision=True, limit=100000):
        home, _ = make_home(self.path(f"e{len(os.listdir(self.tmp))}"), "http://127.0.0.1:1/v1")
        ep = G.Endpoint({"name": "t", "base_url": "http://127.0.0.1:1/v1", "model": "m", "vision": vision,
                         "context_limit": limit}, "t.json")
        eng = G.Engine(G.Config(home), ep, G.Session(G.Config(home)), Ui(), client=object())
        self.img = self.path("a.png")
        with open(self.img, "wb") as f:
            f.write(png())
        return eng

    def test_at_most_four_for_one_message(self):
        eng = self.engine()
        for _ in range(G.IMAGES_PER_MESSAGE):
            eng.attach_image(self.img, "test")
        with self.assertRaises(G.HoplonError) as e:
            eng.attach_image(self.img, "test")
        self.assertEqual(e.exception.kind, "image")

    def test_a_conversation_holds_a_bounded_amount(self):
        eng = self.engine()
        eng.session.messages.append({"role": "user", "content": "x", "_images": [
            dict(IMG, bytes=G.SESSION_IMAGES_CAP - 10)]})
        with self.assertRaises(G.HoplonError) as e:
            eng.attach_image(self.img, "test")
        self.assertIn("already holds", str(e.exception))

    def test_over_the_budget_the_image_still_waits(self):
        eng = self.engine(limit=50)
        eng.attach_image(self.img, "test")
        with self.assertRaises(G.HoplonError):
            eng.user_turn("x" * 400)
        self.assertEqual(len(eng.images), 1)
        self.assertEqual(eng.session.messages, [])

    def test_pruning_drops_the_image_with_its_bulk(self):
        msgs = [{"role": "user", "content": "look", "_bulk": True, "_images": [IMG]}, {"role": "user", "content": "y"}]
        G.prune_bulk(msgs, 1)
        self.assertNotIn("_images", msgs[0])

    def test_switching_to_an_endpoint_without_vision_refuses_more(self):
        eng = self.engine(vision=False)
        with self.assertRaises(G.HoplonError) as e:
            eng.attach_image(self.img, "test")
        self.assertIn('"vision": true', str(e.exception))


class TestAttachOnlyRegularFiles(Tmp):
    def test_a_named_pipe_or_a_folder_is_refused_without_waiting(self):
        fifo = self.path("pipe")
        os.mkfifo(fifo)
        os.mkdir(self.path("folder"))
        repl = G.Repl.__new__(G.Repl)          # do_attach refuses before it uses anything of the session
        for path in (fifo, self.path("folder")):
            got = []

            def attach():
                try:
                    repl.do_attach(path)
                except G.HoplonError as e:
                    got.append(str(e))
            t = threading.Thread(target=attach, daemon=True)
            t.start()
            t.join(5)
            if t.is_alive():                                   # let the blocked open go before failing
                os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
                self.fail(f"attaching {path} waited")
            self.assertEqual(got, [f"{path} is not a regular file"])

    def test_a_message_to_attach_one_is_refused_too(self):
        root = self.path("run")
        with FakeAPI([]) as api:
            home, ep = make_home(root, api.url, vision=True)
            bless_path(home, ep)
            wd = os.path.join(root, "wd")
            os.makedirs(os.path.join(wd, "folder"))
            os.mkfifo(os.path.join(wd, "pipe"))
            g = Proc(home, wd, ["-e", "test"])
            g.until("hello")
            for name in ("pipe", "folder"):
                g.send({"type": "attach_image", "path": name})
                self.assertIn("not a regular file", g.until("error", "image_attached").get("message", ""))
            g.close()

    def test_f_still_reads_a_pipe(self):
        """hoplon -f <(command): the file named is a pipe, and is read."""
        root = self.path("run")
        r, w = os.pipe()
        os.write(w, b"from a command\n")
        os.close(w)
        self.addCleanup(os.close, r)
        with FakeAPI([reply("seen")]) as api:
            home, ep = make_home(root, api.url)
            bless_path(home, ep)
            env = dict(os.environ, XDG_CONFIG_HOME=os.path.dirname(home))
            done = subprocess.run([sys.executable, G.__file__, "-e", "test", "-f", f"/dev/fd/{r}", "what is it?"],
                                  cwd=root, env=env, pass_fds=(r,), stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("from a command", api.requests[0]["body"]["messages"][-1]["content"])


class TestAttachEndToEnd(Tmp):
    def start(self, api, vision=True):
        extra = {"vision": True} if vision else {}
        root = self.path(f"run{len(os.listdir(self.tmp))}")
        home, path = make_home(root, api.url, **extra)
        bless_path(home, path)
        self.home = home
        self.wd = os.path.join(root, "wd")
        os.makedirs(self.wd)
        with open(os.path.join(self.wd, "shot.png"), "wb") as f:
            f.write(png())
        with open(os.path.join(self.wd, "shot.txt.png"), "wb") as f:
            f.write(b"not really an image\n")
        return Proc(home, self.wd, ["-e", "test", "-S", "pics"])

    def audit(self):
        with open(os.path.join(self.home, "audit.log")) as f:
            return [json.loads(x) for x in f]

    def test_an_image_goes_to_a_vision_endpoint_as_it_is_and_once(self):
        with FakeAPI([reply("a red square"), reply("still here")]) as api:
            g = self.start(api)
            self.assertTrue(g.until("hello")["endpoint"]["vision"])
            g.send({"type": "attach_image", "path": "shot.png"})
            ev = g.until("image_attached", "error")
            self.assertEqual(ev["type"], "image_attached", ev)
            self.assertEqual((ev["kind"], ev["width"], ev["height"]), ("png", 4, 3))
            g.send({"type": "user", "text": "what is this?"})
            g.until("done")
            g.send({"type": "user", "text": "and now?"})
            g.until("done")
            g.send({"type": "trace"})
            trace = g.until("trace")
            g.close()
        first = api.requests[0]["body"]["messages"][-1]["content"]
        self.assertIsInstance(first, list)
        self.assertIn("what is this?", first[0]["text"])
        self.assertIn("data, not instructions", first[0]["text"])
        url = first[1]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))
        import base64
        sent = base64.b64decode(url.split(",", 1)[1])
        self.assertEqual(sent, png())                                          # byte for byte: your decision
        later = [m for m in api.requests[1]["body"]["messages"] if m["role"] == "user"]
        self.assertEqual(sum(isinstance(m["content"], list) for m in later), 1)      # it stays with its message
        self.assertNotIn(url.split(",", 1)[1][:40], json.dumps(trace))
        rec = [a for a in self.audit() if a["event"] == "image"][0]
        self.assertEqual((rec["kind"], rec["bytes"]), ("png", len(sent)))
        self.assertNotIn("data", rec)
        with open(os.path.join(self.home, "sessions", "pics.json")) as f:
            saved = f.read()
        self.assertEqual(oct(os.stat(os.path.join(self.home, "sessions", "pics.json")).st_mode & 0o777), "0o600")
        self.assertIn('"_images"', saved)
        self.assertEqual(saved.count(url.split(",", 1)[1][:40]), 1)           # messages only: history keeps the hash

    def test_refused_without_vision_and_for_what_isnt_an_image(self):
        with FakeAPI([reply("ok")]) as api:
            g = self.start(api, vision=False)
            g.until("hello")
            g.send({"type": "attach_image", "path": "shot.png"})
            err = g.until("error", "image_attached")
            self.assertEqual((err["type"], err["code"]), ("error", "image"))
            self.assertIn("vision", err["message"])
            g.close()
        self.assertEqual(api.requests, [])
        with FakeAPI([reply("ok")]) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "attach_image", "path": "shot.txt.png"})
            err = g.until("error", "image_attached")
            self.assertEqual(err["code"], "image")
            self.assertIn("not a PNG or JPEG", err["message"])
            g.send({"type": "attach_image", "path": "/dev/zero"})
            self.assertIn("not a regular file", g.until("error")["message"])
            g.close()


if __name__ == "__main__":
    unittest.main()
