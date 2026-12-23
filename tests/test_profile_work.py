"""A profile's "work" lists (issue 9, part 4): writable, leave_out and data paths that fill the start list of a work
session in a temporary tree. They are checked like the agents block (each bad value names its key); the start list is
filled in this order, the first rule for a path winning: what you kept for the project, the profile, hoplon's own
suggestions; secret-looking files are always left out; a path the project lacks is skipped; with no such lists the
start list is what hoplon makes without them (the whole folder writable, `w ./`); and the permissions screen names the profile as the source. The profile only fills the list
you review: nothing starts without you. Tests use temporary directories, never the real ~/.config/hoplon.

Run: python3 -m unittest tests.test_profile_work
"""

import os
import shutil
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fakeapi import FakeAPI  # noqa: E402
import test_permissions_save as TPS  # noqa: E402
import test_work  # noqa: E402
import test_work_setup  # noqa: E402
from test_hoplon import G  # noqa: E402
from test_work_setup import FakePodman  # noqa: E402

P = "p.json"
SECRET = test_work_setup.SECRET


def lines(text):
    return [ln.split("#")[0].split() for ln in text.splitlines()]


class TestValidation(unittest.TestCase):
    def test_the_example_from_the_issue_is_accepted_and_stored(self):
        w = G.parse_work({"start": "temporary", "writable": ["./"], "data": ["data/"], "leave_out": [".venv/"]}, P)
        self.assertEqual((w["start"], w["writable"], w["data"], w["leave_out"]),
                         ("temporary", ["./"], ["data/"], [".venv/"]))

    def test_a_profile_without_them_has_empty_lists_and_the_one_start(self):
        w = G.parse_work({}, P)
        # no writable at all is None (hoplon's default, the whole folder), unlike [] (nothing writable by default)
        self.assertEqual((w["start"], w["writable"], w["data"], w["leave_out"]), ("temporary", None, [], []))
        self.assertEqual(G.parse_work({"writable": []}, P)["writable"], [])

    def test_paths_are_normalised_and_repeats_dropped(self):
        w = G.parse_work({"writable": ["src", "./src/", "src", "a/./b.py", ".", "./"]}, P)
        self.assertEqual(w["writable"], ["src", "src/", "a/b.py", "./"])

    def test_each_bad_value_is_refused_naming_its_key(self):
        bad = {"start": ["git", "", None, 5],
               "writable": ["src", "/etc", "~/x", "../up", "a/../../b", "a\nb", "", 5, None, [], {"a": 1}],
               "leave_out": ["/abs", "..", "x/../..", "./", ".", 7],
               "data": ["/abs", "../x", "./", 3, ""]}
        for key, values in bad.items():
            for v in values:
                value = [v] if key != "start" else v
                if key == "writable" and v == "src":
                    value = "src"                       # not a list
                if key == "writable" and v in ("/etc", "~/x", "../up", "a/../../b", "a\nb", "", 5, None, [], {"a": 1}):
                    value = ["ok/", v]
                with self.subTest(key=key, value=value):
                    with self.assertRaises(G.HoplonError) as cm:
                        G.parse_work({key: value}, P)
                    self.assertIn(f"'{key}'", str(cm.exception))
                    self.assertIn(P, str(cm.exception))

    def test_whole_project_is_for_writable_only(self):
        G.parse_work({"writable": ["./"]}, P)
        for key in ("leave_out", "data"):
            with self.assertRaises(G.HoplonError) as cm:
                G.parse_work({key: ["./"]}, P)
            self.assertIn(f"'{key}'", str(cm.exception))

    def test_too_many_paths_and_an_unknown_key(self):
        with self.assertRaises(G.HoplonError) as cm:
            G.parse_work({"leave_out": [f"d{i}/" for i in range(G.WORK_PATHS_MAX + 1)]}, P)
        self.assertIn("'leave_out'", str(cm.exception))
        with self.assertRaises(G.HoplonError) as cm:
            G.parse_work({"writeable": ["x"]}, P)
        self.assertIn("writeable", str(cm.exception))

    def test_a_profile_carries_them(self):
        p = G.Profile({"name": "w", "sandbox": {}, "work": {"writable": ["src/"], "data": ["data/"]}}, P)
        self.assertEqual((p.work["writable"], p.work["data"]), (["src/"], ["data/"]))
        text, _ = p.summary()
        self.assertIn("work:     fills the start list of a work session with writable src/", text)
        self.assertIn("data data/: does nothing in this release (kept for a later one)", text)


    def test_the_summary_says_what_an_empty_writable_means(self):
        p = G.Profile({"name": "w", "sandbox": {}, "work": {"writable": []}}, P)
        text, _ = p.summary()
        self.assertIn("nothing writable by default in a temporary tree", text)
        text, _ = G.Profile({"name": "w", "sandbox": {}, "work": {"test": "true"}}, P).summary()
        self.assertNotIn("writable", text)


class FolderBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hoplon-pw-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel, text in {"src/a.py": "print(1)\n", "README": "hi\n", ".env": SECRET, "data/in.csv": "x\n",
                          ".venv/pyvenv.cfg": "", ".venv/lib/x.py": "", "node_modules/m/i.js": "",
                          "keys/notes.txt": SECRET, "docs/d.md": "d\n"}.items():
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            with open(os.path.join(self.root, rel), "w") as f:
                f.write(text)

    def folder(self, kept=(), **work):
        return G.Folder(self.root, test_work_setup.Box(), writable=kept,
                        profile=G.parse_work(work, P) if work else None)

    def mark(self, folder, rel, mode="scratch"):
        return folder.mark(rel, folder.parse(folder.text(mode), mode))


class TestTheStartList(FolderBase):
    def test_no_work_in_the_profile_is_todays_list_byte_for_byte(self):
        today = G.Folder(self.root, test_work_setup.Box()).text("scratch")
        self.assertEqual(self.folder().text("scratch"), today)
        self.assertEqual(self.folder(**{}).text("scratch"), today)
        self.assertEqual(G.Folder(self.root, test_work_setup.Box(), profile=G.parse_work({}, P)).text("scratch"), today)
        kept = [("src", True)]
        self.assertEqual(G.Folder(self.root, test_work_setup.Box(), writable=kept, profile=None).text("scratch"),
                         G.Folder(self.root, test_work_setup.Box(), writable=kept).text("scratch"))
        self.assertEqual(self.folder(writable=["src/"]).text("init"), G.Folder(self.root, test_work_setup.Box()).text("init"))

    def test_the_profile_fills_the_list_and_says_so(self):
        text = self.folder(writable=["src/", "README"], leave_out=["docs/"]).text("scratch")
        self.assertIn("w  src/  # your profile", text)
        self.assertIn("w  README  # your profile", text)
        self.assertIn("-  docs/  # your profile", text)
        f = self.folder(writable=["src/", "README"], leave_out=["docs/"])
        self.assertEqual([self.mark(f, x) for x in ("src/a.py", "README", "docs/d.md", "data/in.csv")],
                         ["w", "w", "-", "r"])

    def test_the_whole_folder_writable_still_leaves_out_what_hoplon_suggests(self):
        f = self.folder(writable=["./"])
        self.assertEqual(lines(f.text("scratch"))[0], ["w", "./"])
        self.assertEqual([self.mark(f, x) for x in ("src/a.py", "data/in.csv", ".venv/lib/x.py",
                                                      "node_modules/m/i.js")], ["w", "w", "-", "-"])

    def test_profile_over_default(self):
        f = self.folder(leave_out=["src/"])
        self.assertEqual(self.mark(f, "src/a.py"), "-")
        # hoplon suggests leaving out node_modules/: the profile making it writable beats that
        base = G.Folder(self.root, test_work_setup.Box())
        self.assertEqual(self.mark(base, "node_modules/m/i.js"), "-")
        f = self.folder(writable=["node_modules/"])
        self.assertEqual(self.mark(f, "node_modules/m/i.js"), "w")
        self.assertEqual(f.text("scratch").count("node_modules/"), 1)   # one row for one path
        # a hidden folder keeps its own rules, as when you allow one: the profile can't make it writable
        self.assertEqual(self.mark(self.folder(writable=[".venv/"]), ".venv/lib/x.py"), "-")

    def test_project_over_profile(self):
        f = self.folder(writable=["src/"], leave_out=["docs/"])
        kept = G.Folder(self.root, test_work_setup.Box(), writable=[("docs", True)], profile=f.profile)
        self.assertEqual(self.mark(kept, "docs/d.md"), "w")             # you kept docs/ writable for this project
        self.assertIn("w  docs/  # you kept it writable for this project", kept.text("scratch"))
        self.assertNotIn("-  docs/", kept.text("scratch"))
        self.assertEqual(self.mark(kept, "src/a.py"), "w")

    def test_the_list_you_review_is_over_both(self):
        f = self.folder(writable=["src/"], leave_out=["docs/"])
        edited = f.text("scratch") + "r  src/\nw  docs/\n"
        rules = f.parse(edited, "scratch")
        self.assertEqual((f.mark("src/a.py", rules), f.mark("docs/d.md", rules)), ("w", "-"))    # first rule wins...
        edited = f.text("scratch").replace("w  src/  # your profile", "r  src/").replace("-  docs/  # your profile",
                                                                                         "w  docs/")
        rules = f.parse(edited, "scratch")
        self.assertEqual((f.mark("src/a.py", rules), f.mark("docs/d.md", rules)), ("r", "w"))    # ...so you edit the line

    def test_secret_files_are_left_out_whatever_the_profile_says(self):
        f = self.folder(writable=["./", ".env", "keys/", "keys/notes.txt", ".venv/pyvenv.cfg"], leave_out=[".env"])
        text = f.text("scratch")
        self.assertNotIn("w  .env", text)
        self.assertNotIn("w  .venv/pyvenv.cfg", text)             # held to its own rules, as for a path you allow
        self.assertNotIn("-  .env", text)
        self.assertIn("!  .env", text)
        rules = f.parse(text, "scratch")
        for rel in (".env", "keys/notes.txt"):
            self.assertEqual(f.mark(rel, rules), "!")
        files, _ = f.chosen(rules)
        self.assertNotIn(".env", files)
        self.assertNotIn("keys/notes.txt", files)
        # a named .git folder is the same
        os.makedirs(os.path.join(self.root, ".git"))
        open(os.path.join(self.root, ".git", "config"), "w").write("x\n")
        f = self.folder(writable=[".git/", ".git/config"])
        self.assertNotIn("w  .git", f.text("scratch"))

    def test_a_listed_path_the_project_does_not_have_is_skipped(self):
        f = self.folder(writable=["nothing/", "gone.py", "src/"], leave_out=["missing/"], data=["nodata/"])
        text = f.text("scratch")
        for name in ("nothing", "gone.py", "missing", "nodata"):
            self.assertNotIn(name, text)
        self.assertIn("w  src/", text)
        f.parse(text, "scratch")                                         # and the list is one hoplon can use

    def test_data_has_no_effect_on_the_list(self):
        self.assertEqual(self.folder(data=["data/"]).text("scratch"), G.Folder(self.root, test_work_setup.Box()).text("scratch"))

    def test_git_here_is_untouched(self):
        self.assertEqual(self.folder(writable=["src/"], leave_out=["docs/"]).text("init"),
                         G.Folder(self.root, test_work_setup.Box()).text("init"))


