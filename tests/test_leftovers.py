"""Tests for leftovers: everything hoplon makes for sandboxes and jobs is found again, with whether it is likely stale
and why, the exact command that removes it, and a clean that removes only what is stale and safe to remove. Every
place it looks is pointed into a temp directory here (TMPDIR, XDG_RUNTIME_DIR, TMUX_TMPDIR, XDG_STATE_HOME, a fake
podman on PATH), so the tests never see, or touch, the real ones."""

import ast
import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI  # noqa: E402
from test_hoplon import HERE, G, Proc, Tmp, bless_path, make_home  # noqa: E402

FAKE_PODMAN = """#!/bin/sh
case "$1 $2" in
  "ps -a") cat "$FAKE_PODMAN_PS" ;;
  "rm -f") echo "$3" >> "$FAKE_PODMAN_RM" ;;
esac
"""


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                   cwd=cwd, check=True, capture_output=True)


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


class Places(Tmp):
    """A tree with one of each kind of leftover, in temp directories named as the environment would name them."""

    def setUp(self):
        super().setUp()
        self.state, self.tmpdir = self.path("state"), self.path("tmp")
        self.runtime, self.tmux = self.path("run"), self.path("tmuxdir")
        self.bin = self.path("bin")
        for d in (self.state, self.tmpdir, self.runtime, self.tmux, self.bin):
            os.makedirs(d)
        os.makedirs(os.path.join(self.tmux, f"tmux-{os.getuid()}"))
        with open(os.path.join(self.bin, "podman"), "w") as f:
            f.write(FAKE_PODMAN)
        os.chmod(os.path.join(self.bin, "podman"), 0o755)
        self.ps = self.path("ps.json")
        self.rm = self.path("rm.log")
        self.write(self.ps, "[]")
        self.env = {"XDG_STATE_HOME": self.state, "TMPDIR": self.tmpdir, "XDG_RUNTIME_DIR": self.runtime,
                    "TMUX_TMPDIR": self.tmux, "PATH": self.bin + os.pathsep + os.environ["PATH"],
                    "FAKE_PODMAN_PS": self.ps, "FAKE_PODMAN_RM": self.rm}
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        G.tempfile.tempdir = None                       # gettempdir() reads TMPDIR again
        self.addCleanup(setattr, G.tempfile, "tempdir", None)
        self.cfg = G.Config(self.path("home", "hoplon"))
        self.cfg.ensure()

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def old(self, path, hours=5):
        t = time.time() - hours * 3600
        os.utime(path, (t, t), follow_symlinks=False)

    def repo(self, name):
        top = self.path(name)
        os.makedirs(top)
        git(top, "init", "-q", "-b", "main")
        self.write(os.path.join(top, "a.txt"), "a\n")
        git(top, "add", "-A")
        git(top, "commit", "-q", "-m", "a")
        return os.path.realpath(top)

    def by(self, items, kind):
        return [i for i in items if i["kind"] == kind]


