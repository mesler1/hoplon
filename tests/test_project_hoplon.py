"""Tests for issue #112: project-local .hoplon/{skills,tools,panels}/ discovery with home precedence.

Run: python3 -m unittest tests.test_project_hoplon
"""

import json
import os
import sys
import unittest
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

    def test_bundled_hoplon_root_dirs_found_by_default_at_lowest_precedence(self):
        """Shipped skills/, tools/, profiles/, and panels/ in hoplon's root are found by default, start unblessed,
        and yield to user home, config *_dirs, and project .hoplon/ copies."""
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

        # Project .hoplon/ overrides bundled copy and lists bundled copy as hidden
        write_skill(os.path.join(self.proj, ".hoplon", "skills"), "bash", "# Project bash\n")
        write_tool_set(os.path.join(self.proj, ".hoplon", "tools"), "git", "project git")
        write_panel(os.path.join(self.proj, ".hoplon", "panels"), "todo", "project todo")
        s_bash = next(r for r in G.skill_rows(self.cfg) if r["name"] == "bash")
        t_git = next(r for r in G.tool_set_rows(self.cfg) if r["name"] == "git")
        p_todo = next(r for r in G.panel_rows(self.cfg) if r["name"] == "todo")
        self.assertEqual((s_bash["source"], s_bash["hidden"]), (".hoplon/skills/bash", ["hoplon/skills/bash"]))
        self.assertEqual((t_git["source"], t_git["hidden"]), (".hoplon/tools/git", ["hoplon/tools/git"]))
        self.assertEqual((p_todo["source"], p_todo["hidden"]), (".hoplon/panels/todo", ["hoplon/panels/todo"]))

        # Home overrides both project and bundled, and an explicitly blessed profile wins over bundled
        custom_prof = self.path("custom", "coder.json")
        os.makedirs(os.path.dirname(custom_prof), exist_ok=True)
        with open(custom_prof, "w") as f:
            json.dump({"name": "coder", "description": "custom coder"}, f)
        bless_path(self.home, custom_prof)
        self.assertEqual(G.find_named(self.cfg, "profile", "coder"), os.path.abspath(custom_prof))

        # When hoplon_dir() is None, no bundled directories are searched
        from unittest import mock
        with mock.patch.object(G, "hoplon_dir", return_value=None):
            self.assertNotIn("slurm", G.find_skills(self.cfg))
            self.assertNotIn("slurm", G.find_tool_sets(self.cfg))
            self.assertNotIn("slurm", G.find_panels(self.cfg))
            self.assertNotIn("sandbox-worker", {r["name"] for r in G.list_named(self.cfg, "profile")})


if __name__ == "__main__":
    unittest.main()
