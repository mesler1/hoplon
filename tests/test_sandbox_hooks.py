"""Tests for the sandbox hooks in sandbox/run. podman is a fake
that logs what it was given. Run: python3 -m unittest discover -s tests"""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

from test_hoplon import G  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RUN = os.path.join(ROOT, "sandbox", "run")
BASH = shutil.which("bash") or "/bin/bash"

FAKE_PODMAN = """#!/bin/sh
[ "$1" = run ] || exit 0
{
  echo "RUN"
  for a in "$@"; do echo "ARG:$a"; done
  for v in $FAKE_LOG_VARS; do eval "printf 'ENV:%s=%s\\n' $v \\"\\${$v-<unset>}\\""; done
} >> "$FAKE_LOG"
exit 0
"""


def scratch_base():
    """A folder for the sandbox tests' temporary trees. Not under /tmp: sandbox/run never mounts from there. The
    checkout; inside "sandbox/run tests", where that is read-only, /work; else your cache folder."""
    never = ("/tmp", "/var/tmp", "/run", "/dev", os.path.realpath(os.environ.get("XDG_RUNTIME_DIR") or "/run"))
    for d in (ROOT, "/work", os.path.join(os.path.expanduser("~"), ".cache")):
        real = os.path.realpath(d)
        if (os.path.isdir(real) and os.access(real, os.W_OK) and not any(c in real for c in " \t,:")
                and not any(real == n or real.startswith(n + "/") for n in never)):
            return real
    raise unittest.SkipTest("no writable folder outside /tmp for the sandbox tests")


def write(path, text, mode=0o755):
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


class SandboxCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix=".hoplon-test-", dir=scratch_base())
        self.addCleanup(self._td.cleanup)
        self.tmp = os.path.realpath(self._td.name)
        self.bin = self.p("fakebin")
        self.home = self.p("home")
        self.state = self.p("state")
        self.hooks = os.path.join(self.state, "hooks")
        self.log = self.p("podman.log")
        for d in (self.bin, self.home, self.hooks):
            os.makedirs(d)
        write(os.path.join(self.bin, "podman"), FAKE_PODMAN)

    def p(self, *parts):
        return os.path.join(self.tmp, *parts)

    def hook(self, name, lines=(), body=None, mode=0o755, directory=None):
        text = body if body is not None else (
            "#!/bin/sh\ncat <<'HOOK_EOF'\n" + "\n".join(lines) + "\nHOOK_EOF\n")
        path = os.path.join(directory or self.hooks, name)
        write(path, text, mode)
        return path

    def run_sandbox(self, *args, mode="selfcheck", env=None, log_vars=""):
        e = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], HOME=self.home,
                 HOPLON_SANDBOX_STATE=self.state, FAKE_LOG=self.log, FAKE_LOG_VARS=log_vars)
        for k in ("HOPLON_SANDBOX_HOOKS", "HOPLON_SANDBOX_RO", "HOPLON_KEY_ENV", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                  "XDG_RUNTIME_DIR"):
            e.pop(k, None)
        e.update(env or {})
        return subprocess.run(["bash", RUN, mode, *args], env=e, capture_output=True, text=True, timeout=60)

    def podman_runs(self):
        """One (args, env) pair per podman run."""
        if not os.path.exists(self.log):
            return []
        runs = []
        with open(self.log) as f:
            for line in f.read().splitlines():
                if line == "RUN":
                    runs.append(([], {}))
                elif line.startswith("ARG:"):
                    runs[-1][0].append(line[4:])
                elif line.startswith("ENV:"):
                    k, _, v = line[4:].partition("=")
                    runs[-1][1][k] = v
        return runs

    def ok(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        runs = self.podman_runs()
        self.assertEqual(len(runs), 1, r.stderr)
        return runs[0]

    def refused(self, r, text=None):
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.podman_runs(), [], "podman was started")
        if text:
            self.assertIn(text, r.stderr)

    def tree(self, *rel):
        """Make directories under the temp dir and return the first."""
        for r in rel:
            os.makedirs(self.p(r), exist_ok=True)
        return self.p(rel[0])


