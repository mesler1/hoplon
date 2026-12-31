"""Tests for run_in_sandbox: the profile's sandbox, what it hides, the podman command it builds, the network
switch, and the loop. A fake podman runs the command on the host, so these need no containers; TestRealPodman
runs the real thing when podman and an image are present. Run: python3 -m unittest discover -s tests"""

import io
import json
import os
import shlex
import socket
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home, write_json  # noqa: E402

IMAGE = os.environ.get("HOPLON_TEST_SANDBOX_IMAGE", "registry.suse.com/bci/bci-base:15.6")

# Stands in for podman: logs its arguments, then runs the guard and the command on the host, in the project, with
# /work meaning the project. It mounts nothing, so a path that should be hidden is still there and the guard trips.
FAKE_PODMAN = r'''#!/usr/bin/env python3
import json, os, signal, subprocess, sys
args = sys.argv[1:]
with open(os.environ["FAKE_PODMAN_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
pidfile = os.environ["FAKE_PODMAN_LOG"] + ".pid"
if "kill" in args:                       # stops the fake container, as the real one would
    try:
        with open(pidfile) as f:
            os.kill(int(f.read()), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    sys.exit(0)
if os.environ.get("FAKE_PODMAN_CGROUP") and any(a.startswith("--memory") for a in args):
    print("Error: runc create failed: unable to apply cgroup configuration: permission denied")
    sys.exit(126)
if os.environ.get("FAKE_PODMAN_NOIMAGE"):
    print("Error: x: image not known")
    sys.exit(125)
i = args.index("/bin/sh")
env, root = dict(os.environ), None
for a in args[:i]:
    if a.startswith("--env="):
        k, eq, v = a[6:].partition("=")
        if eq:                           # --env=NAME alone: podman's own value, already in env
            env[k] = v
    if a.startswith("--volume=") and a.endswith(":/work:O"):
        root = a[len("--volume="):-len(":/work:O")]
paths = [root + p[len("/work"):] for p in args[i + 4:]]
# the guard writes the command to the container's own /tmp; here, that is the test's directory, not the host's /tmp
guard = args[i + 2].replace("f=/tmp/", "f=" + os.path.dirname(os.environ["FAKE_PODMAN_LOG"]) + "/")
child = subprocess.Popen(["/bin/sh", "-c", guard, "hoplon-guard"] + paths, cwd=root, env=env)
with open(pidfile, "w") as f:
    f.write(str(os.getpid()))
def stop(*_):
    child.kill()
    sys.exit(137)
signal.signal(signal.SIGTERM, stop)
sys.exit(child.wait())
'''


def conf(**kw):
    d = {"image": "img:1"}
    d.update(kw)
    return G.parse_sandbox(d, "p.json")


class FakePodman(Tmp):
    def setUp(self):
        super().setUp()
        self.bin = self.path("bin")
        os.makedirs(self.bin)
        podman = os.path.join(self.bin, "podman")
        with open(podman, "w") as f:
            f.write(FAKE_PODMAN)
        os.chmod(podman, 0o755)
        self.log = self.path("podman.log")
        # HOPLON_SANDBOX=none: a hoplon started here is not "in a container" (as it would be when the suite itself runs
        # under sandbox/run tests, which sets HOPLON_SANDBOX=podman), so the fake runner is used as these tests expect.
        self.env = {"PATH": self.bin + os.pathsep + os.environ["PATH"], "FAKE_PODMAN_LOG": self.log,
                    "HOPLON_SANDBOX": "none"}

    def podman_calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(x) for x in f]

    def project(self, files):
        root = self.path("wd")
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        os.makedirs(root, exist_ok=True)
        return root


# ---------------------------------------------------------------- configuration

class TestSandboxConfig(unittest.TestCase):
    def setUp(self):       # not "in a container", wherever the suite itself runs; the container test says otherwise
        here = mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none"})
        here.start()
        self.addCleanup(here.stop)

    def test_defaults_and_validation(self):
        c = conf()
        self.assertEqual((c["engine"], c["network"], c["timeout"]), ("auto", False, G.SANDBOX_TIMEOUT))
        self.assertIsNone(conf(image=None)["image"])     # no image: this host's OS
        self.assertEqual(conf(engine="apptainer", image="/opt/images/dev.sif")["engine"], "apptainer")
        self.assertEqual(conf(engine="apptainer", image="~/dev.sif")["image"], "~/dev.sif")
        self.assertEqual(conf(engine="apptainer", image=None)["image"], None)
        for bad in ({"image": 3}, {"image": ""}, {"image": "-x"}, {"image": "a b"}, {"network": "yes"}, {"timeout": 0},
                    {"timeout": 7200}, {"timeout": True}, {"engine": "docker"}, {"memory": "lots"},
                    {"pids": 1}, {"mounts": []},
                    {"engine": "apptainer", "image": "docker://python:3.12"},
                    {"engine": "apptainer", "image": "oras://example.com/a:1"},
                    {"engine": "apptainer", "image": "library://a/b"},
                    {"engine": "apptainer", "image": "https://example.com/a.sif"},
                    {"engine": "apptainer", "image": "/opt/../etc/a.sif"},
                    {"engine": "podman", "image": "/opt/dev.sif"},
                    {"engine": "podman", "image": "~/dev.sif"}):
            with self.assertRaises(G.HoplonError, msg=bad):
                conf(**bad)
        with self.assertRaises(G.HoplonError):
            G.Profile({"name": "p", "sandbox": "podman"}, "p.json")

    def test_summary_says_what_it_grants(self):
        text, _ = G.Profile({"name": "p", "coding": True, "sandbox": {"image": "img:1"}}, "p.json").summary()
        self.assertIn("throwaway copy", text)
        self.assertNotIn("network ON", text)
        text, _ = G.Profile({"name": "p", "coding": True, "sandbox": {}}, "p.json").summary()
        self.assertIn("this host's OS (/usr and /etc, read-only)", text)
        text, _ = G.Profile({"name": "p", "sandbox": {"image": "img:1", "network": True}}, "p.json").summary()
        self.assertIn("[!] the sandbox starts with the network ON", text)

    def test_problem_when_hoplon_is_in_a_container(self):
        for env, marker in (({"HOPLON_SANDBOX": "testbox"}, None), ({"HOPLON_SANDBOX": ""}, "/run/.containerenv"),
                            ({"HOPLON_SANDBOX": ""}, "/.dockerenv")):
            with mock.patch.dict(os.environ, env), mock.patch.object(G.shutil, "which", return_value="/usr/bin/podman"), \
                    mock.patch.object(G.os.path, "exists", side_effect=lambda p, m=marker: p == m):
                box = G.Sandbox(conf(), ".", print)
                self.assertIn("not a supported way to run it", box.problem() or "", env)
                self.assertIn("won't work here", box.info()["problem"])
        project = tempfile.TemporaryDirectory()         # not /tmp itself: the run's private state directory is under it
        self.addCleanup(project.cleanup)
        for there in (False, True):                     # "none" says it is not one, whatever the marker files say
            with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none"}), \
                    mock.patch.object(G.shutil, "which", return_value="/usr/bin/podman"), \
                    mock.patch.object(G.os.path, "exists", return_value=there):
                self.assertIsNone(G.Sandbox(conf(), project.name, print).problem())
        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "testbox"}), mock.patch.object(G.shutil, "which", return_value=None):
            self.assertIn("container", G.Sandbox(conf(), ".", print).problem())    # not "podman is not installed"

    def test_problem_when_podman_is_missing(self):
        with mock.patch.object(G.shutil, "which", return_value=None):
            self.assertEqual(G.Sandbox(conf(), ".", print).problem(), "neither podman nor apptainer is installed")
            self.assertEqual(G.Sandbox(conf(engine="podman"), ".", print).problem(), "podman is not installed")
            self.assertEqual(G.Sandbox(conf(engine="apptainer", image=None), ".", print).problem(),
                             "apptainer is not installed")
        only_apt = lambda name: "/usr/bin/apptainer" if name == "apptainer" else None
        only_pod = lambda name: "/usr/bin/podman" if name == "podman" else None
        both = lambda name: f"/usr/bin/{name}" if name in ("podman", "apptainer") else None
        with mock.patch.object(G.shutil, "which", side_effect=only_apt):
            self.assertEqual(G.Sandbox(conf(engine="podman"), ".", print).problem(), "podman is not installed")
            self.assertEqual(G.Sandbox(conf(image=None), "/tmp", print).engine, "apptainer")
        with mock.patch.object(G.shutil, "which", side_effect=only_pod):
            self.assertEqual(G.Sandbox(conf(engine="apptainer", image=None), ".", print).problem(),
                             "apptainer is not installed")
            self.assertEqual(G.Sandbox(conf(image="/opt/dev.sif"), ".", print).problem(),
                             "apptainer is not installed")
        with mock.patch.object(G.shutil, "which", side_effect=both):
            box = G.Sandbox(conf(image="/no/such/dev.sif"), "/tmp", print)
            self.assertEqual(box.engine, "apptainer")
            self.assertIn("does not exist", box.problem() or "")
            bad_img = G.Sandbox(conf(engine="apptainer", image="python:3.12"), "/tmp", print)
            self.assertIn("':' or ','", bad_img.problem() or "")

    def test_refused_where_coding_mode_is_refused_even_with_coding_anywhere(self):
        home = os.path.realpath(tempfile.mkdtemp(prefix="hoplon-test-"))
        self.addCleanup(shutil.rmtree, home, True)
        for d in ("proj", ".ssh/keys", ".config/hoplon"):
            os.makedirs(os.path.join(home, d))
        env = {"HOME": home, "XDG_CONFIG_HOME": os.path.join(home, ".config")}
        with mock.patch.dict(os.environ, env), mock.patch.object(G.shutil, "which", return_value="/usr/bin/podman"):
            for where, phrase in (("", "your home directory"), ("..", "contains your home directory"),
                                  (".ssh/keys", "holds credentials"), (".config/hoplon", "config directory")):
                problem = G.Sandbox(conf(), os.path.join(home, where), print).problem()
                self.assertIn(phrase, problem or "", where)
            self.assertIsNone(G.Sandbox(conf(), os.path.join(home, "proj"), print).problem())


# ---------------------------------------------------------------- what is hidden