class TestTheScreen(TPS.Base):
    def test_profile_rules_are_shown_with_their_source_and_data_says_it_does_nothing_yet(self):
        self.probe.profile.work = G.parse_work({"writable": ["src/"], "leave_out": [".venv/"], "data": ["data/"]}, P)
        info = G.Gate.permissions_info(self.probe)
        self.assertEqual([(x["path"], x["mark"], x["source"]) for x in info["profile"]],
                         [("src/", "w", "your profile"), (".venv/", "-", "your profile"), ("data/", "d", "your profile")])
        self.assertTrue(all("effect" in x for x in info["profile"] if x["mark"] == "d"))
        self.assertFalse(any("effect" in x for x in info["profile"] if x["mark"] != "d"))
        self.assertEqual(info["files"][0]["data"], [])                   # nothing reads data yet: it is not enforced
        lines_ = "\n".join(G.permissions_lines(info))
        self.assertIn("src/ writable (your profile)", lines_)
        said = "does nothing in this release (kept for a later one)"      # the one wording, on every screen
        self.assertIn("data/ data (your profile), " + said, lines_)
        self.assertIn("data: " + said, lines_)

    def test_no_work_in_the_profile_shows_nothing_new(self):
        self.assertEqual(G.Gate.permissions_info(self.probe)["profile"], [])

    def test_a_path_on_a_read_only_list_is_not_offered_as_writable(self):
        self.probe.profile.work = G.parse_work({"writable": ["src/", "frozen/", ".github/", "a.py"]}, P)
        self.assertEqual(G.Gate.profile_work(self.probe, usable=True)["writable"], ["src/", "a.py"])   # frozen/ is read-only
        self.assertEqual(G.Gate.profile_work(self.probe)["writable"], ["src/", "frozen/", ".github/", "a.py"])

    def test_a_writable_path_in_a_work_copy_says_your_profile_unless_you_kept_it(self):
        import types
        scratch = types.SimpleNamespace(writable_paths=lambda: ["src/", "docs/", "a.py", "other/"])
        self.probe.work = types.SimpleNamespace(scratch=scratch, listed=None, home=self.probe.wd,
                                                tree=types.SimpleNamespace(branch="b"),
                                                setup={"writable": ["src", "docs", "a.py"]})
        self.probe.profile.work = G.parse_work({"writable": ["src/", "docs/"]}, P)
        self.probe.project_marks.append(("docs", True, "w"))
        info = G.Gate.permissions_info(self.probe)
        self.assertEqual({x["path"]: x["source"] for x in info["files"][1]["writable_from"]},
                         {"src/": "your profile", "docs/": "this project", "a.py": "the list the session started with",
                          "other/": "this session"})


