"""The docs say what the code does: docs/reference.md is what docs/gen.py makes of the code, and the hand-written docs
name every setting, key, message and feature the code has. Run: python3 -m unittest discover -s tests"""
import inspect
import json
import os
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DOCS = os.path.join(REPO, "docs")
sys.path.insert(0, DOCS)
import gen  # noqa: E402

G = gen.hoplon()


def doc(name):
    with open(os.path.join(DOCS, name), encoding="utf-8") as f:
        return f.read()


def section(text, start, end):
    """The part of text from the line start to the line end (or to the end)."""
    i = text.index(start)
    j = text.find(end, i + len(start)) if end else -1
    return text[i:j if j >= 0 else len(text)]


def first_cells(text):
    """The backticked names in the first cell of each table row: | `a`, `b` | ... |."""
    out = []
    for line in text.splitlines():
        m = re.match(r"\|([^|]*)\|", line)
        if m:
            out += re.findall(r"`([^`]+)`", m.group(1))
    return out


class TestReference(unittest.TestCase):
    def test_reference_is_what_the_code_says(self):
        with open(gen.REFERENCE, encoding="utf-8") as f:
            self.assertEqual(f.read(), gen.reference(), "docs/reference.md is out of date: run python3 docs/gen.py")

    def test_hidden_options_stay_out(self):
        text = gen.reference()
        for hidden in ("--sandbox-network", "--sandbox-root", "--sandbox-fixtures", "--check"):
            self.assertNotIn(hidden, text)


class TestReplHelp(unittest.TestCase):
    def test_help_names_every_command_the_repl_takes(self):
        src = inspect.getsource(G.Repl.command)
        taken = set(G.FRONT_COMMANDS) | set(re.findall(r'cmd == "([a-z_]+)"', src)) | {"quit"}
        shown = set(re.findall(r"(?m)(?:^|\s):([a-z_]+)", G.HELP))
        self.assertEqual(taken - shown, set(), "commands the REPL takes that :help leaves out")
        self.assertEqual(shown - taken, set(), "commands :help names that the REPL doesn't take")


class TestConfiguration(unittest.TestCase):
    def test_settings_table_has_every_setting_and_its_default(self):
        rows = {}
        for line in section(doc("configuration.md"), "| Setting |", "\n\n").splitlines()[2:]:
            cells = [c.strip() for c in line.strip("|").split("|")]
            rows[cells[0].strip("`")] = cells[1].strip("`")
        settings = {k: v for k, v in G.STARTER_CONFIG.items() if not k.startswith("_")}
        self.assertEqual(sorted(rows), sorted(settings))
        for k, v in settings.items():
            self.assertEqual(rows[k], json.dumps(v), k)

    def test_the_directories_hoplon_creates_are_named(self):
        with open(os.path.join(REPO, "hoplon_core", "config.py"), encoding="utf-8") as f:
            made = re.search(r"created \{self\.home\} \(([^)]*)\)", f.read()).group(1)
        said = section(doc("configuration.md"), "On first run", "\n\n")
        for name in made.split(", "):
            self.assertIn(f"`{name}`", said)

    def test_the_repository_layout_names_every_top_level_directory(self):
        listed = section(doc("configuration.md"), "## Files", "## Live test")
        for name in sorted(os.listdir(REPO)):
            path = os.path.join(REPO, name)
            if os.path.isdir(path) and not name.startswith((".", "__")):
                self.assertRegex(listed, rf"(?m)^{re.escape(name)}/", name)

    def test_starter_help_names_every_setting(self):
        for k in G.STARTER_CONFIG:
            if not k.startswith("_"):
                self.assertIn(k, G.STARTER_CONFIG["_help"])


class TestJsonProtocol(unittest.TestCase):
    def setUp(self):
        self.text = doc("json-protocol.md")
        self.src = inspect.getsource(G.run_json)

    def test_every_message_a_wrapper_may_send_is_in_the_table(self):
        handled = set(G.FRONT_COMMANDS) | set(re.findall(r't == "([a-z_]+)"', self.src))
        for group in re.findall(r"t in \(([^)]*)\)", self.src):
            handled |= set(re.findall(r'"([a-z_]+)"', group))
        handled -= {"halt"}      # hoplon's own: a stop that arrives as a turn ends becomes one; no wrapper sends it
        handled -= {"scratch", "init"}      # work_setup's modes, not messages
        table = set(first_cells(section(self.text, "**Messages a wrapper sends**", "**Events hoplon sends**")))
        table -= {"type"}
        self.assertEqual(handled - table, set(), "messages hoplon takes that the table leaves out")
        self.assertEqual(table - handled, set(), "messages the table names that hoplon doesn't take")

    def test_every_hello_feature_is_named(self):
        features = re.search(r'"features": \[([^\]]*)\]', self.src).group(1)
        for f in re.findall(r'"([a-z_]+)"', features):
            self.assertIn(f"`{f}`", self.text, f)


class TestKeys(unittest.TestCase):
    """Every key a file may have is named in the doc that describes that file."""

    def check(self, keys, name):
        text = doc(name)
        missing = sorted(k for k in keys if f"`{k}`" not in text and f'"{k}"' not in text)
        self.assertEqual(missing, [], f"{name} doesn't name these keys")

    def test_endpoint_keys(self):
        self.check(G.ENDPOINT_KEYS, "endpoints-and-profiles.md")

    def test_profile_keys(self):
        self.check(G.PROFILE_KEYS, "endpoints-and-profiles.md")

    def test_sandbox_keys(self):
        self.check(G.SANDBOX_KEYS, "sandbox.md")

    def test_work_keys(self):
        self.check(G.WORK_KEYS, "work-sessions.md")

    def test_tool_set_and_tool_keys(self):
        self.check(G.TOOL_SET_KEYS | G.TOOL_KEYS, "tools.md")

    def test_panel_keys(self):
        self.check(G.PANEL_KEYS, "panels.md")


if __name__ == "__main__":
    unittest.main()