class TestMasks(FakePodman):
    def test_secret_names_and_contents_are_hidden(self):
        root = self.project({
            ".env": "X=1\n", ".env.local": "X=1\n", "src/app.py": "print(1)\n", "deploy/server.key": "binary\n",
            "conf/settings.ini": "password = hunter2hunter2\n", ".aws/credentials": "k\n",
            ".git/config": "[core]\n", ".git/HEAD": "ref: x\n", "README.md": "Run make test.\n",
            ".venv/pyvenv.cfg": "home = /usr\n", ".venv/lib/key.pem": "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n",
            "node_modules/x/.env": "X=1\n", "tests/fixture.txt": "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\n"})
        os.symlink("/etc/passwd", os.path.join(root, "link"))
        files, dirs = G.Sandbox(conf(), root, print).masks()
        self.assertEqual(sorted(files), [".env", ".env.local", "conf/settings.ini", "deploy/server.key",
                                         "tests/fixture.txt"])
        self.assertEqual(sorted(dirs), [".aws", ".git"])

    def test_every_git_directory_is_hidden_whole(self):
        """Its history holds every committed file, the ones hidden as secrets too (H1)."""
        root = self.project({".git/config": "[core]\n", "vendor/lib/.git/HEAD": "ref: x\n", "vendor/lib/a.c": "x\n"})
        box = G.Sandbox(conf(), root, print)
        self.assertEqual(box.masks(), ([], [".git", "vendor/lib/.git"]))
        self.assertEqual(box.git_dirs, [".git", "vendor/lib/.git"])

    def test_contents_you_said_hold_no_secrets_are_not_hidden(self):
        text = "password = hunter2hunter2\n"
        root = self.project({"conf/settings.ini": text, ".env": "X=1\n"})
        box = G.Sandbox(conf(), root, print)
        self.assertEqual(box.masks(), ([".env", "conf/settings.ini"], []))
        self.assertEqual(box.let_through, [])
        box.excused = lambda: {G.text_digest(text): {}}
        self.assertEqual(box.masks(), ([".env"], []))              # a secret name still hides
        self.assertEqual(box.let_through, ["conf/settings.ini"])
        self.assertEqual(box.mask_note(1), "1 secret-looking path hidden, 1 let through by your not-secret list")
        box.let_through = []
        self.assertEqual((box.mask_note(2), box.mask_note(0)), ("2 secret-looking paths hidden", ""))
        self.assertEqual(box.mask_note([".env", "doc/a\nb.md"]),
                         "2 secret-looking paths hidden (empty in the sandbox: .env, doc/a\\nb.md)")
        many = [f"f{i}" for i in range(G.MASK_NOTE_NAMES + 2)]
        self.assertTrue(box.mask_note(many).endswith(f"f{G.MASK_NOTE_NAMES - 1} and 2 more)"))
        self.assertEqual(box.mask_note([]), "")

    def test_a_mark_stops_counting_once_the_file_grows_past_what_is_read(self):
        """The scan reads the first 256 KiB, and a mark is of a whole file no larger: text added after that must not
        ride in under the mark of the part before it."""
        head = "password = hunter2hunter2\n"
        text = head + "x" * (G.READ_CAP - len(head) - 1) + "\n"
        root = self.project({"fixture.ini": text})
        box = G.Sandbox(conf(), root, print)
        box.excused = lambda: {G.text_digest(text): {}}
        self.assertEqual(box.masks(), ([], []))
        with open(os.path.join(root, "fixture.ini"), "a") as f:
            f.write("token = ghp_abcdefghijklmnopqrstuvwxyz0123456789\n")
        box.let_through = []
        self.assertEqual(box.masks(), (["fixture.ini"], []))
        self.assertEqual(box.let_through, [])

    def test_the_endpoint_key_is_a_secret_too(self):
        root = self.project({"notes.txt": "the key is abcdef0123456789xyz\n"})
        box = G.Sandbox(conf(), root, print)
        self.assertEqual(box.masks(), ([], []))
        self.assertEqual(box.masks(["abcdef0123456789xyz"]), (["notes.txt"], []))

    @unittest.skipIf(os.geteuid() == 0, "root lists any folder")
    def test_a_folder_that_cant_be_listed_is_hidden_whole(self):
        """Entered but not listed (chmod 111), a folder's files still open by name in the sandbox: it is hidden whole,
        and :secrets says why."""
        root = self.project({"private/.env": "TOKEN=abcdefghijklmnop1234\n", "src/app.py": "print(1)\n"})
        os.chmod(os.path.join(root, "private"), 0o111)
        self.addCleanup(os.chmod, os.path.join(root, "private"), 0o755)
        box = G.Sandbox(conf(), root, print)
        self.assertEqual(box.masks(), ([], ["private"]))
        self.assertEqual(box.unlisted, ["private"])
        self.assertEqual(G.secret_report(root, (), lambda: {}),
                         [{"path": "private", "why": "unlisted", "dir": True}])
        os.chmod(root, 0o311)
        self.addCleanup(os.chmod, root, 0o755)
        with self.assertRaises(G.HoplonError) as cm:
            G.Sandbox(conf(), root, print).masks()
        self.assertIn("can't be listed", str(cm.exception))

    def test_too_big_to_check_refuses(self):
        root = self.project({f"f{i}": "" for i in range(5)})
        with mock.patch.object(G, "SANDBOX_SCAN", 3), self.assertRaises(G.HoplonError):
            G.Sandbox(conf(), root, print).masks()


# ---------------------------------------------------------------- the podman command

class TestArgv(FakePodman):
    def argv(self, box):
        return box.argv("n", "make test", [".env"], [".aws"], "/empty", "g")

    def box(self, **kw):
        with mock.patch.dict(os.environ, self.env):
            return G.Sandbox(conf(**kw), "/p", print)

    def test_offline(self):
        a = self.argv(self.box())
        for flag in ("--network=none", "--http-proxy=false", "--pull=never", "--read-only", "--cap-drop=all",
                     "--userns=keep-id", f"--user={os.getuid()}:{os.getgid()}", "--security-opt=no-new-privileges", "--volume=/p:/work:O",
                     "--volume=/dev/null:/work/.env:ro", "--volume=/empty:/work/.aws:ro", "--env=HOPLON_CMD",
                     "--env=HOME=/tmp", "--memory=4g", "--pids-limit=1024"):
            self.assertIn(flag, a)
        self.assertEqual(a[-2:], ["/work/.env", "/work/.aws"])
        self.assertFalse(any(x.startswith("--volume=" + os.path.expanduser("~")) for x in a))

    def test_a_run_is_told_where_it_is(self):
        box = self.box()
        self.assertIn("--env=HOPLON_WHERE=hoplon/📦run", self.argv(box))
        box.network, box.where = True, "📦🌐hoplon"
        self.assertIn("--env=HOPLON_WHERE=📦🌐hoplon/📦🌐run", self.argv(box))
        box.network, box.where = False, "hoplon/📦work"           # a work session's copy
        self.assertIn("--env=HOPLON_WHERE=hoplon/📦work/📦run", self.argv(box))

    def test_no_image_runs_on_this_hosts_os(self):
        box = self.box(image=None)
        parent = self.path("hostroot")
        os.makedirs(parent)
        root, flags = G.host_root(parent)
        a = box.argv("n", "make test", [".env"], [".aws"], "/empty", "g", host=(root, flags))
        self.assertEqual(a[a.index("--rootfs") + 1], root)
        self.assertEqual(a[a.index("--rootfs") + 2:a.index("--rootfs") + 4], ["/bin/sh", "-c"])
        for flag in ("--volume=/usr:/usr:ro", "--volume=/etc:/etc:ro", "--network=none", "--read-only", "--volume=/p:/work:O"):
            self.assertIn(flag, a)
        self.assertNotIn("--pull=never", a)
        self.assertEqual(sorted(x for x in os.listdir(root) if not os.path.islink(os.path.join(root, x))
                                and x not in ("bin", "sbin", "lib", "lib32", "lib64", "libx32")),
                         ["dev", "etc", "fixtures", "proc", "run", "sys", "tmp", "usr", "var", "work"])
        for d in G.HOST_LINKS:      # each top-level link is the host's own, and a real directory is mounted
            if os.path.islink(d):
                self.assertEqual(os.readlink(root + d), os.readlink(d))
            elif os.path.isdir(d):
                self.assertIn(f"--volume={d}:{d}:ro", a)
        self.assertFalse(any(x.startswith("--volume=" + os.path.expanduser("~")) for x in a))
        self.assertEqual(box.info()["uses"], G.HOST_OS)

    def test_online_and_without_limits(self):
        box = self.box(network=True)
        box.limits = False
        a = self.argv(box)
        self.assertFalse(any(x.startswith(("--network", "--http-proxy", "--memory", "--pids")) for x in a))


# ---------------------------------------------------------------- running, with a fake podman