class TestScan(Places):
    def test_samples_folders_are_stale_once_their_hoplon_has_exited(self):
        proj = self.repo("proj")
        gone = G.Fixtures(self.cfg.fixtures_dir, proj, "s1")
        gone.add([], proj) if False else gone.ensure()
        meta = os.path.join(gone.group, "s1.json")
        rec = json.load(open(meta))
        json.dump(dict(rec, pid=dead_pid()), open(meta, "w"))
        live = G.Fixtures(self.cfg.fixtures_dir, proj, "s2")
        live.ensure()
        with mock.patch.object(G, "hoplon_alive", lambda pid: pid == os.getpid()):
            items = {i["path"]: i for i in self.by(G.leftovers(self.cfg), "fixtures")}
        self.assertIn("has exited", items[gone.dir]["stale"])
        self.assertTrue(items[gone.dir]["safe"])
        self.assertEqual(items[gone.dir]["remove"], f"rm -rf -- {gone.dir} {meta}")
        self.assertIsNone(items[live.dir]["stale"])
        self.assertFalse(items[live.dir]["safe"])

    def copy(self, proj, name, branch, pid, extra_commit=False):
        home = os.path.join(self.state, "hoplon", "work", name)
        os.makedirs(home)
        git(home, "clone", "-q", "--bare", proj, "git")
        if extra_commit:
            tree = os.path.join(home, "tree")
            git(home, "clone", "-q", os.path.join(home, "git"), tree)
            self.write(os.path.join(tree, "b.txt"), "b\n")
            git(tree, "add", "-A")
            git(tree, "commit", "-q", "-m", "b")
            git(tree, "push", "-q", "origin", "HEAD:main")
        self.write(os.path.join(home, "hoplon.json"),
                   json.dumps({"project": proj, "branch": branch, "pid": pid, "created": G.now()}))
        return home

    def test_work_copies_say_whether_removing_them_loses_commits(self):
        proj = self.repo("proj")
        git(proj, "branch", "hoplon/work-1")
        saved = self.copy(proj, "proj-1-aaa", "hoplon/work-1", dead_pid())
        unsaved = self.copy(proj, "proj-2-bbb", "hoplon/work-2", dead_pid(), extra_commit=True)
        unknown = os.path.join(self.state, "hoplon", "work", "proj-3-ccc")
        os.makedirs(unknown)
        items = {i["path"]: i for i in self.by(G.leftovers(self.cfg), "work")}
        self.assertTrue(items[saved]["safe"])
        self.assertIn("has ended", items[saved]["stale"])
        self.assertFalse(items[unsaved]["safe"])
        self.assertIn("HEAD:refs/heads/hoplon/work-2-kept", items[unsaved]["note"])
        self.assertFalse(items[unknown]["safe"])
        self.assertIn("look in it before removing it", items[unknown]["note"])

    def test_a_temporary_tree_left_behind_is_never_safe_to_remove(self):
        base = os.path.join(self.state, "hoplon", "scratch")
        gone, live = os.path.join(base, "f-aaa"), os.path.join(base, "f-bbb")
        for home, pid in ((gone, dead_pid()), (live, os.getpid())):
            os.makedirs(os.path.join(home, "tree"))
            self.write(os.path.join(home, "scratch.json"),
                       json.dumps({"folder": "/data/run", "pid": pid, "created": G.now()}))
        with mock.patch.object(G, "hoplon_alive", lambda pid: pid == os.getpid()):
            items = {i["path"]: i for i in self.by(G.leftovers(self.cfg), "scratch")}
        self.assertIn("has ended", items[gone]["stale"])
        self.assertFalse(items[gone]["safe"])
        self.assertIn("copy what you want into /data/run", items[gone]["note"])
        self.assertEqual(items[gone]["remove"], f"rm -rf -- {gone}")
        self.assertIsNone(items[live]["stale"])

    def test_work_branches_merged_are_stale_and_unmerged_are_your_work(self):
        proj = self.repo("proj")
        git(proj, "branch", "hoplon/work-1")
        git(proj, "checkout", "-q", "-b", "hoplon/work-2")
        self.write(os.path.join(proj, "c.txt"), "c\n")
        git(proj, "add", "-A")
        git(proj, "commit", "-q", "-m", "c")
        git(proj, "checkout", "-q", "main")
        G.remember_project(proj)
        items = {i["path"]: i for i in self.by(G.leftovers(self.cfg), "branch")}
        merged, mine = items[proj + "#hoplon/work-1"], items[proj + "#hoplon/work-2"]
        self.assertEqual(merged["stale"], "merged into your current branch")
        self.assertEqual(merged["remove"], f"git -C {proj} branch -d hoplon/work-1")
        self.assertIsNone(mine["stale"])
        self.assertIn("your work to review", mine["note"])

    def test_clean_leftovers_removes_merged_branch_via_extra_projects(self):
        proj = self.repo("extra-proj")
        git(proj, "branch", "hoplon/work-1")
        items = self.by(G.leftovers(self.cfg, [proj]), "branch")
        self.assertEqual(len(items), 1)
        done = G.clean_leftovers(self.cfg, [items[0]["id"]], self.cfg.audit, "test", [proj])
        self.assertEqual(done["removed"], [items[0]["id"]])
        self.assertEqual(done["skipped"], [])

    def test_containers_temp_files_and_tui_folders(self):
        dead = dead_pid()
        json.dump([{"Names": [f"hoplon-{dead}-1-0123456789ab"], "Created": time.time() - 99, "State": "exited"},
                   {"Names": [f"hoplon-{os.getpid()}-2-0123456789ab"], "Created": time.time(), "State": "running"},
                   {"Names": ["hoplon-db"], "Created": 0, "State": "running"}], open(self.ps, "w"))
        for name in ("hoplon-sh-abc", "hoplon-x1y2z3.txt", "hoplon-notes"):
            self.write(os.path.join(self.tmpdir, name), "x")
            self.old(os.path.join(self.tmpdir, name))
        self.write(os.path.join(self.tmpdir, "hoplon-sh-new"), "x")
        os.makedirs(os.path.join(self.tmpdir, "hoplon-empty-q"))
        self.old(os.path.join(self.tmpdir, "hoplon-empty-q"))
        os.makedirs(os.path.join(self.tmpdir, "hoplon-test-q"))
        dead_tui = os.path.join(self.runtime, "hoplon-tui.AAAA")
        live_tui = os.path.join(self.runtime, "hoplon-tui.BBBB")
        os.makedirs(dead_tui)
        os.makedirs(live_tui)
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(os.path.join(live_tui, "sock"))
        srv.listen(1)
        self.addCleanup(srv.close)
        gone = socket.socket(socket.AF_UNIX)
        gone.bind(os.path.join(self.tmux, f"tmux-{os.getuid()}", "hoplon-tui-123"))
        gone.close()
        with mock.patch.object(G, "hoplon_alive", lambda pid: pid == os.getpid()):
            items = G.leftovers(self.cfg)
        names = {os.path.basename(i["path"].split(":", 1)[-1]): i for i in items}
        self.assertIn("has exited", names[f"hoplon-{dead}-1-0123456789ab"]["stale"])
        self.assertEqual(names[f"hoplon-{dead}-1-0123456789ab"]["remove"],
                         f"podman rm -f hoplon-{dead}-1-0123456789ab")
        self.assertIsNone(names[f"hoplon-{os.getpid()}-2-0123456789ab"]["stale"])
        self.assertNotIn("hoplon-db", names)                       # not one of ours, by its name
        self.assertTrue(names["hoplon-sh-abc"]["stale"])
        self.assertIn("may hold what you typed", names["hoplon-sh-abc"]["what"])
        self.assertTrue(names["hoplon-x1y2z3.txt"]["stale"])
        self.assertIsNone(names["hoplon-sh-new"]["stale"])          # too new to call stale
        self.assertTrue(names["hoplon-empty-q"]["stale"])
        self.assertNotIn("hoplon-notes", names)
        self.assertNotIn("hoplon-test-q", names)
        self.assertEqual(names["hoplon-tui.AAAA"]["stale"], "no hoplon-tui is listening in it")
        self.assertIsNone(names["hoplon-tui.BBBB"]["stale"])
        self.assertIn("socket file is left", names["hoplon-tui-123"]["stale"])

    def test_a_tmux_socket_of_another_user_is_not_listed(self):
        sockets = os.path.join(self.tmux, f"tmux-{os.getuid()}")
        self.write(os.path.join(sockets, "hoplon-tui-123"), "")
        self.assertEqual(len(G.leftover_tui([], sockets)), 1)
        mine = os.getuid()
        with mock.patch.object(G.os, "getuid", lambda: mine + 1):
            self.assertEqual(G.leftover_tui([], sockets), [])

    def test_a_temporary_file_or_folder_in_use_is_never_safe_to_remove(self):
        folder = os.path.join(self.tmpdir, "hoplon-root-inuse")
        buffer = os.path.join(self.tmpdir, "hoplon-mem-inuse.md")
        os.makedirs(folder)
        self.write(buffer, "x")
        self.old(folder)
        self.old(buffer)
        holders = [subprocess.Popen(["sleep", "60"], cwd=folder),                  # works in one
                   subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", buffer])]    # names the other
        for p in holders:
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
        items = {os.path.basename(i["path"]): i for i in G.leftover_temp(self.tmpdir)}
        for name in ("hoplon-root-inuse", "hoplon-mem-inuse.md"):
            self.assertEqual((items[name]["stale"], items[name]["safe"], items[name]["remove"]), (None, False, ""))
            self.assertIn("in use", items[name]["what"])
        for p in holders:
            p.kill()
            p.wait()
        items = G.leftover_temp(self.tmpdir)
        self.assertEqual([bool(i["safe"]) for i in items], [True, True])

    def test_a_folder_hoplon_holds_for_a_run_is_in_use(self):
        with G.held_dir(prefix="hoplon-empty-") as d:
            self.old(d)
            (item,) = G.leftover_temp(self.tmpdir)
            self.assertEqual((item["stale"], item["safe"]), (None, False))

    def test_every_temporary_name_hoplon_makes_is_listed(self):
        """Every file or folder the source makes in the system's temporary folder, by the start and end of its
        name, is one leftover_temp knows. A call with dir= makes it elsewhere."""
        root = os.path.dirname(HERE) if os.path.basename(HERE) == "tests" else HERE
        makers = {"mkstemp": False, "mkdtemp": True, "TemporaryDirectory": True, "held_dir": True,
                  "NamedTemporaryFile": False}
        sources = [os.path.join(root, "hoplon")]
        for top in ("hoplon_core", "tui", "tools", "panels"):
            for d, _, files in os.walk(os.path.join(root, top)):
                sources += [os.path.join(d, f) for f in files if f.endswith(".py") or f == "hoplon-tui"]
        found = set()
        for path in sources:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            if text.startswith(("#!/bin/sh", "#!/usr/bin/env bash", "#!/bin/bash")):
                continue
            for node in ast.walk(ast.parse(text)):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", getattr(node.func, "id", None))
                kw = {k.arg: k.value for k in node.keywords}
                if name not in makers or "dir" in kw:
                    continue
                if name == "TemporaryDirectory" and isinstance(kw.get("prefix"), ast.Name):
                    continue                                    # held_dir itself: its callers are checked
                where = f"{os.path.relpath(path, root)}:{node.lineno}"
                self.assertIsInstance(kw.get("prefix"), ast.Constant, f"{where}: give the name a literal prefix")
                suffix = kw["suffix"].value if "suffix" in kw else ""
                found.add((kw["prefix"].value, suffix, makers[name]))
        with open(os.path.join(root, "sandbox", "run"), encoding="utf-8") as f:
            found |= {(m, "", True) for m in re.findall(r"mktemp -d [^\n]*/(hoplon-[\w-]*?)X{4,}", f.read())}
        self.assertIn(("hoplon-sbx-", "", True), found)
        self.assertGreater(len(found), 8)
        for prefix, suffix, is_dir in sorted(found):
            with self.subTest(prefix=prefix, suffix=suffix):
                path = os.path.join(self.tmpdir, prefix + "q1w2e3r4" + suffix)
                os.mkdir(path) if is_dir else self.write(path, "x")
                self.assertIn(path, [i["path"] for i in G.leftover_temp(self.tmpdir)])

    def test_clean_removes_only_what_is_stale_and_safe_now(self):
        proj = self.repo("proj")
        keep = self.copy(proj, "proj-2-bbb", "hoplon/work-2", dead_pid(), extra_commit=True)
        for name in ("hoplon-sh-a", "hoplon-sh-b"):
            self.write(os.path.join(self.tmpdir, name), "x")
            self.old(os.path.join(self.tmpdir, name))
        items = G.leftovers(self.cfg)
        ids = [i["id"] for i in items]
        logged = []
        audit = mock.Mock(log=lambda e, **f: logged.append((e, f)))
        os.remove(os.path.join(self.tmpdir, "hoplon-sh-b"))         # gone between the listing and the clean
        done = G.clean_leftovers(self.cfg, ids, audit, "test")
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "hoplon-sh-a")))
        self.assertTrue(os.path.isdir(keep))                          # it may hold commits: never removed by clean
        self.assertEqual(len(done["removed"]), 1)
        self.assertEqual({s["why"] for s in done["skipped"]}, {"it needs a look first", "already gone"})
        self.assertEqual([e for e, _ in logged], ["leftover_removed"])

    def test_alike_stale_ones_are_one_entry_with_one_command(self):
        for n in range(5):
            self.write(os.path.join(self.tmpdir, f"hoplon-sh-{n}"), "x")
            self.old(os.path.join(self.tmpdir, f"hoplon-sh-{n}"))
        text = "\n".join(G.leftover_lines(G.leftovers(self.cfg), "hoplon --clean-stale"))
        self.assertIn("✗ 5 × a captured :sh session", text)
        self.assertEqual(text.count("remove: rm -rf --"), 1)
        self.assertIn("hoplon --clean-stale removes the 5 stale ones", text)
        self.assertIn("Nothing left over", G.leftover_lines([], "x")[0])


