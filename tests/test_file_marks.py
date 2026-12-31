"""Write marks in the files pane (issue 9, part 2): each entry hoplon lists says what the gate would do to it now (w
writable, r read-only, ! always hidden; d, data, is reserved and never given), a folder has one mark when everything in
it shares it, and a work session's changed files say so. Display only: nothing here or in the pane changes a mark.

Run: python3 -m unittest tests.test_file_marks
"""

import importlib.machinery
import importlib.util
import os
import shutil
import sys
import tempfile
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tui"))
from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_sandbox_runner import FakePodman  # noqa: E402
import test_hoplon as T  # noqa: E402
import test_work  # noqa: E402

G = T.G


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


P = load("files_pane_for_marks", os.path.join(REPO, "tui", "files.py"))


class Probe(G.Gate):
    """A gate with just what listing and marking need: a folder, maybe a work session's list, a profile."""

    def __init__(self, root, read_only=(), list_rules=None):
        self.wd = G.Workdir(root)
        self.profile = types.SimpleNamespace(read_only=list(read_only))
        self.cfg = types.SimpleNamespace(not_secret=lambda: {})
        self.secrets = lambda: []
        listed = G.WriteList(list_rules) if list_rules is not None else None
        self.work = types.SimpleNamespace(scratch=None, listed=listed, home=self.wd) if listed else None


def gate_says(probe, path):
    """What the gate itself does with a write to path, in the order its file tools ask: the mark that matches."""
    parts = G.split_rel(path)
    try:
        G.Gate.no_git(probe, path)
    except G.NotWritable:
        pass_list = False
    except ValueError:
        return "!"                      # memory files and .git: never written by a file tool
    else:
        pass_list = True
    if G.is_hidden(parts):
        return "!"
    try:
        G.Gate.refuse_read_only(probe, path)
    except ValueError:
        return "r"
    return "w" if pass_list else "r"


class TestTheMarkIsWhatTheGateDoes(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hoplon-marks-")
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, ".hoplon"))
        with open(os.path.join(self.root, ".hoplon", "read-only"), "w") as f:
            f.write("frozen/\n")

    PATHS = ["a.py", "src/b.py", "big.h5", "frozen/x.c", "frozen", ".env", "id_rsa", "server.key", "sub/id_rsa",
             ".hoplon/memory/m.md", ".hoplon/read-only", ".git/config", "src/.cache/x", "notes.md", "tests/t.py",
             "data/raw.csv"]

    def check(self, probe):
        rules = G.Gate.read_only_rules(probe)
        for path in self.PATHS:
            with self.subTest(path=path):
                self.assertEqual(probe.path_mark(G.split_rel(path), rules), gate_says(probe, path))

    def test_your_folder(self):
        self.check(Probe(self.root, read_only=["*.h5"]))

    def test_a_work_list_marks_what_it_lets_the_session_write(self):
        probe = Probe(self.root, read_only=["*.h5"], list_rules=[("r", "", True), ("w", "src", True)])
        self.check(probe)
        rules = G.Gate.read_only_rules(probe)
        got = {p: probe.path_mark(G.split_rel(p), rules) for p in self.PATHS}
        self.assertEqual((got["src/b.py"], got["tests/t.py"], got["notes.md"], got["big.h5"], got["frozen/x.c"]),
                         ("w", "r", "r", "r", "r"))
        self.assertEqual((got[".env"], got["id_rsa"], got[".git/config"], got[".hoplon/memory/m.md"]),
                         ("!", "!", "!", "!"))

    def test_a_list_that_writes_everything_still_leaves_hidden_and_read_only_alone(self):
        probe = Probe(self.root, list_rules=[("w", "", True)])
        self.check(probe)
        self.assertEqual(probe.path_mark(["a.py"], G.Gate.read_only_rules(probe)), "w")

    def test_data_is_never_given(self):
        probe = Probe(self.root, read_only=["data/"])
        rules = G.Gate.read_only_rules(probe)
        self.assertNotIn("d", {probe.path_mark(G.split_rel(p), rules) for p in self.PATHS})


