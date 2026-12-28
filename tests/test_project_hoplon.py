"""Tests for issue #112: project-local .hoplon/{skills,tools,panels}/ discovery with home precedence.

Run: python3 -m unittest tests.test_project_hoplon
"""

import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tui"))

from fakeapi import FakeAPI, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402


def write_skill(base, name, text):
    d = os.path.join(base, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w") as f:
        f.write(text)
    return d


def write_tool_set(base, name, desc="tool set"):
    d = os.path.join(base, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "tools.json"), "w") as f:
        json.dump({
            "name": name, "description": desc, "search": ["/usr/bin", "/bin"],
            "tools": {"ping": {"describe": "echo", "argv": ["true"], "access": "read", "network": "none"}},
        }, f)
    return d


def write_panel(base, name, desc="panel"):
    d = os.path.join(base, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "panel.json"), "w") as f:
        json.dump({"name": name, "description": desc, "program": "run.py"}, f)
    with open(os.path.join(d, "run.py"), "w") as f:
        f.write("#!/usr/bin/env python3\n")
    return d


class TestProjectHoplonDiscovery(Tmp):
    def setUp(self):
        super().setUp()
        self.home = self.path("home", "hoplon")
        os.makedirs(self.home)
        self.cfg = G.Config(self.home)
        self.proj = self.path("proj")
        os.makedirs(os.path.join(self.proj, ".git"))
        self.sub = os.path.join(self.proj, "src", "pkg")
        os.makedirs(self.sub)
        self._orig_cwd = os.getcwd()
        self.addCleanup(os.chdir, self._orig_cwd)

    def test_project_skills_tools_and_panels_found_from_root_and_subdir_and_start_unblessed(self):
        ps = write_skill(os.path.join(self.proj, ".hoplon", "skills"), "proj-skill", "# Project skill\nBe neat.\n")
        pt = write_tool_set(os.path.join(self.proj, ".hoplon", "tools"), "proj-tools", "project tools")
        pp = write_panel(os.path.join(self.proj, ".hoplon", "panels"), "proj-panel", "project panel")

        for where in (self.proj, self.sub):
            os.chdir(where)
            skills = {r["name"]: r for r in G.skill_rows(self.cfg)}
            tools = {r["name"]: r for r in G.tool_set_rows(self.cfg)}
            panels = {r["name"]: r for r in G.panel_rows(self.cfg)}

            self.assertIn("proj-skill", skills)
            self.assertEqual((skills["proj-skill"]["status"], skills["proj-skill"]["source"], skills["proj-skill"]["path"]),
                             ("unblessed", ".hoplon/skills/proj-skill", os.path.abspath(ps)))

            self.assertIn("proj-tools", tools)
            self.assertEqual((tools["proj-tools"]["status"], tools["proj-tools"]["source"], tools["proj-tools"]["dir"]),
                             ("unblessed", ".hoplon/tools/proj-tools", os.path.abspath(pt)))

            self.assertIn("proj-panel", panels)
            self.assertEqual((panels["proj-panel"]["status"], panels["proj-panel"]["source"], panels["proj-panel"]["dir"]),
                             ("unblessed", ".hoplon/panels/proj-panel", os.path.abspath(pp)))

    def test_home_takes_precedence_and_marks_project_copy_hidden(self):
        write_skill(os.path.join(self.home, "skills"), "shared", "# Home skill\nFrom home.\n")
        write_skill(os.path.join(self.proj, ".hoplon", "skills"), "shared", "# Project skill\nFrom project.\n")

        write_tool_set(os.path.join(self.home, "tools"), "shared", "home tools")
        write_tool_set(os.path.join(self.proj, ".hoplon", "tools"), "shared", "project tools")

        write_panel(os.path.join(self.home, "panels"), "shared", "home panel")
        write_panel(os.path.join(self.proj, ".hoplon", "panels"), "shared", "project panel")

        os.chdir(self.proj)
        s = next(r for r in G.skill_rows(self.cfg) if r["name"] == "shared")
        self.assertIn("Home skill", s["description"])
        self.assertEqual(s["hidden"], [".hoplon/skills/shared"])
        self.assertIn(".hoplon/skills/shared hidden", "\n".join(G.skill_lines([s])))

        t = next(r for r in G.tool_set_rows(self.cfg) if r["name"] == "shared")
        self.assertEqual(t["description"], "home tools")
        self.assertEqual(t["hidden"], [".hoplon/tools/shared"])

        p = next(r for r in G.panel_rows(self.cfg) if r["name"] == "shared")
        self.assertEqual(p["description"], "home panel")
        self.assertEqual(p["hidden"], [".hoplon/panels/shared"])
        self.assertIn(".hoplon/panels/shared hidden", "\n".join(G.panel_lines([p])))

    def test_symlinked_dot_hoplon_is_ignored(self):
        real_dir = self.path("elsewhere")
        write_skill(os.path.join(real_dir, "skills"), "sneaky", "# Sneaky\n")
        os.symlink(real_dir, os.path.join(self.proj, ".hoplon"))
        os.chdir(self.proj)
        self.assertNotIn("sneaky", G.find_skills(self.cfg))

    def test_blessed_project_skill_and_panel_work_over_json(self):
        with FakeAPI([reply("ok")]) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            ps = write_skill(os.path.join(self.proj, ".hoplon", "skills"), "repo-rules", "# Repo rules\nFollow them.\n")
            pp = write_panel(os.path.join(self.proj, ".hoplon", "panels"), "repo-view", "repo viewer")
            cfg = G.Config(home)
            cfg.set_blessed(os.path.abspath(ps), {"kind": "skill", "name": "repo-rules", "hash": G.hash_skill(ps)[0]})
            cfg.set_blessed(os.path.abspath(pp), {"kind": "panel", "name": "repo-view", "hash": G.hash_skill(pp)[0]})

            g = Proc(home, self.sub, ["-e", "test", "-k", "repo-rules"])
            hello = g.until("hello")
            self.assertEqual(hello["skills"], ["repo-rules"])
            g.send({"type": "panels"})
            panels_ev = g.until("panels")
            g.send({"type": "register_tools", "tools": [
                {"name": "panel_repo-view_info", "description": "info", "parameters": {"type": "object", "properties": {}},
                 "panel": "repo-view"}]})
            g.until("registered")
            g.close()

        row = next(r for r in panels_ev["panels"] if r["name"] == "repo-view")
        self.assertEqual((row["name"], row["source"], row["blessed"]), ("repo-view", ".hoplon/panels/repo-view", True))

    def test_bundled_hoplon_root_dirs_found_by_default_and_win_over_a_projects_copy(self):
        """Shipped skills/, tools/, profiles/, and panels/ in hoplon's root are found by default, start unblessed,
        yield to user home and config *_dirs copies, and win over project .hoplon/ copies."""
        os.chdir(self.proj)
        skills = {r["name"]: r for r in G.skill_rows(self.cfg)}
        tools = {r["name"]: r for r in G.tool_set_rows(self.cfg)}
        panels = {r["name"]: r for r in G.panel_rows(self.cfg)}
        profiles = {r["name"]: r for r in G.list_named(self.cfg, "profile")}

        self.assertIn("bash", skills)
        self.assertEqual((skills["bash"]["status"], skills["bash"]["source"]), ("unblessed", "hoplon/skills/bash"))
        self.assertIn("git", tools)
        self.assertEqual((tools["git"]["status"], tools["git"]["source"]), ("unblessed", "hoplon/tools/git"))
        self.assertIn("todo", panels)
        self.assertEqual((panels["todo"]["status"], panels["todo"]["source"]), ("unblessed", "hoplon/panels/todo"))
        self.assertIn("coder", profiles)
        self.assertEqual(profiles["coder"]["status"], "unblessed")
        self.assertEqual(G.find_named(self.cfg, "profile", "coder"),
                         os.path.abspath(os.path.join(REPO, "profiles", "coder.json")))

        # The bundled copy wins over a project .hoplon/ copy, which is listed as hidden
        write_skill(os.path.join(self.proj, ".hoplon", "skills"), "bash", "# Project bash\n")
        write_tool_set(os.path.join(self.proj, ".hoplon", "tools"), "git", "project git")
        write_panel(os.path.join(self.proj, ".hoplon", "panels"), "todo", "project todo")
        s_bash = next(r for r in G.skill_rows(self.cfg) if r["name"] == "bash")
        t_git = next(r for r in G.tool_set_rows(self.cfg) if r["name"] == "git")
        p_todo = next(r for r in G.panel_rows(self.cfg) if r["name"] == "todo")
        self.assertEqual((s_bash["source"], s_bash["hidden"]), ("hoplon/skills/bash", [".hoplon/skills/bash"]))
        self.assertEqual((t_git["source"], t_git["hidden"]), ("hoplon/tools/git", [".hoplon/tools/git"]))
        self.assertEqual((p_todo["source"], p_todo["hidden"]), ("hoplon/panels/todo", [".hoplon/panels/todo"]))

        # Home overrides both bundled and project, and an explicitly blessed profile wins over bundled
        custom_prof = self.path("custom", "coder.json")
        os.makedirs(os.path.dirname(custom_prof), exist_ok=True)
        with open(custom_prof, "w") as f:
            json.dump({"name": "coder", "description": "custom coder"}, f)
        bless_path(self.home, custom_prof)
        self.assertEqual(G.find_named(self.cfg, "profile", "coder"), os.path.abspath(custom_prof))

        # When hoplon_dir() is None, no bundled directories are searched
        with mock.patch.object(G, "hoplon_dir", return_value=None):
            self.assertNotIn("slurm", G.find_skills(self.cfg))
            self.assertNotIn("slurm", G.find_tool_sets(self.cfg))
            self.assertNotIn("slurm", G.find_panels(self.cfg))
            self.assertNotIn("sandbox-worker", {r["name"] for r in G.list_named(self.cfg, "profile")})


