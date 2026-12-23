# tests/test_ensure_dir.py: every folder hoplon creates is 0700, the parents it makes too, whatever the umask.

import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)
from test_hoplon import G  # noqa: E402


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class TestEnsureDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hoplon-test-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)

    def test_missing_parents_are_0700_too_under_a_022_umask(self):
        leaf = G.ensure_dir(os.path.join(self.tmp, ".local", "state", "hoplon"))
        for d in (".local", os.path.join(".local", "state"), os.path.join(".local", "state", "hoplon")):
            self.assertEqual(mode(os.path.join(self.tmp, d)), 0o700, d)
        self.assertEqual(leaf, os.path.join(self.tmp, ".local", "state", "hoplon"))

    def test_folders_that_exist_are_left_as_they_are(self):
        os.makedirs(os.path.join(self.tmp, "a", "b"))
        os.chmod(os.path.join(self.tmp, "a"), 0o755)
        os.chmod(os.path.join(self.tmp, "a", "b"), 0o750)
        G.ensure_dir(os.path.join(self.tmp, "a", "b", "c"))
        self.assertEqual([mode(os.path.join(self.tmp, *p)) for p in (("a",), ("a", "b"), ("a", "b", "c"))],
                         [0o755, 0o750, 0o700])
        G.ensure_dir(os.path.join(self.tmp, "a", "b", "c"))                     # again: no error, no change
        self.assertEqual(mode(os.path.join(self.tmp, "a", "b")), 0o750)

    def test_a_file_in_the_way_is_an_error(self):
        path = os.path.join(self.tmp, "f")
        open(path, "w").close()
        with self.assertRaises(OSError):
            G.ensure_dir(path)
        with self.assertRaises(OSError):
            G.ensure_dir(os.path.join(path, "sub"))

    def test_write_private_makes_its_parents_private(self):
        G.write_private(os.path.join(self.tmp, "x", "y", "f.json"), "{}")
        self.assertEqual([mode(os.path.join(self.tmp, "x")), mode(os.path.join(self.tmp, "x", "y"))], [0o700, 0o700])
        self.assertEqual(mode(os.path.join(self.tmp, "x", "y", "f.json")), 0o600)


if __name__ == "__main__":
    unittest.main()