class TestAFileWhoseContentsLookSecret(unittest.TestCase):
    """What the pane and the permissions info show is what the gate does with the file: reading it asks, an edit to it
    asks even in a work copy, a work copy's version is never copied back. So it is never a plain w or r."""
    KEY = "api_key = " + "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hoplon-marks-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel, text in (("conf/app.txt", self.KEY + "\n"), ("conf/plain.txt", "hello\n"), ("sub/x.txt", self.KEY + "\n")):
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            with open(os.path.join(self.root, rel), "w") as f:
                f.write(text)
        self.probe = Probe(self.root, read_only=["*.h5"], list_rules=[("w", "", True)])
        self.probe.session = types.SimpleNamespace(coding=True)
        self.probe.ui = types.SimpleNamespace(performs=True)
        self.probe.changed_paths = lambda: set()

    def test_the_listing_marks_it_as_the_gate_treats_it(self):
        self.assertTrue(G.looks_secret(self.KEY + "\n", "conf/app.txt"))      # the fixture really looks secret
        rows, _ = G.Gate.files(self.probe, "conf")
        by = {r["name"]: r for r in rows}
        self.assertEqual((by["app.txt"]["secret"], by["app.txt"]["asks"], by["app.txt"]["mark"]), (True, True, "!"))
        self.assertEqual((by["plain.txt"]["secret"], by["plain.txt"]["mark"]), (False, "w"))

    def test_every_listed_entry_matches_what_the_gate_would_do(self):
        rules = G.Gate.read_only_rules(self.probe)
        for row in G.Gate.files(self.probe, "conf")[0]:
            with self.subTest(entry=row["name"]):
                asks = not self.probe.read_allowed(["conf", row["name"]]) or row["secret"] is not False
                self.assertEqual(row["asks"], asks)
                if row["secret"] or asks and row["mark"] != "w":
                    self.assertEqual(row["mark"], "!")
                self.assertEqual(row["mark"], self.probe.file_mark(["conf", row["name"]], rules))

    def test_a_folder_holding_one_is_not_plain_w(self):
        rules = G.Gate.read_only_rules(self.probe)
        self.assertIsNone(self.probe.dir_mark(["conf"], rules, [1000]))         # one !, one w
        self.assertEqual(self.probe.dir_mark(["sub"], rules, [1000]), "!")

    def test_a_folders_mark_reads_your_not_secret_list_once(self):
        reads = []
        self.probe.cfg = types.SimpleNamespace(not_secret=lambda: reads.append(1) or {})
        rules = G.Gate.read_only_rules(self.probe)
        self.probe.dir_mark(["conf"], rules, [1000])                    # two files in it
        self.assertEqual(len(reads), 1)

    def test_marking_it_as_holding_none_lifts_it(self):
        with open(os.path.join(self.root, "conf", "app.txt")) as f:
            text = f.read()
        self.probe.cfg = types.SimpleNamespace(not_secret=lambda: {G.text_digest(text): "x"})
        rows, _ = G.Gate.files(self.probe, "conf")
        self.assertEqual({r["name"]: r["mark"] for r in rows}, {"app.txt": "w", "plain.txt": "w"})

    def test_a_file_the_gate_cannot_check_is_not_marked_w_in_a_work_copy(self):
        """A binary file or one over 1 MB, where a work copy asks about any change to it, is "?"; one between 256 KB and
        1 MB is checked the way an edit checks it (WRITE_CAP), so it is "w", or "!" when its text looks secret."""
        files = {"plain.txt": b"hello\n", "mid.txt": b"x" * (300 * 1024), "mid_secret.txt": self.KEY.encode() + b"\n" * 2 + b"x" * (300 * 1024),
                 "huge.txt": b"x" * (G.WRITE_CAP + 1), "bin.dat": b"\0\1\2" * 10}
        for name, data in files.items():
            with open(os.path.join(self.root, "conf", name), "wb") as f:
                f.write(data)
        want = {"plain.txt": "w", "mid.txt": "w", "mid_secret.txt": "!", "huge.txt": "?", "bin.dat": "?"}
        rows, _ = G.Gate.files(self.probe, "conf")
        self.assertEqual({r["name"]: r["mark"] for r in rows if r["name"] in want}, want)
        rules = G.Gate.read_only_rules(self.probe)
        for name, mark in want.items():                        # the listing and a folder's mark use the same answer
            self.assertEqual(self.probe.file_mark(["conf", name], rules), mark)
        self.assertIsNone(self.probe.dir_mark(["conf"], rules, [1000]))
        self.probe.work = None                                 # your own folder: an edit is proposed and asked anyway
        rows, _ = G.Gate.files(self.probe, "conf")
        self.assertEqual({r["name"]: r["mark"] for r in rows if r["name"] in ("huge.txt", "bin.dat")},
                         {"huge.txt": "w", "bin.dat": "w"})

    def test_the_gate_asks_about_a_change_to_what_the_listing_marks_question_mark(self):
        """The mark is what work_edit does: the same files, asked through a proposal."""
        for name, data in {"bin.dat": b"\0\1\2", "mid.txt": b"x" * (300 * 1024)}.items():
            with open(os.path.join(self.root, "conf", name), "wb") as f:
                f.write(data)
        self.probe.work.items = [object()]
        self.probe.work.current, self.probe.work.role = 1, "item"
        self.probe.work.tree = None
        self.probe.cfg = types.SimpleNamespace(not_secret=lambda: {})
        for name, asks in (("bin.dat", True), ("mid.txt", False)):
            p = G.Proposal("p1", "write", "tc", path="conf/" + name, exists=True, content="new\n", undiffable="x" if asks else None)
            self.assertEqual(G.Gate.work_edit(self.probe, p), not asks, name)

    def test_the_permissions_screen_says_so(self):
        self.assertIn("never copied back", G.Gate.CONTENT_SECRET)
        self.assertIn("never copied back", self.probe.CONTENT_SECRET)


