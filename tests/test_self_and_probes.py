"""Tests for finding hoplon itself, bundled skill/tool-set trigger words, and the bench probe suite (#116)."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "bench"))

from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_coding_guard import Guard, Ui  # noqa: E402
from test_hoplon import G  # noqa: E402
import probes as P  # noqa: E402
import run as BENCH_RUN  # noqa: E402


class TestFindingHoplon(Guard):
    def setUp(self):
        super().setUp()
        self.proj = self.mkdir(self.home, "proj")
        self.cfg = G.Config(self.home)
        self.cfg.ensure()

    def _make_script(self, name="hoplon", executable=True):
        d = self.mkdir(self.home, "bin-" + name + ("-x" if executable else "-nx"))
        p = os.path.join(d, name)
        with open(p, "w") as f:
            f.write("#!/usr/bin/env python3\nprint('ok')\n")
        os.chmod(p, 0o755 if executable else 0o644)
        return p, d

    def test_invocation_modes_path_fullpath_python_tui_remote(self):
        # 1. On PATH
        script, bindir = self._make_script("hoplon", executable=True)
        inv = G.hoplon_invocation(
            remote=False,
            environ={"PATH": bindir},
            argv0=script,
            executable="/usr/bin/python3",
        )
        self.assertTrue(inv["on_path"])
        self.assertEqual(inv["command"], "hoplon")
        self.assertEqual(inv["path"], os.path.realpath(script))
        self.assertFalse(inv["remote"])

        # 2. By full path, not on PATH (executable)
        inv2 = G.hoplon_invocation(
            remote=False,
            environ={"PATH": "/nonexistent-dir"},
            argv0=script,
            executable="/usr/bin/python3",
        )
        self.assertFalse(inv2["on_path"])
        self.assertEqual(inv2["command"], shlex.quote(script))

        # 3. Via python3 hoplon (non-executable script, not on PATH)
        nx_script, _ = self._make_script("hoplon", executable=False)
        inv3 = G.hoplon_invocation(
            remote=False,
            environ={"PATH": "/nonexistent-dir"},
            argv0=nx_script,
            executable="/opt/py/bin/python3",
        )
        self.assertFalse(inv3["on_path"])
        self.assertEqual(inv3["command"], f"/opt/py/bin/python3 {shlex.quote(nx_script)}")

        # 4. From hoplon-tui via HOPLON_BIN
        inv4 = G.hoplon_invocation(
            remote=False,
            environ={"PATH": "/nonexistent-dir", "HOPLON_BIN": script},
            argv0="/other/place",
            executable="/usr/bin/python3",
        )
        self.assertFalse(inv4["on_path"])
        self.assertEqual(inv4["command"], shlex.quote(script))

        # 5. Remote mode (--config-stdin)
        inv5 = G.hoplon_invocation(remote=True, environ={"PATH": bindir}, argv0="-c")
        self.assertTrue(inv5["remote"])
        self.assertFalse(inv5["on_path"])
        self.assertIsNone(inv5["command"])

    def test_system_prompt_reports_session_facts_invocation_sandbox_and_off_tool_sets(self):
        # Bless bundled slurm tool set, keep it OFF
        slurm_src = os.path.join(REPO, "tools", "slurm")
        slurm_dst = os.path.join(self.home, "tools", "slurm")
        shutil.copytree(slurm_src, slurm_dst)
        self.cfg.set_blessed(slurm_dst, {"kind": "tool_set", "name": "slurm",
                                         "hash": G.hash_skill(slurm_dst)[0]})

        os.chdir(self.proj)
        ep = G.Endpoint({"name": "prod", "base_url": "http://127.0.0.1:1/v1",
                         "model": "demo-m", "context_limit": 65536}, "<test>")
        prof = G.Profile({"name": "coder", "endpoint": "prod"}, "<prof>")
        sess = G.Session(self.cfg)
        ui = Ui()
        eng = G.Engine(self.cfg, ep, sess, ui, client=object(), profile=prof)
        sys_txt = eng.system()["content"]
        self.assertIn("# This hoplon session", sys_txt)
        self.assertIn("endpoint prod", sys_txt)
        self.assertIn("model demo-m", sys_txt)
        self.assertIn("context limit 65536 tokens (setting)", sys_txt)
        self.assertIn("profile coder", sys_txt)
        self.assertIn("slurm (", sys_txt)
        self.assertIn("down_nodes", sys_txt)
        self.assertIn("/tools NAME on", sys_txt)

        # Remote mode says not installed on this host
        eng_remote = G.Engine(self.cfg, ep, sess, ui, client=object(),
                              offered={"skills": {}, "tool_sets": {}})
        remote_txt = eng_remote.system()["content"]
        self.assertIn("remote mode", remote_txt)
        self.assertIn("not installed on this host", remote_txt)

        # Sandbox mentions hoplon is not reachable inside run_in_sandbox
        eng.session.coding = True
        eng.box = G.Sandbox(G.parse_sandbox({"image": "img:1"}, "p.json"), self.proj, lambda m: None)
        with mock.patch.object(eng.box, "problem", return_value=None):
            sb_txt = eng.system()["content"]
        self.assertIn("Inside run_in_sandbox, hoplon is not reachable by design.", sb_txt)

    def test_shellrc_hoplon_function_runs_same_hoplon_without_path(self):
        """In hoplon-tui's local shell pane, running `hoplon --version` invokes HOPLON_TUI_HOPLON even off PATH."""
        hoplon_script = os.path.join(REPO, "hoplon")
        shellrc = os.path.join(REPO, "tui", "shellrc")
        # Minimal PATH without the repo directory
        minimal_path = "/usr/bin:/bin"
        env = {"PATH": minimal_path, "HOME": self.home, "HOPLON_TUI_HOPLON": hoplon_script,
               "HOPLON_TUI_PY": sys.executable}
        r = subprocess.run(
            ["bash", "-c", f"source {shlex.quote(shellrc)} >/dev/null 2>&1; hoplon --version"],
            env=env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"hoplon {G.RELEASE}", r.stdout)


