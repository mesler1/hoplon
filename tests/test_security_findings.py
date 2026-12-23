"""Security findings as tests, so a fix can't regress and an open finding can't be forgotten.

Each confirmed finding of an audit gets a test here that passes once it is fixed. While it is open, the test is
marked @open_finding (unittest's expectedFailure): the suite passes, and the finding is on record. A fix makes
the test pass, which unittest reports as an unexpected success, so the suite fails until the marker comes off
and AUDIT.md's row says `fixed`. TestFindingsTable holds AUDIT.md's "Findings from the 2026-12-04 audit" table
to these markers, both ways.

Run: python3 -m unittest tests.test_security_findings
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_hoplon import G  # noqa: E402

open_finding = unittest.expectedFailure      # an open finding: remove when it is fixed, and mark AUDIT.md's row


class TestH1GitHistory(unittest.TestCase):
    """H1 (#161): the sandbox hides a secret file but mounts the .git that holds its contents."""

    def setUp(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        with open(os.path.join(self.root, ".env"), "w") as f:
            f.write("DB_PASSWORD=correct-horse-battery-staple-9931\n")
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "one"]):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.root, check=True,
                           env=env, stdout=subprocess.DEVNULL)

    def test_h1_a_projects_git_directory_is_hidden_from_sandboxed_runs(self):
        box = G.Sandbox(G.parse_sandbox({}, "profile"), self.root, print)
        box.excused = dict
        files, dirs = box.masks(())
        self.assertIn(".env", files)                 # the file itself is hidden today
        self.assertIn(".git", dirs)                  # ... and its committed copy must be too


SECRET_FORMS = {
    "json_api_key": '{"api_key": "sk_live_abcdefghijkl1234"}',
    "json_password": '"password": "hunter2hunter2"',
    "db_pass": "DB_PASS=hunter2hunter2",
    "basic_auth": "Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==",
    "url_password_with_slash": "postgres://user:pa/ssw0rd99@db.example/x",
    "quoted_secret_with_spaces": 'client_secret = "abc def ghi jkl"',
}


