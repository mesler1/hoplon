"""Offline tests for how file proposals are approved and applied. Run: python3 -m unittest discover -s tests"""

import io
import os
import sys
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_hoplon as T  # noqa: E402
from fakeapi import FakeAPI, call, calls, reply  # noqa: E402

GENERIC = "declined by the user"


class Approvals(T.Tmp):
    def start(self, api, *args):
        home, path = T.make_home(self.tmp, api.url)
        T.bless_path(home, path)
        self.wd = self.path("wd")
        os.makedirs(self.wd, exist_ok=True)
        return T.Proc(home, self.wd, ["-e", "test"] + list(args))

    def put(self, name, text):
        with open(os.path.join(self.wd, name), "w") as f:
            f.write(text)

    def get(self, name):
        with open(os.path.join(self.wd, name)) as f:
            return f.read()

    def tool_results(self, api):
        return [m["content"] for m in api.requests[-1]["body"]["messages"] if m["role"] == "tool"]

    def edit_once(self, turn, *args, setup=()):
        """Run one edit proposal that cannot be previewed; return (tool result, events)."""
        self.setUp()                                    # a fresh directory and config per run
        with FakeAPI([turn, reply("ok")]) as api:
            g = self.start(api, *args)
            for name, text in setup:
                self.put(name, text)
            g.send({"type": "user", "text": "edit"})
            g.until("done")
            g.close()
            self.assertFalse([e for e in g.events if e["type"] == "proposal"])
            (result,) = self.tool_results(api)
            return result, g.events


class TestEditDisclosure(Approvals):
    def mismatches(self, path):
        return [call("edit_file", path=path, old_text="nope", new_text="x", reason="r"),     # not found
                call("edit_file", path=path, old_text="a", new_text="x", reason="r")]        # ambiguous

    def test_hidden_file_with_coding_off_gives_only_the_generic_result(self):
        for turn in self.mismatches(".env"):
            result, events = self.edit_once(turn, setup=[(".env", "TOKEN=aaa\n")])
            self.assertEqual(result, GENERIC)
            notes = [e["message"] for e in events if e["type"] == "notice"]
            self.assertTrue(any("not applied" in n and "appears" in n for n in notes), notes)  # the user is told

    def test_missing_hidden_file_gives_the_same_result(self):
        result, _ = self.edit_once(call("edit_file", path=".nope", old_text="a", new_text="b", reason="r"))
        self.assertEqual(result, GENERIC)

    def test_plain_file_with_coding_off_gives_only_the_generic_result(self):
        result, _ = self.edit_once(self.mismatches("a.txt")[1], setup=[("a.txt", "aaa\n")])
        self.assertEqual(result, GENERIC)

    def test_hidden_file_with_coding_on_gives_only_the_generic_result(self):
        result, _ = self.edit_once(self.mismatches(".env")[0], "--coding", setup=[(".env", "TOKEN=aaa\n")])
        self.assertEqual(result, GENERIC)

    def test_authorized_read_keeps_the_detail(self):
        result, _ = self.edit_once(self.mismatches("a.txt")[1], "--coding", setup=[("a.txt", "aaa\n")])
        self.assertIn("appears 3 times in a.txt", result)
        result, _ = self.edit_once(self.mismatches("a.txt")[0], "--coding", setup=[("a.txt", "aaa\n")])
        self.assertIn("appears 0 times in a.txt", result)

    def test_edit_that_can_be_previewed_still_asks(self):
        with FakeAPI([call("edit_file", path=".env", old_text="aaa", new_text="bbb", reason="r"), reply("ok")]) as api:
            g = self.start(api)
            self.put(".env", "TOKEN=aaa\n")
            g.send({"type": "user", "text": "edit"})
            p = g.until("proposal")
            self.assertEqual(p["kind"], "edit")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            self.assertEqual(self.get(".env"), "TOKEN=bbb\n")