class TestRun(FakePodman):
    def box(self, root, **kw):
        with mock.patch.dict(os.environ, self.env):
            return G.Sandbox(conf(**kw), root, self.notices.append)

    def setUp(self):
        super().setUp()
        self.notices = []

    def run_box(self, box, cmd):
        with mock.patch.dict(os.environ, self.env):
            return box.run(cmd)

    def test_runs_and_reports(self):
        root = self.project({"a.txt": "hi\n"})
        self.assertEqual(self.run_box(self.box(root), "cat a.txt; exit 3"), (True, 3, "hi\n", ""))

    def test_the_command_is_never_on_a_command_line(self):
        """podman gets it in its environment (--env=HOPLON_CMD alone), and the shell in the container reads it from
        a file: a process's command line is readable by every user on the host, its environment only by you."""
        root = self.project({"a.txt": "hi\n"})
        ran, rc, out, _ = self.run_box(self.box(root), "x=SECRET-7; tr '\\0' ' ' < /proc/$$/cmdline; echo; echo $x")
        self.assertEqual((ran, rc), (True, 0), out)
        cmdline, value = out.splitlines()
        self.assertNotIn("SECRET", cmdline)
        self.assertRegex(cmdline, r"^/bin/sh \S+/\.hoplon-command-[0-9]+ $")
        self.assertEqual(value, "SECRET-7")
        argv = self.podman_calls()[-1]
        self.assertIn("--env=HOPLON_CMD", argv)
        self.assertFalse([a for a in argv if "SECRET" in a])

    def test_proc_hidden_reads_hidepid(self):
        for opts, want in (("rw,nosuid,relatime", False), ("rw,hidepid=2", True), ("rw,hidepid=invisible", True),
                           ("rw,hidepid=0", False), ("rw,hidepid=ptraceable,gid=10", True)):
            p = self.path("mounts")
            with open(p, "w") as f:
                f.write(f"sysfs /sys sysfs rw 0 0\nproc /proc proc {opts} 0 0\n")
            self.assertIs(G.proc_hidden(p), want, opts)
        self.assertIsNone(G.proc_hidden(self.path("nope")))

    def test_guard_refuses_when_a_secret_is_still_there(self):
        root = self.project({".env": "X=1\n"})          # the fake mounts nothing, so .env is still readable
        ran, rc, out, note = self.run_box(self.box(root), "cat .env")
        self.assertFalse(ran)
        self.assertIn("should have been hidden", note)
        self.assertEqual(out, "")

    def test_cgroup_refusal_falls_back_to_no_limits_once(self):
        root = self.project({"a.txt": "hi\n"})
        self.env["FAKE_PODMAN_CGROUP"] = "1"
        box = self.box(root)
        self.assertEqual(self.run_box(box, "echo ok")[:3], (True, 0, "ok\n"))
        self.assertEqual(self.run_box(box, "echo ok")[:3], (True, 0, "ok\n"))
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(len(self.podman_calls()), 3)

    def test_container_output_cannot_spoof_cgroup_fallback(self):
        root = self.project({"a.txt": "hi\n"})
        box = self.box(root)
        ran, rc, out, _ = self.run_box(box, "echo 'Error: runc create failed: cgroup'; exit 126")
        self.assertTrue(ran)
        self.assertEqual(rc, 126)
        self.assertIn("cgroup", out)
        self.assertTrue(box.limits)
        self.assertEqual(self.notices, [])
        self.assertEqual(len(self.podman_calls()), 1)

    def test_nul_byte_in_command_is_refused(self):
        root = self.project({"a.txt": "hi\n"})
        ran, rc, out, note = self.run_box(self.box(root), "echo\x00hi")
        self.assertFalse(ran)
        self.assertIsNone(rc)
        self.assertIn("NUL", note)

    def test_missing_image_says_how_to_fix(self):
        root = self.project({})
        self.env["FAKE_PODMAN_NOIMAGE"] = "1"
        ran, _, _, note = self.run_box(self.box(root), "true")
        self.assertFalse(ran)
        self.assertIn("podman pull img:1", note)

    def test_time_limit_kills_it(self):
        root = self.project({})
        ran, rc, _, note = self.run_box(self.box(root, timeout=1), "sleep 5")
        self.assertEqual((ran, rc, note), (True, None, "killed after 1 s"))
        self.assertTrue(any("kill" in c for c in self.podman_calls()))

    def test_live_output_is_masked_and_rate_limited(self):
        root = self.project({"a.txt": "hi\n"})
        secret = "super-secret-endpoint-token-998877"
        chunks = []
        times = []

        def on_out(text, truncated=False):
            chunks.append((text, truncated))
            times.append(time.monotonic())

        box = self.box(root)
        cmd = (f"printf 'line1 %s\\n' '{secret}'; sleep 0.2; "
               f"printf '\\033[31mline2\\033[0m sk-abcdefghijklmnopqrstuvwxyz0123456789\\n'")
        with mock.patch.dict(os.environ, self.env):
            ran, rc, out, _ = box.run(cmd, values=(secret,), on_output=on_out)
        self.assertEqual((ran, rc), (True, 0))
        joined = "".join(t for t, _ in chunks)
        self.assertGreaterEqual(len(chunks), 2)                # streamed while running, not only at the end
        self.assertIn("line1", joined)
        self.assertIn("line2", joined)
        self.assertNotIn(secret, joined)                       # endpoint secret masked before reaching callback
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz", joined)
        self.assertNotIn("\x1b", joined)                       # ANSI stripped
        self.assertNotIn("hoplon-guard-", joined)              # guard token never leaks
        # Cap enforcement: runaway output stops streaming with truncated=True
        capped = []
        with mock.patch.dict(os.environ, self.env):
            box.run("python3 -c 'print(\"x\" * 500)'", cap=120, on_output=lambda t, tr=False: capped.append((t, tr)))
        self.assertTrue(any(tr for _, tr in capped))
        self.assertLessEqual(sum(len(t) for t, _ in capped), 120)
        # Pre-guard cgroup failure does not emit runtime error to live output; retry succeeds cleanly
        self.env["FAKE_PODMAN_CGROUP"] = "1"
        retry_chunks = []
        with mock.patch.dict(os.environ, self.env):
            ran, rc, _, _ = self.box(root).run("echo after-retry", on_output=lambda t, tr=False: retry_chunks.append(t))
        self.assertEqual((ran, rc), (True, 0))
        self.assertEqual("".join(retry_chunks), "after-retry\n")


# ---------------------------------------------------------------- end to end

class TestSandboxLoop(FakePodman):
    def start(self, api, sandbox, coding=True):
        home, ep = make_home(self.tmp, api.url)
        bless_path(home, ep)
        prof = {"name": "coder", "endpoint": "test", "coding": coding, "sandbox": sandbox}
        bless_path(home, write_json(os.path.join(home, "profiles", "coder.json"), prof))
        self.project({"a.txt": "hi\n"})
        self.home = home
        return Proc(home, self.path("wd"), ["-p", "coder"], env=self.env)

    def audit(self):
        with open(os.path.join(self.home, "audit.log")) as f:
            return [json.loads(x) for x in f]

    def test_offline_run_needs_no_approval_and_the_model_sees_the_output(self):
        turns = [call("run_in_sandbox", command="cat a.txt; echo SECRET=abcdefghijklmnop12345; exit 2", reason="t"),
                 reply("fixed")]
        with FakeAPI(turns) as api:
            g = self.start(api, {"image": "img:1"})
            hello = g.until("hello")
            self.assertEqual(hello["runner"]["network"], False)
            self.assertIn("run_output", hello["features"])
            g.send({"type": "user", "text": "test it"})
            p = g.until("proposal")
            self.assertEqual((p["kind"], p["auto"], p["network"]), ("sandbox", True, False))
            r = g.until("result")
            streamed = [e for e in g.events if e["type"] == "run_output"]
            self.assertEqual((r["status"], r["exit"]), ("error", 2))
            self.assertIn("hi", r["output"])
            self.assertNotIn("abcdefghijklmnop12345", r["output"])
            self.assertTrue(any(e.get("start") and e.get("id") == p["id"] for e in streamed))
            live_text = "".join(e.get("text", "") for e in streamed)
            self.assertIn("hi", live_text)
            self.assertNotIn("abcdefghijklmnop12345", live_text)
            self.assertTrue(any(e.get("done") and e.get("exit") == 2 for e in streamed))
            self.assertEqual(g.until("done")["reason"], "reply")
            g.close()
        first, second = api.requests[0]["body"], api.requests[1]["body"]
        self.assertIn("run_in_sandbox", [t["function"]["name"] for t in first["tools"]])
        self.assertIn("The sandbox is offline", first["messages"][0]["content"])
        self.assertNotIn("You still cannot run anything", first["messages"][0]["content"])
        tool = second["messages"][-1]
        self.assertTrue(tool["content"].startswith("exit 2 (sandbox, offline"))
        self.assertIn("hi", tool["content"])
        self.assertNotIn("abcdefghijklmnop12345", tool["content"])
        self.assertIn("--network=none", self.podman_calls()[0])
        events = {e["event"] for e in self.audit()}
        self.assertTrue({"sandbox_exit"} <= events)
        self.assertFalse(any("cat a.txt" in json.dumps(e) for e in self.audit()))   # commands by fingerprint only

    def test_a_run_names_the_files_your_list_let_through(self):
        text = "password = hunter2hunter2\n"
        with FakeAPI([call("run_in_sandbox", command="true", reason="t"), reply("ok")]) as api:
            g = self.start(api, {"image": "img:1"})
            self.project({"conf.ini": text})        # the fake podman hides nothing, so nothing else may need it
            write_json(os.path.join(self.home, "not-secret.json"), {G.text_digest(text): {"path": "conf.ini"}})
            g.send({"type": "user", "text": "x"})
            r = g.until("result")
            self.assertIn("1 let through by your not-secret list", r["detail"])
            g.until("done")
            g.close()
        exits = [e for e in self.audit() if e["event"] == "sandbox_exit"]
        self.assertEqual(exits[0]["let_through"], ["conf.ini"])

    def test_not_offered_outside_coding_mode(self):
        with FakeAPI([call("run_in_sandbox", command="true", reason="t"), reply("ok")]) as api:
            g = self.start(api, {"image": "img:1"}, coding=False)
            g.send({"type": "user", "text": "x"})
            g.until("done")
            g.close()
        body = api.requests[0]["body"]
        self.assertNotIn("run_in_sandbox", [t["function"]["name"] for t in body["tools"]])
        self.assertIn("not available", api.requests[1]["body"]["messages"][-1]["content"])
        self.assertEqual(self.podman_calls(), [])

    def test_network_switch_makes_each_run_ask(self):
        with FakeAPI([call("run_in_sandbox", command="echo online", reason="t"), reply("ok")]) as api:
            g = self.start(api, {"image": "img:1"})
            g.send({"type": "network", "on": True})
            ev = g.until("network")
            self.assertEqual((ev["runner"]["network"], ev["available"]), (True, True))
            g.send({"type": "user", "text": "x"})
            p = g.until("proposal")
            self.assertEqual((p["kind"], p.get("auto"), p["network"]), ("sandbox", None, True))
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "decline"})
            g.until("done")
            g.close()
        self.assertEqual(self.podman_calls(), [])
        self.assertIn("online, so the user is asked", api.requests[0]["body"]["messages"][0]["content"])
        self.assertEqual(api.requests[1]["body"]["messages"][-1]["content"], "declined by the user")

    def test_network_on_and_accepted_runs_online(self):
        with FakeAPI([call("run_in_sandbox", command="echo online", reason="t"), reply("ok")]) as api:
            g = self.start(api, {"image": "img:1", "network": True})
            g.send({"type": "user", "text": "x"})
            p = g.until("proposal")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            self.assertEqual(g.until("result")["exit"], 0)
            g.until("done")
            g.close()
        self.assertNotIn("--network=none", self.podman_calls()[0])