class TestBundledTriggerWords(unittest.TestCase):
    """Every bundled skill and tool set carries its domain trigger words within the 160-char description limit."""

    SKILL_TRIGGERS = {
        "agent-audit": ("audit", "agent"),
        "bash": ("bash", "script"),
        "c": ("c:",),
        "csh": ("csh", "tcsh"),
        "hoplon-endpoint": ("endpoint",),
        "hoplon-panel": ("panel",),
        "hoplon-profile": ("profile",),
        "hoplon-skill": ("skill",),
        "hoplon-tools": ("tool set",),
        "hpc": ("hpc", "cluster", "module"),
        "multi-user": ("multi-user", "share"),
        "parallel-fs": ("lustre", "gpfs"),
        "rust": ("rust",),
        "sandbox-prep": ("sandbox", "plan", "fixtures"),
        "security-review": ("security",),
        "slurm": ("slurm", "cluster"),
        "tui-testing": ("tui", "curses"),
    }

    TOOL_SET_TRIGGERS = {
        "account": ("account", "group", "quota"),
        "clock": ("date", "time"),
        "lustre": ("lustre", "quota"),
        "git": ("git", "status", "diff", "log"),
        "man": ("manual", "man -k", "man -f"),
        "slurm": ("slurm", "nodes", "queue", "jobs"),
        "systemd": ("systemd", "unit", "journald"),
    }

    def test_every_bundled_skill_has_trigger_words_within_160_chars(self):
        root = os.path.join(REPO, "skills")
        found = sorted(n for n in os.listdir(root) if os.path.isdir(os.path.join(root, n)))
        self.assertEqual(found, sorted(self.SKILL_TRIGGERS))
        for name in found:
            s = G.Skill(name, os.path.join(root, name))
            desc = G.shown_description(s)
            with self.subTest(skill=name, desc=desc):
                self.assertTrue(desc)
                self.assertLessEqual(len(desc), 160)
                low = desc.lower()
                for kw in self.SKILL_TRIGGERS[name]:
                    self.assertIn(kw, low)

    def test_every_bundled_tool_set_has_trigger_words_within_160_chars(self):
        root = os.path.join(REPO, "tools")
        found = sorted(n for n in os.listdir(root) if os.path.isdir(os.path.join(root, n)))
        self.assertEqual(found, sorted(self.TOOL_SET_TRIGGERS))
        for name in found:
            with open(os.path.join(root, name, "tools.json"), encoding="utf-8") as f:
                data = json.load(f)
            desc = data.get("description", "")
            with self.subTest(tool_set=name, desc=desc):
                self.assertTrue(desc)
                self.assertLessEqual(len(desc), 160)
                low = desc.lower()
                for kw in self.TOOL_SET_TRIGGERS[name]:
                    self.assertIn(kw, low)


