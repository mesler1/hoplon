"""Google Cloud ADC support: contrib/gcp-adc-token, opt-in endpoint option, 5-minute refresh, and zero leaks.
Run: python3 -m unittest tests/test_adc.py"""

import http.server
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI, reply  # noqa: E402
from test_hoplon import G, Tmp  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTRIB_SCRIPT = os.path.join(REPO, "contrib", "gcp-adc-token")


class MockMetadataServer:
    """Loopback HTTP server mimicking a GCP metadata/key service for offline tests."""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.seen = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                outer.seen.append({"path": self.path, "headers": hdrs})
                status, extra_headers, body = outer.handler_fn(self.path, hdrs)
                self.send_response(status)
                for k, v in extra_headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.srv.server_address[1]}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=5)


def make_script(path, body, mode=0o755):
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    os.chmod(path, mode)
    return path


class TestAdcEndpoint(Tmp):
    def ep(self, **extra):
        data = {"name": "gcp", "base_url": "https://llm.example/v1", "model": "m", **extra}
        return G.Endpoint(data, "gcp.json")

    def test_adc_is_opt_in_and_strictly_validated(self):
        default_ep = self.ep()
        self.assertFalse(default_ep.adc)
        self.assertIn("none", default_ep.key_source()[0])

        enabled = self.ep(adc=True)
        self.assertTrue(enabled.adc)
        src, flagged = enabled.key_source()
        self.assertFalse(flagged)
        self.assertIn("Google Cloud ADC", src)
        self.assertIn("5 min", src)
        summary, sflag = enabled.summary()
        self.assertFalse(sflag)
        self.assertIn("key from: Google Cloud ADC", summary)

        for bad in ("true", "false", 1, 0, None, {}, []):
            with self.assertRaisesRegex(G.HoplonError, "'adc' must be true or false"):
                self.ep(adc=bad)

    def test_adc_is_mutually_exclusive_with_key_env_and_key_file(self):
        with self.assertRaisesRegex(G.HoplonError, "at most one of key_env, key_file, or adc"):
            self.ep(adc=True, key_env="SOME_KEY")
        with self.assertRaisesRegex(G.HoplonError, "at most one of key_env, key_file, or adc"):
            self.ep(adc=True, key_file="/tmp/some-key")
        with self.assertRaisesRegex(G.HoplonError, "at most one of key_env, key_file, or adc"):
            self.ep(key_env="SOME_KEY", key_file="/tmp/some-key")
        # adc=False does not conflict with key_env
        ep = self.ep(adc=False, key_env="SOME_KEY")
        self.assertFalse(ep.adc)
        self.assertEqual(ep.key_env, "SOME_KEY")


