"""Files the user marks read-only (the project's .hoplon/read-only and the profile's read_only, as .gitignore
patterns): the model's edits and writes to them are refused, sandboxed runs see them read-only, and a work session
that changed one isn't merged. Run: python3 -m unittest discover -s tests"""

import os
import shutil
import subprocess
import sys
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_hoplon as T  # noqa: E402
from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_edits import Edits, edit  # noqa: E402

G = T.G


def rules(text, source="t"):
    return G.read_only_rules(text, source)


class TestPatterns(unittest.TestCase):
    LIST = "# data\n*.h5\ndata/raw/\n/top.txt\ndocs/**/ref.csv\nresults/\n!results/scratch.txt\nlib/[ab]*.py\n\n"

    def test_gitignore_rules(self):
        r = rules(self.LIST)
        for path, want in [("x.h5", True), ("a/b/x.h5", True), ("data/raw/f", True), ("data/raw", True),
                           ("other/data/raw/f", False), ("top.txt", True), ("a/top.txt", False),
                           ("docs/ref.csv", True), ("docs/a/b/ref.csv", True), ("results/x", True),
                           ("results/scratch.txt", True),       # as in git: no exempting a file in a listed folder
                           ("lib/a1.py", True), ("lib/c.py", False), ("src/x.py", False), ("data/rawer", False)]:
            self.assertIs(G.read_only_match(r, path) is not None, want, path)

    def test_a_later_exemption_wins_and_the_list_itself_is_always_read_only(self):
        r = rules("*.csv\n!keep/*.csv\n")
        self.assertIsNotNone(G.read_only_match(r, "a.csv"))
        self.assertIsNone(G.read_only_match(r, "keep/b.csv"))
        self.assertEqual(G.read_only_match([], ".hoplon/read-only")[3], "always")
        self.assertEqual(G.read_only_match(r, "data.csv")[2:], ("*.csv", "t"))

    def test_the_project_exempts_only_its_own_patterns_never_the_profiles(self):
        wd = T.tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wd, True)
        os.makedirs(os.path.join(wd, ".hoplon"))
        with open(os.path.join(wd, ".hoplon", "read-only"), "w") as f:
            f.write("!small.h5\nsrc/gen/\n")
        eng = types.SimpleNamespace(wd=G.Workdir(wd), work=None,
                                    profile=types.SimpleNamespace(read_only=["*.h5"]))
        self.assertIn("your profile: *.h5", G.Gate.read_only_why(eng, "big.h5"))
        self.assertIn("your profile: *.h5", G.Gate.read_only_why(eng, "small.h5"))   # the project's ! can't lift it
        self.assertIn(".hoplon/read-only: src/gen/", G.Gate.read_only_why(eng, "src/gen/x.c"))
        self.assertIn("only the user changes it", G.Gate.read_only_why(eng, ".hoplon/read-only"))
        self.assertEqual(G.Gate.read_only_among(eng, ["proj/big.h5", "proj/a.py", "other/big.h5"], "proj"),
                         ["proj/big.h5"])                      # paths from the repository's top, rules from proj

    def test_the_profile_setting_is_checked(self):
        for bad in ("*.h5", [1], [""], ["a\nb"]):
            with self.assertRaisesRegex(G.HoplonError, "'read_only' must be a list of patterns"):
                G.Profile({"name": "p", "read_only": bad}, "p.json")
        self.assertEqual(G.Profile({"name": "p", "read_only": ["data/"]}, "p.json").read_only, ["data/"])


def write(path, content):
    return call("write_file", path=path, content=content, reason="r")