class TestHooksDirectory(SandboxCase):
    def test_no_hooks_directory_runs_as_before(self):
        shutil.rmtree(self.hooks)
        r = self.run_sandbox()
        args, _ = self.ok(r)
        self.assertNotIn("hook", r.stderr)
        self.assertEqual([a for a in args if a.startswith(self.tmp)], [])

    def test_empty_hooks_directory(self):
        r = self.run_sandbox()
        self.ok(r)
        self.assertNotIn("hook", r.stderr)

    def test_override_directory(self):
        other = self.p("other-hooks")
        os.makedirs(other)
        d = self.tree("mods/a")
        self.hook("a", [f"ro {d}"], directory=other)
        self.hook("ignored", ["ro /nonexistent-ignored"])
        r = self.run_sandbox(env={"HOPLON_SANDBOX_HOOKS": other})
        args, _ = self.ok(r)
        self.assertIn(f"{d}:{d}:ro", args)
        self.assertNotIn("ignored", r.stderr)

    def test_hooks_run_in_name_order_with_the_mode(self):
        seen = self.p("order")
        for name in ("20-b", "10-a", "5-z"):
            self.hook(name, body=f"#!/bin/sh\necho \"{name} $1 $#\" >> {seen}\n")
        for mode in ("selfcheck", "tests"):
            self.run_sandbox(mode=mode)
        with open(seen) as f:
            lines = f.read().splitlines()
        self.assertEqual(lines, ["10-a selfcheck 1", "20-b selfcheck 1", "5-z selfcheck 1",
                                 "10-a tests 1", "20-b tests 1", "5-z tests 1"])

    def test_hook_gets_no_input(self):
        out = self.p("stdin")
        self.hook("a", body=f"#!/bin/sh\ncat > {out}\n")
        self.ok(self.run_sandbox())
        with open(out) as f:
            self.assertEqual(f.read(), "")

    def test_unknown_mode_runs_no_hooks(self):
        seen = self.p("ran")
        self.hook("a", body=f"#!/bin/sh\ntouch {seen}\n")
        r = self.run_sandbox(mode="nonsense")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(os.path.exists(seen))

    def test_report_line_per_hook(self):
        d = self.tree("mods/a")
        self.hook("a", [f"ro {d}", "# a comment", "", "env FOO_HOME"], )
        self.hook("b", [])
        r = self.run_sandbox(env={"FOO_HOME": d})
        self.ok(r)
        lines = [ln for ln in r.stderr.splitlines() if ln.startswith("sandbox/run: hook ")]
        self.assertEqual(lines, [f"sandbox/run: hook a: ro {d}; env FOO_HOME",
                                 "sandbox/run: hook b: no requests"])

    def test_hook_stderr_is_passed_on(self):
        self.hook("a", body="#!/bin/sh\necho hello from the hook >&2\n")
        r = self.run_sandbox()
        self.ok(r)
        self.assertIn("hello from the hook", r.stderr)

    def test_ro_rejects_colon_and_symlink_resolving_to_comma(self):
        target = self.tree("opt_target,rw")
        link = os.path.join(self.tmp, "clean_link")
        os.symlink(target, link)
        colon = self.tree("opt:colon")
        self.hook("a", [f"ro {link}", f"ro {colon}"])
        r = self.run_sandbox()
        self.ok(r)
        mounts = [a for args, _ in self.podman_runs() for a in args if a.startswith("-v") or ":ro" in a]
        self.assertFalse(any(target in m or colon in m for m in mounts), mounts)


