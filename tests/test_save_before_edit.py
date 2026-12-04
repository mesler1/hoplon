"""Before an approved edit or write changes a real file whose current version git doesn't have, hoplon saves that
version on refs/hoplon/saved; outside a git repository the card warns there is no way back.
Run: python3 -m unittest discover -s tests"""

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_hoplon as T  # noqa: E402
from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_edits import Edits, edit  # noqa: E402

G = T.G
REF = "refs/hoplon/saved"


def write(path, content):
    return call("write_file", path=path, content=content, reason="r")


class Saves(Edits):
    def git(self, *args, check=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="u",
                   GIT_AUTHOR_EMAIL="u@u", GIT_COMMITTER_NAME="u", GIT_COMMITTER_EMAIL="u@u")
        r = subprocess.run(["git", *args], cwd=self.wd, env=env, capture_output=True, text=True)
        if check and r.returncode:
            self.fail(f"git {args}: {r.stderr}")
        return r.stdout

    def repo(self, files):
        """A git repository in the project folder, with files committed."""
        os.makedirs(self.wd, exist_ok=True)
        self.git("init", "-q", "-b", "main")
        for name, text in files.items():
            self.put(name, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")

    def saves(self):
        return self.git("rev-list", REF, check=False).split()

    def go(self, turns, answers, setup=None, files=None):
        """Start hoplon, run setup, then one turn per answer list; returns (proposals per turn, notices)."""
        with FakeAPI(turns) as api:
            g = self.start(api, on=False)
            self.wd = self.path("wd")
            if files is not None:
                self.repo(files)
            if setup:
                setup()
            out = [self.turn(g, a) for a in answers]
            g.close()
        return out, [e.get("message", "") for e in g.events if e.get("type") == "notice"]


class TestSaveBeforeEdit(Saves):
    def test_a_committed_file_needs_no_save(self):
        (props,), _ = self.go([edit("a.txt", "one", "two"), reply("ok")], [["accept"]], files={"a.txt": "one\n"})
        self.assertNotIn("git", props[0])
        self.assertEqual(self.get("a.txt"), "two\n")
        self.assertEqual(self.saves(), [])

    def test_uncommitted_changes_are_saved_off_the_branch_first(self):
        def dirty():
            self.put("a.txt", "one mine\n")
            self.put("b.txt", "staged\n")
            self.git("add", "b.txt")
        head = None

        def setup():
            nonlocal head
            dirty()
            head = self.git("rev-parse", "HEAD")
        (props,), notices = self.go([edit("a.txt", "one", "two"), reply("ok")], [["accept"]], setup=setup,
                                    files={"a.txt": "one\n"})
        self.assertEqual(props[0]["git"], "save")
        self.assertEqual(self.get("a.txt"), "two mine\n")
        (commit,) = self.saves()
        self.assertEqual(self.git("show", f"{commit}:a.txt"), "one mine\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)                    # the branch is untouched
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "b.txt\n")    # and so is the index
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae>", commit), "hoplon <hoplon@localhost>\n")
        restore = [n for n in notices if "restore --source=" in n]
        self.assertEqual(len(restore), 1, notices)
        self.assertIn(f"--source={commit[:12]} -- a.txt", restore[0])
        subprocess.run(restore[0].split("get it back: ", 1)[1], shell=True, check=True, cwd="/",
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        self.assertEqual(self.get("a.txt"), "one mine\n")                         # the command it gives works

    def test_hoplons_own_change_is_not_saved_again_but_yours_is(self):
        turns = [edit("a.txt", "one", "two"), reply("ok"), edit("a.txt", "two", "three"), reply("ok"),
                 edit("a.txt", "three", "four"), reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, on=False)
            self.wd = self.path("wd")
            self.repo({"a.txt": "one\n"})
            self.put("a.txt", "one x\n")
            (p1,) = self.turn(g, ["accept"])
            (p2,) = self.turn(g, ["accept"])                  # its last change was hoplon's: nothing of yours to lose
            self.put("a.txt", "three y\n")                    # then you change it
            (p3,) = self.turn(g, ["accept"])
            g.close()
        self.assertEqual((p1.get("git"), p2.get("git"), p3.get("git")), ("save", None, "save"))
        last, first = self.saves()
        self.assertEqual(self.git("show", f"{first}:a.txt"), "one x\n")
        self.assertEqual(self.git("show", f"{last}:a.txt"), "three y\n")
        self.assertEqual(self.get("a.txt"), "four y\n")

    def test_an_untracked_file_is_saved_and_a_new_one_needs_nothing(self):
        turns = [write("notes.txt", "new\n"), reply("ok"), write("fresh.txt", "x\n"), reply("ok")]
        (p1,), (p2,) = self.go(turns, [["accept"], ["accept"]], setup=lambda: self.put("notes.txt", "mine\n"),
                               files={"a.txt": "one\n"})[0]
        self.assertEqual((p1.get("git"), p2.get("git")), ("save", None))
        (commit,) = self.saves()
        self.assertEqual(self.git("show", f"{commit}:notes.txt"), "mine\n")
        self.assertEqual(self.git("status", "--porcelain"), "?? fresh.txt\n?? notes.txt\n")

    def test_a_decline_saves_nothing(self):
        (props,), _ = self.go([edit("a.txt", "one", "two"), reply("ok")], [["decline"]],
                              setup=lambda: self.put("a.txt", "one mine\n"), files={"a.txt": "one\n"})
        self.assertEqual(props[0]["git"], "save")
        self.assertEqual(self.saves(), [])
        self.assertEqual(self.get("a.txt"), "one mine\n")

    def test_outside_git_the_card_says_there_is_no_way_back(self):
        (props,), _ = self.go([edit("a.txt", "one", "two"), reply("ok")], [["accept"]],
                              setup=lambda: self.put("a.txt", "one\n"))
        self.assertEqual(props[0]["git"], "none")
        self.assertEqual(self.get("a.txt"), "two\n")


class TestReplCard(unittest.TestCase):
    def test_the_line_comes_above_the_diff(self):
        import io
        from unittest import mock
        for git, words in (("save", "saves its current version"), ("none", "NO WAY BACK")):
            p = G.Proposal("p1", "edit", "tc", path="a.txt", reason="why", diff="@@ -1 +1 @@\n-one\n+two\n", git=git)
            out = io.StringIO()
            with mock.patch.object(G, "ask_yes", return_value=False):
                G.TtyUI(out).decide([p])
            shown = out.getvalue()
            self.assertLess(shown.index(words), shown.index("-one"), shown)


class TestGitSave(T.Tmp):
    def test_an_executable_keeps_its_mode_and_saves_chain(self):
        top = os.path.realpath(self.path("r"))
        os.makedirs(os.path.join(top, "d"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "init", "-q"], cwd=top, env=env, check=True)
        self.assertEqual(G.git_where(os.path.join(top, "d"), "x.sh"), (top, "d/x.sh"))
        self.assertIsNone(G.git_where(self.tmp, "x.sh"))
        self.assertFalse(G.git_has(top, "d/x.sh", b"#!/bin/sh\n"))             # no commit at all yet
        one = G.git_save(top, "d/x.sh", b"#!/bin/sh\n", executable=True)
        two = G.git_save(top, "d/x.sh", b"#!/bin/sh\necho\n")
        tree = subprocess.run(["git", "ls-tree", "-r", one], cwd=top, env=env, capture_output=True, text=True).stdout
        self.assertTrue(tree.startswith("100755 blob "), tree)
        parent = subprocess.run(["git", "rev-parse", f"{two}^"], cwd=top, env=env, capture_output=True,
                                text=True).stdout.strip()
        self.assertEqual(parent, one)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=top, env=env, capture_output=True, text=True)
        self.assertEqual(status.stdout, "")                                      # no index, no files, no branch


if __name__ == "__main__":
    unittest.main()