class TestRefused(Edits):
    def go(self, turns, setup, answers=()):
        with FakeAPI(turns) as api:
            g = self.start(api, on=False)
            setup()
            props = self.turn(g, list(answers))
            g.close()
            return props, [m["content"] for m in api.requests[-1]["body"]["messages"] if m["role"] == "tool"], g

    def listed(self, text):
        os.makedirs(os.path.join(self.wd, ".hoplon"), exist_ok=True)
        self.put(".hoplon/read-only", text)

    def test_an_edit_or_write_to_a_listed_file_is_refused_without_asking(self):
        def setup():
            self.listed("data/\n*.h5\n")
            os.makedirs(os.path.join(self.wd, "data"))
            self.put("data/ref.txt", "expected\n")
            self.put("ok.txt", "one\n")
        turns = [edit("data/ref.txt", "expected", "whatever"), write("new.h5", "x"),
                 write(".hoplon/read-only", ""), edit("ok.txt", "one", "two"), reply("done")]
        props, results, _ = self.go(turns, setup, ["accept"])
        self.assertEqual([p["kind"] for p in props], ["edit"])     # the refused ones never reach you as a card
        self.assertIn("data/ref.txt is read-only: the user's read-only list protects it (.hoplon/read-only: data/)",
                      results[0])
        self.assertIn("if the task needs it changed, say so", results[0])
        self.assertIn("*.h5", results[1])
        self.assertIn("only the user changes it", results[2])
        self.assertEqual((self.get("data/ref.txt"), self.get(".hoplon/read-only"), self.get("ok.txt")),
                         ("expected\n", "data/\n*.h5\n", "two\n"))
        self.assertFalse(os.path.exists(os.path.join(self.wd, "new.h5")))

    def test_the_user_lists_and_adds_patterns(self):
        with FakeAPI([reply("ok")]) as api:
            g = self.start(api, on=False)
            self.assertEqual(self.hello["read_only"], {"file": ".hoplon/read-only", "rules": []})
            g.send({"type": "readonly", "add": "data/"})
            ev = g.until("readonly")
            self.assertEqual((ev["added"], ev["rules"]), ("data/", [{"pattern": "data/", "source": ".hoplon/read-only"}]))
            g.send({"type": "readonly", "add": "data/"})          # already there: not added twice
            g.send({"type": "readonly", "add": "#nope"})
            err = g.until("error")
            self.assertIn("one line, as in .gitignore", err["message"])
            g.send({"type": "readonly"})
            self.assertEqual(len(g.until("readonly")["rules"]), 1)
            g.close()
        self.assertTrue(self.get(".hoplon/read-only").endswith("\ndata/\n"))
        self.assertEqual(self.get(".hoplon/read-only").count("data/"), 1)
        self.assertIn("read_only_add", [e["event"] for e in self.audit()])


class TestSandboxMounts(T.Tmp):
    def project(self):
        root = os.path.realpath(self.path("p"))
        for rel, text in {"a.txt": "a\n", "ref.out": "expected\n", "data/x.bin": "x", "data/.env": "API_KEY=1\n",
                          "data/sub/y.bin": "y", ".hoplon/read-only": "ref.out\ndata/\n"}.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        return root

    def test_listed_paths_are_mounted_read_only_and_secrets_in_them_still_hidden(self):
        root = self.project()
        with mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "podman" else None):
            box = G.Sandbox(G.parse_sandbox({"image": "img:1"}, "p.json"), root, lambda m: None)
        box.read_only = rules("ref.out\ndata/\n")
        files, dirs = box.masks()
        self.assertEqual(sorted(box.ro_paths), [".hoplon/read-only", "data", "ref.out"])   # data's insides: by data
        self.assertIn("data/.env", files)
        argv = box.argv("n", "c", files, dirs, "/e", "g")
        for p in box.ro_paths:
            self.assertIn(f"--volume={root}/{p}:/work/{p}:ro", argv)
        self.assertLess(argv.index(f"--volume={root}:/work:O"), argv.index(f"--volume={root}/data:/work/data:ro"))
        self.assertLess(argv.index(f"--volume={root}/data:/work/data:ro"),
                        argv.index("--volume=/dev/null:/work/data/.env:ro"))           # the secret is hidden on top

    def test_a_name_that_cant_be_mounted_refuses_the_run(self):
        root = self.project()
        with open(os.path.join(root, "a:b.out"), "w") as f:
            f.write("x")
        with mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "podman" else None):
            box = G.Sandbox(G.parse_sandbox({"image": "img:1"}, "p.json"), root, lambda m: None)
        box.read_only = rules("*.out\n")
        files, dirs = box.masks()
        self.assertIn("can't mount a:b.out read-only", box.mask_problem(files, dirs))

    @unittest.skipUnless(shutil.which("podman"), "needs podman")
    def test_in_a_real_run_they_cant_be_changed(self):
        root = self.project()
        box = G.Sandbox(G.parse_sandbox({"image": None, "timeout": 60}, "p.json"), root, lambda m: None)
        box.read_only = rules("ref.out\ndata/\n")
        ran, rc, out, _ = box.run("{ echo x > ref.out && echo WROTE-REF; echo x > data/x.bin && echo WROTE-DATA; "
                                  "touch data/new && echo NEW-IN-DATA; rm -f data/sub/y.bin; "
                                  "echo x > .hoplon/read-only && echo WROTE-LIST; } 2>/dev/null; "
                                  "test -e data/sub/y.bin && echo STILL; cat data/.env; cat ref.out; "
                                  "echo b > a.txt && echo WROTE-A")
        self.assertTrue(ran, out)
        self.assertEqual(out, "STILL\nexpected\nWROTE-A\n")      # .env is hidden inside the read-only folder


if __name__ == "__main__":
    unittest.main()