class TestStaleApprovals(Approvals):
    def test_two_writes_to_one_path_second_is_refused(self):
        turns = [calls(("write_file", {"path": "x.txt", "content": "first\n", "reason": "r"}),
                       ("write_file", {"path": "x.txt", "content": "second\n", "reason": "r"})),
                 reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.send({"type": "user", "text": "go"})
            p1, p2 = g.until("proposal"), g.until("proposal")
            for p in (p1, p2):
                g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            self.assertEqual(self.get("x.txt"), "first\n")
            first, second = self.tool_results(api)
            self.assertIn("wrote x.txt", first)
            self.assertEqual(second, "not applied: your earlier change in this reply changed x.txt after this one "
                                     "was made; read it, then propose this change again against what is there now")
            results = [e for e in g.events if e["type"] == "result"]
            self.assertEqual([r["status"] for r in results], ["ok", "error"])
            self.assertEqual(results[1]["detail"], "an earlier change in this reply changed x.txt, so nothing was "
                                                   "written")      # not you: the message mustn't say you did

    def two_edits(self, first, second, text="one\ntwo\n", path="x.txt", *more, args=("--coding",)):
        """Edits to path in one reply (first, second, then any more), all accepted, in coding mode unless args say
        otherwise: (path after, the results the model got, the result events). An edit is (old_text, new_text), or
        ("delete",) to delete the file."""
        def tool(e):
            return (("delete_file", {"path": path, "reason": "r"}) if e == ("delete",) else
                    ("edit_file", {"path": path, "old_text": e[0], "new_text": e[1], "reason": "r"}))
        edits = (first, second) + more
        with FakeAPI([calls(*(tool(e) for e in edits)), reply("ok")]) as api:
            g = self.start(api, *args)
            self.put(path, text)
            g.send({"type": "user", "text": "go"})
            for _ in edits:
                p = g.until("proposal")
                g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            after = self.get(path) if os.path.exists(os.path.join(self.wd, path)) else None
            return after, self.tool_results(api), [e for e in g.events if e["type"] == "result"]

    def test_two_edits_to_one_file_in_one_reply_both_apply(self):
        text, (first, second), results = self.two_edits(("one", "ONE"), ("two", "TWO"))
        self.assertEqual(text, "ONE\nTWO\n")
        self.assertEqual((first, second), ("edited x.txt", "edited x.txt"))
        self.assertEqual([r["status"] for r in results], ["ok", "ok"])
        self.assertEqual(results[1]["detail"], "edited x.txt, on top of the change before it")

    def test_an_edit_lands_where_it_was_shown_though_its_text_now_appears_twice(self):
        text, _, results = self.two_edits(("one", "two"), ("two", "three"))
        self.assertEqual(text, "two\nthree\n")
        self.assertEqual([r["status"] for r in results], ["ok", "ok"])

    def test_an_edit_whose_text_an_earlier_one_replaced_is_refused_not_moved(self):
        # The second was shown changing dev's "off"; after the first, the only "off" is prod's. It must not go there.
        text, (_, second), results = self.two_edits(("dev=off\nprod=on", "dev=on\nprod=off"), ("off", "disabled"),
                                                    text="dev=off\nprod=on\n")
        self.assertEqual(text, "dev=on\nprod=off\n")
        self.assertIn("an earlier change in this reply replaced part of the text this edit replaces", second)
        self.assertEqual([r["status"] for r in results], ["ok", "error"])

    def test_edits_out_of_order_all_land(self):
        text, _, results = self.two_edits(("c", "C3"), ("a", "A1"), "a\nb\nc\n", "x.txt", ("b", "B22"))
        self.assertEqual(text, "A1\nB22\nC3\n")
        self.assertEqual([r["status"] for r in results], ["ok", "ok", "ok"])

    def test_an_edit_after_a_delete_is_refused_and_says_why(self):
        text, (_, second), results = self.two_edits(("delete",), ("one", "ONE"))
        self.assertIsNone(text)
        self.assertTrue(second.startswith("not applied: your earlier change in this reply changed x.txt"), second)
        self.assertEqual([r["status"] for r in results], ["ok", "error"])

    def test_a_file_the_model_may_not_read_gets_no_edit_on_top(self):
        # Where it went, or didn't, could tell the model something about a file it may not read: a hidden one, or
        # any file with coding mode off (next test).
        text, (_, second), _ = self.two_edits(("A=1", "A=3"), ("B=2", "B=4"), "A=1\nB=2\n", ".env")
        self.assertEqual(text, "A=3\nB=2\n")
        self.assertTrue(second.startswith("not applied: your earlier change in this reply changed .env"), second)

    def test_with_coding_mode_off_no_edit_goes_on_top(self):
        text, (_, second), _ = self.two_edits(("A=1", "A=3"), ("B=2", "B=4"), "A=1\nB=2\n", args=())
        self.assertEqual(text, "A=3\nB=2\n")
        self.assertTrue(second.startswith("not applied: your earlier change in this reply changed x.txt"), second)

    def engine(self):
        """An Engine in-process, working in self.wd."""
        self.wd = self.path("wd")
        os.makedirs(self.wd, exist_ok=True)
        cfg = T.G.Config(os.path.join(self.tmp, "home", "hoplon"))
        cfg.ensure()
        ep = T.G.Endpoint({"name": "t", "base_url": "https://llm.invalid/v1", "model": "m"}, "t.json")
        here = os.getcwd()
        os.chdir(self.wd)
        self.addCleanup(os.chdir, here)
        return T.G.Engine(cfg, ep, T.G.Session(cfg), T.G.PlainUI(io.StringIO()))

    def test_a_save_of_yours_just_after_hoplons_write_is_not_taken_for_hoplons(self):
        eng = self.engine()
        self.put("x.txt", "yours\n")
        T.G.Gate.left(eng, "x.txt", "what hoplon wrote\n")       # the file doesn't hold what hoplon wrote
        self.assertFalse(T.G.Gate.changed_by_us(eng, "x.txt"))
        T.G.Gate.left(eng, "x.txt", "yours\n")
        self.assertTrue(T.G.Gate.changed_by_us(eng, "x.txt"))
        with mock.patch.object(T.G.os, "getuid", return_value=os.getuid() + 1):   # the same bytes, another's file
            T.G.Gate.left(eng, "x.txt", "yours\n")
        self.assertFalse(T.G.Gate.changed_by_us(eng, "x.txt"))

    def test_an_edit_after_a_change_of_yours_still_says_you_changed_it(self):
        eng = self.engine()
        self.put("x.txt", "one\ntwo\n")
        p1, p2 = (T.G.Gate.build_edit(eng, f"p{n}", f"c{n}", {"path": "x.txt", "old_text": a, "new_text": b},
                                      "r", "edit_file") for n, a, b in ((1, "one", "ONE"), (2, "two", "TWO")))
        self.assertEqual(eng.perform_file(p1), "edited x.txt")
        self.put("x.txt", "ONE\ntwo\nmine\n")          # you change it after hoplon's first edit
        self.assertIn("changed since the user reviewed", eng.perform_file(p2))
        self.assertEqual(self.get("x.txt"), "ONE\ntwo\nmine\n")

    def test_write_to_file_modified_after_preview_is_refused(self):
        with FakeAPI([call("write_file", path="x.txt", content="mine\n", reason="r"), reply("ok")]) as api:
            g = self.start(api)
            self.put("x.txt", "old\n")
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            self.put("x.txt", "edited in an editor\n")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            self.assertEqual(self.get("x.txt"), "edited in an editor\n")
            self.assertIn("changed since the user reviewed", self.tool_results(api)[0])

    def test_new_file_that_appears_after_preview_is_refused(self):
        with FakeAPI([call("write_file", path="x.txt", content="mine\n", reason="r"), reply("ok")]) as api:
            g = self.start(api)
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            self.put("x.txt", "someone else\n")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            self.assertEqual(self.get("x.txt"), "someone else\n")
            self.assertIn("changed since the user reviewed", self.tool_results(api)[0])

    def test_edit_of_file_modified_after_preview_is_refused(self):
        with FakeAPI([call("edit_file", path="x.txt", old_text="one", new_text="two", reason="r"), reply("ok")]) as api:
            g = self.start(api)
            self.put("x.txt", "one\n")
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            self.put("x.txt", "one\nplus a line\n")           # old_text still matches once; the file differs
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            self.assertEqual(self.get("x.txt"), "one\nplus a line\n")
            self.assertIn("changed since the user reviewed", self.tool_results(api)[0])

    def test_unchanged_target_is_applied(self):
        with FakeAPI([call("write_file", path="x.txt", content="new\n", reason="r"), reply("ok")]) as api:
            g = self.start(api)
            self.put("x.txt", "old\n")
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            self.assertEqual(self.get("x.txt"), "new\n")


if __name__ == "__main__":
    unittest.main()
