"""Allowing a file during a work session in a temporary tree: a write the list alone refuses asks the user (allow the
file, allow its folder, or no), `work_allow` does it without the model, and nothing the model can call widens the list.
Run: python3 -m unittest discover -s tests"""

import contextlib
import io
import os
import sys
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G  # noqa: E402
import test_work  # noqa: E402
import test_work_setup  # noqa: E402
from test_sandbox_runner import FakePodman  # noqa: E402

FILES = {"a.txt": "hi\n", "b.txt": "bee\n", "docs/d1.txt": "one\n", "docs/d2.txt": "two\n", "src/s.txt": "old\n",
         "locked.txt": "keep\n", ".hoplon/read-only": "locked.txt\n", ".secret-notes": "x\n"}


class AllowBase(FakePodman):
    audit, approve = test_work.WorkTest.audit, test_work.WorkTest.approve
    ended = test_work.WorkTest.ended

    def start(self, api, work=None, **kw):
        """These sessions start from "r ./" (the profile asks for nothing writable by default) and mark what they
        test with: the tests are about what a list that doesn't allow a path refuses, not about hoplon's default."""
        return test_work.WorkTest.start(self, api, {"writable": []} if work is None else work, **kw)
    tool_replies = test_work.WorkTest.tool_replies

    def setUp(self):
        super().setUp()
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def begin(self, g, writable="w src/\n"):
        """The session, started in a temporary tree with only what `writable` marks."""
        g.send({"type": "work", "task": "t"})
        err = g.until("error")
        self.assertEqual(err["code"], "work_setup")
        sc = err["setup"]["scratch"]
        g.send({"type": "work", "task": "t", "setup": {"mode": "scratch", "list": sc["list"] + writable}})
        self.assertEqual(g.until("work")["state"], "started")
        self.approve(g)

    def card(self, g, kind="allow"):
        """The next proposal that waits for an answer."""
        while True:
            p = g.until("proposal")
            if not p.get("auto"):
                self.assertEqual(p["kind"], kind, p)
                return p

    def answer(self, g, p, decision, **extra):
        g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": decision, **extra})

    def allowed(self, g):
        """The next work event that says a path was allowed."""
        ev = g.until("work")
        while ev["state"] != "allowed":
            ev = g.until("work")
        return ev

    def finish(self, g):
        ended = self.ended(g)
        g.until("done")
        return ended


