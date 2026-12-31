"""hoplon-tui --list, driving the real launcher: each test has its own tmux socket directory, config, state, data,
runtime and temporary folders, and ends only the servers it started there.
Run: python3 -m unittest discover -s tests -p test_tui_list.py"""

import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)
from test_tui import FakeAPI, G, REPO, call, reply  # noqa: E402
from fakeapi import slow  # noqa: E402

LAUNCHER = os.path.join(REPO, "tui", "hoplon-tui")
NOTHING = "No hoplon-tui session is running on this host.\n"


def until(what, check, timeout=15):
    end = time.time() + timeout
    while True:
        got = check()
        if got:
            return got
        if time.time() > end:
            raise AssertionError(f"never: {what}")
        time.sleep(0.1)


@unittest.skipUnless(shutil.which("tmux") and shutil.which("script"), "needs tmux and script")
class TestList(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="gl-", dir="/tmp"))     # short: socket paths are limited
        self.addCleanup(shutil.rmtree, self.tmp, True)
        dirs = {"XDG_CONFIG_HOME": "cfg", "XDG_STATE_HOME": "state", "XDG_DATA_HOME": "data",
                "XDG_RUNTIME_DIR": "run", "TMPDIR": "tmp", "TMUX_TMPDIR": "tmux", "HOME": "home"}
        self.env = dict(os.environ, LANG="C.UTF-8", TERM="xterm-256color", EDITOR="true", VISUAL="true")
        for var, name in dirs.items():
            self.env[var] = os.path.join(self.tmp, name)
            os.mkdir(self.env[var], 0o700)
        for var in ("TMUX", "TMUX_PANE", "HOPLON_TUI_SOCKET", "HOPLON_TUI_NESTED", "HOPLON_BIN"):
            self.env.pop(var, None)
        self.sockets = os.path.join(self.env["TMUX_TMPDIR"], f"tmux-{os.getuid()}")
        self.addCleanup(self.end_servers)       # runs before the folders go

    def end_servers(self):
        for path in self.socket_paths():
            subprocess.run(["tmux", "-S", path, "kill-server"], capture_output=True, timeout=10)

    def socket_paths(self):
        """The sockets alone: tmux also keeps NAME.lock there while it starts a server."""
        try:
            paths = [os.path.join(self.sockets, n) for n in sorted(os.listdir(self.sockets))]
            return [p for p in paths if stat.S_ISSOCK(os.lstat(p).st_mode)]
        except FileNotFoundError:
            return []

    def folder(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        return path

    def configure(self, api, *folders):
        home = os.path.join(self.env["XDG_CONFIG_HOME"], "hoplon")
        os.makedirs(os.path.join(home, "endpoints"))
        ep = os.path.join(home, "endpoints", "test.json")
        G.write_private(ep, '{"name": "test", "base_url": "%s", "model": "fake-model", "context_limit": 100000}'
                        % api.url)
        cfg = G.Config(home)
        cfg.ensure()
        cfg.set_blessed(ep, {"kind": "endpoint", "name": "test", "hash": G.hash_file(ep)})
        for folder in folders:
            G.save_project_choices(cfg, folder, {"asked": "2026-12-20T00:00:00", "marks": []})

    def tmux(self, sock, *args):
        return subprocess.run(["tmux", "-u", "-S", sock, *args], env=self.env, capture_output=True, text=True,
                              timeout=10).stdout

    def option(self, sock, name):
        return self.tmux(sock, "show", "-sqv", f"@hoplon_{name}").strip()

    def state(self, sock, want):
        until(f"state {want}", lambda: self.option(sock, "state") == want)

    def pane(self, sock, which):
        """The conversation or the prompt pane's id."""
        return self.tmux(sock, "show", "-gv", f"@hoplon_{which}_pane").strip()

    def say(self, sock, text):
        self.tmux(sock, "send-keys", "-t", self.pane(sock, "prompt"), "-l", text)
        self.tmux(sock, "send-keys", "-t", self.pane(sock, "prompt"), "Enter")

    def start(self, folder, args="-e test", **env):
        """The launcher in a terminal of its own: (the terminal's process, its server's socket)."""
        before = set(self.socket_paths())
        proc = subprocess.Popen(["script", "-qfc", f"stty cols 110 rows 40; {shlex.quote(LAUNCHER)} {args}",
                                 "/dev/null"], cwd=folder, env=dict(self.env, **env), stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.kill(), proc.wait(10), proc.stdin.close()))
        sock = until("a new tmux server", lambda: sorted(set(self.socket_paths()) - before))[0]
        try:
            until("state idle", lambda: self.option(sock, "state") == "idle", 40)
        except AssertionError:
            panes = self.tmux(sock, "list-panes", "-a", "-F", "#{pane_id}").split()
            self.fail(f"never idle: state {self.option(sock, 'state')!r}, the terminal's exit {proc.poll()}\n"
                      + "".join(self.tmux(sock, "capture-pane", "-p", "-t", p).rstrip() + "\n--\n" for p in panes))
        until("attached", lambda: self.tmux(sock, "display", "-p", "-t", "hoplon", "#{session_attached}").strip() == "1")
        return proc, sock

    def list(self, *args, **env):
        r = subprocess.run([LAUNCHER, "--list", *args], cwd=self.tmp, env=dict(self.env, **env), capture_output=True,
                           text=True, encoding="utf-8", timeout=60, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr

    def listed(self, **env):
        """{the attach command: the line about that session}"""
        rc, out, err = self.list(**env)
        self.assertEqual((rc, err), (0, ""), out)
        if out == NOTHING:
            return {}
        rows = out.splitlines()
        self.assertEqual(len(rows) % 2, 0, out)
        return {cmd.strip(): line for line, cmd in zip(rows[::2], rows[1::2])}

    def private_folders(self):
        run = self.env["XDG_RUNTIME_DIR"]
        return [os.path.join(run, n) for n in os.listdir(run) if n.startswith("hoplon-tui.")]

    def test_nothing_running_says_so_and_starts_nothing(self):
        self.assertEqual(self.list(), (0, NOTHING, ""))
        for var in ("TMUX_TMPDIR", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "TMPDIR"):
            self.assertEqual(os.listdir(self.env[var]), [], var)

    def test_list_takes_no_option_that_starts_a_conversation(self):
        for args in (["-e", "test"], ["-S", "name"], ["-p", "x"], ["--no-save"], ["--coding"], ["--files"],
                     ["--no-panel"], ["-k", "s"]):
            with self.subTest(args=args):
                rc, out, err = self.list(*args)
                self.assertNotEqual(rc, 0)
                self.assertIn("--list only lists", err)
        self.assertEqual(os.listdir(self.env["TMUX_TMPDIR"]), [])

    def test_two_sessions_one_whose_terminal_is_lost_are_listed_and_can_be_attached(self):
        one, two = self.folder("project one"), self.folder("two")
        with FakeAPI([]) as api:
            self.configure(api, one, two)
            first, sock1 = self.start(one, "-e test -S tui-first")
            _, sock2 = self.start(two, "-e test --no-save")
            first.kill()                                  # the terminal under it is gone
            first.wait(10)
            until("detached", lambda: self.tmux(sock1, "display", "-p", "-t", "hoplon",
                                                "#{session_attached}").strip() == "0")
            before = (self.socket_paths(), sorted(self.private_folders()))
            rows = self.listed()
            self.assertEqual((self.socket_paths(), sorted(self.private_folders())), before)
            cmd1, cmd2 = (f"tmux -L {os.path.basename(s)} attach" for s in (sock1, sock2))
            self.assertEqual(sorted(rows), sorted([cmd1, cmd2]))
            for part in ("tui-first", one, "profile (none)", "endpoint test", " old  detached  idle"):
                self.assertIn(part, rows[cmd1])
            for part in ("(not saved)", two, " old  attached  idle"):
                self.assertIn(part, rows[cmd2])
            again = subprocess.Popen(["script", "-qfc", f"stty cols 110 rows 40; {cmd1}", "/dev/null"], env=self.env,
                                     stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(lambda: (again.kill(), again.wait(10), again.stdin.close()))
            until("attached again", lambda: "  attached  " in self.listed()[cmd1])

    def test_busy_waiting_and_exited(self):
        wd = self.folder("wd")
        turns = [slow(reply("Hello there."), 4), call("write_file", path="new.txt", content="x\n", reason="r")]
        with FakeAPI(turns) as api:
            self.configure(api, wd)
            _, sock = self.start(wd)
            self.say(sock, "hi")
            self.state(sock, "busy")
            (line,) = self.listed().values()
            self.assertTrue(line.endswith("  busy"), line)
            self.state(sock, "idle")
            self.say(sock, "make a file")
            self.state(sock, "waiting")
            (line,) = self.listed().values()
            self.assertTrue(line.endswith("  waiting for an answer"), line)
            pane = self.tmux(sock, "display", "-p", "-t", self.pane(sock, "conv"), "#{pane_pid}").strip()
            tree = subprocess.run(["ps", "-e", "-o", "pid=,ppid=,args="], capture_output=True, text=True).stdout
            procs = [ln.split(None, 2) for ln in tree.splitlines()]
            below, more = {pane}, True
            while more:
                more = {p for p, pp, _ in procs if pp in below} - below
                below |= more
            (child,) = [p for p, _, a in procs if p in below and "--json" in a and "conversation.py" not in a
                        and not a.startswith(("sh ", "bash "))]
            os.kill(int(child), signal.SIGKILL)           # hoplon, under the pane this test started
            self.state(sock, "exited")
            (line,) = self.listed().values()
            self.assertTrue(line.endswith("  exited"), line)

    def test_a_session_whose_private_folder_is_gone_is_listed_in_full(self):
        wd = self.folder("wd")
        with FakeAPI([]) as api:
            self.configure(api, wd)
            _, sock = self.start(wd, "-e test -S tui-kept")
            for folder in self.private_folders():
                shutil.rmtree(folder)                     # as at the user's last logout
            (line,) = self.listed().values()
            for part in ("tui-kept", wd, "endpoint test", "attached", "idle"):
                self.assertIn(part, line)

    def test_a_socket_of_your_own_is_found_and_not_one_from_another_host(self):
        wd = self.folder("wd")
        with FakeAPI([]) as api:
            self.configure(api, wd)
            _, sock = self.start(wd, HOPLON_TUI_SOCKET="mine")
            self.assertEqual(os.path.basename(sock), "mine")
            self.assertEqual(list(self.listed()), ["tmux -L mine attach"])
            # listed from a shell whose TMUX_TMPDIR differs: by the socket's path
            self.assertEqual(list(self.listed(TMUX_TMPDIR=self.folder("elsewhere"))), [f"tmux -S {sock} attach"])
            (private,) = self.private_folders()
            with open(os.path.join(private, "host"), "w") as f:
                f.write("some-other-node\n")
            self.assertEqual(self.listed(), {})

    def test_dead_sockets_are_not_listed(self):
        os.mkdir(self.sockets, 0o700)
        path = os.path.join(self.sockets, "hoplon-tui-999999999")
        s = socket.socket(socket.AF_UNIX)
        s.bind(path)
        s.close()
        private = os.path.join(self.env["XDG_RUNTIME_DIR"], "hoplon-tui.dead00")
        os.mkdir(private, 0o700)
        with open(os.path.join(private, "session"), "w") as f:
            f.write('{"socket": "hoplon-tui-999999999", "socket_path": "%s"}' % path)
        os.mkfifo(os.path.join(self.folder("run/hoplon-tui.fifo00"), "session"))    # never waited on
        self.assertEqual(self.list(), (0, NOTHING, ""))
        self.assertTrue(os.path.exists(path))

    def test_an_older_server_and_one_that_hangs(self):
        wd = self.folder("old #{pid}")
        os.mkdir(self.sockets, 0o700)
        old = os.path.join(self.sockets, "hoplon-tui-424242")
        self.tmux(old, "-f", "/dev/null", "new-session", "-d", "-s", "hoplon", "-c", wd.replace("#", "##"),
                  "sleep 300")
        hung = os.path.join(self.sockets, "hoplon-tui-434343")
        self.tmux(hung, "-f", "/dev/null", "new-session", "-d", "-s", "hoplon", "sleep 300")
        pid = int(self.tmux(hung, "display", "-p", "#{pid}"))
        os.kill(pid, signal.SIGSTOP)                       # the server this test started
        self.addCleanup(os.kill, pid, signal.SIGCONT)      # before end_servers
        began = time.time()
        rows = self.listed()
        self.assertLess(time.time() - began, 20)
        line = rows["tmux -L hoplon-tui-424242 attach"]
        for part in (wd, "detached", "older hoplon-tui", "are not recorded"):
            self.assertIn(part, line)
        self.assertIn("does not answer", rows["tmux -L hoplon-tui-434343 attach"])

    def test_odd_folder_names_print_as_themselves_and_run_nothing(self):
        name = "a b\nc é \x1b[2J #{pid} #(touch PWNED) ##[fg=red] ;"
        wd = self.folder(name)
        with FakeAPI([]) as api:
            self.configure(api, wd)
            _, sock = self.start(wd)
            (line,) = self.listed().values()
            self.assertIn(f"{self.tmp}/a b\\nc é ", line)
            self.assertIn(" #{pid} #(touch PWNED) ##[fg=red] ;", line)
            self.assertNotIn("\x1b", line)
            for pane in ("conv", "shell", "prompt"):      # each is in the folder itself, not in your home
                pid = self.tmux(sock, "display", "-p", "-t", self.pane(sock, pane), "#{pane_pid}").strip()
                self.assertEqual(os.readlink(f"/proc/{pid}/cwd"), wd, pane)
            (item,) = G.leftover_tui([], self.sockets)
            self.assertIn(f"in {self.tmp}/a b\\nc é ", item["what"])
            self.assertNotIn("\x1b", item["what"])
            time.sleep(0.5)                               # a #() job would have run by now
            self.assertEqual([d for d, subdirs, files in os.walk(self.tmp) if "PWNED" in files], [])

    def test_a_folder_named_like_a_tmux_format_is_started_in_and_runs_nothing(self):
        wd = self.folder("#{pid} #(touch PWNED)")
        with FakeAPI([]) as api:
            self.configure(api, wd)
            _, sock = self.start(wd)
            for pane in ("conv", "shell", "prompt"):
                pid = self.tmux(sock, "display", "-p", "-t", self.pane(sock, pane), "#{pane_pid}").strip()
                self.assertEqual(os.readlink(f"/proc/{pid}/cwd"), wd, pane)
            time.sleep(0.5)                               # a #() job would have run by now
            self.assertEqual([d for d, _, files in os.walk(self.tmp) if "PWNED" in files], [])

    def test_values_come_back_as_they_were_set(self):
        import running
        os.mkdir(self.sockets, 0o700)
        sock = os.path.join(self.sockets, "hoplon-tui-454545")
        self.tmux(sock, "-f", "/dev/null", "new-session", "-d", "-s", "hoplon", "sleep 300")
        values = {"record": "1", "session": "#{pid};", "saved": "1", "folder": ";", "state_dir": "x|y %41",
                  "profile": "#(touch PWNED)", "endpoint": os.fsdecode(b"\xff\n"), "state": "idle"}
        self.tmux(sock, *running.set_options(values))
        got = G.tui_query(sock)
        for key in ("session", "folder", "state_dir", "profile", "endpoint", "state"):
            self.assertEqual(got[key], values[key], key)
        out = running.lines(G, G.tui_running([], self.sockets), self.sockets)
        "\n".join(out).encode("utf-8")                     # nothing a terminal's encoding would refuse

    def test_a_start_directory_given_to_tmux_stands_for_itself(self):
        import running
        os.mkdir(self.sockets, 0o700)
        sock = os.path.join(self.sockets, "hoplon-tui-464646")
        self.tmux(sock, "-f", "/dev/null", "new-session", "-d", "-s", "hoplon", "sleep 300")
        for i, name in enumerate(("#{pid}", "##{pid}", "#(touch PWNED)", "a#[x", "##[fg=red] #", "###[", "x;",
                                  "x\\;", "a\nb é")):
            with self.subTest(name=name):
                wd = self.folder(f"d{i}/{name}")
                pid = self.tmux(sock, "split-window", "-d", "-c", running.start_dir(wd), "-P", "-F", "#{pane_pid}",
                                "sleep 300").strip()
                until(f"a pane in {name!r}", lambda: os.readlink(f"/proc/{pid}/cwd") == wd, 5)
                self.tmux(sock, "kill-pane", "-a", "-t", "hoplon")
        time.sleep(0.5)
        self.assertEqual([d for d, _, files in os.walk(self.tmp) if "PWNED" in files], [])

    def test_leftovers_names_the_conversation_and_how_to_attach(self):
        wd = self.folder("wd")
        with FakeAPI([]) as api:
            self.configure(api, wd)
            _, sock = self.start(wd, "-e test -S tui-named")
            (item,) = G.leftover_tui([], self.sockets)
        name = os.path.basename(sock)
        self.assertTrue(re.fullmatch(r"hoplon-tui-\d+", name))
        self.assertIn(f"running: conversation tui-named in {wd}; attach: tmux", item["what"])
        self.assertIsNone(item["stale"])
        self.assertEqual(item["remove"], f"tmux -L {name} kill-server")


if __name__ == "__main__":
    unittest.main()