class TestContribScript(unittest.TestCase):
    def run_script(self, env):
        clean = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}
        return subprocess.run([CONTRIB_SCRIPT], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=clean, text=True, timeout=10)

    def test_requires_metadata_host_env_var_nothing_hardcoded(self):
        r = self.run_script({})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertIn("HOPLON_ADC_METADATA_HOST", r.stderr)

    def test_fetches_token_with_metadata_flavor_and_env_options(self):
        tok = "ya29.test-token-value-1234567890abcdef"

        def handler(path, hdrs):
            if hdrs.get("metadata-flavor") != "Google":
                return 403, {}, b"missing flavor"
            body = json.dumps({"access_token": tok, "expires_in": 3599, "token_type": "Bearer"}).encode()
            return 200, {"Content-Type": "application/json"}, body

        with MockMetadataServer(handler) as srv:
            # HOPLON_ADC_METADATA_HOST works and ignores ambient proxy env vars
            r = self.run_script({
                "HOPLON_ADC_METADATA_HOST": srv.host,
                "http_proxy": "http://127.0.0.1:1",
                "HTTP_PROXY": "http://127.0.0.1:1",
                "all_proxy": "http://127.0.0.1:1",
            })
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout, tok + "\n")
            self.assertEqual(r.stderr, "")
            self.assertEqual(srv.seen[-1]["path"], "/computeMetadata/v1/instance/service-accounts/default/token")
            self.assertEqual(srv.seen[-1]["headers"].get("metadata-flavor"), "Google")

            # GCE_METADATA_HOST fallback + custom account & scopes
            r2 = self.run_script({
                "GCE_METADATA_HOST": srv.host,
                "HOPLON_ADC_SERVICE_ACCOUNT": "worker@proj.iam.gserviceaccount.com",
                "HOPLON_ADC_SCOPES": "https://www.googleapis.com/auth/cloud-platform",
            })
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(r2.stdout, tok + "\n")
            self.assertIn("worker%40proj.iam.gserviceaccount.com/token?scopes=", srv.seen[-1]["path"])

    def test_refuses_redirects_bad_inputs_and_never_leaks_body_on_error(self):
        secret_body = b'{"error": "super-secret-body-999", "access_token": "ya29.leaked-body-secret-123456"}'

        # Redirect refused
        with MockMetadataServer(lambda p, h: (302, {"Location": "http://127.0.0.1:1/steal"}, secret_body)) as srv:
            r = self.run_script({"HOPLON_ADC_METADATA_HOST": srv.host})
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(r.stdout, "")
            self.assertIn("redirect", r.stderr.lower())
            self.assertNotIn("super-secret-body-999", r.stderr)
            self.assertNotIn("ya29.leaked-body-secret", r.stderr)

        # HTTP error does not echo body
        with MockMetadataServer(lambda p, h: (500, {}, secret_body)) as srv:
            r = self.run_script({"HOPLON_ADC_METADATA_HOST": srv.host})
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("HTTP 500", r.stderr)
            self.assertNotIn("super-secret-body-999", r.stderr)
            self.assertNotIn("ya29.leaked-body-secret", r.stderr)

        # Malformed token (newline / header injection) rejected without echoing token
        bad_tok = "ya29.goodpart\r\nX-Injected: bad"
        with MockMetadataServer(lambda p, h: (200, {}, json.dumps({"access_token": bad_tok}).encode())) as srv:
            r = self.run_script({"HOPLON_ADC_METADATA_HOST": srv.host})
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(r.stdout, "")
            self.assertNotIn("ya29.goodpart", r.stderr)

        # Invalid env inputs rejected
        for bad_env in (
            {"HOPLON_ADC_METADATA_HOST": "http://127.0.0.1:80"},
            {"HOPLON_ADC_METADATA_HOST": "127.0.0.1/path"},
            {"HOPLON_ADC_METADATA_HOST": "user@127.0.0.1"},
            {"HOPLON_ADC_METADATA_HOST": "127.0.0.1:80", "HOPLON_ADC_SERVICE_ACCOUNT": "../other"},
            {"HOPLON_ADC_METADATA_HOST": "127.0.0.1:80", "HOPLON_ADC_TIMEOUT": "999"},
        ):
            r = self.run_script(bad_env)
            self.assertNotEqual(r.returncode, 0, bad_env)
            self.assertEqual(r.stdout, "")


class TestAdcScriptTrust(Tmp):
    def test_refuses_symlink_non_executable_and_writable_script(self):
        contrib = self.path("contrib")
        os.makedirs(contrib, mode=0o755)
        script = os.path.join(contrib, "gcp-adc-token")

        with mock.patch.object(G, "bundled_dir", return_value=None):
            with self.assertRaisesRegex(G.HoplonError, "not found"):
                G._trusted_adc_script()

        with mock.patch.object(G, "bundled_dir", return_value=contrib):
            with self.assertRaisesRegex(G.HoplonError, "not found"):
                G._trusted_adc_script()

            # Non-executable
            make_script(script, "#!/bin/sh\necho ok\n", mode=0o600)
            with self.assertRaisesRegex(G.HoplonError, "not executable"):
                G._trusted_adc_script()

            # World/group writable
            os.chmod(script, 0o775)
            with self.assertRaisesRegex(G.HoplonError, "writable"):
                G._trusted_adc_script()

            # Symlink refused
            target = make_script(self.path("real-script"), "#!/bin/sh\necho ok\n", mode=0o755)
            os.unlink(script)
            os.symlink(target, script)
            with self.assertRaisesRegex(G.HoplonError, "regular file"):
                G._trusted_adc_script()

            # Valid script in safe dir passes
            os.unlink(script)
            make_script(script, "#!/bin/sh\necho ok\n", mode=0o755)
            self.assertEqual(G._trusted_adc_script(), os.path.realpath(script))

            # World-writable non-sticky parent directory refused
            os.chmod(contrib, 0o777)
            self.addCleanup(os.chmod, contrib, 0o755)
            with self.assertRaisesRegex(G.HoplonError, "writable"):
                G._trusted_adc_script()