class TestCopyRecord(Places):
    def test_a_work_copy_says_whose_it_is(self):
        proj = self.repo("proj")
        copy, _ = G.Copy.create(proj)
        self.addCleanup(copy.remove)
        rec = json.load(open(os.path.join(copy.home, "hoplon.json")))
        self.assertEqual((rec["project"], rec["branch"], rec["pid"]), (proj, copy.branch, os.getpid()))
        self.assertEqual(json.load(open(G.projects_file())), [proj])
        self.assertFalse(os.path.exists(os.path.join(copy.path, "hoplon.json")))   # not where the model looks


class TestTuiDirs(Places):
    """hoplon-tui's private folder goes in $XDG_RUNTIME_DIR, else $TMPDIR, else /tmp; leftovers look where it would
    have gone, by the same rule as tui/hoplon-tui's runtime_base."""

    def setUp(self):
        super().setUp()
        self.system_tmp = self.path("systmp")       # stands in for /tmp, so the tests never list the real one
        os.makedirs(self.system_tmp)
        patcher = mock.patch.object(G, "SYSTEM_TMP", self.system_tmp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def runtime_base(self, env):
        with open(os.path.join(os.path.dirname(HERE), "tui", "hoplon-tui"), encoding="utf-8") as f:
            script = f.read()
        fns = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", script, re.S | re.M).group(0)
                      for name in ("trusted", "runtime_base"))
        r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + fns + "state_name=hoplon-tui.XXXXXX\nruntime_base"],
                           env=env, text=True, capture_output=True, check=True)
        return r.stdout.strip()

    def folder(self, name, mode):
        d = self.path(name)
        os.makedirs(d)
        os.chmod(d, mode)
        self.addCleanup(os.chmod, d, 0o700)
        return d

    def link(self, name, target):
        os.symlink(target, self.path(name))
        return self.path(name)

    def test_the_launcher_and_the_listing_agree(self):
        long = self.path("x" * (G.SOCKET_PATH_MAX - len(self.tmp)))
        os.makedirs(long)
        base = {"PATH": os.environ["PATH"]}
        cases = [({"XDG_RUNTIME_DIR": self.runtime, "TMPDIR": self.tmpdir}, self.runtime),
                 ({"TMPDIR": self.tmpdir}, self.tmpdir),
                 ({"XDG_RUNTIME_DIR": self.path("missing"), "TMPDIR": self.tmpdir + "//"}, self.tmpdir),
                 ({"TMPDIR": "relative"}, "/tmp"),
                 ({"TMPDIR": long}, "/tmp"),                                      # too long for the socket in it
                 ({"TMPDIR": self.folder("shut", 0o600)}, "/tmp"),               # writable, but can't be entered
                 ({"TMPDIR": self.folder("open", 0o777)}, "/tmp"),               # others could rename what's in it
                 ({"TMPDIR": self.folder("sticky", 0o1777)}, self.path("sticky")),   # like /tmp: they can't
                 ({"TMPDIR": self.link("link", self.tmpdir)}, self.tmpdir),          # the folder, not the link
                 ({}, "/tmp")]
        for env, want in cases:
            with self.subTest(env=env):
                self.assertEqual(self.runtime_base(dict(base, **env)), want)
                self.assertEqual(G.tui_dirs(env)[0], self.system_tmp if want == "/tmp" else want)

    def test_every_place_an_earlier_run_could_have_used_is_listed(self):
        both = {"XDG_RUNTIME_DIR": self.runtime, "TMPDIR": self.tmpdir}
        self.assertEqual(G.tui_dirs(both), [self.runtime, self.tmpdir])   # one run may have had no XDG_RUNTIME_DIR
        # Without XDG_RUNTIME_DIR, hoplon-tui used /tmp before it followed TMPDIR.
        self.assertEqual(G.tui_dirs({"TMPDIR": self.tmpdir}), [self.tmpdir, self.system_tmp])
        odd = os.fsdecode(os.fsencode(self.tmp) + b"/\xff")             # a name that isn't UTF-8: no crash
        os.makedirs(odd)
        self.assertEqual(G.tui_dirs({"TMPDIR": odd}), [odd, self.system_tmp])

    def test_folders_in_tmpdir_and_the_old_place_are_listed(self):
        os.environ.pop("XDG_RUNTIME_DIR")
        os.makedirs(os.path.join(self.tmpdir, "hoplon-tui.CCCC"))
        os.makedirs(os.path.join(self.system_tmp, "hoplon-tui.DDDD"))
        tui = {os.path.basename(i["path"]): i for i in G.leftovers(self.cfg) if i["kind"] == "tui"}
        self.assertEqual(sorted(tui), ["hoplon-tui.CCCC", "hoplon-tui.DDDD"])
        self.assertEqual(tui["hoplon-tui.CCCC"]["stale"], "no hoplon-tui is listening in it")

    def test_one_made_on_another_host_is_never_called_stale(self):
        # A shared TMPDIR on a cluster: its socket can't be reached from here, live or not.
        os.environ.pop("XDG_RUNTIME_DIR")
        for name, host in (("hoplon-tui.EEEE", "node-elsewhere"), ("hoplon-tui.FFFF", os.uname().nodename)):
            self.write(os.path.join(self.tmpdir, name, "host"), host + "\n")
        tui = {os.path.basename(i["path"]): i for i in G.leftovers(self.cfg) if i["kind"] == "tui"}
        self.assertIsNone(tui["hoplon-tui.EEEE"]["stale"])
        self.assertIn("made on node-elsewhere", tui["hoplon-tui.EEEE"]["what"])
        self.assertEqual(tui["hoplon-tui.FFFF"]["stale"], "no hoplon-tui is listening in it")