class TestFolderMarks(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hoplon-marks-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel in ("src/a.py", "src/deep/b.py", "mixed/a.py", "mixed/gen.h5", "empty/.keep-not", "hid/.x/y"):
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            open(os.path.join(self.root, rel), "w").close()
        os.remove(os.path.join(self.root, "empty/.keep-not"))
        self.probe = Probe(self.root, read_only=["*.h5"])
        self.rules = G.Gate.read_only_rules(self.probe)

    def mark(self, rel, visits=1000):
        return self.probe.dir_mark(rel.split("/"), self.rules, [visits])

    def test_a_folder_has_a_mark_only_when_everything_in_it_shares_one(self):
        self.assertEqual(self.mark("src"), "w")                     # and a folder inside it too
        self.assertIsNone(self.mark("mixed"))                       # a.py writable, gen.h5 read-only
        self.assertEqual(self.mark("empty"), "w")                   # nothing inside: its own
        self.assertEqual(self.mark("hid"), "!")                     # everything in it is hidden
        self.assertEqual(self.mark("hid/.x"), "!")

    def test_a_folder_too_big_to_look_through_cheaply_has_none(self):
        self.assertEqual(self.mark("src", visits=10), "w")
        self.assertIsNone(self.mark("src", visits=2))

    def test_a_listing_gives_each_entry_its_mark_and_a_folder_its_own(self):
        rows, _ = self.probe_files()
        by = {r["name"]: r for r in rows}
        self.assertEqual((by["src"]["mark"], by["empty"]["mark"]), ("w", "w"))
        self.assertNotIn("mark", by["mixed"])
        self.assertEqual(by["hid"].get("mark"), "!")
        self.assertNotIn("changed", by["src"])                      # not in a work session

    def probe_files(self):
        probe = self.probe
        probe.cfg = types.SimpleNamespace(not_secret=lambda: {})
        probe.session = types.SimpleNamespace(coding=False)
        probe.ui = types.SimpleNamespace(performs=True)
        probe.secrets = lambda: []
        return G.Gate.files(probe, ".")


class TestMarksFromHoplon(FakePodman):
    """hoplon --json: a work session's listing carries the marks, and says which files the session changed."""
    repo, start, audit, approve = (test_work.WorkTest.repo, test_work.WorkTest.start, test_work.WorkTest.audit,
                                   test_work.WorkTest.approve)

    def setUp(self):
        super().setUp()
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def test_a_work_copy_marks_entries_and_the_files_it_changed(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("write_file", path="src/new.py", content="x\n", reason="r"), reply("pausing")]
        self.repo({"a.txt": "hi\n", "src/old.py": "o\n", "keep/k.txt": "k\n", ".hoplon/read-only": "keep/\n",
                   ".env": "A=1\n"})
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "files", "path": "."})
            before = {e["name"]: e for e in g.until("files")["entries"]}
            self.assertEqual({k: before[k].get("changed") for k in ("a.txt", "src")}, {"a.txt": None, "src": None})
            g.send({"type": "work", "task": "t"})
            g.until("work")
            self.approve(g)
            g.until("done")
            g.send({"type": "files", "path": "."})
            top = {e["name"]: e for e in g.until("files")["entries"]}
            g.send({"type": "files", "path": "src"})
            src = {e["name"]: e for e in g.until("files")["entries"]}
            g.close()
        self.assertEqual((before["a.txt"]["mark"], before["keep"]["mark"], before[".env"]["mark"]), ("w", "r", "!"))
        self.assertEqual((top["a.txt"]["mark"], top["keep"]["mark"], top[".env"]["mark"], top[".git"]["mark"]
                          if ".git" in top else "!"), ("w", "r", "!", "!"))
        self.assertTrue(top["src"].get("changed"))                  # a folder with a changed file in it
        self.assertNotIn("changed", top["a.txt"])
        self.assertEqual((src["new.py"]["mark"], src["new.py"].get("changed"), src["old.py"].get("changed")),
                         ("w", True, None))
        self.assertNotIn("changed", before["src"])