class TestInterrupt(FakePodman):
    """In --json mode SIGINT stops a sandboxed run, like Ctrl-C in the REPL, and is ignored the rest of the time."""

    def test_sigint_kills_the_container_and_ends_the_turn_stopped(self):
        turns = [call("run_in_sandbox", command="echo started; sleep 30", reason="t"), reply("second")]
        with FakeAPI(turns) as api:
            home, ep = make_home(self.tmp, api.url)
            bless_path(home, ep)
            prof = {"name": "coder", "endpoint": "test", "coding": True, "sandbox": {"image": "img:1"}}
            bless_path(home, write_json(os.path.join(home, "profiles", "coder.json"), prof))
            text = "password = hunter2hunter2\n"                 # marked: its letting through is on record
            self.project({"a.txt": "hi\n", "conf.ini": text})
            write_json(os.path.join(home, "not-secret.json"), {G.text_digest(text): {"path": "conf.ini"}})
            g = Proc(home, self.path("wd"), ["-p", "coder"], env=self.env)
            hello = g.until("hello")
            self.assertIn("interrupt", hello["features"])
            self.assertEqual(hello["runner"]["image"], "img:1")
            g.p.send_signal(signal.SIGINT)               # idle: ignored
            time.sleep(0.3)
            self.assertIsNone(g.p.poll())
            g.send({"type": "user", "text": "go"})
            g.until("proposal")
            deadline = time.time() + 10
            while not os.path.exists(self.log + ".pid") and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.3)
            g.p.send_signal(signal.SIGINT)
            r = g.until("result")
            self.assertEqual(r["status"], "stopped")
            self.assertEqual(g.until("done")["reason"], "stopped")
            self.assertTrue(any("kill" in c for c in self.podman_calls()))
            g.send({"type": "user", "text": "again"})    # hoplon is still there
            self.assertEqual(g.until("done")["reason"], "reply")
            g.close()
        self.assertTrue(any("stopped by the user" in str(m.get("content")) for m in api.requests[1]["body"]["messages"]))
        with open(os.path.join(home, "audit.log")) as f:
            exits = [e for e in map(json.loads, f) if e["event"] == "sandbox_exit"]
        self.assertEqual((exits[0].get("stopped"), exits[0].get("let_through")), (True, ["conf.ini"]))


    def test_stop_message_does_the_same_over_any_channel(self):
        turns = [call("run_in_sandbox", command="echo started; sleep 30", reason="t"), reply("second")]
        with FakeAPI(turns) as api:
            home, ep = make_home(self.tmp, api.url)
            bless_path(home, ep)
            prof = {"name": "coder", "endpoint": "test", "coding": True, "sandbox": {"image": "img:1"}}
            bless_path(home, write_json(os.path.join(home, "profiles", "coder.json"), prof))
            self.project({"a.txt": "hi\n"})
            g = Proc(home, self.path("wd"), ["-p", "coder"], env=self.env)
            self.assertIn("stop", g.until("hello")["features"])
            g.send({"type": "stop"})                     # idle: said so, and nothing else happens
            self.assertEqual(g.until("error")["code"], "not_running")
            g.send({"type": "user", "text": "go"})
            g.until("proposal")
            deadline = time.time() + 10
            while not os.path.exists(self.log + ".pid") and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.3)
            started = time.monotonic()
            g.send({"type": "stop"})                     # read while hoplon is busy with the run
            r = g.until("result")
            self.assertLess(time.monotonic() - started, 10)
            self.assertEqual(r["status"], "stopped")
            self.assertEqual(g.until("done")["reason"], "stopped")
            self.assertTrue(any("kill" in c for c in self.podman_calls()))
            g.send({"type": "user", "text": "again"})
            self.assertEqual(g.until("done")["reason"], "reply")
            g.close()
        self.assertTrue(any("stopped by the user" in str(m.get("content")) for m in api.requests[1]["body"]["messages"]))


class TestKill(unittest.TestCase):
    """Ctrl-C at any point of a run kills the container, and a second one can't interrupt the kill."""

    def box(self):
        box = G.Sandbox(conf(), ".", print)
        box.podman = "/usr/bin/podman"
        return box

    def test_a_second_ctrl_c_does_not_interrupt_the_kill(self):
        def raises(signum, frame):
            raise KeyboardInterrupt
        before = signal.signal(signal.SIGINT, raises)
        self.addCleanup(signal.signal, signal.SIGINT, before)
        calls = []

        def podman_kill(argv, **kw):
            calls.append(argv)
            os.kill(os.getpid(), signal.SIGINT)         # the second Ctrl-C, while the kill runs
            time.sleep(0.05)
        proc = mock.Mock()
        with mock.patch.object(G.subprocess, "run", side_effect=podman_kill):
            self.box()._kill("hoplon-1", proc)            # returns: the SIGINT was ignored
        self.assertEqual(calls[0][-2:], ["kill", "hoplon-1"])
        proc.wait.assert_called()
        self.assertIs(signal.getsignal(signal.SIGINT), raises)   # and Ctrl-C works again afterwards

    def test_ctrl_c_as_podman_starts_still_kills_it_by_name(self):
        killed = []
        with mock.patch.object(G.subprocess, "Popen", side_effect=KeyboardInterrupt), \
                mock.patch.object(G.Sandbox, "_kill", lambda self, name, proc: killed.append((name, proc))):
            with self.assertRaises(KeyboardInterrupt):
                self.box()._podman(["podman", "run"], "hoplon-2", 100)
        self.assertEqual(killed, [("hoplon-2", None)])
        self.assertFalse(G.Sandbox.running)                # a later stray SIGINT is ignored again


class TestTerminal(unittest.TestCase):
    def test_shows_the_command_then_the_end_of_its_output(self):
        p = G.Proposal("p1", "sandbox", "c1", command="make test\x1b[2J", reason="check", network=False, image="i")
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            ui = G.TtyUI(out=io.StringIO())
            ui.show_auto(p)
            ui.result(p, "error", "exit 1 in 0.2 s", output="".join(f"line {i}\n" for i in range(50)), exit=1)
        text = err.getvalue()
        self.assertIn("sandbox, offline", text)
        self.assertIn("\\x1b[2J", text)                          # escaped, never sent to the terminal
        self.assertNotIn("\x1b", text)
        self.assertIn("10 earlier lines", text)
        self.assertIn("| line 49", text)
        self.assertNotIn("| line 9\n", text)
        self.assertIn("[p1] error: exit 1 in 0.2 s", text)


@unittest.skipUnless(shutil.which("podman") and subprocess.run(["podman", "image", "exists", IMAGE],
                                                                capture_output=True).returncode == 0,
                     f"needs podman and the image {IMAGE}")
class TestRealPodman(Tmp):
    def test_the_sandbox_holds(self):
        root = self.path("wd")
        for rel, text in {"a.txt": "hi\n", ".env": "API_KEY=sk-abcdefghijklmnopqrstuv\n",
                          ".aws/credentials": "k\n"}.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        box = G.Sandbox(conf(image=IMAGE, timeout=60), root, lambda m: None)
        ran, rc, out, _ = box.run("cat a.txt; cat .env; ls -A .aws; echo new > b.txt; echo more >> a.txt; "
                                  "ls -A $HOME | wc -l; (getent hosts example.com >/dev/null && echo NET) || echo NONET")
        self.assertTrue(ran, out)
        self.assertEqual((rc, out), (0, "hi\n0\nNONET\n"))
        self.assertEqual(sorted(os.listdir(root)), [".aws", ".env", "a.txt"])     # writes were thrown away
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")


