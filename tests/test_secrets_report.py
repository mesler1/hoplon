"""Tests for :secrets (secret_report): the files a sandboxed run would show empty, and why; hoplon --secrets; and the
notice before the first run. Run: python3 -m unittest tests.test_secrets_report"""

import json
import os
import subprocess
import sys
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fakeapi import FakeAPI  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402

KEY = "Zx9Q7mK2pL8vN4tR6wY1"


class Project(Tmp):
    def setUp(self):
        super().setUp()
        self.root = self.path("proj")
        files = {"fixtures/creds.txt": "user = me\nAPI_KEY=\"sk-live-abcdef1234567890abcdef\"\n",
                 "fixtures/db.yml": "password: hunter22hunter\n",
                 "notes.txt": f"the key is {KEY}\n",
                 ".env": "X=1\n", ".ssh/id": "hi\n", "ok.py": "print(1)\n",
                 ".git/config": "[remote]\n\turl = https://me:ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/x\n",
                 "old.txt": "password = fixture1234\n"}
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            with open(os.path.join(self.root, rel), "w") as f:
                f.write(text)
        self.excused = {G.text_digest(files["old.txt"]): {"path": "old.txt"}}


class TestReport(Project):
    def test_each_hidden_file_says_why_and_the_lines_but_never_the_text(self):
        rows = G.secret_report(self.root, [KEY], lambda: self.excused)
        why = {r["path"]: r["why"] for r in rows}
        self.assertEqual(why, {"fixtures/creds.txt": "content", "fixtures/db.yml": "content",
                               "notes.txt": "endpoint_key", ".git": "git", ".env": "name",
                               ".ssh": "name", "old.txt": "excused"})
        self.assertEqual([r["path"] for r in rows][:2], ["fixtures/creds.txt", "fixtures/db.yml"])   # what you can mark, first
        creds = rows[0]
        self.assertEqual(creds["lines"], [2])
        self.assertEqual(creds["counts"], {"api key": 1, "secret assignment": 1})
        self.assertEqual(creds["sha256"], G.text_digest(open(os.path.join(self.root, "fixtures/creds.txt")).read()))
        self.assertTrue(next(r for r in rows if r["path"] == ".ssh")["dir"])
        dumped = json.dumps(rows)
        for secret in ("sk-live", "hunter22", KEY, "ghp_", "fixture1234"):
            self.assertNotIn(secret, dumped)

    def test_it_is_the_sandbox_s_own_list(self):
        box = G.Sandbox({"engine": "auto", "image": "", "network": False}, self.root, lambda *a, **k: None)
        box.excused = lambda: self.excused
        files, dirs = box.masks([KEY])
        rows = G.secret_report(self.root, [KEY], lambda: self.excused)
        self.assertEqual(sorted(files + dirs), sorted(r["path"] for r in rows if r["why"] != "excused"))

    def test_a_second_scan_of_the_same_texts_checks_none_of_them_again(self):
        G.LOOKS_SECRET.clear()
        with mock.patch.object(G, "looks_secret", wraps=G.looks_secret) as looks:
            G.Sandbox({"engine": "auto", "image": "", "network": False}, self.root, None).masks([KEY])
            first = looks.call_count
            other = G.Sandbox({"engine": "auto", "image": "", "network": False}, self.root, None)
            other.masks([KEY])
            self.assertEqual(looks.call_count, first)              # a new scanner, the same texts: none again
            self.assertGreater(first, 0)


class TestKept(Project):
    """secret-scan.json: what scans found, kept between runs of hoplon, for this version only."""

    def setUp(self):
        super().setUp()
        self.file = self.path("secret-scan.json")
        self.addCleanup(G.set_looks_file, None)
        self.addCleanup(G.LOOKS_SECRET.clear)

    def scan(self):
        """A scan as a fresh hoplon would do it: nothing in memory, the file read again. Returns looks_secret's calls."""
        G.LOOKS_SECRET.clear()
        G.set_looks_file(self.file)
        with mock.patch.object(G, "looks_secret", wraps=G.looks_secret) as looks:
            G.Sandbox({"engine": "auto", "image": "", "network": False}, self.root, None).masks([KEY])
        return looks.call_count

    def test_a_new_hoplon_checks_only_the_texts_no_earlier_one_did(self):
        first = self.scan()
        self.assertGreater(first, 0)
        self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o600)
        self.assertEqual(self.scan(), 0)
        with open(os.path.join(self.root, "fixtures/db.yml"), "a") as f:
            f.write("more\n")
        self.assertEqual(self.scan(), 1)                       # only the changed text
        with open(self.file) as f:
            kept = json.load(f)
        self.assertEqual(kept["version"], G.VERSION)
        self.assertNotIn("hunter22", json.dumps(kept))          # hashes and answers, no text

    def test_another_version_s_or_a_damaged_file_is_as_good_as_none(self):
        first = self.scan()
        with open(self.file) as f:
            kept = json.load(f)
        for damaged in (dict(kept, version="0.0.1"), "not json {", {"version": G.VERSION, "looks": []},
                        {"version": G.VERSION, "looks": {k: "yes" for k in kept["looks"]}},
                        {"version": G.VERSION, "looks": {"../x:1": False, "abc:2": False}}):
            with self.subTest(damaged=str(damaged)[:40]):
                with open(self.file, "w") as f:
                    f.write(damaged if isinstance(damaged, str) else json.dumps(damaged))
                os.chmod(self.file, 0o600)
                self.assertEqual(self.scan(), first)

    def test_a_file_others_could_write_is_not_believed(self):
        self.scan()
        os.chmod(self.file, 0o666)
        self.assertGreater(self.scan(), 0)