class TestHookChecks(SandboxCase):
    def test_nonzero_exit_refused(self):
        self.hook("a", body="#!/bin/sh\necho 'ro /nonexistent'\nexit 3\n")
        self.refused(self.run_sandbox(), "hook a failed")

    def test_unknown_request_refused_and_shown_safely(self):
        self.hook("a", ["mount /etc"])
        self.refused(self.run_sandbox(), "unknown request")
        self.hook("a", ["rw /tmp"])
        self.refused(self.run_sandbox(), "unknown request")
        self.hook("a", ["ro /a /b"])
        self.refused(self.run_sandbox(), "unknown request")
        self.hook("a", ["ro", "path"])
        self.refused(self.run_sandbox(), "unknown request")
        self.hook("a", body="#!/bin/sh\nprintf 'bad\\033[31mred\\n'\n")
        r = self.run_sandbox()
        self.refused(r, "unknown request")
        self.assertNotIn("\x1b", r.stderr)

    def test_group_writable_hook_refused(self):
        self.hook("a", [], mode=0o775)
        self.refused(self.run_sandbox(), "writable by group or others")

    def test_other_writable_hook_refused(self):
        self.hook("a", [], mode=0o757)
        self.refused(self.run_sandbox(), "writable by group or others")

    def test_group_writable_directory_refused(self):
        self.hook("a", [])
        os.chmod(self.hooks, 0o775)
        self.refused(self.run_sandbox(), "hooks directory")

    def test_hooks_path_that_is_a_file_refused(self):
        shutil.rmtree(self.hooks)
        write(self.hooks, "x", 0o644)
        self.refused(self.run_sandbox(), "hooks directory")

    def test_symlinked_hook_is_checked_at_its_target(self):
        target = self.hook("real", [], directory=self.tmp, mode=0o775)
        os.symlink(target, os.path.join(self.hooks, "a"))
        self.refused(self.run_sandbox(), "writable by group or others")
        os.chmod(target, 0o755)
        self.ok(self.run_sandbox())

    def test_symlink_to_a_directory_refused(self):
        os.symlink(self.tmp, os.path.join(self.hooks, "a"))
        self.refused(self.run_sandbox(), "not a regular file")

    def test_broken_symlink_refused(self):
        os.symlink(self.p("missing"), os.path.join(self.hooks, "a"))
        self.refused(self.run_sandbox(), "cannot resolve")

    def test_non_executable_file_ignored_with_a_note(self):
        seen = self.p("ran")
        self.hook("a", body=f"#!/bin/sh\ntouch {seen}\n", mode=0o644)
        r = self.run_sandbox()
        self.ok(r)
        self.assertIn("hook a ignored: not executable", r.stderr)
        self.assertFalse(os.path.exists(seen))

    def test_odd_file_name_skipped_with_a_note(self):
        seen = self.p("ran")
        self.hook("bad name", body=f"#!/bin/sh\ntouch {seen}\n")
        self.hook("semi;colon", body=f"#!/bin/sh\ntouch {seen}\n")
        r = self.run_sandbox()
        self.ok(r)
        self.assertEqual(r.stderr.count("skipped: a hook name is"), 2, r.stderr)
        self.assertFalse(os.path.exists(seen))


class TestRoRequests(SandboxCase):
    def test_ro_adds_a_read_only_mount(self):
        d = self.tree("mods/gcc")
        self.hook("a", [f"ro {d}"])
        r = self.run_sandbox()
        args, _ = self.ok(r)
        self.assertIn(f"{d}:{d}:ro", args)
        self.assertIn(f"sandbox/run: hook a: ro {d}", r.stderr)

    def test_ro_is_resolved_and_not_added_twice(self):
        d = self.tree("mods/gcc")
        link = self.p("link")
        os.symlink(d, link)
        self.hook("a", [f"ro {d}", f"ro {link}"])
        self.hook("b", [f"ro {d}"])
        args, _ = self.ok(self.run_sandbox(env={"HOPLON_SANDBOX_RO": d}))
        self.assertEqual(args.count(f"{d}:{d}:ro"), 1)

    def test_ro_under_an_existing_mount_is_not_repeated(self):
        self.hook("a", ["ro /usr/bin"])
        r = self.run_sandbox()
        args, _ = self.ok(r)
        self.assertNotIn("/usr/bin:/usr/bin:ro", args)
        self.assertIn("already mounted", r.stderr)

    def test_unsafe_ro_is_skipped_with_a_note(self):
        d = self.tree("mods/gcc")
        self.hook("a", ["ro " + self.home, "ro " + os.path.dirname(self.home), "ro /", "ro /usr",
                        "ro /opt", "ro /opt/hoplon", "ro /tmp", "ro /etc", "ro relative/dir",
                        "ro " + self.p("missing"), "ro " + d])
        r = self.run_sandbox()
        args, _ = self.ok(r)
        self.assertEqual([a for a in args if a.endswith(":ro") and a.startswith(self.tmp)], [f"{d}:{d}:ro"])
        for bad in (self.home, "/", "/usr", "/opt", "/opt/hoplon", "/tmp", "/etc", "relative/dir",
                    self.p("missing")):
            self.assertIn(f"skipped ro {bad} (", r.stderr)
        self.assertNotIn(f"{self.home}:{self.home}", " ".join(args))
        self.assertNotIn("-v /:/:ro", " ".join(args))
        self.assertIn("would cover the sandbox's own /opt/hoplon", r.stderr)

    def test_hoplon_sandbox_ro_still_refuses(self):
        r = self.run_sandbox(env={"HOPLON_SANDBOX_RO": "/"})
        self.refused(r, "HOPLON_SANDBOX_RO: '/' is or contains your home directory")
        r = self.run_sandbox(env={"HOPLON_SANDBOX_RO": "/opt"})
        self.refused(r, "would cover the sandbox's own /opt/hoplon; name a deeper directory")
        r = self.run_sandbox(env={"HOPLON_SANDBOX_RO": self.p("missing")})
        self.refused(r, "is not an absolute path to a directory")

    def test_hoplon_sandbox_ro_adds_a_mount(self):
        d = self.tree("mods/gcc")
        args, _ = self.ok(self.run_sandbox(env={"HOPLON_SANDBOX_RO": d}))
        self.assertIn(f"{d}:{d}:ro", args)