class TestM1SecretForms(unittest.TestCase):
    """M1 (#162): common secret forms that looks_secret and redact miss. One test per form, so each flips alone."""

    def check(self, form):
        text = SECRET_FORMS[form]
        self.assertTrue(G.looks_secret(text), text)
        self.assertNotEqual(G.redact(text, [])[0], text)

    def test_m1_json_api_key(self):
        self.check("json_api_key")

    def test_m1_json_password(self):
        self.check("json_password")

    def test_m1_db_pass(self):
        self.check("db_pass")

    def test_m1_basic_auth(self):
        self.check("basic_auth")

    def test_m1_url_password_with_slash(self):
        self.check("url_password_with_slash")

    def test_m1_quoted_secret_with_spaces(self):
        self.check("quoted_secret_with_spaces")

    def test_the_forms_already_caught_stay_caught(self):
        for text in ("PASSWORD=hunter2hunter2", "password: hunter2hunter2",
                     "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
                     "postgres://user:passw0rd99@db.example/x", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"):
            self.assertTrue(G.looks_secret(text), text)


class TestM2SearchRegex(unittest.TestCase):
    """M2 (#163): patterns the search_files guard let through that backtrack exponentially. Only compiled here,
    never run; and the match itself runs in a child process stopped at the time limit."""

    def test_m2_exponential_patterns_are_refused(self):
        for pattern in ("(a|a)*$", "(a|aa)+$", "(a?){26}a{26}"):
            with self.subTest(pattern=pattern), self.assertRaises(ValueError):
                G._compile_search_regex(pattern)

    def test_the_patterns_already_refused_stay_refused(self):
        for pattern in ("(a*)*$", "(.*a){12}", "(a+)+b", "((ab)?c)+", "(?:x|y)*z"):
            with self.subTest(pattern=pattern), self.assertRaises(ValueError):
                G._compile_search_regex(pattern)

    def test_ordinary_patterns_still_compile(self):
        for pattern in (r"def\s+foo_\d+", "(?:foo|bar)baz", "(?P<n>ab)+", "colou?r",
                        "(?i)token", "[(|?]+x", "(ab){2}"):
            with self.subTest(pattern=pattern):
                G._compile_search_regex(pattern)

    def test_a_match_the_guard_lets_through_is_stopped_at_the_time_limit(self):
        """No guard is complete: \\w*\\w*\\w*\\w*\\w*x has no group, and is O(n^5) on a long line of a."""
        m = G.RegexMatcher(r"\w*\w*\w*\w*\w*x", False)
        self.addCleanup(m.close)
        start = time.monotonic()
        with self.assertRaises(G.RegexMatcher.TooSlow):
            m.find(["a" * 16000], False, time.monotonic() + 1)
        self.assertLess(time.monotonic() - start, 3)
        self.assertIsNotNone(m.proc.poll())          # the child was stopped

    def test_the_child_finds_what_re_finds(self):
        m = G.RegexMatcher("b+", True)
        self.addCleanup(m.close)
        deadline = time.monotonic() + 10
        self.assertEqual(m.find(["abc", "x", "aBBb", "\u00e9b"], False, deadline), [(0, 1), (2, 1), (3, 1)])
        self.assertEqual(m.find(["x", "b", "b"], True, deadline), [(1, 0)])


class TestL6RunUser(unittest.TestCase):
    """L6 (#164): a wrapper's run message can run a write tool; only hoplon-tui refuses it."""

    @open_finding
    def test_l6_the_gate_refuses_a_write_tool_asked_for_by_a_wrapper(self):
        tool = SimpleNamespace(name="w", as_user=None, auto=False, access="write", read_only=False,
                               check=lambda params: params)
        e = SimpleNamespace(tool_sets=[SimpleNamespace(name="s", tools={"w": tool})],
                            run_tool=mock.Mock(return_value="ran"))
        with self.assertRaises(G.HoplonError):
            G.Gate.run_user(e, "s", "w", {})
        e.run_tool.assert_not_called()


class TestL11CodingRefusal(unittest.TestCase):
    """L11 (#164): coding mode is refused in hoplon's config directory, but not in one that holds it."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        for d in (".config/hoplon", ".local/state/hoplon", ".ssh"):
            os.makedirs(os.path.join(self.home, d))
        env = {"HOME": self.home, "XDG_CONFIG_HOME": os.path.join(self.home, ".config"),
               "XDG_STATE_HOME": os.path.join(self.home, ".local", "state")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_places_already_refused_stay_refused(self):
        for d in ("", ".config/hoplon", ".ssh"):
            self.assertIsNotNone(G.coding_refusal(os.path.join(self.home, d)), d or "~")

    @open_finding
    def test_l11_a_directory_holding_hoplons_config_or_state_is_refused(self):
        for d in (".config", ".local/state"):
            with self.subTest(d=d):
                self.assertIsNotNone(G.coding_refusal(os.path.join(self.home, d)), d)


class TestL9KeyProxyGone(unittest.TestCase):
    def test_l9_there_is_no_key_proxy_to_reach(self):
        """L9 was about the key proxy of hoplon-tui's remote mode, which is gone with it: nothing listens for others."""
        self.assertFalse(os.path.exists(os.path.join(HERE, "..", "tui", "keyproxy.py")))
        with open(os.path.join(HERE, "..", "tui", "hoplon-tui"), encoding="utf-8") as f:
            launcher = f.read()
        self.assertNotIn("-O forward", launcher)
        self.assertNotIn("--remote", launcher)


class TestFindingsTable(unittest.TestCase):
    """AUDIT.md's table for the 2026-12-04 audit and the markers above agree: a row is `open` exactly when the
    tests it names are marked @open_finding, and every marked test is in the table."""

    SECTION = "## Findings from the 2026-12-04 audit"

    def rows(self):
        with open(os.path.join(HERE, "..", "AUDIT.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn(self.SECTION, text)
        body = text.split(self.SECTION, 1)[1].split("\n## ", 1)[0]
        out = []
        for line in body.splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) == 5 and re.fullmatch(r"[HML]\d+", cells[0]):
                tests = re.findall(r"`test_security_findings\.(\w+)\.(test_\w+)`", cells[4])
                out.append((cells[0], cells[2], tests))
        return out

    def test_open_rows_and_open_markers_agree(self):
        named = set()
        for finding, state, tests in self.rows():
            self.assertTrue(re.fullmatch(r"(open|fixed)(, untested)?", state), finding)
            self.assertEqual(state.endswith(", untested"), not tests, finding)
            for cls, meth in tests:
                named.add((cls, meth))
                marked = getattr(getattr(globals()[cls], meth), "__unittest_expecting_failure__", False)
                self.assertEqual(marked, state == "open", f"{finding}: {cls}.{meth} is "
                                 f"{'marked' if marked else 'not marked'} open, the table says {state}")
        for cls in (c for c in globals().values() if isinstance(c, type) and issubclass(c, unittest.TestCase)):
            for meth in dir(cls):
                if getattr(getattr(cls, meth), "__unittest_expecting_failure__", False):
                    self.assertIn((cls.__name__, meth), named, f"{cls.__name__}.{meth} is open but not in AUDIT.md")


if __name__ == "__main__":
    unittest.main()
