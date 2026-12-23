"""Before an approved edit or write changes a real file whose current version git doesn't have, hoplon saves that
version on refs/hoplon/saved; outside a git repository the card warns there is no way back.
Run: python3 -m unittest discover -s tests"""

import os
import subprocess
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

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


def delete(path):
    return call("delete_file", path=path, reason="r")


class TestDelete(Saves):
    def test_a_delete_asks_and_a_committed_file_needs_no_save(self):
        (props,), _ = self.go([delete("a.txt"), reply("ok")], [["accept"]], files={"a.txt": "one\n", "b.txt": "x\n"})
        self.assertEqual((props[0]["kind"], props[0].get("auto"), props[0]["size"]), ("delete", None, 4))
        self.assertIn("-one", props[0]["diff"])
        self.assertNotIn("git", props[0])
        self.assertFalse(os.path.exists(os.path.join(self.wd, "a.txt")))
        self.assertEqual(self.saves(), [])

    def test_an_uncommitted_file_is_saved_before_it_goes_and_a_decline_keeps_it(self):
        (props,), notices = self.go([delete("notes.txt"), reply("ok")], [["accept"]],
                                    setup=lambda: self.put("notes.txt", "mine\n"), files={"a.txt": "one\n"})
        self.assertEqual(props[0]["git"], "save")
        (commit,) = self.saves()
        self.assertEqual(self.git("show", f"{commit}:notes.txt"), "mine\n")
        self.assertTrue(any("restore --source=" in n for n in notices), notices)
        self.assertFalse(os.path.exists(os.path.join(self.wd, "notes.txt")))

    def test_a_declined_delete_keeps_the_file(self):
        (props,), _ = self.go([delete("a.txt"), reply("ok")], [["decline"]], files={"a.txt": "one\n"})
        self.assertEqual(self.get("a.txt"), "one\n")

    def test_approved_files_never_covers_a_delete(self):
        turns = [edit("a.txt", "one", "two"), reply("ok"), delete("a.txt"), reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, on=True)
            self.wd = self.path("wd")
            self.repo({"a.txt": "one\n"})
            (p1,) = self.turn(g, ["accept"])
            (p2,) = self.turn(g, ["decline"])
            g.close()
        self.assertIsNone(p2.get("auto"))                       # an approved edit to it doesn't let a delete through
        self.assertEqual(self.get("a.txt"), "two\n")

    def test_what_cannot_be_deleted(self):
        paths = ("missing.txt", "d", "link", ".hoplon/read-only")
        turns = [x for path in paths for x in (delete(path), reply("ok"))]

        def setup():
            os.makedirs(os.path.join(self.wd, "d"))
            os.symlink("a.txt", os.path.join(self.wd, "link"))
        props, _ = self.go(turns, [[]] * len(paths), setup=setup, files={"a.txt": "one\n"})
        self.assertEqual(props, [[]] * len(paths))              # each is refused before it becomes a proposal
        self.assertTrue(os.path.isdir(os.path.join(self.wd, "d")))
        self.assertTrue(os.path.islink(os.path.join(self.wd, "link")))


class TestRemove(T.Tmp):
    def test_only_the_file_as_it_was_reviewed_is_deleted(self):
        wd = G.Workdir(self.tmp)
        path = os.path.join(self.tmp, "a.txt")
        with open(path, "w") as f:
            f.write("one\n")
        state, _ = wd.snapshot("a.txt")
        with open(path, "w") as f:
            f.write("two!\n")
        with self.assertRaises(G.StaleApproval):
            wd.remove("a.txt", expected=state)
        with open(path) as f:
            self.assertEqual(f.read(), "two!\n")                 # changed since: kept
        self.assertEqual(sorted(os.listdir(self.tmp)), ["a.txt"])  # and no staging directory is left
        state, _ = wd.snapshot("a.txt")
        wd.remove("a.txt", expected=state)
        self.assertEqual(os.listdir(self.tmp), [])
        with self.assertRaises(G.StaleApproval):
            wd.remove("a.txt", expected=state)                   # already gone


class TestReplCard(unittest.TestCase):
    def test_a_delete_shows_what_goes(self):
        import io
        from unittest import mock
        for fields, words in (({"diff": "--- a/a.txt\n+++ b/a.txt\n@@ -1 +0,0 @@\n-one\n"}, "    | -one"),
                              ({"diff": "(cannot show the file: binary files are refused)",
                                "undiffable": "binary files are refused"}, "it can't be shown: binary files")):
            p = G.Proposal("p1", "delete", "tc", path="a.txt", reason="why", size=4, git="none", **fields)
            out = io.StringIO()
            with mock.patch.object(G, "ask_yes", return_value=False):
                G.TtyUI(out).decide([p])
            shown = out.getvalue()
            self.assertIn("Delete a.txt", shown)
            self.assertIn(words, shown)
            self.assertLess(shown.index("NO WAY BACK"), shown.index("Delete a.txt") + 200)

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
