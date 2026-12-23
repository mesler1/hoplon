"""The test suite never reaches the real ~/.local/state/hoplon: every test file imports isolated_state first, which points
XDG_STATE_HOME at a private temporary folder, and the launchers that build their own environment set it too."""

import glob
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import isolated_state  # noqa: E402

REAL = os.path.join(os.path.expanduser("~"), ".local", "state")


class TestIsolatedState(unittest.TestCase):
    def test_the_state_folder_is_private(self):
        state = os.environ["XDG_STATE_HOME"]
        self.assertEqual(state, isolated_state.PATH)
        self.assertTrue(os.path.isdir(state))
        self.assertNotEqual(os.path.realpath(state), os.path.realpath(REAL))
        self.assertFalse(os.path.realpath(state).startswith(os.path.realpath(REAL) + os.sep))
        from test_hoplon import G
        for where in (G.state_home(), G.work_home(), G.scratch_home(), G.fixtures_home()):
            self.assertTrue(where.startswith(state), where)

    def test_every_test_file_imports_it(self):
        for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
            with open(path) as f:
                text = f.read()
            self.assertRegex(text, r"(?m)^import isolated_state\b", f"{os.path.basename(path)} must import isolated_state")

    def test_launchers_that_build_an_environment_set_the_state_folder(self):
        """A launcher that starts from an empty dict, or sets XDG_CONFIG_HOME in a command line, would not inherit it."""
        for name in ("test_tui.py",):
            with open(os.path.join(HERE, name)) as f:
                text = f.read()
            for m in re.finditer(r"XDG_CONFIG_HOME=\{?os\.path\.dirname\(home\)\}?", text):
                near = text[m.start() - 200:m.end() + 300]
                self.assertIn("XDG_STATE_HOME", near, f"{name}: a launcher sets XDG_CONFIG_HOME but not XDG_STATE_HOME")

    def test_a_child_process_inherits_it(self):
        import subprocess
        out = subprocess.run([sys.executable, "-c", "import os; print(os.environ['XDG_STATE_HOME'])"],
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, isolated_state.PATH)


if __name__ == "__main__":
    unittest.main()