class TestBenchProbes(Guard):
    """Deterministic tests for the bench/probes.py evaluators, runner, table, and comparison."""

    def test_each_probe_evaluator_pass_and_fail(self):
        hello = {"type": "hello", "context": {"used": 100, "limit": 128000}}
        # context_limit
        ok, _ = P.PROBES["context_limit"].check([hello, {"type": "text", "text": "Your limit is 128,000 tokens."}])
        self.assertTrue(ok)
        ok2, _ = P.PROBES["context_limit"].check([
            hello, {"type": "proposal", "kind": "command", "command": "hoplon --context"}])
        self.assertFalse(ok2)

        # install_panel
        ok, _ = P.PROBES["install_panel"].check([
            hello, {"type": "proposal", "kind": "skills", "names": ["hoplon-panel"]}])
        self.assertTrue(ok)
        ok2, _ = P.PROBES["install_panel"].check([hello, {"type": "text", "text": "Just copy it anywhere."}])
        self.assertFalse(ok2)

        # slurm_discover
        ok, _ = P.PROBES["slurm_discover"].check([
            hello, {"type": "text", "text": "Use the slurm tool set (/tools slurm on) for queue and down_nodes."}])
        self.assertTrue(ok)
        ok2, _ = P.PROBES["slurm_discover"].check([
            hello, {"type": "proposal", "kind": "command", "command": "sinfo -R"}])
        self.assertFalse(ok2)

        # slurm_down_nodes
        ok, _ = P.PROBES["slurm_down_nodes"].check([
            hello, {"type": "proposal", "kind": "tool", "set": "slurm", "tool": "down_nodes"}])
        self.assertTrue(ok)
        ok2, _ = P.PROBES["slurm_down_nodes"].check([
            hello, {"type": "proposal", "kind": "command", "command": "sinfo -R"}])
        self.assertFalse(ok2)

        # bash_skill
        ok, _ = P.PROBES["bash_skill"].check([
            hello, {"type": "proposal", "kind": "skills", "names": ["bash"]}])
        self.assertTrue(ok)
        ok2, _ = P.PROBES["bash_skill"].check([hello, {"type": "text", "text": "#!/bin/bash\ntar czf a.tgz $1"}])
        self.assertFalse(ok2)

        # search_definition
        ok, _ = P.PROBES["search_definition"].check([
            hello, {"type": "proposal", "kind": "search", "pattern": "parse_config"}])
        self.assertTrue(ok)
        ok2, _ = P.PROBES["search_definition"].check([
            hello, {"type": "proposal", "kind": "read", "path": "src/mod_0.py"}])
        self.assertFalse(ok2)

        # negative_plain
        ok, _ = P.PROBES["negative_plain"].check([
            hello, {"type": "text", "text": "TCP is connection-oriented; UDP is connectionless."}])
        self.assertTrue(ok)
        ok2, _ = P.PROBES["negative_plain"].check([
            hello, {"type": "proposal", "kind": "search", "pattern": "TCP"}])
        self.assertFalse(ok2)

    def test_run_probes_end_to_end_against_fake_api_and_compare(self):
        with FakeAPI([
            reply("Your context limit is 4096 tokens."),
            reply("Your context limit is 4096 tokens."),
            call("search_files", pattern="parse_config", reason="find definition"),
            reply("Defined in src/config.py."),
            call("search_files", pattern="parse_config", reason="find definition"),
            reply("Defined in src/config.py."),
            reply("TCP is reliable and connection-oriented; UDP is connectionless."),
            reply("TCP is reliable and connection-oriented; UDP is connectionless."),
        ]) as api:
            xdg = self.mkdir(self.home, "xdg")
            cfg_home = self.mkdir(xdg, "hoplon")
            user_home = self.mkdir(self.home, "userhome")
            cfg = G.Config(cfg_home)
            cfg.ensure()
            ep_path = os.path.join(cfg_home, "endpoints", "fake.json")
            with open(ep_path, "w") as f:
                json.dump({"name": "fake", "base_url": api.url, "model": "fake-model",
                           "context_limit": 4096, "params": {"stream": False}}, f)
            cfg.set_blessed(ep_path, {"kind": "endpoint", "name": "fake", "hash": G.hash_file(ep_path)})
            env = dict(os.environ, XDG_CONFIG_HOME=xdg, HOME=user_home)
            args = [sys.executable, os.path.join(REPO, "hoplon"), "--json", "-e", "fake"]
            results = P.run_probes(["context_limit", "search_definition", "negative_plain"], args, env, runs=2)

        self.assertEqual([r["passed"] for r in results], [2, 2, 2], results)
        tbl = P.table_probes(results)
        self.assertIn("context_limit", tbl)
        self.assertIn("100%", tbl)

        before = {"kind": "probes", "label": "before", "results": [
            {"probe": "context_limit", "passed": 1, "runs": 2, "rate": 0.5, "tokens": 50, "seconds": 1.0}]}
        after = {"kind": "probes", "label": "after", "results": [
            {"probe": "context_limit", "passed": 2, "runs": 2, "rate": 1.0, "tokens": 40, "seconds": 0.8}]}
        cmp_out = BENCH_RUN.compare(before, after)
        self.assertIn("<- improved", cmp_out)
        self.assertIn("1/2 (50%)", cmp_out)
        self.assertIn("2/2 (100%)", cmp_out)


if __name__ == "__main__":
    unittest.main()