class TestPrivateFolders(SandboxCase):
    def mounted(self, args, d):
        return f"{d}:{d}:ro" in args

    def test_a_hook_cannot_mount_anything_in_your_home(self):
        d = self.tree("home/modules/gcc")
        link = self.p("way-in")
        os.symlink(d, link)
        self.hook("a", [f"ro {d}", f"ro {link}"])
        r = self.run_sandbox()
        args, _ = self.ok(r)
        self.assertFalse(self.mounted(args, d))
        self.assertIn(f"skipped ro {d} (is in your home directory)", r.stderr)
        self.assertIn(f"skipped ro {link} (is in your home directory)", r.stderr)

    def test_you_can_mount_an_ordinary_folder_in_your_home(self):
        d = self.tree("home/opt/python-3.12")
        args, _ = self.ok(self.run_sandbox(env={"HOPLON_SANDBOX_RO": d}))
        self.assertTrue(self.mounted(args, d))

    def test_private_folders_are_never_mounted(self):
        places = [".ssh", ".gnupg", ".aws", ".kube", ".docker", ".password-store", ".config/gcloud",
                  ".config/hoplon", ".local/state/hoplon", ".local/share/hoplon-sandbox"]
        for rel in places:
            self.tree("home/" + rel + "/sub")
        asked = [os.path.join(self.home, rel) for rel in places]
        asked += [a + "/sub" for a in asked]                                    # in one
        asked += [os.path.join(self.home, r) for r in (".config", ".local", ".local/share")]   # containing one
        for d in asked:
            with self.subTest(d=d):
                self.refused(self.run_sandbox(env={"HOPLON_SANDBOX_RO": d}), "which is private")

    def test_private_folders_that_do_not_exist_yet_still_count(self):
        d = self.tree("home/.config")
        self.refused(self.run_sandbox(env={"HOPLON_SANDBOX_RO": d}), "which is private")

    def test_moved_config_state_and_sandbox_folders(self):
        cfg, st = self.tree("elsewhere/cfg/hoplon"), self.tree("other/state/hoplon")
        env = {"XDG_CONFIG_HOME": os.path.dirname(cfg), "XDG_STATE_HOME": os.path.dirname(st)}
        for d in (cfg, os.path.dirname(cfg), st, os.path.dirname(st), self.state):
            with self.subTest(d=d):
                self.refused(self.run_sandbox(env=dict(env, HOPLON_SANDBOX_RO=d)), "which is private")
        self.hook("a", [f"ro {cfg}"])
        r = self.run_sandbox(env=env)
        args, _ = self.ok(r)
        self.assertFalse(self.mounted(args, cfg))

    def test_a_link_to_a_private_folder_does_not_get_around_it(self):
        keys = self.tree("keys/ssh")
        os.symlink(keys, os.path.join(self.home, ".ssh"))
        link = self.p("innocent")
        os.symlink(keys, link)
        for d in (keys, self.p("keys"), link):
            with self.subTest(d=d):
                self.refused(self.run_sandbox(env={"HOPLON_SANDBOX_RO": d}), "which is private")
        self.hook("a", [f"ro {link}"])
        args, _ = self.ok(self.run_sandbox())
        self.assertFalse(self.mounted(args, keys))

    def test_the_list_is_coding_modes_list(self):
        with open(RUN) as f:
            m = re.search(r"^private_under_home=\(([^)]*)\)$", f.read(), re.M)
        self.assertEqual(tuple(m.group(1).split()), G.CODING_REFUSED_UNDER_HOME)