KINDS = (("tools", "tool_set", "find_tool_sets", write_tool_set),
         ("panels", "panel", "find_panels", write_panel),
         ("skills", "skill", "find_skills", lambda base, name: write_skill(base, name, f"# {name}\n")))


class Places(Tmp):
    """A config home, a project with a git root and a subfolder, and a stand-in for the directory hoplon ships from."""

    def setUp(self):
        super().setUp()
        self.home = self.path("home", "hoplon")
        os.makedirs(self.home)
        self.proj = self.path("proj")
        os.makedirs(os.path.join(self.proj, ".git"))
        self.sub = os.path.join(self.proj, "src")
        os.makedirs(self.sub)
        self.shipped = self.path("shipped")
        os.makedirs(os.path.join(self.shipped, "hoplon_core"))
        for k in ("tools", "panels", "skills"):
            os.makedirs(os.path.join(self.shipped, k))
        self.more = self.path("more")
        with open(os.path.join(self.home, "config.json"), "w") as f:
            json.dump({"tool_dirs": [os.path.join(self.more, "tools")],
                       "skill_dirs": [os.path.join(self.home, "skills"), os.path.join(self.more, "skills")]}, f)
        self.cfg = G.Config(self.home)
        p = mock.patch.object(G, "hoplon_dir", return_value=self.shipped)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.sub)

    def places(self, kind):
        """The directories searched, the winner first. There is no panel_dirs setting."""
        out = [os.path.join(self.home, kind)]
        if kind != "panels":
            out.append(os.path.join(self.more, kind))
        return out + [os.path.join(self.shipped, kind), os.path.join(self.sub, ".hoplon", kind),
                      os.path.join(self.proj, ".hoplon", kind)]