class TestAWorkSessionStartsFromIt(FakePodman):
    start, audit, approve = test_work.WorkTest.start, test_work.WorkTest.audit, test_work.WorkTest.approve

    def setUp(self):
        super().setUp()
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def offer(self, work):
        self.project({"a.txt": "hi\n", "src/b.txt": "old\n", ".env": SECRET, "data/in.csv": "x\n"})
        with FakeAPI([]) as api:
            g = self.start(api, work)
            g.until("hello")
            g.send({"type": "work", "task": "fix b"})
            err = g.until("error")
            g.close()
        self.assertEqual(err["code"], "work_setup")
        return err["setup"]["scratch"]

    def test_the_offered_list_is_the_profiles_and_the_secret_file_stays_out(self):
        sc = self.offer({"writable": ["src/", ".env", "missing/"], "leave_out": ["data/"], "data": ["data/"]})
        self.assertEqual(sc["writable"], ["src"])
        self.assertIn("w  src/  # your profile", sc["list"])
        self.assertIn("!  .env", sc["list"])
        self.assertNotIn("w  .env", sc["list"])
        self.assertNotIn("missing", sc["list"])

    def test_a_profile_with_no_such_lists_offers_what_it_always_did(self):
        plain = self.offer({"test": "true"})
        self.assertEqual(plain["writable"], [""])                       # hoplon's default: w ./
        self.assertEqual(plain["list"].splitlines()[0], "w  ./")
        self.assertEqual(plain["list"], self.offer(None)["list"])
        none = self.offer({"writable": []})                             # asked for nothing writable: r ./, as before
        self.assertEqual((none["writable"], none["list"].splitlines()[0]), ([], "r  ./"))
        self.assertEqual(none["list"].splitlines()[1:], plain["list"].splitlines()[1:])