class TestSocketPlaces(SandboxCase):
    def check(self, d, env=None, why="is under"):
        env = env or {}
        self.refused(self.run_sandbox(env=dict(env, HOPLON_SANDBOX_RO=d)), why)
        self.hook("a", [f"ro {d}"])
        r = self.run_sandbox(env=env)
        args, _ = self.ok(r)
        self.assertFalse([a for a in args if a.startswith(os.path.realpath(d) + ":")], args)
        self.assertIn(f"skipped ro {d} ({why}", r.stderr)
        os.remove(os.path.join(self.hooks, "a"))
        os.remove(self.log)

    def test_folders_under_tmp_are_never_mounted(self):
        for top in [t for t in ("/tmp", "/var/tmp") if os.access(t, os.W_OK)]:   # no /var/tmp inside a sandbox
            with self.subTest(top=top):
                d = tempfile.mkdtemp(dir=top)
                self.addCleanup(shutil.rmtree, d)
                self.check(d, why=f"is under {top}")
                link = self.p("to-" + top.replace("/", ""))
                os.symlink(d, link)
                self.check(link, why=f"is under {top}")

    def test_the_runtime_directory_wherever_it_is(self):
        rt = self.tree("run-me/sub")
        rt = os.path.dirname(rt)
        link = self.p("rt-link")
        os.symlink(rt, link)
        for named in (rt, link):
            for d in (rt, os.path.join(rt, "sub")):
                with self.subTest(named=named, d=d):
                    self.check(d, {"XDG_RUNTIME_DIR": named}, "is, is in or contains $XDG_RUNTIME_DIR")
        deep = self.tree("outer/inner/rt")
        self.check(self.p("outer"), {"XDG_RUNTIME_DIR": deep}, "is, is in or contains $XDG_RUNTIME_DIR")

    def test_var_run(self):
        if not os.path.isdir("/var/run"):
            self.skipTest("no /var/run here")
        self.refused(self.run_sandbox(env={"HOPLON_SANDBOX_RO": "/var/run"}), "the sandbox's own /run")


class TestFoldersAbove(SandboxCase):
    """Nobody else may be able to replace a folder above the hooks or a linked hook's target."""

    def test_a_folder_above_the_hooks_directory(self):
        hooks = self.tree("shared/mine/hooks")
        self.hook("a", [], directory=hooks)
        env = {"HOPLON_SANDBOX_HOOKS": hooks}
        os.chmod(self.p("shared"), 0o777)
        self.refused(self.run_sandbox(env=env), f"{self.p('shared')} can be changed by another user")
        os.chmod(self.p("shared"), 0o1777)             # sticky, like /tmp: only you can replace what is yours
        self.ok(self.run_sandbox(env=env))

    def test_a_folder_above_a_linked_hooks_target(self):
        real = self.tree("shared/mine")
        target = self.hook("real", [], directory=real)
        os.symlink(target, os.path.join(self.hooks, "a"))
        os.chmod(self.p("shared"), 0o777)
        self.refused(self.run_sandbox(), f"hook a: {self.p('shared')} can be changed by another user")
        os.chmod(self.p("shared"), 0o755)
        self.ok(self.run_sandbox())

    def test_the_folder_holding_a_linked_hooks_directory(self):
        real = self.tree("mine/hooks")
        link = os.path.join(self.tree("shared"), "hooks")
        os.symlink(real, link)
        os.chmod(self.p("shared"), 0o777)
        self.refused(self.run_sandbox(env={"HOPLON_SANDBOX_HOOKS": link}), "can be changed by another user")

    def test_the_check_is_hoplon_tuis(self):
        def functions(path):
            with open(path) as f:
                text = f.read()
            return [re.search(r"^%s\(\) \{\n.*?^\}\n" % name, text, re.M | re.S).group(0)
                    for name in ("own_group", "trusted")]
        self.assertEqual(functions(RUN), functions(os.path.join(ROOT, "tui", "hoplon-tui")))


