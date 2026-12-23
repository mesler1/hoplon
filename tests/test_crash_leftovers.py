"""After a crash: hoplon finds the copies a hoplon that is gone left behind, says whose they are and whether they hold
work their branch lacks, and offers to save that work to a branch or remove them; nothing is removed without a yes,
nothing that may hold unsaved work is removed before it is saved, and nothing in use is offered.
Run: python3 -m unittest tests.test_crash_leftovers
"""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fakeapi import FakeAPI, call, reply, slow  # noqa: E402
from test_hoplon import G, Proc, bless_path, make_home  # noqa: E402
import test_agents  # noqa: E402
import test_leftovers  # noqa: E402
import test_work_setup  # noqa: E402

git = test_leftovers.git
dead_pid = test_leftovers.dead_pid


def rev(cwd, *args):
    return G.run_git(list(args), cwd)[1].strip()


class Crashed(test_leftovers.Places):
    """A project, and real copies of it made by hoplon whose records say their hoplon is gone."""

    def setUp(self):
        super().setUp()
        self.proj = self.repo("proj")
        self.ids = 0

    def audit_events(self, name):
        if not os.path.exists(self.cfg.audit.path):
            return []
        with open(self.cfg.audit.path) as f:
            return [r for r in map(json.loads, f) if r["event"] == name]

    def made(self, agent=None, write=None, commit=None, pid=None, record=True, plan=("w ./",)):
        """A real copy (G.Copy.create) of the project: with `write` {path: text} in its files, committed there if
        `commit`, and its record changed to say a hoplon that is gone made it (pid, or a dead one)."""
        c, _ = G.Copy.create(self.proj, agent, "sess-1")
        if agent:           # a writing sub-agent's copy records the list it is held to (begin_writing)
            rules, _ = G.parse_write_list(list(plan))
            c.listed = G.WriteList(rules)
            c.record_list(rules)
        for rel, text in (write or {}).items():
            self.write(os.path.join(c.path, rel), text)
        if commit:
            c.commit(commit)
        rec_path = os.path.join(c.home, "hoplon.json")
        rec = json.load(open(rec_path))
        rec["pid"] = dead_pid() if pid is None else pid
        with open(rec_path, "w") as f:
            json.dump(rec, f)
        return c

    def unsafe_work_home(self):
        """A work folder other users can write to, and a temporary tree in the scratch folder, which is fine."""
        self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        os.chmod(G.work_home(), 0o777)
        self.addCleanup(os.chmod, G.work_home(), 0o700)
        home = os.path.join(G.scratch_home(), "f-aaa")
        os.makedirs(os.path.join(home, "tree"))
        self.write(os.path.join(home, "scratch.json"),
                   json.dumps({"folder": self.path("data"), "pid": dead_pid(), "created": G.now(), "agent": "ag1",
                               "kind": "writer"}))
        return home

    def item(self, c):
        return next(i for i in G.crash_leftovers() if i["path"] == c.home)

    def branches(self):
        return rev(self.proj, "for-each-ref", "--format=%(refname:short)", "refs/heads/").split()


class TestRecords(Crashed):
    def test_a_copy_records_its_agent_kind_and_session_and_old_records_still_load(self):
        main, _ = G.Copy.create(self.proj, None, "sess-1")
        sub, _ = G.Copy.create(self.proj, "a1b2c3d4", "sess-1")
        for c in (main, sub):
            self.addCleanup(c.remove)
        rec = lambda c: json.load(open(os.path.join(c.home, "hoplon.json")))  # noqa: E731
        self.assertEqual({k: rec(main)[k] for k in ("agent", "kind", "session", "pid")},
                         {"agent": "main", "kind": "work", "session": "sess-1", "pid": os.getpid()})
        self.assertEqual({k: rec(sub)[k] for k in ("agent", "kind", "session")},
                         {"agent": "a1b2c3d4", "kind": "writer", "session": "sess-1"})
        # a record from before these were kept: no agent, kind or session
        old = {k: v for k, v in rec(main).items() if k not in ("agent", "kind", "session")}
        with open(os.path.join(main.home, "hoplon.json"), "w") as f:
            json.dump(dict(old, pid=dead_pid()), f)
        found = {i["path"]: i for i in G.leftover_copies(G.work_home())}
        self.assertEqual((found[main.home]["made_by"], found[main.home]["role"]), ("main", "work session"))
        self.assertNotIn("made by", found[main.home]["what"])
        self.assertEqual((found[sub.home]["made_by"], found[sub.home]["role"]), ("a1b2c3d4", "writing sub-agent"))
        self.assertIn("made by writing sub-agent a1b2c3d4", found[sub.home]["what"])

    def test_a_temporary_tree_records_its_agent_too(self):
        folder = self.path("folder")
        os.makedirs(folder)
        self.write(os.path.join(folder, "a.txt"), "a\n")
        f = G.Folder(folder, test_work_setup.Box())
        s = G.Scratch.create(f, f.parse(f.text("scratch"), "scratch"), "ag9", "sess-2")
        self.addCleanup(s.remove)
        rec = json.load(open(os.path.join(s.home, "scratch.json")))
        self.assertEqual((rec["agent"], rec["kind"], rec["session"]), ("ag9", "writer", "sess-2"))
        self.assertEqual(os.stat(os.path.join(s.home, "scratch.json")).st_mode & 0o777, 0o600)
        rec["pid"] = dead_pid()
        with open(os.path.join(s.home, "scratch.json"), "w") as out:
            json.dump(rec, out)
        [it] = G.crash_leftovers()
        self.assertEqual((it["kind"], it["made_by"], it["safe"], it["saveable"]), ("scratch", "ag9", False, False))
        self.assertIn("made by writing sub-agent ag9", it["what"])


