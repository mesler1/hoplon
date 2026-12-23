"""The launcher hands over to a newer Python when the python3 reading it is too old (SLES 15 and RHEL 8 have 3.6).

An old Python is played by the one running the tests with sys.version_info set back, since the hand-over reads
nothing else of it. Each run is a child process, so its exec and exit are real.

Run: python3 -m unittest tests.test_launcher_python
"""

import ast
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import tokenize
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
LAUNCHER = os.path.join(os.path.dirname(HERE), "hoplon")

# Reads the launcher as the old Python would: version 3.6, run as a script with these arguments.
AS_OLD = ("import sys; sys.version_info = (3, 6, 15, 'final', 0); p = sys.argv[1]; sys.argv = [p] + sys.argv[2:]; "
          "exec(compile(open(p).read(), p, 'exec'), {'__name__': '__main__', '__file__': p})")


class TestHandOver(unittest.TestCase):

    def setUp(self):
        self.bin = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.bin)

    def add(self, name, target=None, script=None):
        """A python on the bin directory: a link to a real one, or a script that plays one."""
        path = os.path.join(self.bin, name)
        if target:
            os.symlink(target, path)
        else:
            with open(path, "w") as f:
                f.write("#!/bin/sh\n" + script)
            os.chmod(path, stat.S_IRWXU)
        return path

    def run_old(self, *args, **env):
        env = dict({k: v for k, v in os.environ.items() if k != "HOPLON_PYTHON"}, PATH=self.bin, **env)
        return subprocess.run([sys.executable, "-c", AS_OLD, LAUNCHER, *args], env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)

    def test_an_old_python_hands_over_to_a_newer_one(self):
        self.add("python3.12", target=sys.executable)
        r = self.run_old("--version")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^hoplon \d+\.\d+\.\d+")

    def test_the_newest_is_taken_and_one_too_old_is_passed_over(self):
        self.add("python3.15", script="exit 1\n")            # says it is older than 3.10, whatever its name
        self.add("python3.13", target=sys.executable)
        self.add("python3.11", script="echo wrong; exit 3\n")
        r = self.run_old("--version")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("wrong", r.stdout)

    def test_hoplon_python_is_used_when_set(self):
        self.add("python3.13", script="echo wrong\n")
        mine = self.add("mypython", target=sys.executable)
        r = self.run_old("--version", HOPLON_PYTHON=mine)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^hoplon ")

    def test_none_says_what_to_install(self):
        self.add("python3.11", script="exit 1\n")
        r = self.run_old("--version")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Python 3.10 or newer is required", r.stderr)
        self.assertIn("3.6", r.stderr)
        self.assertIn("HOPLON_PYTHON", r.stderr)
        self.assertEqual(r.stdout, "")

    def test_hoplon_python_too_old_is_refused_too(self):
        self.add("python3.13", target=sys.executable)
        old = self.add("oldpython", script="exit 1\n")
        r = self.run_old("--version", HOPLON_PYTHON=old)
        self.assertEqual(r.returncode, 1)
        self.assertIn("HOPLON_PYTHON", r.stderr)

    def test_one_another_user_could_have_put_there_is_passed_over(self):
        self.add("python3.13", script='exec %s "$@"\n' % sys.executable)    # a file here (a link to a real
        # python elsewhere is checked, and run, where it leads)
        os.chmod(self.bin, 0o777)            # anyone can write here (and no sticky bit)
        self.addCleanup(os.chmod, self.bin, 0o700)
        r = self.run_old("--version")
        self.assertEqual(r.returncode, 1)
        self.assertIn("passed over %s" % os.path.join(self.bin, "python3.13"), r.stderr)
        self.assertIn("others can write to %s" % os.path.realpath(self.bin), r.stderr)

    def test_a_writable_python_is_passed_over_and_a_sticky_directory_is_fine(self):
        bad = self.add("python3.14", script="echo wrong\n")
        os.chmod(bad, 0o777)
        self.add("python3.12", target=sys.executable)
        os.chmod(self.bin, 0o1777)           # like /tmp: others can't replace what is yours in it
        self.addCleanup(os.chmod, self.bin, 0o700)
        r = self.run_old("--version")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("wrong", r.stdout)

    def test_a_relative_path_entry_is_passed_over(self):
        self.add("python3.12", target=sys.executable)
        env = dict({k: v for k, v in os.environ.items() if k != "HOPLON_PYTHON"}, PATH=".")
        r = subprocess.run([sys.executable, "-c", AS_OLD, LAUNCHER, "--version"], env=env, cwd=self.bin,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Python 3.10 or newer is required", r.stderr)

    def test_hoplon_python_must_be_an_absolute_path(self):
        self.add("mypython", target=sys.executable)
        r = self.run_old("--version", HOPLON_PYTHON="mypython")
        self.assertEqual(r.returncode, 1)
        self.assertIn("HOPLON_PYTHON must be an absolute path", r.stderr)

    def test_the_arguments_and_standard_input_reach_the_new_python(self):
        self.add("python3.12", target=sys.executable)
        r = self.run_old("--bundle")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("# hoplon, as one script"))
        self.assertRegex(r.stderr.strip(), r"^sha256:[0-9a-f]{64}$")


class TestOldSyntax(unittest.TestCase):
    """The launcher has to be read by an old Python before it can hand over, so it uses nothing newer than 3.6 can
    parse: no f-strings (3.6 has them, 3.4 and 3.5 don't), and the grammar of 3.7, the oldest ast can check."""

    def setUp(self):
        with open(LAUNCHER, encoding="utf-8") as f:
            self.text = f.read()

    def test_no_f_strings(self):
        for tok in tokenize.generate_tokens(io.StringIO(self.text).readline):
            name = tokenize.tok_name[tok.type]
            self.assertNotEqual(name, "FSTRING_START", tok)
            if tok.type == tokenize.STRING:
                self.assertNotIn("f", tok.string.split("'")[0].split('"')[0].lower(), tok)

    def test_an_older_grammar_parses_it(self):
        ast.parse(self.text, feature_version=(3, 7))


class TestOldestPython(unittest.TestCase):
    """hoplon and hoplon-tui run on Python 3.10 and newer, but the tests run on whatever is newest: every part is
    compiled here by each python3.10 and python3.11 on PATH, which ast.parse's feature_version doesn't catch
    (a nested f-string with the same quotes, which only 3.12 parses)."""

    def test_every_part_compiles_on_310_and_311(self):
        root = os.path.dirname(HERE)
        files = [os.path.join(d, f) for sub in ("hoplon_core", "tui", os.path.join("tui", "features"))
                 for d in [os.path.join(root, sub)] for f in sorted(os.listdir(d)) if f.endswith(".py")]
        found = [p for p in (shutil.which("python3.10"), shutil.which("python3.11")) if p]
        if not found:
            self.skipTest("no python3.10 or python3.11 on PATH")
        for py in found:
            with self.subTest(python=py):
                r = subprocess.run([py, "-c", "import sys\nfor f in sys.argv[1:]:\n    compile(open(f, encoding='utf-8')"
                                    ".read(), f, 'exec')", *files], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, timeout=120)
                self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