class TestOffer(Project):
    def engine(self, notices):
        cfg = types.SimpleNamespace(home=self.path("home"), not_secret=lambda: self.excused)
        os.makedirs(cfg.home)
        e = types.SimpleNamespace(cfg=cfg, wd=G.Workdir(self.root), work=None, secrets=lambda: [KEY],
                                  ui=types.SimpleNamespace(notice=notices.append), audit=None)
        e.secret_report = lambda source=None: G.Gate.secret_report(e, source)
        return e

    def test_it_says_once_for_each_set_of_files_and_how_to_review_them(self):
        notices = []
        e = self.engine(notices)
        G.Gate.offer_secrets(e)
        self.assertEqual(len(notices), 1)
        self.assertIn("2 files look as if they hold secrets, so the sandbox will show them empty: fixtures/creds.txt, "
                      "fixtures/db.yml", notices[0])
        self.assertIn(":secrets (/secrets in hoplon-tui)", notices[0])
        G.Gate.offer_secrets(e)                                    # once a session
        e._secrets_offered = False
        G.Gate.offer_secrets(e)                                    # nor again for the same files, in a new one
        self.assertEqual(len(notices), 1)
        with open(os.path.join(self.root, "fixtures/db.yml"), "a") as f:
            f.write("token: abcdefgh12345678\n")
        e._secrets_offered = False
        G.Gate.offer_secrets(e)                                    # a changed file says it again
        self.assertEqual(len(notices), 2)

    def test_nothing_to_mark_says_nothing(self):
        for rel in ("fixtures/creds.txt", "fixtures/db.yml"):
            os.remove(os.path.join(self.root, rel))
        notices = []
        G.Gate.offer_secrets(self.engine(notices))
        self.assertEqual(notices, [])                              # .env and the like can't be marked anyway


class TestCommands(Project):
    def test_secrets_over_json_and_from_the_shell(self):
        with FakeAPI([]) as api:
            home, path = make_home(self.tmp, api.url, key_env="SECRETS_TEST_KEY")
            bless_path(home, path)
            g = Proc(home, self.root, ["-e", "test"], env={"SECRETS_TEST_KEY": KEY})
            g.send({"type": "secrets"})
            rows = g.until("secrets")["files"]
            g.close()
        self.assertEqual({r["path"]: r["why"] for r in rows}["notes.txt"], "endpoint_key")
        self.assertNotIn("hunter22", json.dumps(rows))
        with open(os.path.join(home, "audit.log")) as f:
            audit = [json.loads(x) for x in f]
        rec = [a for a in audit if a["event"] == "secrets_report"]
        self.assertEqual([(a["source"], a["hidden"], a["content"]) for a in rec], [("wrapper", 7, 3)])        # old.txt is marked in no home here
        env = dict(os.environ, XDG_CONFIG_HOME=os.path.dirname(home), SECRETS_TEST_KEY=KEY)
        run = lambda *a: subprocess.run([sys.executable, G.__file__, "-e", "test", *a], env=env, cwd=self.root,
                                        text=True, capture_output=True, timeout=60)
        r = run("--secrets")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Look as if they hold secrets (3)", r.stdout)
        self.assertIn('    2 | API_KEY="sk-live-abcdef1234567890abcdef"', r.stdout)     # your terminal: the real line
        self.assertIn("Hold the endpoint's key (1): always hidden\n  notes.txt", r.stdout)
        self.assertNotIn(KEY, r.stdout)
        r = run("--secrets", "--json")
        self.assertEqual(json.loads(r.stdout)["type"], "secrets")
        self.assertNotIn("sk-live", r.stdout)


if __name__ == "__main__":
    unittest.main()