class TestSearchOrder(Places):
    def test_yours_then_shipped_then_the_projects_and_every_other_copy_is_hidden(self):
        for kind, _bless_kind, find, write in KINDS:
            with self.subTest(kind):
                left = [write(d, "same") for d in self.places(kind)]
                while left:
                    found = getattr(G, find)(self.cfg)["same"]
                    self.assertEqual(found.path, left[0])
                    # .hoplon/... is shown alike for both project roots, so it is named once
                    want = list(dict.fromkeys(G.source_path(d) for d in left[1:]))
                    self.assertEqual(found.hidden, want)
                    shutil.rmtree(left.pop(0))

    def test_a_shipped_copy_wins_over_the_projects(self):
        for kind, _bless_kind, find, write in KINDS:
            with self.subTest(kind):
                mine = write(os.path.join(self.proj, ".hoplon", kind), "same")
                shipped = write(os.path.join(self.shipped, kind), "same")
                found = getattr(G, find)(self.cfg)["same"]
                self.assertEqual((found.path, found.hidden), (shipped, [G.source_path(mine)]))


class TestBlessingScreen(Places):
    FROM = "comes from the project"
    LOSES = "won't be used under"

    def screen(self, path):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            G.bless(self.cfg, path, lambda q: False)
        return out.getvalue()

    def test_a_project_item_with_its_own_name_says_where_it_is_from_and_can_be_blessed_and_used(self):
        for kind, bless_kind, find, write in KINDS:
            with self.subTest(kind):
                d = write(os.path.join(self.proj, ".hoplon", kind), f"own-{bless_kind.replace('_', '-')}")
                name = os.path.basename(d)
                os.chdir(os.path.dirname(d))
                spellings = [d, name, os.path.relpath(d, self.sub)]
                for i, path in enumerate(spellings):          # by its full path, its name, and a path from a subfolder
                    os.chdir(os.path.dirname(d) if i < 2 else self.sub)
                    text = self.screen(path)
                    self.assertIn(f"  [!] this {bless_kind.replace('_', ' ')} {self.FROM}", text)
                    self.assertNotIn(self.LOSES, text)
                os.chdir(self.sub)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertTrue(G.bless(self.cfg, d, lambda q: True))
                found = getattr(G, find)(self.cfg)[name]
                self.assertEqual(found.path, d)
                self.assertEqual(G.bless_status(self.cfg, bless_kind, found.path, G.hash_skill(d)[0]), "blessed")

    def test_a_project_copy_of_a_taken_name_says_it_wont_be_used_under_it(self):
        for kind, bless_kind, _find, write in KINDS:
            for winner_at in range(len(self.places(kind)) - 1):
                with self.subTest(kind, winner=winner_at):
                    places = self.places(kind)
                    winner = write(places[winner_at], "same")
                    mine = write(places[-1], "same")          # the git root's .hoplon: every other place wins over it
                    text = self.screen(mine)
                    self.assertIn(self.FROM, text)
                    self.assertIn(f"  [!] {G.source_path(winner)} has this name and wins over it: this copy won't "
                                  f"be used under the name same. Renaming its folder", text)
                    also = {"tool_set": '(and "name" in its tools.json)', "panel": '(and "name" in its panel.json',
                            "skill": "Renaming its folder makes it available"}[bless_kind]
                    self.assertIn(also, text)
                    shutil.rmtree(winner)
                    shutil.rmtree(mine)

    def test_the_lines_are_the_same_from_a_folder_outside_the_project(self):
        other = self.path("other")
        os.makedirs(os.path.join(other, ".git"))
        for kind, bless_kind, _find, write in KINDS:
            with self.subTest(kind):
                mine = write(os.path.join(self.proj, ".hoplon", kind), "same")
                write(os.path.join(other, ".hoplon", kind), "same")     # another project, not this copy's
                os.chdir(other)
                text = self.screen(mine)
                self.assertIn(f"  [!] this {bless_kind.replace('_', ' ')} {self.FROM}", text)
                self.assertNotIn(self.LOSES, text)
                shipped = write(os.path.join(self.shipped, kind), "same")
                self.assertIn(f"  [!] {G.source_path(shipped)} has this name and wins over it", self.screen(mine))
                os.chdir(self.sub)

    def test_a_folder_of_yours_named_in_config_json_is_yours_wherever_it_is(self):
        mine = self.path("me", ".hoplon", "tools")
        with open(os.path.join(self.home, "config.json"), "w") as f:
            json.dump({"tool_dirs": [mine]}, f)
        self.cfg = G.Config(self.home)
        self.assertNotIn(self.FROM, self.screen(write_tool_set(mine, "same")))

    def test_yours_and_shipped_ones_have_no_project_line(self):
        for kind, _bless_kind, _find, write in KINDS:
            places = self.places(kind)
            for i, d in enumerate(places[:-2]):
                with self.subTest(kind, place=i):
                    write(os.path.join(self.proj, ".hoplon", kind), f"n{i}")     # a project copy of the same name
                    text = self.screen(write(d, f"n{i}"))
                    self.assertNotIn(self.FROM, text)
                    self.assertNotIn(self.LOSES, text)