class TestAdcScriptExecution(Tmp):
    def test_minimal_env_and_no_token_leak_on_error(self):
        # Verify minimal env: ADC_ENV_VARS forwarded, proxies/LD_*/secrets stripped
        dump = self.path("dump-env")
        make_script(dump, "#!/usr/bin/env python3\nimport json, os, base64\n"
                          "print(base64.urlsafe_b64encode(json.dumps(dict(os.environ)).encode()).decode())\n")
        extra_env = {
            "HOPLON_ADC_METADATA_HOST": "127.0.0.1:1234",
            "HOPLON_ADC_SERVICE_ACCOUNT": "svc",
            "HTTP_PROXY": "http://evil.proxy:8080",
            "https_proxy": "http://evil.proxy:8080",
            "LD_PRELOAD": "/tmp/evil.so",
            "PYTHONPATH": "/tmp/evil",
            "OPENAI_API_KEY": "sk-should-never-be-forwarded-123456",
        }
        with mock.patch.dict(os.environ, extra_env, clear=False):
            raw = G._run_adc_script(dump)
        import base64
        seen = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
        self.assertEqual(seen.get("HOPLON_ADC_METADATA_HOST"), "127.0.0.1:1234")
        self.assertEqual(seen.get("HOPLON_ADC_SERVICE_ACCOUNT"), "svc")
        self.assertEqual(seen.get("PYTHONNOUSERSITE"), "1")
        for forbidden in ("HTTP_PROXY", "https_proxy", "LD_PRELOAD", "PYTHONPATH", "OPENAI_API_KEY"):
            self.assertNotIn(forbidden, seen)

        # Invalid multiline token on stdout is NEVER echoed in error message
        bad_out = self.path("bad-out")
        make_script(bad_out, "#!/bin/sh\nprintf 'ya29.secret-line-one-1234567890\\nline2\\n'\n")
        with self.assertRaises(G.HoplonError) as cm:
            G._run_adc_script(bad_out)
        self.assertNotIn("ya29.secret-line-one", str(cm.exception))

        # Non-zero exit redacts any token in stderr and never echoes stdout
        fail_script = self.path("fail")
        make_script(fail_script, "#!/bin/sh\nprintf 'ya29.stdout-secret-123456789012345\\n'\n"
                                 "printf 'failed with ya29.stderr-secret-123456789012345\\n' >&2\nexit 2\n")
        with self.assertRaises(G.HoplonError) as cm:
            G._run_adc_script(fail_script)
        self.assertNotIn("stdout-secret", str(cm.exception))
        self.assertNotIn("stderr-secret", str(cm.exception))
        self.assertIn("[REDACTED gcp access token]", str(cm.exception))

        # Oversized stdout rejected
        big = self.path("big")
        make_script(big, "#!/usr/bin/env python3\nimport sys\nsys.stdout.write('a' * 50000)\n")
        with self.assertRaisesRegex(G.HoplonError, "size limit"):
            G._run_adc_script(big)

        # Timeout kills the process group promptly
        slow = self.path("slow")
        make_script(slow, "#!/bin/sh\nsleep 30\n")
        t0 = time.monotonic()
        with mock.patch.object(G, "ADC_TIMEOUT", 0.3):
            with self.assertRaisesRegex(G.HoplonError, "timed out"):
                G._run_adc_script(slow)
        self.assertLess(time.monotonic() - t0, 3.0)