class TestPathRequests(SandboxCase):
    def setUp(self):
        super().setUp()
        self.d = self.tree("mods/gcc/bin", "mods/gcc/lib", "outside/lib")
        os.symlink(self.p("outside", "lib"), self.p("mods", "gcc", "escape"))
        os.symlink(self.p("mods", "gcc", "lib"), self.p("mods", "gcc", "inlink"))
        self.gcc = self.p("mods", "gcc")

    def value(self):
        g = self.gcc
        return ":".join([g + "/bin", "", "relative/dir", ".", self.p("missing"), self.p("outside", "lib"),
                         g + "/escape", g + "/inlink", g + "/lib", g + "/bin", g + "/bin/../lib"])

    def test_filtered_value_reaches_podman_environment_only(self):
        self.hook("a", [f"ro {self.gcc}", "path MYPATH"])
        v = self.value()
        r = self.run_sandbox(env={"MYPATH": v}, log_vars="MYPATH")
        args, env = self.ok(r)
        expected = f"{self.gcc}/bin:{self.gcc}/lib"
        self.assertEqual(env["MYPATH"], expected)
        self.assertIn("-e", args)
        self.assertEqual(args[args.index("MYPATH") - 1], "-e")
        for a in args:
            self.assertNotIn(self.gcc + "/bin", a if a != f"{self.gcc}:{self.gcc}:ro" else "")
            self.assertNotIn("MYPATH=", a)
        self.assertIn("path MYPATH", r.stderr)

    def test_request_order_does_not_matter(self):
        self.hook("a", ["path MYPATH"])
        self.hook("b", [f"ro {self.gcc}"])
        _, env = self.ok(self.run_sandbox(env={"MYPATH": self.value()}, log_vars="MYPATH"))
        self.assertEqual(env["MYPATH"], f"{self.gcc}/bin:{self.gcc}/lib")

    def test_nothing_left_means_not_passed(self):
        self.hook("a", [f"ro {self.gcc}", "path MYPATH"])
        r = self.run_sandbox(env={"MYPATH": f":rel:{self.p('outside', 'lib')}:{self.gcc}/escape"},
                             log_vars="MYPATH")
        args, env = self.ok(r)
        self.assertNotIn("MYPATH", args)
        self.assertIn("skipped path MYPATH", r.stderr)

    def test_unset_variable_passes_nothing(self):
        self.hook("a", ["path MYPATH"])
        r = self.run_sandbox(log_vars="MYPATH")
        args, env = self.ok(r)
        self.assertNotIn("MYPATH", args)
        self.assertEqual(env["MYPATH"], "<unset>")  # unset here too: nothing was invented

    def test_ld_library_path_is_accepted(self):
        self.hook("a", [f"ro {self.gcc}", "path LD_LIBRARY_PATH"])
        args, env = self.ok(self.run_sandbox(env={"LD_LIBRARY_PATH": self.gcc + "/lib:/nonexistent"},
                                             log_vars="LD_LIBRARY_PATH"))
        self.assertEqual(env["LD_LIBRARY_PATH"], self.gcc + "/lib")
        self.assertIn("LD_LIBRARY_PATH", args)

    def test_path_variable_is_filtered_and_podman_still_runs(self):
        self.hook("a", [f"ro {self.gcc}", "path PATH"])
        usr_bin = os.path.realpath("/usr/bin")
        value = f"{self.gcc}/bin:{self.bin}:relative:{usr_bin}"
        r = self.run_sandbox(env={"PATH": value}, log_vars="PATH")
        # the fake podman is found by its absolute path; PATH gets only /usr/bin for its own sh
        args, env = self.ok(r)
        self.assertEqual(env["PATH"], f"{self.gcc}/bin:{usr_bin}")
        self.assertNotIn(self.bin, env["PATH"])

    def test_two_hooks_asking_for_one_variable(self):
        self.hook("a", [f"ro {self.gcc}", "path MYPATH"])
        self.hook("b", ["path MYPATH"])
        args, _ = self.ok(self.run_sandbox(env={"MYPATH": self.gcc + "/bin"}))
        self.assertEqual(args.count("MYPATH"), 1)