class TestThePaneShowsMarksAndChangesNone(unittest.TestCase):
    def ent(self, name, kind="file", **kw):
        return {"name": name, "kind": kind, "size": 1, "hidden": False, **kw}

    def tree(self):
        t = P.Tree()
        t.receive({"type": "listing", "path": ".", "entries": [
            self.ent("a.py", mark="w", changed=True), self.ent("b.h5", mark="r"), self.ent(".env", mark="!"),
            self.ent("src", "dir", mark="w", size=None), self.ent("plain"), self.ent("odd", mark="d"),
            self.ent("x", mark="rm -rf")]})
        return t

    def test_each_row_shows_its_mark_and_whether_it_changed_beside_the_other_marks(self):
        rows = {r[1]["name"]: "".join(s for s, _ in r[0]) for r in self.tree().rows(60)}
        self.assertTrue(rows["a.py"].startswith("w~ "), rows["a.py"])
        self.assertTrue(rows["b.h5"].startswith("r  "), rows["b.h5"])
        self.assertTrue(rows[".env"].startswith("!  "))
        self.assertTrue(rows["src"].startswith("w  ") and "src/" in rows["src"])
        self.assertTrue(rows["plain"].startswith("   "))
        self.assertTrue(rows["odd"].startswith("   "))             # data isn't given yet: an unknown mark is none
        self.assertTrue(rows["x"].startswith("   "))

    def test_a_question_mark_is_shown_and_the_legend_explains_it(self):
        t = P.Tree()
        t.receive({"type": "listing", "path": ".", "entries": [self.ent("bin.dat", mark="?")]})
        self.assertTrue("".join(s for s, _ in t.rows(60)[0][0]).startswith("?  "))
        self.assertIn("? can't be checked", P.LEGEND)

    def test_a_tree_without_marks_looks_as_it_did_and_has_no_legend(self):
        t = P.Tree()
        t.receive({"type": "listing", "path": ".", "entries": [self.ent("a.py")]})
        self.assertEqual("".join(s for s, _ in t.rows(40)[0][0]).split()[0], "a.py")
        self.assertTrue("".join(s for s, _ in t.rows(40)[0][0]).startswith("  a.py"))
        t.receive({"type": "place", "key": "k", "label": "your folder", "path": "/p", "kind": "folder"})
        self.assertFalse(any("writable" in "".join(s for s, _ in r) for r in t.header(80)))

    def test_the_legend_says_what_the_marks_mean(self):
        t = self.tree()
        t.receive({"type": "place", "key": "k", "label": "your folder", "path": "/p", "kind": "folder"})
        legend = "".join(s for s, _ in t.header(120)[-1])
        for word in ("w writable", "r read-only", "! hidden", "~ changed"):
            self.assertIn(word, legend)

    def test_no_key_asks_hoplon_to_change_a_mark(self):
        t = self.tree()
        for k in "wrd!~mMcCxu\n":
            for msg in t.key(k):
                # "permission" is only a question to the conversation pane, which asks you; it changes nothing
                self.assertIn(msg["type"], ("list", "view", "attach", "insert", "not_secret", "permission"))
                self.assertEqual("mark" in msg, msg["type"] == "permission")
                self.assertNotIn(msg["type"], ("permissions", "work_allow", "set"))


if __name__ == "__main__":
    unittest.main()