class TestFinding(Crashed):
    def test_a_copy_whose_hoplon_is_gone_is_found_with_its_agent_and_what_it_holds(self):
        mine = self.made(None, {"b.txt": "b\n"}, "main work")
        theirs = self.made("a1b2c3d4", {"c.txt": "c\n"}, None)             # an uncommitted file only
        merged = self.made("e5f6a7b8")                                       # nothing made: the branch has all of it
        git(self.proj, "branch", merged.branch)
        found = {i["path"]: i for i in G.crash_leftovers()}
        self.assertEqual(set(found), {mine.home, theirs.home, merged.home})
        self.assertIn("holds commits its branch lacks", found[mine.home]["holds"])
        self.assertEqual((found[mine.home]["made_by"], found[mine.home]["saveable"], found[mine.home]["safe"]),
                         ("main", True, False))
        self.assertIn("1 uncommitted change", found[theirs.home]["holds"])
        self.assertEqual((found[theirs.home]["made_by"], found[theirs.home]["saveable"], found[theirs.home]["safe"]),
                         ("a1b2c3d4", True, False))
        self.assertEqual((found[merged.home]["saveable"], found[merged.home]["safe"]), (False, True))
        text = "\n".join(G.crash_lines(list(found.values())))
        self.assertIn("found 3 copies left by a hoplon that is no longer running", text)
        self.assertIn("made by writing sub-agent a1b2c3d4", text)
        self.assertIn("holds commits its branch lacks", text)

    def test_a_copy_in_use_is_never_offered_nor_one_with_no_record(self):
        live = self.made(None, {"b.txt": "b\n"}, "x", pid=os.getpid())
        half = os.path.join(G.work_home(), "proj-9-half")           # being made by another hoplon: no record yet
        os.makedirs(half)
        with mock.patch.object(G, "hoplon_alive", lambda pid: pid == os.getpid()):
            self.assertEqual(G.crash_leftovers(), [])
            [it] = [i for i in G.leftovers(self.cfg) if i["path"] == live.home]
            self.assertIsNone(it["stale"])
            done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
            self.assertEqual((done["saved"], done["skipped"][0]["why"]), ([], "in use"))
            self.assertEqual(G.clean_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")["removed"], [])
        self.assertTrue(os.path.isdir(live.home))
        self.assertNotIn("hoplon/work-1-kept", self.branches())

    def test_a_copy_with_uncommitted_files_is_not_safe_even_when_its_commits_are_on_the_branch(self):
        c = self.made(None, {"b.txt": "b\n"}, None)
        git(self.proj, "branch", c.branch)
        it = self.item(c)
        self.assertFalse(it["safe"])
        self.assertIn("1 path", it["note"])
        self.assertEqual(G.clean_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")["removed"], [])
        self.assertTrue(os.path.isdir(c.home))


class TestIgnoredFiles(Crashed):
    """git status doesn't show what .gitignore names, so a crashed copy holding only such files looked clean."""

    def ignoring(self, **kw):
        c = self.made(kw.pop("agent", None), {".gitignore": "*.log\nout/\n"}, "ignore logs and out/", **kw)
        self.write(os.path.join(c.path, "build.log"), "work that git ignores\n")
        self.write(os.path.join(c.path, "out", "x.bin"), "and this\n")
        git(self.proj, "fetch", "-q", os.path.join(c.home, "git"), f"HEAD:refs/heads/{c.branch}")
        return c

    def test_files_git_ignores_make_a_copy_unsaved_work_not_clean(self):
        c = self.ignoring()
        self.assertEqual(G.copy_pending(c.home), 0)                     # git status sees nothing
        self.assertEqual(G.copy_ignored(c.home), 2)
        it = self.item(c)
        self.assertFalse(it["safe"])                                    # the branch has every commit, and still
        self.assertIn("2 files", it["note"])
        self.assertIn("git ignores", it["note"])
        self.assertIn("2 files git ignores", it["holds"])
        self.assertNotIn("all its work is on a branch", it["holds"])
        self.assertEqual(G.clean_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")["removed"], [])
        self.assertTrue(os.path.isdir(c.home))

    def test_a_copy_with_nothing_ignored_is_still_clean(self):
        c = self.made(None, {"b.txt": "b\n"}, "committed")
        git(self.proj, "fetch", "-q", os.path.join(c.home, "git"), f"HEAD:refs/heads/{c.branch}")
        self.assertEqual(G.copy_ignored(c.home), 0)
        self.assertTrue(self.item(c)["safe"])

    def test_saving_a_writers_copy_still_holds_to_its_list_and_never_commits_what_git_ignores(self):
        c = self.ignoring(agent="a1b2c3d4", plan=("w src/", "w .gitignore"))
        self.write(os.path.join(c.path, "src", "new.py"), "x = 1\n")
        it = self.item(c)
        self.assertTrue(it["saveable"])
        self.assertIn("1 path", it["note"])
        self.assertIn("2 files", it["note"])
        [got] = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")["saved"]
        files = rev(self.proj, "ls-tree", "-r", "--name-only", got["branch"]).split()
        self.assertIn("src/new.py", files)
        self.assertNotIn("build.log", files)
        self.assertNotIn("out/x.bin", files)
        self.assertTrue(os.path.exists(os.path.join(c.path, "build.log")))        # and not lost
        self.assertFalse(self.item(c)["safe"])                                   # still holds what no branch has


class TestSaving(Crashed):
    def test_saving_makes_a_branch_with_the_work_and_then_the_copy_is_safe_to_remove(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "committed in the copy")
        self.write(os.path.join(c.path, "loose.txt"), "never committed\n")         # and one never committed
        head_before = rev(self.proj, "rev-parse", "HEAD")
        it = self.item(c)
        self.assertFalse(it["safe"])
        done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
        self.assertEqual([(s["branch"], s["new"], s["committed"]) for s in done["saved"]],
                         [(f"{c.branch}-kept", True, True)])
        kept = f"{c.branch}-kept"
        self.assertEqual(rev(self.proj, "show", f"{kept}:b.txt"), "b")
        self.assertEqual(rev(self.proj, "show", f"{kept}:loose.txt"), "never committed")
        self.assertIn("saved after hoplon ended", rev(self.proj, "log", "-1", "--format=%B", kept))
        self.assertEqual(rev(self.proj, "rev-parse", "HEAD"), head_before)           # your checkout is untouched
        self.assertEqual(git_status(self.proj), "")
        it = self.item(c)
        self.assertTrue(it["safe"])                                                  # now it can be removed
        gone = G.clean_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
        self.assertEqual(gone["removed"], [it["id"]])
        self.assertFalse(os.path.exists(c.home))
        self.assertIn(kept, self.branches())                                         # and the work is still there
        saved, removed = self.audit_events("leftover_saved"), self.audit_events("leftover_removed")
        self.assertEqual((saved[0]["branch"], saved[0]["agent"], saved[0]["from_branch"], saved[0]["committed"]),
                         (kept, "a1b2c3d4", c.branch, True))
        self.assertEqual((removed[0]["kind"], removed[0]["path"], removed[0]["source"]), ("work", c.home, "test"))

    def test_a_crashed_writer_is_saved_by_its_list_and_what_it_doesnt_mark_w_stays_in_the_copy(self):
        c = self.made("a1b2c3d4", {"src/new.py": "x = 1\n", "junk.txt": "j\n", "a.txt": "changed\n"}, None,
                      plan=("w src/",))
        [it] = [i for i in G.crash_leftovers() if i["path"] == c.home]
        self.assertTrue(it["saveable"])
        done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
        [got] = done["saved"]
        self.assertEqual((got["branch"], got["left_out"]), (f"{c.branch}-kept", ["a.txt", "junk.txt"]))
        self.assertEqual(rev(self.proj, "show", f"{got['branch']}:src/new.py"), "x = 1")
        self.assertEqual(rev(self.proj, "show", f"{got['branch']}:a.txt"), "a")            # the tracked change: not kept
        self.assertEqual(rev(self.proj, "ls-tree", "-r", "--name-only", got["branch"]).split(), ["a.txt", "src/new.py"])
        self.assertEqual(open(os.path.join(c.path, "a.txt")).read(), "changed\n")         # and not lost
        self.assertEqual(open(os.path.join(c.path, "junk.txt")).read(), "j\n")
        self.assertEqual(self.audit_events("leftover_saved")[0]["left_out"], ["a.txt", "junk.txt"])
        self.assertFalse(self.item(c)["safe"])                                           # it still holds what wasn't saved
        text = "\n".join(G.saved_lines(done))
        self.assertIn("left out, outside its list (still in the copy until you remove it): a.txt, junk.txt", text)

    def test_commits_a_writer_made_are_saved_even_with_a_list_that_cant_be_read(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        self.write(os.path.join(c.path, "loose.txt"), "never committed\n")
        for bad in ("garbage", [["w", 1, True]], None):
            rec = json.load(open(os.path.join(c.home, "hoplon.json")))
            rec.pop("list", None) if bad is None else rec.update(list=bad)
            with open(os.path.join(c.home, "hoplon.json"), "w") as f:
                json.dump(rec, f)
            [it] = [i for i in G.crash_leftovers() if i["path"] == c.home]
            self.assertFalse(it["saveable"], bad)                                       # uncommitted files, list unreadable
            self.assertIn("can't be read", it["note"])
            done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
            self.assertEqual(done["saved"], [])
            self.assertIn("can't be read", done["failed"][0]["error"])
            self.assertIn("git -C", done["failed"][0]["error"])
            self.assertNotIn(f"{c.branch}-kept", self.branches())
            self.assertEqual(open(os.path.join(c.path, "loose.txt")).read(), "never committed\n")
        os.unlink(os.path.join(c.path, "loose.txt"))                                    # nothing uncommitted: the commits only
        [it] = [i for i in G.crash_leftovers() if i["path"] == c.home]
        self.assertTrue(it["saveable"])
        self.assertEqual(G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")["saved"][0]["left_out"], [])

    def test_a_users_own_session_records_no_list_and_saves_everything(self):
        c = self.made(None, {"src/new.py": "x\n", "junk.txt": "j\n", "a.txt": "changed\n"}, None)
        self.assertNotIn("list", json.load(open(os.path.join(c.home, "hoplon.json"))))
        done = G.save_leftovers(self.cfg, [self.item(c)["id"]], self.cfg.audit, "test")
        self.assertEqual(done["saved"][0]["left_out"], [])
        self.assertEqual(rev(self.proj, "ls-tree", "-r", "--name-only", done["saved"][0]["branch"]).split(),
                         ["a.txt", "junk.txt", "src/new.py"])

    def test_saving_never_replaces_a_branch_that_is_there(self):
        c = self.made(None, {"b.txt": "b\n"}, "work")
        git(self.proj, "branch", f"{c.branch}-kept")                                 # one of that name already
        mine = rev(self.proj, "rev-parse", f"{c.branch}-kept")
        done = G.save_leftovers(self.cfg, [self.item(c)["id"]], self.cfg.audit, "test")
        self.assertEqual(done["saved"][0]["branch"], f"{c.branch}-kept-2")
        self.assertEqual(rev(self.proj, "rev-parse", f"{c.branch}-kept"), mine)
        self.assertEqual(rev(self.proj, "show", f"{c.branch}-kept-2:b.txt"), "b")

    def test_a_copy_whose_commits_a_branch_has_gets_no_new_branch(self):
        c = self.made(None, {"b.txt": "b\n"}, "work")
        git(self.proj, "fetch", "-q", os.path.join(c.home, "git"), f"HEAD:refs/heads/mine")
        it = self.item(c)
        self.assertTrue(it["safe"])
        self.assertFalse(it["saveable"])
        done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
        self.assertEqual(done["saved"], [])
        self.assertEqual(self.branches().count(f"{c.branch}-kept"), 0)

    def test_a_temporary_tree_is_never_copied_back_or_saved(self):
        home = os.path.join(G.scratch_home(), "f-aaa")
        os.makedirs(os.path.join(home, "tree"))
        self.write(os.path.join(home, "tree", "x.txt"), "work\n")
        self.write(os.path.join(home, "scratch.json"),
                   json.dumps({"folder": self.path("data"), "pid": dead_pid(), "created": G.now(), "agent": "ag1",
                               "kind": "writer"}))
        [it] = G.crash_leftovers()
        done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
        self.assertEqual((done["saved"], len(done["skipped"])), ([], 1))
        self.assertIn("never copies a temporary tree's files back", done["skipped"][0]["why"])
        self.assertIn("git -C", done["skipped"][0]["why"])
        self.assertEqual(G.clean_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")["removed"], [])
        self.assertTrue(os.path.exists(os.path.join(home, "tree", "x.txt")))
        self.assertFalse(os.path.exists(self.path("data")))                          # nothing was written to the folder

    def test_a_tree_or_git_folder_that_is_a_symlink_is_never_committed_in_or_fetched_from(self):
        for part in ("tree", "git"):
            with self.subTest(part=part):
                c = self.made(None, {"b.txt": "b\n"}, "work")
                it = self.item(c)
                other = self.path("elsewhere-" + part)
                os.rename(os.path.join(c.home, part), other)
                os.symlink(other, os.path.join(c.home, part))
                before = self.branches()
                done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
                self.assertEqual(done["saved"], [])
                self.assertIn("not a folder of yours", done["failed"][0]["error"])
                self.assertEqual(self.branches(), before)                    # nothing was fetched into the project

    def test_a_tree_folder_that_is_not_there_is_an_error_not_a_crash(self):
        c = self.made(None, {"b.txt": "b\n"}, "work")
        it = self.item(c)
        G.shutil.rmtree(os.path.join(c.home, "tree"))
        done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
        self.assertIn("no tree folder", done["failed"][0]["error"])

    def test_work_and_scratch_folders_other_users_can_write_to_are_refused_and_not_listed(self):
        c = self.made(None, {"b.txt": "b\n"}, "work")
        self.assertEqual([i["path"] for i in G.crash_leftovers()], [c.home])
        os.chmod(G.work_home(), 0o777)
        self.addCleanup(os.chmod, G.work_home(), 0o700)
        self.assertEqual(G.crash_leftovers(), [])
        self.assertNotIn(c.home, [i["path"] for i in G.leftovers(self.cfg)])
        with self.assertRaises(G.HoplonError):
            G.Copy.create(self.proj, None, "sess-1")
        os.chmod(G.work_home(), 0o700)
        os.makedirs(G.scratch_home(), exist_ok=True)
        os.chmod(G.scratch_home(), 0o777)
        self.addCleanup(os.chmod, G.scratch_home(), 0o700)
        folder = self.path("folder")
        os.makedirs(folder)
        self.write(os.path.join(folder, "a.txt"), "a\n")
        f = G.Folder(folder, test_work_setup.Box())
        with self.assertRaises(G.HoplonError):
            G.Scratch.create(f, f.parse(f.text("scratch"), "scratch"))

    def test_a_project_that_is_gone_is_an_error_and_the_copy_stays(self):
        c = self.made(None, {"b.txt": "b\n"}, "work")
        it = self.item(c)
        subprocess.run(["mv", self.proj, self.proj + "-moved"], check=True)
        done = G.save_leftovers(self.cfg, [it["id"]], self.cfg.audit, "test")
        self.assertEqual(done["saved"], [])
        self.assertIn("no branch to put the work on", done["failed"][0]["error"])
        self.assertTrue(os.path.isdir(c.home))
        self.assertEqual(self.audit_events("leftover_failed")[0]["action"], "save")


def git_status(cwd):
    return rev(cwd, "status", "--porcelain")


class TestOffer(Crashed):
    """The REPL's offer at start: one notice, then s (save), r (remove the safe ones) or leave; nothing without a yes."""

    def offer(self, items, answers, yes=False):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch("builtins.input", side_effect=list(answers)), \
                mock.patch.object(G, "ask_yes", return_value=yes) as asked:
            G.crash_offer(self.cfg, self.cfg.audit, items, [self.proj], "startup")
        return out.getvalue(), asked

    def test_leaving_them_and_refusing_remove_nothing(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        safe = self.made()
        git(self.proj, "branch", safe.branch)
        items = G.crash_leftovers()
        for answers in (["l"], [""], ["x"], ["leave them"]):
            out, asked = self.offer(items, answers)
            self.assertIn("Left as they are", out)
            asked.assert_not_called()
            self.assertTrue(os.path.isdir(c.home) and os.path.isdir(safe.home), out)
        out, asked = self.offer(items, ["r", "l"], yes=False)       # a safe one is there, and the answer is no
        asked.assert_called_once()
        self.assertTrue(os.path.isdir(c.home) and os.path.isdir(safe.home), out)
        self.assertEqual(self.audit_events("leftover_removed"), [])

    def test_the_notice_says_how_many_whose_and_what_each_holds(self):
        self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        self.made()
        out, _ = self.offer(G.crash_leftovers(), ["l"])
        self.assertIn("hoplon found 2 copies left by a hoplon that is no longer running", out)
        self.assertIn("made by writing sub-agent a1b2c3d4", out)
        self.assertIn("holds commits its branch lacks", out)
        self.assertIn("1) ", out)
        self.assertIn("2) ", out)
        self.assertIn("Left as they are", out)

    def test_remove_only_takes_the_safe_ones_and_asks_first(self):
        unsaved = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        safe = self.made()
        git(self.proj, "branch", safe.branch)
        out, asked = self.offer(G.crash_leftovers(), ["r", "l"], yes=True)
        self.assertFalse(os.path.exists(safe.home))                                  # removed after the yes
        self.assertTrue(os.path.isdir(unsaved.home))                                 # holds unsaved work: stays
        asked.assert_called_once()
        self.assertIn("1 copy", asked.call_args[0][0])
        self.assertEqual([r["path"] for r in self.audit_events("leftover_removed")], [safe.home])

    def test_a_copy_with_unsaved_work_cannot_be_removed_by_the_offer(self):
        unsaved = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        out, asked = self.offer(G.crash_leftovers(), ["r", "l"], yes=True)
        self.assertTrue(os.path.isdir(unsaved.home))
        self.assertIn("None of those is safe to remove: save their work first", out)
        asked.assert_not_called()

    def test_save_then_a_yes_removes_the_copy_and_the_work_is_on_a_branch(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        out, asked = self.offer(G.crash_leftovers(), ["s"], yes=True)
        self.assertIn("Saved 1.", out)
        self.assertIn(f"{c.branch}-kept", out)
        self.assertFalse(os.path.exists(c.home))
        self.assertEqual(rev(self.proj, "show", f"{c.branch}-kept:b.txt"), "b")
        self.assertEqual(len(self.audit_events("leftover_saved")), 1)

    def test_save_then_no_keeps_the_copy_and_numbers_pick_some(self):
        a = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        b = self.made(None, {"c.txt": "c\n"}, "other work")
        items = G.crash_leftovers()
        picked = [i for i in items if i["path"] == b.home][0]
        n = items.index(picked) + 1
        out, asked = self.offer(items, [f"s {n}", "l"], yes=False)
        self.assertTrue(os.path.isdir(a.home) and os.path.isdir(b.home))             # said no: nothing removed
        kept = [x for x in self.branches() if "-kept" in x]
        self.assertEqual(len(kept), 1)                                               # only the one picked
        self.assertEqual(rev(self.proj, "show", f"{kept[0]}:c.txt"), "c")
        out, _ = self.offer(items, ["s 7", "l"])
        self.assertIn("Numbers from the list", out)

    def test_the_repl_offers_at_start_and_a_run_with_nothing_left_says_nothing(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        ep = G.Endpoint({"name": "t", "base_url": "https://llm.invalid/v1", "model": "m"}, "t.json")
        eng = G.Engine(self.cfg, ep, G.Session(self.cfg), G.PlainUI())
        repl, out = G.Repl(eng), io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch("builtins.input", side_effect=["l"]) as asked:
            repl.leftovers_at_start()
        self.assertIn("hoplon found 1 copy", out.getvalue())
        self.assertEqual(asked.call_count, 1)
        self.assertTrue(os.path.isdir(c.home))
        subprocess.run(["rm", "-rf", c.home], check=True)
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch("builtins.input", side_effect=AssertionError):
            repl.leftovers_at_start()
        self.assertEqual(out.getvalue(), "")

    def test_a_folder_hoplon_skips_is_named_with_its_reason_and_the_rest_is_still_listed(self):
        home = self.unsafe_work_home()
        [skip] = G.skipped_homes()
        self.assertEqual(skip["path"], G.work_home())
        self.assertIn("other users can write to it", skip["why"])
        self.assertEqual([i["path"] for i in G.leftovers(self.cfg) if i["kind"] == "scratch"], [home])
        ep = G.Endpoint({"name": "t", "base_url": "https://llm.invalid/v1", "model": "m"}, "t.json")
        eng = G.Engine(self.cfg, ep, G.Session(self.cfg), G.PlainUI())
        repl, out = G.Repl(eng), io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch("builtins.input", side_effect=["l"]):
            repl.leftovers_at_start()
            start = out.getvalue()
            out.truncate(0)
            out.seek(0)
            repl.command(":leftovers")
        for text in (start, out.getvalue()):
            self.assertIn(f"hoplon skipped {G.work_home()}", text)
            self.assertIn("other users can write to it", text)
        self.assertIn(home, out.getvalue())                          # what is still there is listed

    def test_nothing_is_said_about_folders_that_are_fine(self):
        self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        self.assertEqual(G.skipped_homes(), [])

    def test_leftovers_save_in_the_repl_asks_and_saves(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        ep = G.Endpoint({"name": "t", "base_url": "https://llm.invalid/v1", "model": "m"}, "t.json")
        eng = G.Engine(self.cfg, ep, G.Session(self.cfg), G.PlainUI())
        repl, out = G.Repl(eng), io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            with mock.patch.object(G, "ask_yes", return_value=False):
                repl.command(":leftovers save")
            self.assertNotIn(f"{c.branch}-kept", self.branches())
            repl.command(":leftovers")
            with mock.patch.object(G, "ask_yes", return_value=True):
                repl.command(":leftovers save")
        text = out.getvalue()
        self.assertIn(":leftovers save saves the work of 1 copy", text)
        self.assertIn("made by writing sub-agent a1b2c3d4", text)
        self.assertIn("Nothing saved.", text)
        self.assertIn("Saved 1.", text)
        self.assertIn(f"{c.branch}-kept", self.branches())
        self.assertTrue(os.path.isdir(c.home))                     # saving removes nothing


class TestProtocol(Crashed):
    """hoplon --json: one event at start when something was left; the answer is the leftovers message."""

    runs = 0

    def run_hoplon(self, api, *args):
        self.runs += 1
        home, ep = make_home(self.path(f"j{self.runs}"), api.url)
        bless_path(home, ep)
        return Proc(home, self.proj, ["-e", "test", *args], env=self.env)

    def test_the_event_names_the_copies_and_the_answers_save_then_remove(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        with FakeAPI([]) as api:
            g = self.run_hoplon(api)
            g.until("hello")
            ev = g.until("crash_leftovers")
            self.assertEqual(ev["count"], 1)
            it = ev["items"][0]
            self.assertEqual((it["path"], it["made_by"], it["role"], it["saveable"], it["safe"]),
                             (c.home, "a1b2c3d4", "writing sub-agent", True, False))
            self.assertEqual(os.path.isdir(c.home), True)               # saying it removed nothing
            g.send({"type": "leftovers", "action": "clean", "ids": [it["id"]]})
            r = g.until("leftovers")
            self.assertEqual((r["removed"], r["skipped"][0]["why"]), ([], "it needs a look first"))
            self.assertTrue(os.path.isdir(c.home))                       # refused: unsaved work
            g.send({"type": "leftovers", "action": "save", "ids": [it["id"]]})
            r = g.until("leftovers")
            self.assertEqual([s["branch"] for s in r["saved"]], [f"{c.branch}-kept"])
            self.assertTrue(r["items"][0]["safe"])
            g.send({"type": "leftovers", "action": "clean", "ids": [it["id"]]})
            r = g.until("leftovers")
            self.assertEqual(r["removed"], [it["id"]])
            g.send({"type": "leftovers", "action": "save"})              # ids go with an action
            self.assertEqual(g.until("error")["code"], "bad_message")
            g.close()
        self.assertFalse(os.path.exists(c.home))
        self.assertEqual(rev(self.proj, "show", f"{c.branch}-kept:b.txt"), "b")

    def test_the_events_name_a_folder_hoplon_skipped_and_never_fail(self):
        home = self.unsafe_work_home()
        with FakeAPI([]) as api:
            g = self.run_hoplon(api)
            g.until("hello")
            ev = g.until("crash_leftovers")
            self.assertEqual([i["path"] for i in ev["items"]], [home])
            self.assertEqual([x["path"] for x in ev["unsafe_homes"]], [G.work_home()])
            self.assertIn("other users can write to it", ev["unsafe_homes"][0]["why"])
            g.send({"type": "leftovers"})
            r = g.until("leftovers")
            self.assertEqual([x["path"] for x in r["unsafe_homes"]], [G.work_home()])
            self.assertEqual([i["path"] for i in r["items"] if i["kind"] == "scratch"], [home])
            g.close()

    def test_nothing_is_said_when_nothing_is_left_and_a_run_with_a_prompt_is_not_asked(self):
        with FakeAPI([reply("hi")]) as api:
            g = self.run_hoplon(api)
            g.until("hello")
            g.send({"type": "leftovers"})
            self.assertEqual(g.until("leftovers")["items"], [])
            g.close()
            self.assertNotIn("crash_leftovers", [e["type"] for e in g.events])
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        with FakeAPI([reply("hi")]) as api:
            g = self.run_hoplon(api, "hello there")                          # -p style: a prompt is given
            g.until("hello")
            g.until("done")
            g.close()
        self.assertNotIn("crash_leftovers", [e["type"] for e in g.events])
        self.assertTrue(os.path.isdir(c.home))

    def test_a_plain_one_shot_run_is_not_asked_anything(self):
        c = self.made("a1b2c3d4", {"b.txt": "b\n"}, "work")
        env = dict(os.environ, **self.env)
        with FakeAPI([reply("hi")]) as api:
            home, ep = make_home(self.path("k"), api.url)
            bless_path(home, ep)
            env["XDG_CONFIG_HOME"] = os.path.dirname(home)
            r = subprocess.run([sys.executable, G.__file__, "-e", "test", "hello"], env=env, cwd=self.proj, text=True,
                               capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("left by a hoplon", r.stdout + r.stderr)
        self.assertTrue(os.path.isdir(c.home))


class TestKilledHoplon(test_agents.WriterCase):
    """The #7 test: kill hoplon mid-run with a writing sub-agent; the next start reports its copy, and saves its work
    to a branch on request. A real subprocess, killed with SIGKILL while the sub-agent waits for the model."""

    def test_the_next_start_reports_the_killed_run_and_saves_its_work(self):
        root = self.repo(test_agents.FILES)
        turns = [self.ask(), call("write_file", path="src/new.py", content="x = 1\n", reason="w"),
                 slow(reply("still thinking"), 30)]
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            p = self.card(g)
            self.accept(g, p)
            work = self.path("state", "hoplon", "work")
            deadline = time.time() + 30
            while time.time() < deadline and len([r for r in api.requests if "body" in r]) < 3:
                time.sleep(0.05)
            self.assertGreaterEqual(len([r for r in api.requests if "body" in r]), 3)     # it wrote, and is waiting
            self.assertEqual(len(os.listdir(work)), 1)
            g.p.send_signal(signal.SIGKILL)
            g.p.wait(10)
            g.p.stdin.close()
            g.p.stdout.close()
            g.p.stderr.close()
        copy = os.path.join(work, os.listdir(work)[0])
        rec = json.load(open(os.path.join(copy, "hoplon.json")))
        self.assertEqual((rec["agent"], rec["kind"], rec["branch"]), (p["id"], "writer", "hoplon/work-1"))
        self.assertEqual((rec["list"], rec["sub"]), ([["w", "src", True]], "."))        # the plan's list, as the run held it
        self.assertEqual(rev(root, "branch", "--list", "hoplon/*"), "")      # nothing reached your repository
        # the next start
        with FakeAPI([]) as api:
            g = self.start(api)
            g.until("hello")
            ev = g.until("crash_leftovers")
            [it] = ev["items"]
            self.assertEqual((it["path"], it["made_by"], it["role"], it["safe"], it["saveable"]),
                             (copy, p["id"], "writing sub-agent", False, True))
            self.assertIn("made by writing sub-agent " + p["id"], it["what"])
            self.assertIn("1 uncommitted change", it["holds"])
            self.assertTrue(os.path.isdir(copy))                              # reporting removed nothing
            g.send({"type": "leftovers", "action": "save", "ids": [it["id"]]})
            r = g.until("leftovers")
            self.assertEqual([s["branch"] for s in r["saved"]], ["hoplon/work-1-kept"])
            g.send({"type": "leftovers", "action": "clean", "ids": [it["id"]]})
            self.assertEqual(g.until("leftovers")["removed"], [it["id"]])
            g.close()
        self.assertEqual(rev(root, "show", "hoplon/work-1-kept:src/new.py"), "x = 1")
        self.assertFalse(os.path.exists(copy))
        log = self.audit()
        self.assertEqual([r["event"] for r in log if r["event"].startswith("leftover_")],
                         ["leftover_saved", "leftover_removed"])
        self.assertEqual(next(r for r in log if r["event"] == "leftover_saved")["agent"], p["id"])


if __name__ == "__main__":
    unittest.main()