class TestDefaultsPickTheShippedCopy(Tmp):
    def test_default_tools_and_skills_use_the_shipped_copy_and_name_it_to_bless(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        proj = self.path("proj")
        os.makedirs(os.path.join(proj, ".git"))
        theirs = write_tool_set(os.path.join(proj, ".hoplon", "tools"), "git", "project git")
        write_skill(os.path.join(proj, ".hoplon", "skills"), "bash", "# Project bash\n")
        shipped_set, shipped_skill = os.path.join(REPO, "tools", "git"), os.path.join(REPO, "skills", "bash")
        with FakeAPI([reply("ok")]) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            with open(os.path.join(home, "config.json"), "w") as f:
                json.dump({"default_tools": ["git"], "default_skills": ["bash"]}, f)
            cfg = G.Config(home)
            cfg.set_blessed(theirs, {"kind": "tool_set", "name": "git", "hash": G.hash_skill(theirs)[0]})

            g = Proc(home, proj, ["-e", "test"])                # neither shipped copy blessed yet
            g.p.stdin.close()
            said = g.p.stdout.read() + g.p.stderr.read()
            g.p.wait(timeout=30)
            self.assertIn(f"hoplon --bless {shipped_set}", said)
            self.assertNotIn(f"hoplon --bless {theirs}", said)

            for d, kind in ((shipped_set, "tool_set"), (shipped_skill, "skill")):
                cfg.set_blessed(d, {"kind": kind, "name": os.path.basename(d), "hash": G.hash_skill(d)[0]})
            g = Proc(home, proj, ["-e", "test"])
            hello = g.until("hello")
            sets = g.until("tool_sets")["tool_sets"]
            g.close()
        self.assertEqual((hello["tool_sets"], hello["skills"]), (["git"], ["bash"]))
        row = next(r for r in sets if r["name"] == "git")
        self.assertEqual((row["source"], row["hidden"]), ("hoplon/tools/git", [".hoplon/tools/git"]))


if __name__ == "__main__":
    unittest.main()
