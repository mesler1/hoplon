"""Tests for previously untested AUDIT.md security claims and the 2026-12-01 audit hardening fixes.
Run: python3 -m unittest tests/test_audit_claims.py"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tui"))

from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G, Proc, SCRIPT, Tmp, bless_path, make_home, write_json  # noqa: E402
import ipc as IPC  # noqa: E402
import panelkit as PK  # noqa: E402
import share as SHARE  # noqa: E402


class TestAuditClaims(Tmp):
    """Covers the 13 claims in AUDIT.md that previously had no dedicated test."""

    def test_each_share_is_logged_by_size_and_sha256(self):
        home, ep_path = make_home(self.tmp, "https://llm.example/v1")
        cfg = G.Config(home)
        cfg.ensure()
        ep = G.Endpoint.load(ep_path)
        eng = G.Engine(cfg, ep, G.Session(cfg, None), G.PlainUI())
        body = "shared command output\nline 2\n"
        eng.share("shell", body, ref="c1")
        with open(cfg.audit.path, encoding="utf-8") as f:
            recs = [json.loads(ln) for ln in f if ln.strip()]
        shared = [r for r in recs if r.get("event") == "shared"][-1]
        self.assertEqual(shared["chars"], len(body))
        self.assertEqual(shared["sha256"], hashlib.sha256(body.encode()).hexdigest())
        self.assertEqual((shared["source"], shared["ref"]), ("shell", "c1"))

    def test_odd_model_names_are_left_out_and_list_is_capped(self):
        class FakeResp(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): pass

        ep = G.Endpoint({"name": "e", "base_url": "http://127.0.0.1:9999/v1", "model": "m"}, "e.json")
        cl = G.Client(ep)
        rows = ([{"id": "bad name with spaces"}, {"id": "evil#$(id)"}, {"id": "a\x1b[31mb"}]
                + [{"id": f"model-{i}", "max_model_len": 32768} for i in range(G.MODELS_KEEP + 25)])
        payload = json.dumps({"data": rows}).encode()
        cl._request = lambda path, body=None, trace=False, timeout=None: FakeResp(payload)
        got = cl.model_list()
        self.assertEqual(len(got), G.MODELS_KEEP)
        ids = [m for m, _ in got]
        self.assertNotIn("bad name with spaces", ids)
        self.assertNotIn("evil#$(id)", ids)
        self.assertEqual(got[0], ("model-0", 32768))

        oversized = b"x" * (G.MODELS_CAP + 1)
        cl._request = lambda path, body=None, trace=False, timeout=None: FakeResp(oversized)
        with self.assertRaisesRegex(G.HoplonError, "too large"):
            cl.models()

    def test_a_bare_list_of_models_is_read_and_models_that_cant_chat_are_left_out(self):
        class FakeResp(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): pass

        ep = G.Endpoint({"name": "e", "base_url": "http://127.0.0.1:9999/v1", "model": "m"}, "e.json")
        cl = G.Client(ep)
        rows = [{"id": "BAAI/bge-large-en-v1.5", "object": "model", "type": "embedding", "context_length": 512},
                {"id": "black-forest-labs/FLUX.1-schnell", "type": "image"},
                {"id": "meta-llama/Llama-3.3-70B-Instruct-Turbo", "object": "model", "type": "chat",
                 "context_length": 131072},
                {"id": "Qwen/Qwen2.5-Coder-32B-Instruct", "type": "code", "context_length": 32768},
                {"id": "some/model-with-no-type"}]
        payload = json.dumps(rows).encode()            # Together's /v1/models: a bare array, not {"data": [...]}
        cl._request = lambda path, body=None, trace=False, timeout=None: FakeResp(payload)
        self.assertEqual(cl.model_list(), [("meta-llama/Llama-3.3-70B-Instruct-Turbo", 131072),
                                           ("Qwen/Qwen2.5-Coder-32B-Instruct", 32768),
                                           ("some/model-with-no-type", None)])

    def test_new_files_get_no_execute_bit(self):
        wd = self.path("wd")
        os.makedirs(wd)
        w = G.Workdir(wd)
        old_umask = os.umask(0)
        try:
            w.write("script.sh", "#!/bin/sh\necho hi\n", expected=None)
        finally:
            os.umask(old_umask)
        mode = stat.S_IMODE(os.stat(os.path.join(wd, "script.sh")).st_mode)
        self.assertEqual(mode & 0o111, 0, f"execute bit set: {mode:04o}")

    def test_run_user_refuses_root_tool_that_asks(self):
        home, ep_path = make_home(self.tmp, "https://llm.example/v1")
        cfg = G.Config(home)
        cfg.ensure()
        ep = G.Endpoint.load(ep_path)
        eng = G.Engine(cfg, ep, G.Session(cfg, None), G.PlainUI())
        bin_dir = self.path("bin")
        os.makedirs(bin_dir)
        os.chmod(bin_dir, 0o755)
        sudo = os.path.join(bin_dir, "sudo")
        true_bin = os.path.join(bin_dir, "true")
        for p in (sudo, true_bin):
            with open(p, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nexit 0\n")
            os.chmod(p, 0o755)
        ops_dir = self.path("ops")
        os.makedirs(ops_dir)
        write_json(os.path.join(ops_dir, "tools.json"), {
            "name": "ops",
            "search": [bin_dir],
            "tools": {"chk": {"describe": "check", "access": "read", "network": "none",
                              "argv": ["sudo", "-n", true_bin]}}
        })
        tset = G.ToolSet("ops", ops_dir)
        tset.resolve()
        eng.tool_sets = [tset]
        eng.set_tools = tset.functions()
        with self.assertRaises(G.HoplonError) as cm:
            eng.run_user("ops", "chk", {})
        self.assertEqual(cm.exception.kind, "asks")

    def test_credentials_in_base_url_are_refused(self):
        for url in ("https://user:pass@llm.example/v1", "https://user@llm.example/v1", "https://@llm.example/v1"):
            with self.assertRaisesRegex(G.HoplonError, "credentials", msg=url):
                G.Endpoint({"name": "e", "base_url": url, "model": "m"}, "e.json")

    def test_an_edit_that_cant_be_previewed_is_not_applied(self):
        home, ep_path = make_home(self.tmp, "https://llm.example/v1")
        cfg = G.Config(home)
        cfg.ensure()
        wd = self.path("wd")
        os.makedirs(wd)
        target = os.path.join(wd, "a.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("alpha\nbeta\n")
        old_cwd = os.getcwd()
        os.chdir(wd)
        try:
            eng = G.Engine(cfg, G.Endpoint.load(ep_path), G.Session(cfg, None), G.PlainUI(), coding="--coding")
            p = eng.make_proposal({"id": "c1", "function": {
                "name": "edit_file",
                "arguments": json.dumps({"path": "a.txt", "old_text": "not-there", "new_text": "changed", "reason": "r"})
            }})
            self.assertIsNotNone(p.error)
            self.assertEqual(open(target, encoding="utf-8").read(), "alpha\nbeta\n")
        finally:
            os.chdir(old_cwd)

    def test_blessing_needs_a_terminal(self):
        home, ep_path = make_home(self.tmp, "https://llm.example/v1")
        env = dict(os.environ, XDG_CONFIG_HOME=os.path.dirname(home), HOME=self.tmp)
        r = subprocess.run([sys.executable, SCRIPT, "--bless", ep_path], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("terminal", r.stderr.lower())

    def test_compaction_summary_is_shown_and_can_be_edited(self):
        home, ep_path = make_home(self.tmp, "http://127.0.0.1:9999/v1")
        cfg = G.Config(home)
        cfg.ensure()
        ep = G.Endpoint.load(ep_path)
        sess = G.Session(cfg, None)
        sess.messages = [
            {"role": "user", "content": "first question " * 100},
            {"role": "assistant", "content": "long answer " * 200},
            {"role": "user", "content": "second question"},
            {"role": "assistant", "content": "second answer"},
        ]
        eng = G.Engine(cfg, ep, sess, G.PlainUI())
        eng.send = lambda max_tokens=None, tools=True: {"content": "raw model summary"}
        seen = []
        def edit_fn(summary):
            seen.append(summary)
            return "user-edited summary"
        rep = eng.compact(edit_summary=edit_fn)
        self.assertEqual(seen, ["raw model summary"])
        self.assertEqual(rep["summary"], "user-edited summary")
        self.assertIn("user-edited summary", sess.messages[0]["content"])
        self.assertNotIn("raw model summary", sess.messages[0]["content"])

    def test_session_resumed_elsewhere_has_coding_mode_off(self):
        with FakeAPI([reply("hi"), reply("again")]) as api:
            home, ep_path = make_home(self.tmp, api.url)
            bless_path(home, ep_path)
            wd1 = self.path("wd1")
            wd2 = self.path("wd2")
            os.makedirs(wd1)
            os.makedirs(wd2)
            g1 = Proc(home, wd1, ["-e", "test", "-S", "s1", "--coding"])
            self.assertTrue(g1.until("hello")["coding"])
            g1.send({"type": "user", "text": "one"})
            g1.until("done")
            g1.close()
            g2 = Proc(home, wd2, ["-e", "test", "-S", "s1"])
            h2 = g2.until("hello")
            self.assertTrue(h2["resumed"])
            self.assertFalse(h2["coding"])
            g2.close()

    def test_editor_temporary_file_is_0600(self):
        observed = {}
        def fake_call(argv):
            p = argv[-1]
            observed["mode"] = stat.S_IMODE(os.stat(p).st_mode)
            return 0
        with mock.patch.object(G.subprocess, "call", fake_call), mock.patch.dict(os.environ, {"EDITOR": "true"}):
            G.edit_text("secret output\n", "Title", "sent", "cancel")
        self.assertEqual(observed.get("mode"), 0o600)

    def test_a_blessing_is_logged(self):
        home, ep_path = make_home(self.tmp, "https://llm.example/v1")
        cfg = G.Config(home)
        cfg.ensure()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(G.bless(cfg, ep_path, lambda q: True))
        with open(cfg.audit.path, encoding="utf-8") as f:
            recs = [json.loads(ln) for ln in f if ln.strip()]
        blessed = [r for r in recs if r.get("event") == "bless"]
        self.assertEqual(len(blessed), 1)
        self.assertEqual(blessed[0]["kind"], "endpoint")
        self.assertEqual(blessed[0]["path"], ep_path)

    def test_blessing_flags_allow_http(self):
        ep = G.Endpoint({"name": "plain", "base_url": "http://llm.example/v1", "model": "m", "allow_http": True},
                        "plain.json")
        summary, _ = ep.summary()
        self.assertIn("[!] allow_http", summary)
        self.assertIn("unencrypted", summary)

    def test_certificates_are_checked_with_ca_bundle_if_named(self):
        ep_sys = G.Endpoint({"name": "e1", "base_url": "https://llm.example/v1", "model": "m"}, "e1.json")
        with mock.patch.object(G.ssl, "create_default_context", wraps=ssl.create_default_context) as mk:
            G.Client(ep_sys)
            mk.assert_called_once_with(cafile=None)
        ep_bad = G.Endpoint({"name": "e2", "base_url": "https://llm.example/v1", "model": "m",
                             "ca_bundle": self.path("missing-ca.pem")}, "e2.json")
        with self.assertRaisesRegex(G.HoplonError, "ca_bundle"):
            G.Client(ep_bad)


class TestSchemaLimits(Tmp):
    """A registered tool's schema: refused when hoplon can't check against it; its patterns run with a time limit."""

    def engine(self):
        home, ep_path = make_home(self.tmp, "https://llm.example/v1")
        cfg = G.Config(home)
        cfg.ensure()
        return G.Engine(cfg, G.Endpoint.load(ep_path), G.Session(cfg, None), G.PlainUI())

    def deep(self, levels, leaf):
        for _ in range(levels):
            leaf = {"type": "array", "items": leaf}
        return {"type": "object", "properties": {"a": leaf}}

    def test_a_deep_or_slow_schema_is_refused(self):
        eng = self.engine()
        for schema, why in ((self.deep(16, {"type": "string"}), "more than 16 levels"),
                            (self.deep(3, {"type": "string", "pattern": "("}), "pattern hoplon can't run"),
                            ({"anyOf": [{"pattern": "(a+)+"}]}, "pattern hoplon can't run")):
            with self.assertRaises(G.HoplonError) as e:
                eng.register([{"name": "panel_x_y", "panel": "x", "description": "d", "parameters": schema}])
            self.assertIn("panel_x_y", str(e.exception))
            self.assertIn(why, str(e.exception))
        self.assertEqual(eng.external, {})
        value = [[[[[[[[[[[[[[[[["a"]]]]]]]]]]]]]]]]]
        with G.PatternCheck() as patterns, self.assertRaises(ValueError) as e:
            G.Gate._check_schema({"a": value}, self.deep(17, {"type": "string"}), patterns)
        self.assertIn("nested more than 16", str(e.exception))

        slow = {"type": "object", "properties": {"t": {"type": "string", "pattern": r"x\w*\w*\w*\w*\w*y"}}}
        eng.register([{"name": "panel_x_y", "panel": "x", "description": "d", "parameters": slow}])
        def propose(text):
            return eng.make_proposal({"id": "c", "function": {"name": "panel_x_y",
                                                              "arguments": json.dumps({"t": text})}})
        with mock.patch.object(G, "PATTERN_SECONDS", 0.3):
            self.assertIn("within the time limit", propose("x" + "a" * 240 + "!").error)
        self.assertIsNone(propose("see xaay here").error)          # unanchored, as JSON Schema's patterns are


class TestHardeningFixes(Tmp):
    """Covers Open #3, Open #5, and the 2026-12-01 Low hardening fixes."""

    def test_external_tool_arguments_are_validated_against_schema(self):
        home, ep_path = make_home(self.tmp, "https://llm.example/v1")
        cfg = G.Config(home)
        cfg.ensure()
        eng = G.Engine(cfg, G.Endpoint.load(ep_path), G.Session(cfg, None), G.PlainUI())
        eng.register([{
            "name": "panel_todo_add",
            "panel": "todo",
            "description": "add item",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "minLength": 1, "maxLength": 20},
                    "priority": {"type": "integer", "minimum": 1, "maximum": 5},
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        }])
        ok = eng.make_proposal({"id": "c1", "function": {"name": "panel_todo_add",
                                                         "arguments": json.dumps({"text": "buy milk", "priority": 2})}})
        self.assertIsNone(ok.error)
        for bad_args in (
            {},
            {"text": 123},
            {"text": ""},
            {"text": "x" * 25},
            {"text": "ok", "priority": True},          # bool must not pass as integer
            {"text": "ok", "priority": 9},
            {"text": "ok", "extra": "nope"},
        ):
            p = eng.make_proposal({"id": "c2", "function": {"name": "panel_todo_add",
                                                            "arguments": json.dumps(bad_args)}})
            self.assertIsNotNone(p.error, f"should reject {bad_args!r}")

    def test_json_ui_flags_hidden_chars_in_sandbox_tool_and_external_proposals(self):
        p_box = G.Proposal("p1", "sandbox", "c1", command="echo hi\x1b[31m\u202e", reason="run", network=True, image=None)
        ev_box = G.JsonUI._flag_event(p_box, p_box.event())
        self.assertIn("command", ev_box.get("flagged", []))

        p_tool = G.Proposal("p2", "tool", "c2", set="s", tool="t", source="src",
                            params={"q": "ok\u200b"}, argv="prog ok\u200b", access="write", reason="r")
        ev_tool = G.JsonUI._flag_event(p_tool, p_tool.event())
        self.assertIn("argv", ev_tool.get("flagged", []))
        self.assertIn("params", ev_tool.get("flagged", []))

        p_ext = G.Proposal("p3", "external", "c3", tool="panel_todo_add", args={"text": "a\u202eb"})
        ev_ext = G.JsonUI._flag_event(p_ext, p_ext.event())
        self.assertIn("args", ev_ext.get("flagged", []))

    def test_trusted_binary_checks_ancestors_of_symlink_path(self):
        writable_parent = self.path("writable_parent")
        sub = os.path.join(writable_parent, "bin")
        os.makedirs(sub)
        os.chmod(sub, 0o755)
        os.chmod(writable_parent, 0o777)
        true_bin = shutil.which("true")
        link = os.path.join(sub, "mytrue")
        os.symlink(true_bin, link)
        with self.assertRaisesRegex(G.HoplonError, "writable by group or others"):
            G.trusted_binary("mytrue", [sub])

    def test_leftover_lines_groups_multi_arg_fixture_removes_completely(self):
        items = []
        for i in range(4):
            d = f"/tmp/fix-{i}"
            m = f"/tmp/fix-{i}.json"
            items.append({
                "id": f"fixtures:{i}", "kind": "fixtures", "what": "samples folder", "path": d,
                "bytes": 10, "age": 100, "owner": None, "stale": "hoplon exited", "safe": True,
                "remove": G.sh("rm", "-rf", "--", d, m), "note": None,
            })
        text = "\n".join(G.leftover_lines(items, "hoplon --clean-stale"))
        for i in range(4):
            self.assertIn(f"/tmp/fix-{i} ", text)
            self.assertIn(f"/tmp/fix-{i}.json", text)

    def test_share_trims_multibyte_output_within_ipc_max_line(self):
        # 400k 4-byte emoji chars is < SEND (512k chars) but > 1 MiB UTF-8 JSON bytes
        big = "\U0001f600" * 400_000
        sent = []
        class FakeClient:
            def __init__(self, *a, **kw): pass
            def send(self, msg):
                raw = IPC.encode(msg)
                sent.append(raw)
                return len(raw) <= IPC.MAX_LINE
            def close(self): pass
        fake_in = io.BytesIO(big.encode("utf-8"))
        with open(IPC.socket_path(self.tmp), "w", encoding="utf-8") as f:
            f.write("")
        with mock.patch.dict(os.environ, {"HOPLON_TUI_STATE": self.tmp}), \
                mock.patch.object(SHARE.ipc, "Client", FakeClient), \
                mock.patch.object(SHARE, "copy", lambda fd, keep: keep.add(big.encode("utf-8"))), \
                mock.patch.object(sys, "stdin", type("S", (), {"isatty": lambda self: False, "fileno": lambda self: 0})()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = SHARE.main([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertLessEqual(len(sent[0]), IPC.MAX_LINE)

    def test_panelkit_ask_cleans_prompt(self):
        drawn = []
        class FakeScr:
            def getmaxyx(self): return (24, 80)
            def addstr(self, y, x, s): drawn.append(s)
            def getstr(self, y, x, n): return b"ok"
            def timeout(self, t): pass
        with mock.patch.object(PK.curses, "echo"), mock.patch.object(PK.curses, "noecho"), \
                mock.patch.object(PK.curses, "curs_set"):
            sc = PK.Screen.__new__(PK.Screen)
            sc.scr = FakeScr()
            res = sc.ask("bad\x1b[31m\nprompt: ")
        self.assertEqual(res, "ok")
        self.assertFalse(any("\x1b" in s or "\n" in s for s in drawn))


if __name__ == "__main__":
    unittest.main()