class TestAdcClientRefresh(Tmp):
    def test_refreshes_after_five_minutes_and_masks_rotated_tokens(self):
        tokens = [
            "ya29.first-adc-token-1111111111111111",
            "ya29.second-adc-token-2222222222222222",
            "ya29.third-adc-token-3333333333333333",
        ]
        counter = {"n": 0}
        now = {"t": 1000.0}

        def handler(path, hdrs):
            idx = min(counter["n"], len(tokens) - 1)
            counter["n"] += 1
            body = json.dumps({"access_token": tokens[idx], "expires_in": 3599, "token_type": "Bearer"}).encode()
            return 200, {"Content-Type": "application/json"}, body

        with MockMetadataServer(handler) as meta, FakeAPI([
            reply("one"), reply("two"), reply("three"), reply("four"),
        ]) as api:
            ep = G.Endpoint({"name": "gcp", "base_url": api.url, "model": "m", "adc": True,
                             "params": {"stream": False}}, "gcp.json")
            with mock.patch.dict(os.environ, {"HOPLON_ADC_METADATA_HOST": meta.host}, clear=False):
                with mock.patch.object(G.time, "monotonic", side_effect=lambda: now["t"]):
                    cl = G.Client(ep)
                    cl._clock = lambda: now["t"]
                    self.assertEqual(counter["n"], 1)
                    self.assertEqual(cl._key, tokens[0])

                    # t=0 and t=299s: reuse initial token
                    cl.chat([{"role": "user", "content": "hi"}], None, lambda t: None)
                    now["t"] = 1299.0
                    cl.chat([{"role": "user", "content": "hi2"}], None, lambda t: None)
                    self.assertEqual(counter["n"], 1)
                    self.assertEqual(api.requests[0]["headers"].get("Authorization"), f"Bearer {tokens[0]}")
                    self.assertEqual(api.requests[1]["headers"].get("Authorization"), f"Bearer {tokens[0]}")

                    # t=300s (5 minutes): refreshes automatically
                    now["t"] = 1300.0
                    cl.chat([{"role": "user", "content": "hi3"}], None, lambda t: None)
                    self.assertEqual(counter["n"], 2)
                    self.assertEqual(api.requests[2]["headers"].get("Authorization"), f"Bearer {tokens[1]}")

                    # t=600s (next 5 minutes): refreshes again
                    now["t"] = 1600.0
                    cl.chat([{"role": "user", "content": "hi4"}], None, lambda t: None)
                    self.assertEqual(counter["n"], 3)
                    self.assertEqual(api.requests[3]["headers"].get("Authorization"), f"Bearer {tokens[2]}")

                # Trace never exposes any token
                trace_blob = json.dumps(list(cl.trace))
                for tok in tokens:
                    self.assertNotIn(tok, trace_blob)

                # Environment was never polluted with any token
                for tok in tokens:
                    self.assertNotIn(tok, os.environ.values())

                # Both current and previously rotated tokens stay masked via Client.secrets() and Gate.secrets()
                self.assertEqual(set(cl.secrets()), set(tokens))
                gate = type("FakeGate", (G.Gate,), {})()
                gate.client = cl
                gate.work = None
                self.assertEqual(set(gate.secrets()), set(tokens))

                sample = f"old={tokens[0]} mid={tokens[1]} cur={tokens[2]} other=ya29.standalone-other-token-9999999"
                masked, counts = G.redact(sample, gate.secrets())
                for tok in tokens:
                    self.assertNotIn(tok, masked)
                self.assertNotIn("ya29.standalone-other-token", masked)
                self.assertEqual(counts.get("endpoint key"), 3)
                self.assertEqual(counts.get("gcp access token"), 1)

    def test_retries_once_on_http_401_with_fresh_token(self):
        class AuthChatServer:
            def __init__(self, expected_bearer):
                self.expected = expected_bearer
                self.seen_auth = []
                outer = self

                class Handler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, *a):
                        pass

                    def do_POST(self):
                        n = int(self.headers.get("Content-Length", 0))
                        self.rfile.read(n)
                        auth = self.headers.get("Authorization")
                        outer.seen_auth.append(auth)
                        if outer.expected and auth == outer.expected:
                            data = json.dumps({"choices": [{"message": {"role": "assistant", "content": "recovered"}}]}).encode()
                            self.send_response(200)
                        else:
                            data = json.dumps({"error": "expired"}).encode()
                            self.send_response(401)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)

                self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
                self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
                self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)

            def __enter__(self):
                self.thread.start()
                return self

            def __exit__(self, *a):
                self.srv.shutdown()
                self.srv.server_close()
                self.thread.join(timeout=5)

        tokens = iter(["ya29.expired-early-token-111111111111", "ya29.fresh-retry-token-222222222222"])
        with AuthChatServer("Bearer ya29.fresh-retry-token-222222222222") as api:
            ep = G.Endpoint({"name": "gcp", "base_url": api.url, "model": "m", "adc": True,
                             "params": {"stream": False}}, "gcp.json")
            with mock.patch.object(G.Endpoint, "key", side_effect=lambda self=None: next(tokens)):
                cl = G.Client(ep)
                msg, _ = cl.chat([{"role": "user", "content": "go"}], None, lambda t: None)
            self.assertEqual(msg["content"], "recovered")
            self.assertEqual(api.seen_auth, [
                "Bearer ya29.expired-early-token-111111111111",
                "Bearer ya29.fresh-retry-token-222222222222",
            ])

        # Persistent 401 only retries once (no infinite loop)
        more = iter(["ya29.bad-1-1111111111111111111111111", "ya29.bad-2-2222222222222222222222222"])
        with AuthChatServer(None) as api:
            ep = G.Endpoint({"name": "gcp", "base_url": api.url, "model": "m", "adc": True,
                             "params": {"stream": False}}, "gcp.json")
            with mock.patch.object(G.Endpoint, "key", side_effect=lambda self=None: next(more)):
                cl = G.Client(ep)
                with self.assertRaises(G.HoplonError) as cm:
                    cl.chat([{"role": "user", "content": "go"}], None, lambda t: None)
            self.assertEqual(cm.exception.code, G.EXIT_API)
            self.assertEqual(len(api.seen_auth), 2)

    def test_notifier_and_sandbox_strip_adc_env_vars(self):
        adc_env = {k: f"val-{k}" for k in G.ADC_ENV_VARS}
        with mock.patch.dict(os.environ, adc_env, clear=False):
            # Sandbox apptainer env strips ADC_ENV_VARS
            box = G.Sandbox({"engine": "apptainer", "image": None, "timeout": 30, "network": False},
                            self.tmp, lambda m: None)
            aenv = box._apptainer_env(command="echo hi", guard="g")
            for k in G.ADC_ENV_VARS:
                self.assertNotIn(k, aenv)

            # Notifier strips ADC_ENV_VARS when launching notify hook
            home = self.path("home")
            cfg = G.Config(home)
            cfg.ensure()
            hooks_dir = os.path.join(home, "hooks")
            os.makedirs(hooks_dir, mode=0o700, exist_ok=True)
            hook = make_script(os.path.join(hooks_dir, "notify"), "#!/bin/sh\nexit 0\n", mode=0o700)
            cfg.set_blessed(hook, {"kind": "hook", "name": "notify", "hash": G.hash_file(hook), "blessed_at": G.now()})
            ep = G.Endpoint({"name": "gcp", "base_url": "https://llm.example/v1", "model": "m", "adc": True}, "g.json")
            fake_eng = type("E", (), {
                "cfg": cfg, "endpoint": ep, "session": type("S", (), {"id": "s1"})(),
                "sandbox": None, "audit": cfg.audit, "work": None,
                "ui": type("U", (), {"notice": lambda *a: None})(),
            })()
            captured = {}

            def fake_popen(argv, **kw):
                captured["env"] = kw.get("env", {})
                p = mock.MagicMock()
                p.stdin = mock.MagicMock()
                p.wait.return_value = 0
                return p

            with mock.patch.object(G.subprocess, "Popen", side_effect=fake_popen):
                G.Notifier(fake_eng).fire("reply")
            for k in G.ADC_ENV_VARS:
                self.assertNotIn(k, captured["env"])


if __name__ == "__main__":
    unittest.main()