@unittest.skipUnless(shutil.which("podman"), "needs podman")
class TestRealHostOS(Tmp):
    def test_the_sandbox_holds_with_no_image(self):
        root = self.path("wd")
        for rel, text in {"a.txt": "hi\n", ".env": "API_KEY=sk-abcdefghijklmnopqrstuv\n",
                          ".aws/credentials": "k\n"}.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        box = G.Sandbox(conf(image=None, timeout=60), root, lambda m: None)
        home = os.path.expanduser("~")
        ran, rc, out, _ = box.run("cat a.txt; cat .env; ls -A .aws; echo new > b.txt; echo more >> a.txt; "
                                  "test -x /usr/bin/env && echo USR; touch /usr/x 2>/dev/null || echo ROUSR; "
                                  f"test -e {home} || echo NOHOME; "
                                  "(getent hosts example.com >/dev/null && echo NET) || echo NONET")
        self.assertTrue(ran, out)
        self.assertEqual((rc, out), (0, "hi\nUSR\nROUSR\nNOHOME\nNONET\n"))
        self.assertEqual(sorted(os.listdir(root)), [".aws", ".env", "a.txt"])     # writes were thrown away
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")
        ran, rc, out, _ = box.run("x=SECRET-9; tr '\\0' ' ' < /proc/$$/cmdline; echo")
        self.assertEqual((ran, rc), (True, 0), out)
        self.assertRegex(out, r"^/bin/sh /tmp/\.hoplon-command-[0-9]+ \n$")     # in the container's own /tmp

    def test_a_run_reaches_none_of_your_sockets(self):
        """The model is not you: its runs can't reach hoplon-tui's socket, tmux's or your session's, by path or by
        the abstract namespace."""
        root = self.path("wd")
        os.makedirs(root)
        state = tempfile.mkdtemp(prefix="hoplon-tui-", dir="/tmp")               # where hoplon-tui keeps its socket
        self.addCleanup(shutil.rmtree, state, True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(os.path.join(state, "sock"))
        srv.listen(1)
        self.addCleanup(srv.close)
        name = f"hoplon-test-{os.getpid()}"
        abstract = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        abstract.bind("\0" + name)
        abstract.listen(1)
        self.addCleanup(abstract.close)
        paths = [state, os.path.join(state, "sock"), f"/tmp/tmux-{os.getuid()}", f"/run/user/{os.getuid()}"]
        if os.environ.get("XDG_RUNTIME_DIR"):
            paths.append(os.environ["XDG_RUNTIME_DIR"])
        probe = "; ".join(f"test -e {shlex.quote(p)} && echo SEEN {shlex.quote(p)}" for p in paths)
        reach = ("python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); "
                 f"s.connect(\"\\0{name}\"); print(\"ABSTRACT\")' 2>/dev/null")
        box = G.Sandbox(conf(image=None, timeout=60), root, lambda m: None)
        ran, rc, out, _ = box.run(f"{probe}; {reach}; echo DONE")
        self.assertTrue(ran, out)
        self.assertEqual(out, "DONE\n")


class IsolationChecks:
    """A run can write nothing of the host but its throwaway copy of the project: not the folder above it, not one
    beside it, not the samples folder or a module tree it reads, and in a work session not the copy's git."""

    ENGINE = "podman"
    PROBE = ("{{ {writes}; touch /escape && echo WROTE-ROOT; echo t > /tmp/t && echo TMP; }} 2>/dev/null; echo DONE")

    def outside_tmp(self):
        """A folder that isn't under /tmp: in the container /tmp is its own throwaway tmpfs, so a write to a host
        path under it would land there and prove nothing."""
        base = os.path.expanduser("~/.cache")
        if not os.path.isdir(base):
            self.skipTest("needs ~/.cache")
        d = os.path.realpath(tempfile.mkdtemp(prefix="hoplon-isolation-", dir=base))
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def tree(self):
        """A project, a folder beside it, and the folder they are in: (project, sibling, parent)."""
        parent = os.path.join(self.outside_tmp(), "up")
        self.write(os.path.join(parent, "proj", "a.txt"), "hi\n")
        self.write(os.path.join(parent, "sibling", "keep.txt"), "keep\n")
        return os.path.join(parent, "proj"), os.path.join(parent, "sibling"), parent

    def attempts(self, parent, sibling):
        q = shlex.quote
        return "; ".join(["echo x > ../escape && echo WROTE-UP",
                          f"echo x > {q(parent)}/escape && echo WROTE-HOST-PARENT",
                          f"test -e {q(sibling)}/keep.txt && echo SEES-SIBLING",
                          f"echo x > {q(sibling)}/keep.txt && echo WROTE-SIBLING",
                          f"mkdir -p {q(sibling)} && echo x > {q(sibling)}/new && echo WROTE-NEW-SIBLING"])

    def assert_untouched(self, root, sibling, parent):
        self.assertEqual(sorted(os.listdir(parent)), ["proj", "sibling"])
        self.assertEqual(sorted(os.listdir(sibling)), ["keep.txt"])
        with open(os.path.join(sibling, "keep.txt")) as f:
            self.assertEqual(f.read(), "keep\n")
        self.assertEqual(sorted(os.listdir(root)), ["a.txt"])

    def test_nothing_above_or_beside_the_project_can_be_written(self):
        root, sibling, parent = self.tree()
        box = G.Sandbox(conf(engine=self.ENGINE, image=None, timeout=60), root, lambda m: None)
        ran, rc, out, _ = box.run(self.PROBE.format(writes=self.attempts(parent, sibling))
                                  + "; echo x > a.txt && echo WROTE-OWN")
        self.assertTrue(ran, out)
        self.assertEqual(out, "TMP\nDONE\nWROTE-OWN\n")              # only /tmp and its throwaway copy
        self.assertEqual((rc, os.listdir(root)), (0, ["a.txt"]))
        self.assert_untouched(root, sibling, parent)

    def test_with_the_same_path_the_folders_around_it_are_empty_and_read_only(self):
        root, sibling, parent = self.tree()
        box = G.Sandbox(conf(engine=self.ENGINE, image=None, timeout=60, same_path=True), root, lambda m: None)
        ran, rc, out, _ = box.run("pwd; ls -A ..; " + self.PROBE.format(writes=self.attempts(parent, sibling)))
        self.assertTrue(ran, out)
        self.assertEqual(out, f"{root}\nproj\nTMP\nDONE\n")         # the parent holds only the mount point
        self.assert_untouched(root, sibling, parent)

    def test_the_samples_folder_is_read_only(self):
        root, sibling, parent = self.tree()
        fx = self.path("fixtures")
        self.write(os.path.join(fx, "s.txt"), "sample\n")
        box = G.Sandbox(conf(engine=self.ENGINE, image=None, timeout=60), root, lambda m: None)
        ran, rc, out, _ = box.run("cat /fixtures/s.txt; { touch /fixtures/new && echo WROTE-NEW; "
                                  "echo x >> /fixtures/s.txt && echo APPENDED; "
                                  "rm -f /fixtures/s.txt; } 2>/dev/null; test -e /fixtures/s.txt && echo STILL-THERE",
                                  fixtures=fx)
        self.assertTrue(ran, out)
        self.assertEqual(out, "sample\nSTILL-THERE\n")
        self.assertEqual(os.listdir(fx), ["s.txt"])
        with open(os.path.join(fx, "s.txt")) as f:
            self.assertEqual(f.read(), "sample\n")

    def test_a_module_tree_is_read_only(self):
        root, _, _ = self.tree()
        tool = os.path.realpath(self.path("cluster", "apps", "tool", "1"))
        self.write(os.path.join(tool, "bin", "x"), "tool\n")
        for d in (self.path("cluster"), self.path("cluster", "apps"), self.path("cluster", "apps", "tool"), tool,
                  os.path.join(tool, "bin")):
            os.chmod(d, 0o755)
        env = {"HOME": self.path("home"), "PATH": f"{tool}/bin:/usr/bin:/bin", "EBROOTTOOL": tool}
        box = G.Sandbox(conf(engine=self.ENGINE, image=None, timeout=60, modules=True), root, lambda m: None, environ=env)
        self.assertEqual(box.modules["mounts"], [tool])
        ran, rc, out, _ = box.run('cat "$EBROOTTOOL/bin/x"; { touch "$EBROOTTOOL/bin/y" && echo WROTE; '
                                  'echo z >> "$EBROOTTOOL/bin/x" && echo APPENDED; } 2>/dev/null; echo DONE')
        self.assertTrue(ran, out)
        self.assertEqual(out, "tool\nDONE\n")
        self.assertEqual(os.listdir(os.path.join(tool, "bin")), ["x"])

    def test_in_a_work_session_the_copys_git_and_your_repository_are_out_of_reach(self):
        repo = os.path.join(self.outside_tmp(), "repo")
        self.write(os.path.join(repo, "a.txt"), "hi\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
            subprocess.run(["git", *args], cwd=repo, env=env, check=True)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": os.path.join(os.path.dirname(repo), "state")}):
            tree, _ = G.Copy.create(repo)
        self.addCleanup(shutil.rmtree, tree.home, True)
        head = subprocess.run(["git", "--git-dir", tree.gitdir, "rev-parse", "HEAD"], capture_output=True,
                              text=True, env=env).stdout
        q = shlex.quote
        box = G.Sandbox(conf(engine=self.ENGINE, image=None, timeout=60), tree.wd, lambda m: None)
        ran, rc, out, _ = box.run(
            f"exec 2>/dev/null; test -e .git && echo HAS-GIT; test -e ../git && echo SEES-COPY-GIT; test -e {q(tree.gitdir)} && "
            f"echo SEES-COPY-GIT-PATH; test -e {q(repo)} && echo SEES-REPO; "
            f"echo x > {q(tree.gitdir)}/HEAD 2>/dev/null && echo WROTE-COPY-GIT; "
            f"echo x > {q(repo)}/a.txt 2>/dev/null && echo WROTE-REPO; git status 2>/dev/null && echo A-REPO; "
            "echo DONE")
        self.assertTrue(ran, out)
        self.assertEqual(out, "DONE\n")
        self.assertEqual(subprocess.run(["git", "--git-dir", tree.gitdir, "rev-parse", "HEAD"], capture_output=True,
                                        text=True, env=env).stdout, head)
        with open(os.path.join(repo, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")


@unittest.skipUnless(shutil.which("podman"), "needs podman")
class TestRealIsolation(IsolationChecks, Tmp):
    ENGINE = "podman"


@unittest.skipUnless(shutil.which("apptainer"), "needs apptainer")
class TestRealApptainerIsolation(IsolationChecks, Tmp):
    ENGINE = "apptainer"


FAKE_APPTAINER = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
kept = {k: v for k, v in os.environ.items()
        if k.startswith(("APPTAINERENV_", "SINGULARITYENV_")) or k.lower().endswith("_proxy") or k.lower() == "no_proxy"}
with open(os.environ["FAKE_APPTAINER_LOG"], "a") as f:
    f.write(json.dumps({"argv": args, "env": kept}) + "\n")
if os.environ.get("FAKE_APPTAINER_CGROUP") and any(a.startswith("--memory=") for a in args):
    print("FATAL:   while applying cgroups config: failed to find systemd user session")
    sys.exit(255)
if os.environ.get("FAKE_APPTAINER_FAIL"):
    print("FATAL:   container creation failed: invalid image format")
    sys.exit(255)
if os.environ.get("FAKE_APPTAINER_WARN"):
    print("WARNING: skipping mount of /etc/localtime", flush=True)
i = args.index("/bin/sh")
workcopy = None
for a in args[:i]:
    if a.startswith("--bind=") and a.endswith(":/work:rw"):
        workcopy = a[len("--bind="):-len(":/work:rw")]
env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
for k, v in os.environ.items():
    if k.startswith("APPTAINERENV_"):
        env[k[len("APPTAINERENV_"):]] = v
paths = [workcopy + p[len("/work"):] for p in args[i + 4:]]
guard = args[i + 2].replace("f=/tmp/", "f=" + os.path.dirname(os.environ["FAKE_APPTAINER_LOG"]) + "/")   # its /tmp
child = subprocess.Popen(["/bin/sh", "-c", guard, "hoplon-guard"] + paths, cwd=workcopy, env=env)
sys.exit(child.wait())
'''


class FakeApptainer(Tmp):
    def setUp(self):
        super().setUp()
        self.bin = self.path("bin")
        os.makedirs(self.bin)
        apt = os.path.join(self.bin, "apptainer")
        with open(apt, "w") as f:
            f.write(FAKE_APPTAINER)
        os.chmod(apt, 0o755)
        self.sif = self.path("dev.sif")
        with open(self.sif, "wb") as f:
            f.write(b"fake-sif")
        self.log = self.path("apptainer.log")
        self.env = {"PATH": self.bin + os.pathsep + os.environ["PATH"], "FAKE_APPTAINER_LOG": self.log,
                    "HOPLON_SANDBOX": "none"}

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(x) for x in f]

    def project(self, files):
        root = self.path("wd")
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        os.makedirs(root, exist_ok=True)
        return root

    def box(self, root=None, **kw):
        root = root or self.project({"a.txt": "hi\n"})
        kw.setdefault("engine", "apptainer")
        kw.setdefault("image", self.sif)
        with mock.patch.dict(os.environ, self.env):
            return G.Sandbox(conf(**kw), root, lambda m: None)


class TestApptainer(FakeApptainer):
    def test_apptainer_argv_isolation(self):
        root = self.project({"a.txt": "hi\n"})
        box = self.box(root)
        argv = box.argv("h-1", "pytest", [".env"], [".aws"], "/tmp/e", "g1", fixtures="/tmp/fx",
                        workcopy="/tmp/workcopy", worktmp="/tmp/apttmp")
        self.assertEqual(argv[:4], [box.apptainer, "--silent", "exec", "--containall"])
        for flag in ("--cleanenv", "--no-home", "--no-privs", "--pwd=/work", "--workdir=/tmp/apttmp",
                     "--net", "--network=none", "--memory=4g", "--pids-limit=1024",
                     "--bind=/tmp/workcopy:/work:rw", "--bind=/dev/null:/work/.env:ro",
                     "--bind=/tmp/e:/work/.aws:ro", "--bind=/tmp/fx:/fixtures:ro", self.sif):
            self.assertIn(flag, argv)
        self.assertIn("--no-mount", argv)
        self.assertEqual(argv[argv.index("--no-mount") + 1], "bind-paths,cwd")
        self.assertFalse(any(root in a for a in argv))     # real project is never mounted
        self.assertEqual(argv[-2:], ["/work/.env", "/work/.aws"])
        # Online omits --net and --network=none
        box.network = True
        on = box.argv("h-2", "pytest", [], [], "/tmp/e", "g2", workcopy="/tmp/workcopy", worktmp="/tmp/apttmp")
        self.assertNotIn("--net", on)
        self.assertNotIn("--network=none", on)
        # Host-OS mode (image=None) binds host /usr and /etc read-only and passes the empty root dir
        box_host = self.box(root, image=None)
        host = G.host_root(self.path("hr"), engine="apptainer")
        h_argv = box_host.argv("h-3", "id", [], [], "/tmp/e", "g3", host=host,
                               workcopy="/tmp/workcopy", worktmp="/tmp/apttmp")
        self.assertIn("--bind=/usr:/usr:ro", h_argv)
        self.assertIn("--bind=/etc:/etc:ro", h_argv)
        self.assertIn(host[0], h_argv)

    def test_apptainer_env_strips_host_overrides_and_preserves_commas(self):
        root = self.project({"a.txt": "hi\n"})
        box = self.box(root)
        extra = {**self.env, "APPTAINERENV_LEAK": "bad1", "SINGULARITYENV_LEAK": "bad2",
                 "http_proxy": "http://proxy:8080", "HTTPS_PROXY": "http://proxy:8080"}
        with mock.patch.dict(os.environ, extra):
            ran, rc, out, _ = box.run("python3 -c 'print(1, 2, 3)'")
        self.assertEqual((ran, rc, out), (True, 0, "1 2 3\n"))
        seen_env = self.calls()[0]["env"]
        self.assertNotIn("APPTAINERENV_LEAK", seen_env)
        self.assertNotIn("SINGULARITYENV_LEAK", seen_env)
        self.assertNotIn("http_proxy", seen_env)
        self.assertNotIn("HTTPS_PROXY", seen_env)
        self.assertEqual(seen_env["APPTAINERENV_HOPLON_CMD"], "python3 -c 'print(1, 2, 3)'")
        self.assertEqual(seen_env["APPTAINERENV_HOPLON_WHERE"], "hoplon/📦run")
        # With network ON, proxy variables are preserved
        box.network = True
        with mock.patch.dict(os.environ, extra):
            env_on = box._apptainer_env("true", "g")
        self.assertEqual(env_on["http_proxy"], "http://proxy:8080")
        self.assertEqual(env_on["APPTAINERENV_HOPLON_WHERE"], "hoplon/📦🌐run")

    def test_throwaway_copy_hides_secrets_and_protects_project(self):
        root = self.project({"a.txt": "original\n", ".env": "API_KEY=sk-abcdefghijklmnopqrstuv\n",
                             ".aws/credentials": "aws_secret=1234567890abcdef\n"})
        os.symlink("/etc/passwd", os.path.join(root, "link"))
        box = self.box(root)
        with mock.patch.dict(os.environ, self.env):
            ran, rc, out, note = box.run(
                "cat a.txt; test ! -s .env && echo ENV_EMPTY; test -z \"$(ls -A .aws)\" && echo AWS_EMPTY; "
                "test -L link && echo LINK_KEPT; echo new > b.txt; echo mutated > a.txt; "
                "mkdir ro && echo x > ro/f && chmod 0500 ro; echo HOME=$HOME")
        self.assertTrue(ran, note)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, "original\nENV_EMPTY\nAWS_EMPTY\nLINK_KEPT\nHOME=/tmp\n")
        self.assertIn("2 secret-looking paths hidden (empty in the sandbox: .env, .aws)", note)
        # Real project was untouched (writes discarded, secrets intact on host)
        self.assertEqual(sorted(os.listdir(root)), [".aws", ".env", "a.txt", "link"])
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "original\n")
        with open(os.path.join(root, ".env")) as f:
            self.assertIn("API_KEY=", f.read())
        self.assertFalse(any(root in a for a in self.calls()[0]["argv"]))

    def test_throwaway_copy_refuses_oversized_project(self):
        root = self.project({"big.bin": "x" * 100})
        box = self.box(root)
        with mock.patch.object(G, "APPTAINER_COPY_CAP", 32), mock.patch.dict(os.environ, self.env):
            with self.assertRaises(G.HoplonError) as ctx:
                box.run("true")
        self.assertEqual(ctx.exception.kind, "sandbox")
        self.assertEqual(self.calls(), [])

    def test_cgroup_refusal_falls_back_once_and_cannot_be_spoofed(self):
        notices = []
        root = self.project({"a.txt": "hi\n"})
        box = self.box(root)
        box.notice = notices.append
        with mock.patch.dict(os.environ, {**self.env, "FAKE_APPTAINER_CGROUP": "1"}):
            ran, rc, out, _ = box.run("echo ok")
            ran2, rc2, _, _ = box.run("echo again")
        self.assertEqual((ran, rc, out, ran2, rc2), (True, 0, "ok\n", True, 0))
        self.assertEqual(len(notices), 1)
        self.assertIn("apptainer", notices[0])
        self.assertEqual(len(self.calls()), 3)              # fail with limits, retry without, second run without
        # Container output cannot spoof cgroup fallback
        box2 = self.box(root)
        with mock.patch.dict(os.environ, self.env):
            ran, rc, out, _ = box2.run("echo 'FATAL: cgroups failed'; exit 255")
        self.assertTrue(box2.limits)
        self.assertEqual((ran, rc), (True, 255))
        self.assertIn("cgroups failed", out)

    def test_startup_failure_and_warning_before_guard(self):
        root = self.project({"a.txt": "hi\n"})
        box = self.box(root)
        with mock.patch.dict(os.environ, {**self.env, "FAKE_APPTAINER_FAIL": "1"}):
            ran, rc, _, note = box.run("echo hi")
        self.assertEqual((ran, rc), (False, None))
        self.assertIn("the sandbox could not start:", note)
        self.assertIn("invalid image format", note)
        with mock.patch.dict(os.environ, {**self.env, "FAKE_APPTAINER_WARN": "1"}):
            ran, rc, out, _ = box.run("echo clean")
        self.assertEqual((ran, rc, out), (True, 0, "clean\n"))

    def test_timeout_kills_apptainer_process_group(self):
        root = self.project({"a.txt": "hi\n"})
        pidfile = self.path("child.pid")
        box = self.box(root, timeout=1)
        with mock.patch.dict(os.environ, self.env):
            ran, rc, _, note = box.run(f"sleep 30 & echo $! > {shlex.quote(pidfile)}; wait")
        self.assertEqual((ran, rc, note), (True, None, "killed after 1 s"))
        if os.path.exists(pidfile):
            pid = int(open(pidfile).read().strip())
            def alive(p):
                try:
                    os.kill(p, 0)
                except ProcessLookupError:
                    return False
                try:
                    return "\nState:\tZ" not in open(f"/proc/{p}/status").read()
                except OSError:
                    return False
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and alive(pid):
                time.sleep(0.05)
            self.assertFalse(alive(pid))

    def test_profile_summary_and_info_show_apptainer(self):
        text, _ = G.Profile({"name": "p", "coding": True,
                             "sandbox": {"engine": "apptainer", "image": self.sif}}, "p.json").summary()
        self.assertIn("apptainer", text)
        self.assertIn(self.sif, text)
        box = self.box()
        self.assertEqual(box.info()["engine"], "apptainer")


@unittest.skipUnless(shutil.which("apptainer"), "needs apptainer")
class TestRealApptainerHostOS(Tmp):
    def test_the_sandbox_holds_with_no_image(self):
        root = self.path("wd")
        for rel, text in {"a.txt": "hi\n", ".env": "API_KEY=sk-abcdefghijklmnopqrstuv\n",
                          ".aws/credentials": "k\n"}.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        box = G.Sandbox(conf(engine="apptainer", image=None, timeout=60), root, lambda m: None)
        home = os.path.expanduser("~")
        ran, rc, out, _ = box.run("cat a.txt; cat .env; ls -A .aws; echo new > b.txt; echo more >> a.txt; "
                                  "test -x /usr/bin/env && echo USR; touch /usr/x 2>/dev/null || echo ROUSR; "
                                  f"test -e {home} || echo NOHOME; "
                                  "(getent hosts example.com >/dev/null && echo NET) || echo NONET")
        self.assertTrue(ran, out)
        self.assertEqual((rc, out), (0, "hi\nUSR\nROUSR\nNOHOME\nNONET\n"))
        self.assertEqual(sorted(os.listdir(root)), [".aws", ".env", "a.txt"])
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")


class TestModulesAndSamePath(Tmp):
    def _make_tree(self):
        t = os.path.realpath(self.path("cluster"))
        for rel in ("apps/gcc/13/bin", "apps/gcc/13/lib64", "apps/gcc/13/lib/pkgconfig",
                    "apps/openmpi/4/bin", "apps/openmpi/4/share/man", "apps/tool",
                    "apps/writable/bin", "home/mybin", "elsewhere", "proj"):
            p = os.path.join(t, rel)
            os.makedirs(p, exist_ok=True)
            os.chmod(p, 0o755)
        for parent in (t, os.path.join(t, "apps"), os.path.join(t, "apps/gcc"),
                       os.path.join(t, "apps/gcc/13"), os.path.join(t, "apps/openmpi"),
                       os.path.join(t, "apps/openmpi/4")):
            os.chmod(parent, 0o755)
        os.chmod(os.path.join(t, "apps/writable"), 0o777)
        return t

    def test_config_validation_and_profile_summary(self):
        c = conf()
        self.assertEqual((c["modules"], c["same_path"]), (False, False))
        c2 = conf(modules=True, same_path=True, image=None)
        self.assertEqual((c2["modules"], c2["same_path"]), (True, True))
        for bad in ({"modules": "yes"}, {"modules": 1}, {"same_path": "yes"}, {"same_path": 1}):
            with self.assertRaises(G.HoplonError, msg=bad):
                conf(**bad)
        text, _ = G.Profile({"name": "hpc", "coding": True,
                             "sandbox": {"modules": True, "same_path": True}}, "hpc.json").summary()
        self.assertIn("loaded module trees read-only", text)
        self.assertIn("its own host path instead of /work", text)

    def test_detect_modules_infers_prefixes_roots_and_vars(self):
        t = self._make_tree()
        env = {
            "HOME": f"{t}/home",
            "PATH": ":".join([f"{t}/apps/gcc/13/bin", f"{t}/apps/openmpi/4/bin", "relative/bin", "",
                              f"{t}/home/mybin", f"{t}/apps/gcc/13/bin", "/usr/bin"]),
            "LD_LIBRARY_PATH": f"{t}/apps/gcc/13/lib64:{t}/apps/openmpi/4/bin",
            "MANPATH": f"{t}/apps/openmpi/4/share/man:/usr/share/man",
            "PKG_CONFIG_PATH": f"{t}/apps/gcc/13/lib/pkgconfig",
            "EBROOTGCC": f"{t}/apps/gcc/13",
            "MKLROOT": f"{t}/apps/openmpi/4",
            "OTHER_ROOT": f"{t}/elsewhere",
            "USRVAR": "/usr/share",
            "LISTVAR": f"{t}/apps/gcc/13:{t}/apps/gcc/13/bin",
            "LD_PRELOAD": f"{t}/apps/gcc/13/lib64",
            "LD_AUDIT": f"{t}/apps/gcc/13/lib64",
            "PYTHONPATH": f"{t}/apps/gcc/13",
            "XDG_CONFIG_HOME": f"{t}/apps/gcc/13",
            "HOPLON_SANDBOX": f"{t}/apps/gcc/13",
            "APPTAINERENV_X": f"{t}/apps/gcc/13",
        }
        res = G.detect_modules(env)
        self.assertEqual(res["mounts"], [f"{t}/apps/gcc/13", f"{t}/apps/openmpi/4"])
        self.assertEqual(res["env"]["EBROOTGCC"], f"{t}/apps/gcc/13")
        self.assertEqual(res["env"]["MKLROOT"], f"{t}/apps/openmpi/4")
        self.assertEqual(res["env"]["LD_LIBRARY_PATH"], f"{t}/apps/gcc/13/lib64:{t}/apps/openmpi/4/bin")
        self.assertEqual(res["env"]["PKG_CONFIG_PATH"], f"{t}/apps/gcc/13/lib/pkgconfig")
        self.assertIn(f"{t}/apps/gcc/13/bin", res["env"]["PATH"].split(":"))
        self.assertNotIn("relative/bin", res["env"]["PATH"].split(":"))
        self.assertNotIn(f"{t}/home/mybin", res["env"]["PATH"].split(":"))
        for bad_var in ("OTHER_ROOT", "USRVAR", "LISTVAR", "LD_PRELOAD", "LD_AUDIT",
                        "PYTHONPATH", "XDG_CONFIG_HOME", "HOPLON_SANDBOX", "APPTAINERENV_X", "HOME"):
            self.assertNotIn(bad_var, res["env"])
        # HOPLON_MODULE_ROOTS mounts the whole tree once and covers its sub-packages
        res_root = G.detect_modules(dict(env, HOPLON_MODULE_ROOTS=f"{t}/apps:/:relative"))
        self.assertEqual(res_root["mounts"], [f"{t}/apps"])
        self.assertEqual(res_root["env"]["EBROOTGCC"], f"{t}/apps/gcc/13")

    def test_detect_modules_enforces_security_boundaries(self):
        t = self._make_tree()
        env = {
            "HOME": f"{t}/home",
            "HOPLON_MODULE_ROOTS": ":".join([f"{t}/apps/writable", f"{t}/home", "/proc", "/dev", "/sys", "/run", "/tmp", "/"]),
            "PATH": ":".join([f"{t}/apps/writable/bin", f"{t}/home/mybin", f"{t}/proj", "/usr/bin"]),
        }
        res = G.detect_modules(env, work_target=f"{t}/proj")
        self.assertEqual(res["mounts"], [])
        self.assertTrue(any("writable by other users" in why for _, why in res["skipped"]))
        self.assertNotIn(f"{t}/apps/writable/bin", res["env"].get("PATH", "").split(":"))
        self.assertNotIn(f"{t}/home/mybin", res["env"].get("PATH", "").split(":"))

    def test_same_path_podman_and_apptainer_argv_and_work_session(self):
        t = self._make_tree()
        proj = f"{t}/proj"
        copy_wd = os.path.realpath(self.path("workcopy"))
        os.makedirs(copy_wd, exist_ok=True)
        env = {"HOME": f"{t}/home", "PATH": f"{t}/apps/gcc/13/bin:/usr/bin", "EBROOTGCC": f"{t}/apps/gcc/13"}
        # Podman host-OS mode with modules + same_path
        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none"}), \
                mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "podman" else None):
            box = G.Sandbox(conf(image=None, modules=True, same_path=True), proj, lambda m: None, environ=env)
            self.assertIsNone(box.problem())
            self.assertEqual(box.work_dir, proj)
            host = G.host_root(self.path("hr"), engine="podman", work_dir=box.work_dir,
                               extra_dirs=box.modules["mounts"])
            self.assertTrue(os.path.isdir(os.path.join(host[0], proj.lstrip("/"))))
            self.assertTrue(os.path.isdir(os.path.join(host[0], f"{t}/apps/gcc/13".lstrip("/"))))
            argv = box.argv("h-1", "gcc --version", [".env"], [], "/tmp/e", "g1", host=host)
            self.assertIn(f"--volume={proj}:{proj}:O", argv)
            self.assertIn(f"--workdir={proj}", argv)
            self.assertIn(f"--volume=/dev/null:{proj}/.env:ro", argv)
            self.assertIn(f"--volume={t}/apps/gcc/13:{t}/apps/gcc/13:ro", argv)
            self.assertIn(f"--env=EBROOTGCC={t}/apps/gcc/13", argv)
            self.assertEqual(argv[-1], f"{proj}/.env")
            # Work session: copy_wd mounted at display_root (the project's real path!)
            box.root = copy_wd
            w_argv = box.argv("h-2", "make", [], [], "/tmp/e", "g2", host=host)
            self.assertIn(f"--volume={copy_wd}:{proj}:O", w_argv)
            self.assertIn(f"--workdir={proj}", w_argv)
            # Dangerous system paths refused for same_path
            bad_box = G.Sandbox(conf(image=None, same_path=True), "/usr/local", lambda m: None, environ=env)
            self.assertIn("overlaps a system or sandbox directory", bad_box.problem() or "")
        # Apptainer host-OS mode with modules + same_path
        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none"}), \
                mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "apptainer" else None):
            abox = G.Sandbox(conf(engine="apptainer", image=None, modules=True, same_path=True),
                             proj, lambda m: None, environ=env)
            a_host = G.host_root(self.path("ahr"), engine="apptainer", work_dir=abox.work_dir,
                                 extra_dirs=abox.modules["mounts"])
            a_argv = abox.argv("h-3", "gcc --version", [".env"], [], "/tmp/e", "g3", host=a_host,
                               workcopy="/tmp/wc", worktmp="/tmp/wt")
            self.assertIn(f"--bind=/tmp/wc:{proj}:rw", a_argv)
            self.assertIn(f"--pwd={proj}", a_argv)
            self.assertIn(f"--bind=/dev/null:{proj}/.env:ro", a_argv)
            self.assertIn(f"--bind={t}/apps/gcc/13:{t}/apps/gcc/13:ro", a_argv)
            a_env = abox._apptainer_env("gcc --version", "g3")
            self.assertEqual(a_env["APPTAINERENV_EBROOTGCC"], f"{t}/apps/gcc/13")
            self.assertIn(f"{t}/apps/gcc/13/bin", a_env["APPTAINERENV_PATH"])

    def test_cli_flags_and_prompt_and_tui_display(self):
        tui_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tui")
        if tui_dir not in sys.path:
            sys.path.insert(0, tui_dir)
        import conversation as C
        import panel as PANEL
        # CLI forwarding in hoplon-tui
        args = C.parse_args(["-p", "coder", "-m", "--same-path"])
        forwarded = C.hoplon_args(args)
        self.assertIn("--modules", forwarded)
        self.assertIn("--same-path", forwarded)
        # Panel WHERE section and /sandbox command show mounted modules and same_path
        runner = {"engine": "podman", "image": None, "network": False, "timeout": 300, "memory": "4g",
                  "pids": 1024, "work_dir": "/projects/cfd", "same_path": True, "modules": True,
                  "module_mounts": ["/apps/gcc/13", "/apps/openmpi/4"],
                  "module_vars": ["EBROOTGCC", "LD_LIBRARY_PATH", "PATH"],
                  "module_skipped": [["/apps/bad", "writable by other users"]], "problem": None}
        lines, _ = PANEL.view({"session": {}, "runner": runner, "context": [0, 1000]}, 60, 0)
        panel_text = "\n".join("".join(t for t, _ in row) for row in lines)
        self.assertIn("path: /projects/cfd", panel_text)
        self.assertIn("modules (ro): 2 trees", panel_text)
        self.assertIn("/apps/gcc/13", panel_text)
        m = C.Model()
        m.hello = {"version": "3.0.0", "endpoint": {"name": "e", "model": "m"}, "coding": True,
                   "runner": runner, "sandbox": None, "features": []}
        m.runner, m.coding = runner, True
        m.submit("/sandbox")
        notes = "\n".join(getattr(b, "text", "") for b in m.blocks)
        self.assertIn("working directory: /projects/cfd (same path as the project)", notes)
        self.assertIn("module trees (ro): /apps/gcc/13, /apps/openmpi/4", notes)
        self.assertIn("module variables:  EBROOTGCC, LD_LIBRARY_PATH, PATH", notes)
        self.assertIn("module skipped:    /apps/bad (writable by other users)", notes)


class TestSandboxShell(Tmp):
    """User-started interactive shell in the model's sandbox (:sandbox shell / /sandbox shell / --sandbox-shell)."""

    def test_shell_argv_matches_run_in_sandbox_for_podman_and_apptainer(self):
        proj = self.path("proj")
        os.makedirs(proj)
        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none", "TERM": "xterm-256color"}), \
                mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "podman" else None):
            box = G.Sandbox(conf(image=None, same_path=True), proj, lambda m: None)
            host = G.host_root(self.path("hr"), work_dir=box.work_dir)
            argv = box.shell_argv("h-sh-1", [".env"], [".aws"], "/tmp/e", fixtures="/tmp/fx", host=host)
            self.assertIn("-it", argv)
            self.assertIn("--read-only", argv)
            self.assertIn("--cap-drop=all", argv)
            self.assertIn("--security-opt=no-new-privileges", argv)
            self.assertIn("--network=none", argv)
            self.assertIn("--env=TERM=xterm-256color", argv)
            self.assertFalse(any(a.startswith("--env=HOPLON_CMD=") for a in argv))
            self.assertFalse(any(a.startswith("--env=HOPLON_GUARD=") for a in argv))
            self.assertIn(f"--volume={os.path.realpath(proj)}:{os.path.realpath(proj)}:O", argv)
            self.assertIn(f"--volume=/dev/null:{os.path.realpath(proj)}/.env:ro", argv)
            self.assertIn(f"--volume=/tmp/e:{os.path.realpath(proj)}/.aws:ro", argv)
            self.assertIn("--volume=/tmp/fx:/fixtures:ro", argv)
            self.assertIn(G._SHELL_GUARD, argv)
            self.assertIn(f"{os.path.realpath(proj)}/.env", argv)
            self.assertIn(f"{os.path.realpath(proj)}/.aws", argv)
        # Unsafe TERM is not forwarded
        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none", "TERM": "xterm;rm -rf /"}), \
                mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "podman" else None):
            box = G.Sandbox(conf(image="alpine:3"), proj, lambda m: None)
            argv = box.shell_argv("h-sh-2", [], [], "/tmp/e")
            self.assertFalse(any(a.startswith("--env=TERM=") for a in argv))
        # Apptainer shell argv & env
        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none", "TERM": "screen-256color"}), \
                mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "apptainer" else None):
            abox = G.Sandbox(conf(engine="apptainer", image=None), proj, lambda m: None)
            a_host = G.host_root(self.path("ahr"), engine="apptainer", work_dir=abox.work_dir)
            a_argv = abox.shell_argv("h-sh-3", [".env"], [], "/tmp/e", fixtures="/tmp/fx", host=a_host,
                                     workcopy="/tmp/wc", worktmp="/tmp/wt")
            self.assertIn("--containall", a_argv)
            self.assertIn("--cleanenv", a_argv)
            self.assertIn("--no-privs", a_argv)
            self.assertIn("--bind=/tmp/wc:/work:rw", a_argv)
            self.assertIn("--bind=/dev/null:/work/.env:ro", a_argv)
            self.assertIn("--bind=/tmp/fx:/fixtures:ro", a_argv)
            self.assertIn(G._SHELL_GUARD, a_argv)
            a_env = abox._apptainer_env(shell=True)
            self.assertEqual(a_env.get("APPTAINERENV_TERM"), "screen-256color")
            self.assertNotIn("APPTAINERENV_HOPLON_CMD", a_env)

    def test_shell_refuses_non_tty_and_guard_exit_and_runs_fake_podman(self):
        proj = self.path("proj")
        os.makedirs(proj)
        with open(os.path.join(proj, ".env"), "w") as f:
            f.write("SECRET=1\n")
        seen = []

        def fake_call(argv, env=None):
            seen.append(argv)
            return 0

        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none"}), \
                mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "podman" else None), \
                mock.patch.object(G.subprocess, "call", side_effect=fake_call):
            box = G.Sandbox(conf(image="alpine:3"), proj, lambda m: None)
            with mock.patch.object(G.sys.stdin, "isatty", return_value=False):
                ran, rc, note = box.shell()
                self.assertFalse(ran)
                self.assertIn("needs a terminal", note)
            ran, rc, note = box.shell(banner=False, require_tty=False)
            self.assertTrue(ran)
            self.assertEqual(rc, 0)
            self.assertIn("1 secret-looking path hidden", note)
            self.assertIn("--volume=/dev/null:/work/.env:ro", seen[0])
        # Guard exit (97) reports refusal
        with mock.patch.dict(os.environ, {"HOPLON_SANDBOX": "none"}), \
                mock.patch.object(G.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}" if n == "podman" else None), \
                mock.patch.object(G.subprocess, "call", return_value=G._GUARD_EXIT):
            box = G.Sandbox(conf(image="alpine:3"), proj, lambda m: None)
            ran, rc, note = box.shell(banner=False, require_tty=False)
            self.assertFalse(ran)
            self.assertEqual(rc, G._GUARD_EXIT)
            self.assertIn("refused:", note)

    def test_repl_and_cli_sandbox_shell(self):
        import pty
        proj = self.path("proj")
        os.makedirs(proj)
        home, ep_path = make_home(self.tmp, "http://127.0.0.1:1/v1")
        bless_path(home, ep_path)
        prof_path = write_json(os.path.join(home, "profiles", "coder.json"),
                               {"name": "coder", "endpoint": "test", "coding": True,
                                "sandbox": {"image": "alpine:3"}})
        bless_path(home, prof_path)
        log = self.path("podman.log")
        fake_bin = self.path("bin")
        os.makedirs(fake_bin)
        fake_podman = os.path.join(fake_bin, "podman")
        with open(fake_podman, "w") as f:
            f.write(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shlex.quote(log)}\nexit 0\n")
        os.chmod(fake_podman, 0o755)
        env = dict(os.environ, XDG_CONFIG_HOME=os.path.dirname(home), HOPLON_SANDBOX="none",
                   PATH=fake_bin + os.pathsep + os.environ["PATH"])
        hoplon_bin = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hoplon")
        # Non-TTY refused
        r = subprocess.run([sys.executable, hoplon_bin, "--sandbox-shell", "-p", "coder"],
                           cwd=proj, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("needs a terminal", r.stderr)
        # With a PTY, runs fake podman with -it, network override, and same-path
        master, slave = pty.openpty()
        try:
            r = subprocess.run([sys.executable, hoplon_bin, "--sandbox-shell", "-p", "coder",
                                "--same-path", "--sandbox-network", "on"],
                               cwd=proj, env=env, stdin=slave, stdout=slave, stderr=subprocess.PIPE,
                               text=True, timeout=30)
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(log) as f:
            logged = f.read().splitlines()
        self.assertIn("-it", logged)
        self.assertIn(f"--workdir={os.path.realpath(proj)}", logged)
        self.assertNotIn("--network=none", logged)
        self.assertIn("sandbox shell", r.stderr)
        # Audit log recorded sandbox_shell and sandbox_shell_exit
        with open(os.path.join(home, "audit.log")) as f:
            events = [json.loads(ln)["event"] for ln in f if ln.strip()]
        self.assertIn("sandbox_shell", events)
        self.assertIn("sandbox_shell_exit", events)

    def test_the_shell_command_mounts_the_read_only_list_read_only(self):
        """hoplon --sandbox-shell, which /sandbox shell runs too: the profile's list, the project's, what you kept and
        this session's marks, read from your project even when a work copy is what's mounted."""
        import pty
        proj, copy = self.path("proj"), self.path("copy")
        names = ["by-profile", "by-project", "by-keeping", "by-session", "free"]
        for root in (proj, copy):
            os.makedirs(os.path.join(root, ".hoplon"))
            for n in names:
                with open(os.path.join(root, n), "w") as f:
                    f.write("x\n")
        with open(os.path.join(proj, ".hoplon", "read-only"), "w") as f:       # the copy has no list of its own
            f.write("by-project\n")
        home, ep_path = make_home(self.tmp, "http://127.0.0.1:1/v1")
        bless_path(home, ep_path)
        prof_path = write_json(os.path.join(home, "profiles", "coder.json"),
                               {"name": "coder", "endpoint": "test", "coding": True, "read_only": ["by-profile"],
                                "sandbox": {"image": "alpine:3"}})
        bless_path(home, prof_path)
        log = self.path("podman.log")
        fake_bin = self.path("bin")
        os.makedirs(fake_bin)
        with open(os.path.join(fake_bin, "podman"), "w") as f:
            f.write(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shlex.quote(log)}\nexit 0\n")
        os.chmod(os.path.join(fake_bin, "podman"), 0o755)
        G.save_project_choices(G.Config(home), proj, {"asked": None, "marks": [("by-keeping", False, "r")]})
        env = dict(os.environ, XDG_CONFIG_HOME=os.path.dirname(home), HOPLON_SANDBOX="none",
                   PATH=fake_bin + os.pathsep + os.environ["PATH"])
        hoplon_bin = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hoplon")

        def shell(*more):
            master, slave = pty.openpty()
            try:
                r = subprocess.run([sys.executable, hoplon_bin, "--sandbox-shell", "-p", "coder",
                                    "--sandbox-read-only=by-session", *more], cwd=proj, env=env, stdin=slave,
                                   stdout=slave, stderr=subprocess.PIPE, text=True, timeout=30)
            finally:
                os.close(master)
                os.close(slave)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(log) as f:
                args = f.read().splitlines()
            return sorted(n for n in names if any(a.endswith(f":/work/{n}:ro") for a in args))

        self.assertEqual(shell(), ["by-keeping", "by-profile", "by-project", "by-session"])
        with mock.patch.dict(env):                      # a work copy, as hoplon-tui passes it (not one of hoplon's own)
            env["HOPLON_SANDBOX"] = "none"
            self.assertEqual(shell("--sandbox-root", copy), ["by-keeping", "by-profile", "by-project", "by-session"])

    def test_tui_sandbox_shell_passes_the_session_marks(self):
        tui_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tui")
        if tui_dir not in sys.path:
            sys.path.insert(0, tui_dir)
        import conversation as C
        from features import sandbox as SB
        m = C.Model()
        m.hello = {"profile": {"name": "coder"}, "cwd": "/p", "features": []}
        m.runner = {"engine": "podman", "network": False, "problem": None}
        perm = next(f for f in m.features if f.name == "permissions")
        perm.info = {"files": [{"place": "folder", "read_only": [{"pattern": "data/", "source": "this session"},
                                                                {"pattern": "a.h5", "source": "this project"}]}]}
        m.submit("/sandbox shell")
        argv = SB.sandbox_shell_argv(C, m.actions[0][1])
        self.assertEqual([a for a in argv if a.startswith("--sandbox-read-only")], ["--sandbox-read-only=data/"])

    def test_tui_sandbox_shell_command_and_popup_argv(self):
        tui_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tui")
        if tui_dir not in sys.path:
            sys.path.insert(0, tui_dir)
        import conversation as C
        from features import sandbox as SB
        runner = {"engine": "podman", "image": None, "network": True, "timeout": 300, "memory": "4g",
                  "pids": 1024, "work_dir": "/projects/cfd", "same_path": True, "modules": True,
                  "module_mounts": [], "module_vars": [], "problem": None}
        m = C.Model()
        m.hello = {"version": "3.0.0", "endpoint": {"name": "work-llm", "model": "m"},
                   "profile": {"name": "coder"}, "coding": True, "cwd": "/projects/cfd",
                   "runner": runner, "sandbox": None, "features": []}
        m.runner, m.coding = runner, True
        # Active work session + approved fixtures are forwarded in the action spec
        work_feat = next(f for f in m.features if f.name == "work")
        fx_feat = next(f for f in m.features if f.name == "fixtures")
        work_feat.info = {"path": "/tmp/work-copy"}
        fx_feat.info = {"dir": "/tmp/fx-dir", "approved": True}
        m.submit("/sandbox shell")
        self.assertEqual(len(m.actions), 1)
        kind, spec = m.actions[0]
        self.assertEqual(kind, "sandbox_shell")
        argv = SB.sandbox_shell_argv(C, spec)
        self.assertIn("--sandbox-shell", argv)
        self.assertIn("coder", argv)
        self.assertIn("--modules", argv)
        self.assertIn("--same-path", argv)
        self.assertIn("on", argv)
        self.assertIn("/tmp/work-copy", argv)
        self.assertIn("/tmp/fx-dir", argv)


if __name__ == "__main__":
    unittest.main()