class TestRefusedNames(SandboxCase):
    def setUp(self):
        super().setUp()
        self.marker = self.p("pwned")
        self.evil = f"a[$(touch${{IFS}}{self.marker})]"
        self.assertNotIn(" ", self.evil)

    def check(self, line, env=None):
        self.hook("a", [line])
        r = self.run_sandbox(env=dict({"LD_PRELOAD": "/x", "HOME_X": "1"}, **(env or {})))
        self.assertNotEqual(r.returncode, 0, line)
        self.assertEqual(self.podman_runs(), [], line)
        self.assertFalse(os.path.exists(self.marker), line)
        return r

    def test_refused_requests(self):
        for line in ("path LD_PRELOAD", "path LD_AUDIT", "env LD_PRELOAD", "env LD_LIBRARY_PATH",
                     "env PATH", "env HOME", "env PYTHONPATH", "env XDG_CONFIG_HOME", "env HOPLON_SANDBOX",
                     "path HOME", "path XDG_CONFIG_HOME", "path HOPLON_SANDBOX",
                     "path 1BAD", "env 1BAD", "path A-B", "env A.B", "path A=B", "env a/b",
                     f"path {self.evil}", f"env {self.evil}", "env a[0]", "path a[0]", "env $HOME",
                     "env `id`"):
            with self.subTest(line=line):
                self.check(line)

    def test_names_that_change_how_things_start_are_refused(self):
        names = ("PROMPT_COMMAND PS0 PS1 PS4 CDPATH GLOBIGNORE BASH_ENV BASHOPTS SHELLOPTS ENV IFS INPUTRC ZDOTDIR "
                 "PYTHONSTARTUP PYTHONHOME PERL5OPT PERL5DB RUBYOPT NODE_OPTIONS JAVA_TOOL_OPTIONS LUA_INIT "
                 "GCONV_PATH GLIBC_TUNABLES LOCPATH OPENSSL_CONF GIT_DIR GIT_SSH_COMMAND GIT_CONFIG_COUNT "
                 "http_proxy HTTPS_PROXY all_proxy no_proxy XDG_RUNTIME_DIR HOPLON_WHERE HOPLON_SANDBOX_WORK_HOST "
                 "HOPLON_SANDBOX_NET HOPLON_MODULE_ROOTS").split()
        for name in names:
            for verb in ("env", "path"):
                with self.subTest(line=f"{verb} {name}"):
                    # a PYTHONHOME without a standard library stops the launcher's own Python first
                    value = sys.base_prefix if name == "PYTHONHOME" else "/usr/bin"
                    r = self.check(f"{verb} {name}", {name: value})
                    self.assertIn(name, r.stderr)

    def test_search_paths_are_refused_unfiltered(self):
        for name in ("PERL5LIB", "PERLLIB", "RUBYLIB", "NODE_PATH", "CLASSPATH"):
            with self.subTest(name=name):
                self.assertIn("search paths go through 'path'", self.check(f"env {name}").stderr)

    def test_search_paths_still_go_through_path(self):
        names = ["PATH", "PYTHONPATH", "LD_LIBRARY_PATH", "PERL5LIB"]
        self.hook("a", [f"path {n}" for n in names])
        usr = os.path.realpath("/usr/bin")
        env = {n: usr for n in names}
        env["PATH"] = self.bin + os.pathsep + usr       # the launcher still finds the fake podman
        args, _ = self.ok(self.run_sandbox(env=env))
        for n in names:
            self.assertEqual(args[args.index(n) - 1], "-e")

    def test_site_variables_still_pass(self):
        names = ["EBROOTGCC", "MKLROOT", "I_MPI_ROOT", "LM_LICENSE_FILE", "OMP_NUM_THREADS", "CUDA_VISIBLE_DEVICES"]
        self.hook("a", [f"env {n}" for n in names])
        args, _ = self.ok(self.run_sandbox(env={n: "1" for n in names}))
        for n in names:
            self.assertIn(n, args)

    def test_names_are_refused_even_when_the_variable_is_unset(self):
        r = self.check("env LD_PRELOAD")
        self.assertIn("LD_PRELOAD", r.stderr)

    def test_refused_request_stops_before_any_mount_or_podman(self):
        d = self.tree("mods/a")
        self.hook("a", [f"ro {d}", "env PATH"])
        self.refused(self.run_sandbox())