class TestAllow(AllowBase):
    def run_session(self, turns, steps, writable="w src/\n"):
        root = self.project(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            self.begin(g, writable)
            steps(g)
            ended = self.finish(g)
            g.send({"type": "merge"})
            merged = g.until("merge")
            g.close()
        return root, api, ended, merged

    def test_a_refused_write_asks_and_no_leaves_the_file_unwritten(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="no", reason="r"),
                 call("edit_file", path="src/s.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            p = self.card(g)
            seen.append(p)
            self.answer(g, p, "decline")

        root, api, ended, merged = self.run_session(turns, steps)
        p = seen[0]
        self.assertEqual((p["path"], p["tool"], p["folder"], p["writable"]), ("a.txt", "edit_file", "./", ["src/"]))
        told = [t for t in self.tool_replies(api) if "a.txt" in t]
        self.assertTrue(any("declined by the user" in t and "a.txt is read-only in this work session and stays so" in t
                            and "don't suggest ending the session" in t for t in told), told)
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")
        self.assertEqual(sorted(rel for _, rel in merged["copied"]), ["src/s.txt"])      # never allowed: not copied
        self.assertEqual([r for r in self.audit() if r["event"] == "work_allow"], [])

    def test_allowing_a_file_is_not_allowing_its_neighbours_and_a_folder_covers_new_files(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="docs/d1.txt", old_text="one", new_text="1", reason="r"),   # asks: allow the file
                 call("edit_file", path="docs/d1.txt", old_text="1", new_text="uno", reason="r"),   # applies, no ask
                 call("edit_file", path="docs/d2.txt", old_text="two", new_text="2", reason="r"),   # a neighbour: asks
                 call("edit_file", path="docs/d2.txt", old_text="2", new_text="dos", reason="r"),   # the folder now
                 call("write_file", path="docs/new.txt", content="made\n", reason="r"),             # the folder: no ask
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            p = self.card(g)
            seen.append(p)
            self.assertEqual((p["path"], p["folder"]), ("docs/d1.txt", "docs/"))
            self.answer(g, p, "accept", scope="file")
            p = self.card(g)
            seen.append(p)
            self.assertEqual(p["path"], "docs/d2.txt")
            self.assertEqual(p["writable"], ["src/", "docs/d1.txt"])
            self.answer(g, p, "accept", scope="folder")

        root, api, ended, merged = self.run_session(turns, steps)
        self.assertEqual(len(seen), 2)                      # the second edit of d1 and the new file never asked
        told = self.tool_replies(api)
        self.assertTrue(any("the user allowed docs/d1.txt" in t and "Your edit_file went ahead" in t for t in told))
        self.assertFalse(any("Make your edit_file again" in t for t in told), told)
        self.assertTrue(any("the user allowed docs/" in t for t in told))
        self.assertEqual(sorted(rel for _, rel in merged["copied"]), ["docs/d1.txt", "docs/d2.txt", "docs/new.txt"])
        with open(os.path.join(root, "docs", "new.txt")) as f:
            self.assertEqual(f.read(), "made\n")
        for name, text in (("d1", "uno\n"), ("d2", "dos\n")):
            with open(os.path.join(root, "docs", name + ".txt")) as f:
                self.assertEqual(f.read(), text)
        self.assertEqual(ended["scratch"]["folder"], os.path.realpath(root))

    def test_the_allowed_call_goes_ahead_as_the_allow_and_only_that_call_and_path(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("write_file", path="docs/d1.txt", content="made\n", reason="r"),   # asks: allowed as a file
                 call("write_file", path="docs/d2.txt", content="other\n", reason="r"),  # not allowed: asks again
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            p = self.card(g)
            seen.append(p)
            self.answer(g, p, "accept", scope="file")
            p = self.card(g)
            seen.append(p)
            self.assertEqual(p["path"], "docs/d2.txt")       # allowing d1.txt didn't allow its neighbour
            self.assertEqual(p["writable"], ["src/", "docs/d1.txt"])
            self.answer(g, p, "decline")

        root, api, ended, merged = self.run_session(turns, steps)
        told = self.tool_replies(api)
        self.assertTrue(any("the user allowed docs/d1.txt" in t and "Your write_file went ahead" in t for t in told), told)
        self.assertFalse(any("Make your write_file again" in t for t in told), told)
        self.assertEqual(sorted(rel for _, rel in merged["copied"]), ["docs/d1.txt"])
        with open(os.path.join(root, "docs", "d1.txt")) as f:
            self.assertEqual(f.read(), "made\n")
        with open(os.path.join(root, "docs", "d2.txt")) as f:
            self.assertEqual(f.read(), "two\n")
        got = [r for r in self.audit() if r["event"] == "work_allow"]
        self.assertEqual([(r["path"], r["scope"], r["writable"]) for r in got], [("docs/d1.txt", "file", ["src/", "docs/d1.txt"])])
        # the call that went ahead is in the log as any call in the copy is: proposed, and approved by the rule
        auto = [r for r in self.audit() if r["event"] == "decision" and r.get("by") == "work_copy"]
        self.assertTrue(auto, "the call that went ahead is logged as approved by work_copy")

    def test_an_allowed_call_that_would_ask_is_left_to_the_model_to_make_again(self):
        secret = "API_KEY=sk-abcdefghijklmnopqrstuv\n"
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("write_file", path="a.txt", content=secret, reason="r"),    # allowed, but its text looks secret
                 call("write_file", path="a.txt", content=secret, reason="r"),    # told to make it again: it asks
                 call("edit_file", path="src/s.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            self.answer(g, self.card(g), "accept")
            p = self.card(g, "write")                         # the secret check still asks, as it always did
            seen.append(p)
            self.answer(g, p, "decline")

        root, api, ended, merged = self.run_session(turns, steps)
        self.assertEqual(len(seen), 1)
        told = self.tool_replies(api)
        self.assertTrue(any("the user allowed a.txt" in t and "Make your write_file again" in t for t in told), told)
        self.assertFalse(any("went ahead" in t for t in told), told)
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")

    def test_every_widening_is_logged_as_the_users(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="no", reason="r"),
                 call("edit_file", path="b.txt", old_text="bee", new_text="b", reason="r"),   # a card: the session waits on it
                 call("finish_item", n=1, summary="s"), reply("Done.")]

        def steps(g):
            p = self.card(g)
            self.answer(g, p, "accept")                     # no scope: the file
            self.assertEqual(self.allowed(g)["allowed"], "a.txt")
            hold = self.card(g)                              # b.txt asks: the session waits on it
            g.send({"type": "work_allow", "path": "docs/"})
            ev = self.allowed(g)
            self.assertEqual((ev["allowed"], ev["writable"]), ("docs/", ["src/", "a.txt", "docs/"]))
            self.answer(g, hold, "decline")

        self.run_session(turns, steps)
        got = [r for r in self.audit() if r["event"] == "work_allow"]
        self.assertEqual([(r["path"], r["scope"], r["by"], r["source"]) for r in got],
                         [("a.txt", "file", "user", "card"), ("docs", "folder", "user", "wrapper")])
        self.assertEqual(got[1]["writable"], ["src/", "a.txt", "docs/"])
        self.assertTrue(got[0]["id"].startswith("p"))
        decisions = [r for r in self.audit() if r["event"] == "decision" and r["id"] == got[0]["id"]]
        self.assertEqual([d["decision"] for d in decisions], ["accept"])

    def test_the_model_cant_widen_the_list_by_any_tool(self):
        names = ("allow", "work_allow", "allow_path", "propose_allow", "propose_command")
        turns = [call("propose_work_plan", goal="g", items=["one"])] + \
                [call(n, path="a.txt", folder="./", reason="r") for n in names] + \
                [call("edit_file", path="a.txt", old_text="hi", new_text="no", reason="r"),   # still asks
                 call("edit_file", path="src/s.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]

        def steps(g):
            self.answer(g, self.card(g), "decline")

        root, api, ended, merged = self.run_session(turns, steps)
        told = self.tool_replies(api)
        for n in names[:4]:
            self.assertTrue(any(f"unknown tool '{n}'" in t for t in told), (n, told))
        self.assertEqual(sorted(rel for _, rel in merged["copied"]), ["src/s.txt"])
        offered = {t["function"]["name"] for t in api.requests[0]["body"]["tools"]}
        self.assertFalse(offered & set(names[:4]), offered)
        self.assertNotIn("allow", G.BY_TOOL)
        self.assertEqual([r for r in self.audit() if r["event"] == "work_allow"], [])
        with self.assertRaises(ValueError):                  # and the kind can't be built from a call
            G.Engine.build_allow(mock.Mock(), "p1", "c1", {}, "", "allow")

    def test_what_has_its_own_rules_stays_refused_after_a_folder_is_allowed(self):
        secret = "API_KEY=sk-abcdefghijklmnopqrstuv\n"
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="b.txt", old_text="bee", new_text="b", reason="r"),     # asks: the session waits
                 call("write_file", path="locked.txt", content="no\n", reason="r"),       # the read-only list
                 call("write_file", path=".git/config", content="x\n", reason="r"),       # .git
                 call("write_file", path=".hidden", content="x\n", reason="r"),           # hidden
                 call("write_file", path="notes.txt", content=secret, reason="r"),        # secret-looking
                 call("edit_file", path="a.txt", old_text="hi", new_text="ok", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            hold = self.card(g)
            g.send({"type": "work_allow", "path": "./"})                      # the whole folder
            self.assertEqual(self.allowed(g)["writable"], ["src/", "./"])
            self.answer(g, hold, "decline")
            while True:                                                       # nothing else may be offered
                ev = g.until("proposal")
                if ev["kind"] == "finish":
                    break
                if not ev.get("auto"):
                    seen.append((ev["kind"], ev.get("path")))
                    self.answer(g, ev, "decline")

        root, api, ended, merged = self.run_session(turns, steps)
        self.assertEqual(seen, [("write", ".hidden"), ("write", "notes.txt")])      # their own cards, as before
        told = self.tool_replies(api)
        self.assertTrue(any("locked.txt" in t and "read-only" in t.lower() for t in told), told)
        self.assertTrue(any("nothing under .git can be written" in t for t in told), told)
        self.assertEqual(sorted(rel for _, rel in merged["copied"]), ["a.txt"])
        for rel in (".hidden", "notes.txt", ".git/config"):
            self.assertFalse(os.path.exists(os.path.join(root, rel)), rel)
        with open(os.path.join(root, "locked.txt")) as f:
            self.assertEqual(f.read(), "keep\n")

    def test_work_allow_refuses_what_may_not_be_allowed_and_a_missing_folder(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
call("edit_file", path="b.txt", old_text="bee", new_text="b", reason="r"),   # a card: the session waits on it
                 call("edit_file", path="src/s.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]

        def steps(g):
            hold = self.card(g)
            for path in (".secret-notes", ".git/", ".hoplon/memory/x", "locked.txt", "../x", "nowhere/new.txt",
                         "/etc/passwd"):
                g.send({"type": "work_allow", "path": path})
                err = g.until("error")
                self.assertEqual(err["code"], "work_allow", (path, err))
            g.send({"type": "work_allow", "path": "docs/brand-new.txt"})      # a new file in a folder that is there
            self.assertEqual(self.allowed(g)["allowed"], "docs/brand-new.txt")
            g.send({"type": "work_allow"})
            self.assertEqual(g.until("error")["code"], "bad_message")
            self.answer(g, hold, "decline")

        root, api, ended, merged = self.run_session(turns, steps)
        got = [r["path"] for r in self.audit() if r["event"] == "work_allow"]
        self.assertEqual(got, ["docs/brand-new.txt"])

    def test_a_file_whose_contents_look_secret_is_refused_like_a_secret_name(self):
        """`:work allow settings.txt` says no, as `.secret-notes` does (issue 47): a work copy asks about every change to
        it and never copies it back, so a list line for it would only mislead. The same on the model's card."""
        files = dict(FILES, **{"settings.txt": "password = hunter2xyz\n"})
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="b.txt", old_text="bee", new_text="b", reason="r"),   # a card: the session waits
                 call("write_file", path="settings.txt", content="x\n", reason="r"),
                 call("edit_file", path="src/s.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        root = self.project(files)
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            self.begin(g)
            hold = self.card(g)
            g.send({"type": "work_allow", "path": "settings.txt"})
            err = g.until("error")
            self.assertEqual(err["code"], "work_allow")
            self.assertIn("settings.txt can't be allowed", err["message"])
            self.assertIn("contents look like they hold secrets", err["message"])
            g.send({"type": "work_allow", "path": "docs/d1.txt"})              # an ordinary file still can be
            self.assertEqual(self.allowed(g)["allowed"], "docs/d1.txt")
            self.answer(g, hold, "decline")
            self.finish(g)
            g.close()
        told = self.tool_replies(api)                                          # no card was asked; the model is told no
        self.assertTrue(any("settings.txt" in t and "can't allow it either" in t for t in told), told)
        self.assertFalse(any("hunter2xyz" in t or "look like" in t for t in told), told)
        self.assertEqual([r["path"] for r in self.audit() if r["event"] == "work_allow"], ["docs/d1.txt"])

    def test_a_file_marked_as_holding_no_secrets_can_be_allowed(self):
        text = "password = hunter2xyz\n"
        root = self.project(dict(FILES, **{"settings.txt": text}))
        with FakeAPI([call("propose_work_plan", goal="g", items=["one"]), reply("x")]) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "not_secret", "marks": [{"path": "settings.txt", "sha256": G.text_digest(text)}]})
            self.assertEqual(g.until("not_secret")["marked"], [{"path": "settings.txt", "sha256": G.text_digest(text)}])
            self.begin(g)
            g.send({"type": "work_allow", "path": "settings.txt"})
            self.assertEqual(self.allowed(g)["allowed"], "settings.txt")
            g.send({"type": "work_end"})
            g.close()

    def test_a_hidden_file_or_a_read_only_one_is_refused_without_a_card(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("write_file", path="locked.txt", content="no\n", reason="r"),
                 call("write_file", path=".secret-notes", content="x\n", reason="r"),
                 call("edit_file", path="src/s.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        root, api, ended, merged = self.run_session(turns, lambda g: None)    # no card: nothing waits for an answer
        told = self.tool_replies(api)
        self.assertTrue(any("locked.txt" in t for t in told))
        self.assertTrue(any(".secret-notes" in t and "can't allow it either" in t and "hidden and secret-looking" in t
                            for t in told), told)

    def test_in_a_git_repository_there_is_no_list_to_widen(self):
        root = self.project({"a.txt": "hi\n"})
        test_work.git(root, "init", "-q", "-b", "main")
        test_work.git(root, "add", "-A")
        test_work.git(root, "commit", "-q", "-m", "start")
        with FakeAPI([call("propose_work_plan", goal="g", items=["one"]), reply("x")]) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "work", "task": "t"})
            self.approve(g)
            g.send({"type": "work_allow", "path": "a.txt"})
            self.assertEqual(g.until("error")["code"], "work_allow")
            g.send({"type": "work_end"})
            g.close()


class TestAllowScope(unittest.TestCase):
    def test_a_folder_scope_without_a_folder_is_declined(self):
        ui = G.JsonUI.__new__(G.JsonUI)
        sent = []
        ui.emit = sent.append
        ui.error = lambda msg, code="error": sent.append(("error", code))
        p = G.Proposal("p1", "allow", "c1", path="a.txt", tool="edit_file", folder=None, writable=[])
        msgs = []

        def read():
            if msgs:
                return None
            msgs.append(1)
            return {"type": "decision", "id": "p1", "digest": p.digest, "decision": "accept", "scope": "folder"}
        ui.read = read
        ui.engine = None
        ui.again = []
        ui.decide([p])
        self.assertEqual(p.decision, "decline")
        self.assertIn(("error", "bad_message"), sent)


class TestRepl(unittest.TestCase):
    def repl(self, **work):
        eng = types.SimpleNamespace(work=None, allowed=[], end_work=lambda why: None, pending_memories_ready=[])
        eng.allow_path = lambda path, folder, source: eng.allowed.append((path, folder, source)) or path
        r = types.SimpleNamespace(e=eng, review_pending_memories=lambda: None)
        return r, eng

    def test_work_allow_in_the_repl_allows_one_word_and_a_task_is_still_a_task(self):
        r, eng = self.repl()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            G.Repl.do_work(r, "allow src/")                       # none on: it says so
        self.assertIn("no work session is on", out.getvalue())
        self.assertEqual(eng.allowed, [])
        eng.work = types.SimpleNamespace()
        with contextlib.redirect_stdout(out):
            G.Repl.do_work(r, "allow src/")
            G.Repl.do_work(r, "allow a.txt")
        self.assertEqual(eng.allowed, [("src/", True, ":work allow"), ("a.txt", False, ":work allow")])
        self.assertIsNone(G.allow_arg("allow users to log in"))
        self.assertEqual(G.allow_arg('allow "my dir/"'), "my dir/")

    def test_the_card_in_the_repl_offers_this_file_its_folder_or_no(self):
        for keys, want in ((["y"], ("accept", "file")), (["f"], ("accept", "folder")), (["n"], ("decline", "file")),
                           (["f"], ("accept", "folder")), ([""], ("decline", "file"))):
            with mock.patch("builtins.input", side_effect=keys):
                self.assertEqual(G.ask_allow_choice("Allow p1?", "docs/"), want, keys)
        with mock.patch("builtins.input", side_effect=["f"]):               # no folder offered: f is no
            self.assertEqual(G.ask_allow_choice("Allow p1?", None), ("decline", "file"))

    def test_the_allow_card_says_the_call_goes_ahead_at_once_in_the_repl_and_the_tui(self):
        """perform_allow calls go_ahead, so neither card may say the model changes nothing until it asks again."""
        p = G.Proposal("p1", "allow", "tc", path="a.txt", tool="write_file", reason="r", writable=["src/"], folder=None)
        out = io.StringIO()
        with mock.patch.object(G, "ask_allow_choice", return_value=("decline", "file")):
            G.TtyUI(out).decide([p])
        repl = " ".join(out.getvalue().split())
        from test_tui import C  # noqa: E402
        tui = " ".join(C.Card(p.event()).full_text().split())
        for shown in (repl, tui):
            self.assertIn("goes ahead at once if the rules approve it without asking", shown)
            self.assertNotIn("changes nothing until it asks again", shown)
            self.assertNotIn("then makes its change again", shown)


class TestScratchRules(unittest.TestCase):
    def test_allow_replaces_an_equal_rule_and_a_longer_rule_still_wins(self):
        s = G.Scratch("/h", "/f", [("r", "", True), ("-", "data", True)], "base")
        self.assertFalse(s.writable("a.txt"))
        s.allow("a.txt", False)
        self.assertTrue(s.writable("a.txt"))
        self.assertFalse(s.writable("b.txt"))                                # not its neighbour
        s.allow("", True)                                                    # the whole folder: replaces r ./
        self.assertEqual([r for r in s.rules if r[1] == ""], [("w", "", True)])
        self.assertTrue(s.writable("b.txt"))
        self.assertFalse(s.writable("data/x"))                               # the longer rule still wins
        self.assertEqual(s.writable_paths(), ["a.txt", "./"])


if __name__ == "__main__":
    unittest.main()
