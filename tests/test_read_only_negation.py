"""A '!' line in a project's .hoplon/read-only exempts only that file's own patterns: it never cancels a rule from the
profile's read_only list, nor what you marked read-only for the project or the session. Write, edit and delete all
refuse through Gate.refuse_read_only, and the files pane's mark comes from the same rules.

Run: python3 -m unittest discover -s tests -p test_read_only_negation.py
"""

import os
import shutil
import sys
import tempfile
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)
import test_hoplon as T  # noqa: E402

G = T.G


class Probe(G.Gate):
    def __init__(self, root, project_file, profile=(), work=False, project_marks=(), session_marks=()):
        os.makedirs(os.path.join(root, ".hoplon"), exist_ok=True)
        with open(os.path.join(root, ".hoplon", "read-only"), "w") as f:
            f.write(project_file)
        self.wd = G.Workdir(root)
        self.profile = types.SimpleNamespace(read_only=list(profile))
        self.cfg = types.SimpleNamespace(not_secret=lambda: {})
        self.secrets = lambda: []
        self.project_marks, self.session_marks = list(project_marks), list(session_marks)
        self.work = types.SimpleNamespace(scratch=None, listed=G.WriteList([("w", "", True)]), home=self.wd) \
            if work else None


class TestProjectNegation(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hoplon-negation-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def refused(self, probe, path):
        try:
            G.Gate.refuse_read_only(probe, path)      # what a write, an edit and a delete each call first
        except ValueError as err:
            return str(err)
        return None

    def test_a_project_exemption_leaves_a_profile_rule_standing(self):
        for lines in ("!*\n", "!secret.txt\n", "secret.txt\n!secret.txt\n", "!*\n!secret.txt\n"):
            for work in (False, True):
                with self.subTest(lines=lines, work=work):
                    probe = Probe(self.root, lines, profile=["secret.txt"], work=work)
                    why = self.refused(probe, "secret.txt")
                    self.assertIn("your profile: secret.txt", why)          # the list that protects it is named
                    self.assertEqual(probe.path_mark(["secret.txt"], G.Gate.read_only_rules(probe)), "r")
                    self.assertEqual(G.Gate.read_only_among(probe, ["secret.txt"]), ["secret.txt"])

    def test_it_leaves_the_project_and_session_marks_standing(self):
        probe = Probe(self.root, "!*\n", project_marks=[("kept.txt", False, "r")],
                      session_marks=[("sess.txt", False)], work=True)
        rules = G.Gate.read_only_rules(probe)
        self.assertIn("this project: kept.txt", self.refused(probe, "kept.txt"))
        self.assertIn("this session: sess.txt", self.refused(probe, "sess.txt"))
        self.assertEqual([probe.path_mark([p], rules) for p in ("kept.txt", "sess.txt")], ["r", "r"])

    def test_a_project_exemption_still_exempts_the_projects_own_earlier_pattern(self):
        probe = Probe(self.root, "*.h5\n!small.h5\n", profile=["data/"])
        self.assertIn(".hoplon/read-only: *.h5", self.refused(probe, "big.h5"))
        self.assertIsNone(self.refused(probe, "small.h5"))
        self.assertIn("your profile: data/", self.refused(probe, "data/x.h5"))     # the profile still holds it
        self.assertIsNone(self.refused(Probe(self.root, "!*\n"), "small.h5"))

    def test_the_profiles_own_exemption_still_works(self):
        probe = Probe(self.root, "", profile=["*.h5", "!small.h5"])
        self.assertIn("your profile: *.h5", self.refused(probe, "big.h5"))
        self.assertIsNone(self.refused(probe, "small.h5"))

    def test_a_file_both_list_protect_names_the_profile_and_one_list_exempting_it_leaves_the_other(self):
        probe = Probe(self.root, "secret.txt\n", profile=["secret.txt"])
        self.assertIn("your profile", self.refused(probe, "secret.txt"))
        probe = Probe(self.root, "secret.txt\n", profile=["!secret.txt"])           # nothing the profile protects
        self.assertIn(".hoplon/read-only: secret.txt", self.refused(probe, "secret.txt"))


if __name__ == "__main__":
    unittest.main()