class TestEnvRequests(SandboxCase):
    def test_env_passes_the_name_not_the_value(self):
        self.hook("a", ["env EBROOTGCC", "env MKLROOT"])
        r = self.run_sandbox(env={"EBROOTGCC": "/apps/gcc/13", "MKLROOT": "/apps/mkl"},
                             log_vars="EBROOTGCC MKLROOT")
        args, env = self.ok(r)
        for n in ("EBROOTGCC", "MKLROOT"):
            self.assertEqual(args[args.index(n) - 1], "-e")
        self.assertEqual(env["EBROOTGCC"], "/apps/gcc/13")
        self.assertNotIn("/apps/gcc/13", "\n".join(args))
        self.assertNotIn("EBROOTGCC=", "\n".join(args))
        self.assertIn("env EBROOTGCC MKLROOT", r.stderr)

    def test_unset_variable_is_skipped_quietly(self):
        self.hook("a", ["env XYZZY_TEST_NEVER_SET"])     # a name no real environment has
        r = self.run_sandbox()
        args, _ = self.ok(r)
        self.assertNotIn("XYZZY_TEST_NEVER_SET", args)
        self.assertNotIn("skipped", r.stderr)

    def test_hooks_apply_in_every_mode(self):
        d = self.tree("mods/a")
        self.hook("a", [f"ro {d}", "env FOO_ROOT"])
        ep = self.p("ep.json")
        write(ep, '{"name": "e", "base_url": "https://x.example/v1", "model": "m", "key_env": "K_ENV"}', 0o644)
        for mode, extra, env in (("tests", [], {}), ("selfcheck", [], {}), ("live", [ep], {"K_ENV": "secret"}),
                                 ("hoplon", [], {"HOPLON_SANDBOX_WORK": self.p("work")})):
            with self.subTest(mode=mode):
                if os.path.exists(self.log):
                    os.remove(self.log)
                r = self.run_sandbox(*extra, mode=mode, env=dict(env, FOO_ROOT=d))
                args, _ = self.ok(r)
                self.assertIn(f"{d}:{d}:ro", args)
                self.assertIn("FOO_ROOT", args)
                self.assertNotIn("secret", "\n".join(args))


class TestTightening(SandboxCase):
    def test_ro_under_kernel_and_session_trees_is_skipped(self):
        self.hook("a", ["ro /dev/shm", "ro /proc/self", "ro /sys/kernel"])
        r = self.run_sandbox()
        args, _ = self.ok(r)
        for d in ("/dev/shm", "/proc/self", "/sys/kernel"):
            self.assertNotIn(f"{d}:{d}:ro", args)
        self.assertIn("skipped ro /dev/shm (is under /dev", r.stderr)

    def test_hoplon_sandbox_ro_refuses_them_too(self):
        r = self.run_sandbox(env={"HOPLON_SANDBOX_RO": "/dev/shm"})
        self.refused(r, "is under /dev")

    def test_the_launchers_own_variables_are_not_passed(self):
        """`state`, `repo` and `pybin` are variables inside sandbox/run, not part of the environment."""
        self.hook("a", ["env state", "env repo", "path pybin"])
        r = self.run_sandbox(log_vars="state repo pybin")
        args, env = self.ok(r)
        for name in ("state", "repo", "pybin"):
            self.assertNotIn(name, args)
            self.assertEqual(env[name], "<unset>")

    def test_control_characters_in_a_request_are_refused(self):
        self.hook("a", body="#!/bin/sh\nprintf 'env MY\\033[2JVAR\\n'\n")
        r = self.run_sandbox(env={"MYVAR": "x"})
        self.refused(r, "unknown request")
        self.assertNotIn("\x1b", r.stderr)

    def test_entry_that_resolves_to_a_name_with_a_colon_is_dropped(self):
        mods = self.tree("mods/gcc/bin", "mods/a:b")
        os.symlink(self.p("mods", "a:b"), self.p("mods", "gcc", "link"))
        self.hook("a", [f"ro {self.p('mods')}", "path MYPATH"])
        r = self.run_sandbox(env={"MYPATH": f"{self.p('mods', 'gcc', 'link')}:{self.p('mods', 'gcc', 'bin')}"},
                             log_vars="MYPATH")
        _, env = self.ok(r)
        self.assertEqual(env["MYPATH"], self.p("mods", "gcc", "bin"))


if __name__ == "__main__":
    unittest.main()