class TestCommands(Places):
    def run_hoplon(self, *args, stdin=None):
        env = dict(os.environ, XDG_CONFIG_HOME=self.path("home"))
        return subprocess.run([sys.executable, G.__file__, *args], env=env, cwd=self.tmp, text=True,
                              capture_output=True, stdin=stdin or subprocess.DEVNULL, timeout=60)

    def test_list_as_text_and_json_and_clean_needs_a_terminal(self):
        self.write(os.path.join(self.tmpdir, "hoplon-sh-a"), "x")
        self.old(os.path.join(self.tmpdir, "hoplon-sh-a"))
        r = self.run_hoplon("--leftovers")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("likely stale: left over, 5 h old", r.stdout)
        r = self.run_hoplon("--leftovers", "--json")
        self.assertEqual([i["kind"] for i in json.loads(r.stdout)["items"]], ["temp"])
        r = self.run_hoplon("--clean-stale")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("needs a terminal", r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.tmpdir, "hoplon-sh-a")))

    def test_the_json_message(self):
        self.write(os.path.join(self.tmpdir, "hoplon-sh-a"), "x")
        self.old(os.path.join(self.tmpdir, "hoplon-sh-a"))
        home, ep = make_home(self.path("j"), "http://127.0.0.1:9/v1")
        bless_path(home, ep)
        with FakeAPI([]):
            g = Proc(home, self.tmp, ["-e", "test"], env=self.env)
            hello = g.until("hello")
            self.assertIn("leftovers", hello["features"])
            g.send({"type": "leftovers"})
            items = g.until("leftovers")["items"]
            self.assertEqual([i["kind"] for i in items], ["temp"])
            for bad in ({"action": "clean"}, {"action": "nuke", "ids": ["x"]}, {"ids": [1]}):
                g.send(dict(bad, type="leftovers"))
                self.assertEqual(g.until("error")["code"], "bad_message")
            g.send({"type": "leftovers", "action": "clean", "ids": [items[0]["id"]]})
            ev = g.until("leftovers")
            self.assertEqual((ev["removed"], ev["items"]), ([items[0]["id"]], []))
            g.close()
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "hoplon-sh-a")))

    def test_repl(self):
        self.write(os.path.join(self.tmpdir, "hoplon-sh-a"), "x")
        self.old(os.path.join(self.tmpdir, "hoplon-sh-a"))
        ep = G.Endpoint({"name": "t", "base_url": "https://llm.invalid/v1", "model": "m"}, "t.json")
        eng = G.Engine(self.cfg, ep, G.Session(self.cfg), G.PlainUI())
        repl, out = G.Repl(eng), io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            repl.command(":leftovers")
            with mock.patch.object(G, "ask_yes", return_value=False):
                repl.command(":leftovers clean")
            self.assertTrue(os.path.exists(os.path.join(self.tmpdir, "hoplon-sh-a")))
            with mock.patch.object(G, "ask_yes", return_value=True):
                repl.command(":leftovers clean")
            repl.command(":leftovers sometimes")
        text = out.getvalue()
        self.assertIn(":leftovers clean removes the 1 stale one", text)
        self.assertIn("Removed 1.", text)
        self.assertIn("usage: :leftovers", text)
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "hoplon-sh-a")))


if __name__ == "__main__":
    unittest.main()
