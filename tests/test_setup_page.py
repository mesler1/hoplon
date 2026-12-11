"""docs/setup.html, the page that helps you write an endpoint and a profile, says what hoplon accepts: its rules are
the code's, its presets and starting profiles make files hoplon takes, and what its form makes is parsed by hoplon's
own Endpoint and Profile. The page's checks run in node where it is installed.

Run: python3 -m unittest tests.test_setup_page
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from test_hoplon import G  # noqa: E402

PAGE = os.path.join(REPO, "docs", "setup.html")
NODE = shutil.which("node")


def page():
    with open(PAGE, encoding="utf-8") as f:
        return f.read()


def block(name):
    m = re.search(rf'<script type="application/json" id="{name}">(.*?)</script>', page(), re.S)
    return json.loads(m.group(1))


def core_source():
    text = page()
    return text[text.index("/* core:start"):text.index("/* core:end */")]


def run_core(calls):
    """Each call is (function, argument...): the page's own hoplonCore, run in node; the results, in order."""
    script = (core_source() + "\nconst input = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
              "\nconst core = hoplonCore(input.rules);"
              "\nconsole.log(JSON.stringify(input.calls.map(([fn, ...args]) => core[fn](...args))));")
    r = subprocess.run([NODE, "-e", script], input=json.dumps({"rules": block("hoplon-rules"), "calls": calls}),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


class TestRules(unittest.TestCase):
    """The page's rules are the code's."""

    def setUp(self):
        self.r = block("hoplon-rules")

    def test_patterns(self):
        self.assertEqual(self.r["name"], f"^{G.NAME_RE.pattern}$")
        self.assertEqual(self.r["env"], f"^{G.ENV_NAME_RE.pattern}$")
        self.assertEqual(self.r["alias"], f"^{G.ALIAS_NAME.pattern}$")
        self.assertEqual(self.r["model"], f"^{G.MODEL_ID.pattern}$")
        self.assertEqual(self.r["header"], G.HEADER_NAME.pattern)
        self.assertEqual(tuple(self.r["remote_image_schemes"]), G.REMOTE_IMAGE_SCHEMES)
        with open(os.path.join(REPO, "hoplon_core", "sandbox.py"), encoding="utf-8") as f:
            self.assertIn(f're.fullmatch(r"{self.r["image"][1:-1]}", img)', f.read())

    def test_keys(self):
        self.assertEqual(self.r["endpoint_keys"], sorted(G.ENDPOINT_KEYS))
        self.assertEqual(self.r["profile_keys"], sorted(G.PROFILE_KEYS))

    def test_ranges_and_defaults(self):
        self.assertEqual(tuple(self.r["timeout"]), G.TIMEOUT_RANGE)
        self.assertEqual(self.r["context_limit"], [1, G.CONTEXT_LIMIT_MAX])
        self.assertEqual(self.r["default_context_limit"], G.DEFAULT_CONTEXT_LIMIT)
        self.assertEqual(self.r["min_interval"], [0, G.MIN_INTERVAL_MAX])
        self.assertEqual(self.r["work_steps"], [1, G.WORK_STEPS_MAX])
        self.assertEqual(self.r["default_work_steps"], G.WORK_STEPS)
        self.assertEqual(self.r["work_time"], [60, G.WORK_TIME_MAX])
        self.assertEqual(self.r["default_work_time"], G.WORK_TIME)
        self.assertEqual(self.r["default_sandbox_timeout"], G.SANDBOX_TIMEOUT)
        ep = G.Endpoint({"name": "e", "base_url": "https://x.example/v1", "model": "m"}, "e.json")
        self.assertEqual(ep.timeout, self.r["default_timeout"])
        lo, hi = self.r["sandbox_timeout"]
        for ok in (lo, hi):
            G.parse_sandbox({"timeout": ok}, "p.json")
        for bad in (lo - 1, hi + 1):
            with self.assertRaises(G.HoplonError):
                G.parse_sandbox({"timeout": bad}, "p.json")


class TestPresets(unittest.TestCase):
    def test_every_provider_makes_an_endpoint_hoplon_accepts(self):
        presets = block("hoplon-presets")
        self.assertEqual(len({p["id"] for p in presets}), len(presets))
        for p in presets:
            with self.subTest(preset=p["id"]):
                self.assertTrue(G.NAME_RE.fullmatch(p["id"]))
                data = {"name": p["id"], "base_url": p["base_url"] or "https://llm.example/v1", "model": "some-model"}
                if p.get("key_env"):
                    data["key_env"] = p["key_env"]
                G.Endpoint(data, p["id"] + ".json")
                self.assertEqual(p.get("local", False), p["base_url"].startswith("http://127.0.0.1:"))
                if not p.get("local"):
                    self.assertTrue(p["base_url"] == "" or p["base_url"].startswith("https://"))

    def test_the_bundled_profiles_are_offered_as_they_are(self):
        starters = {s["id"]: s["profile"] for s in block("hoplon-starters")}
        for name in ("coder", "sandbox-worker"):
            with self.subTest(profile=name):
                with open(os.path.join(REPO, "profiles", name + ".json"), encoding="utf-8") as f:
                    self.assertEqual(starters[name], json.load(f))

    def test_every_starting_profile_with_a_name_is_accepted(self):
        for s in block("hoplon-starters"):
            if s["profile"].get("name"):
                with self.subTest(starter=s["id"]):
                    G.Profile(s["profile"], s["id"] + ".json")


class TestNoOutsideResources(unittest.TestCase):
    def test_it_loads_nothing_from_anywhere(self):
        text = page()
        self.assertNotRegex(text, r'<script[^>]+src=|<link[^>]+href=|@import|url\(\s*["\']?https?:')
        self.assertNotIn("fetch(", text)
        self.assertNotIn("XMLHttpRequest", text)
        self.assertIn("default-src 'none'", text)


@unittest.skipUnless(NODE, "node is not installed")
class TestTheForm(unittest.TestCase):
    """What the page makes from a form, parsed by hoplon itself; and what hoplon refuses, the page refuses too."""

    FULL_ENDPOINT = {
        "name": "together", "base_url": "https://api.together.xyz/v1/", "key_mode": "env", "key_env": "TOGETHER_API_KEY",
        "model": "medium", "aliases": {"low": "small/model-8b", "medium": "org/model-32b", "high": "org/model-235b"},
        "context_limit": "131072", "timeout": "300", "vision": True, "description": "Together, three sizes",
        "min_interval": "0.5", "allow_http": False, "proxy": "http://proxy.example:3128", "ca_bundle": "/etc/ca.crt",
        "params": '{"temperature": 0.6, "top_p": 0.95}', "headers": '{"X-Team": "research"}'}

    FULL_PROFILE = {
        "name": "worker", "description": "d", "endpoint": "together", "model": "high", "persona": "Be careful.",
        "skills": "bash, rust", "skills_set": True, "tools": "slurm", "coding": True, "edits": "approved-files",
        "read_only": "*.h5\ndata/raw/\n", "sandbox": "image", "engine": "apptainer", "image": "/opt/images/dev.sif",
        "network": False, "sandbox_timeout": "600", "work": True, "test": "make test", "steps": "30",
        "minutes": "90", "planner_model": "high", "planner_endpoint": "big", "agents_ask": False,
        "agents_listed": True, "agents_endpoints": "big, other"}

    def test_a_full_endpoint_is_accepted(self):
        [r] = run_core([["endpoint", self.FULL_ENDPOINT]])
        self.assertEqual(r["errors"], [])
        ep = G.Endpoint(r["obj"], "together.json")
        self.assertEqual((ep.base_url, ep.model, ep.timeout, ep.context_limit), (
            "https://api.together.xyz/v1", "org/model-32b", 300.0, 131072))
        self.assertEqual(set(r["obj"]) - G.ENDPOINT_KEYS, set())

    def test_a_local_server_needs_no_key(self):
        [r] = run_core([["endpoint", {"name": "vllm", "base_url": "http://127.0.0.1:8000/v1", "key_mode": "none",
                                      "model": "m"}]])
        self.assertEqual((r["errors"], r["warnings"]), ([], []))
        G.Endpoint(r["obj"], "vllm.json")

    def test_a_full_profile_is_accepted(self):
        [r] = run_core([["profile", self.FULL_PROFILE]])
        self.assertEqual(r["errors"], [])
        p = G.Profile(r["obj"], "worker.json")
        self.assertEqual((p.skills, p.sandbox["image"], p.work["time_limit"], p.work["steps_per_item"], p.agents),
                         (["bash", "rust"], "/opt/images/dev.sif", 5400, 30,
                          {"ask": False, "endpoints": ["big", "other"], "listed_models": True}))

    def test_what_hoplon_refuses_the_page_refuses(self):
        base = {"name": "e", "base_url": "https://x.example/v1", "key_mode": "env", "key_env": "K", "model": "m"}
        endpoints = [
            dict(base, name="bad name"),
            dict(base, base_url="http://10.0.0.5:8000/v1"),
            dict(base, key_env="MY-KEY"),
            dict(base, timeout="0"),
            dict(base, timeout="3601"),
            dict(base, context_limit="0"),
            dict(base, min_interval="301"),
            dict(base, params='{"model": "x"}'),
            dict(base, params='{"stream": "yes"}'),
            dict(base, headers='{"Authorization": "Bearer x"}'),
            dict(base, headers='{"bad header": "x"}'),
            dict(base, proxy="socks5://p:1080"),
        ]
        pbase = {"name": "p", "sandbox": "image", "engine": "auto", "coding": True}
        profiles = [
            {"name": "bad name"},
            dict(pbase, image="docker://alpine"),
            dict(pbase, image="../escape"),
            dict(pbase, engine="podman", image="/opt/dev.sif"),
            dict(pbase, image="ok:latest", sandbox_timeout="0"),
            dict(pbase, image="ok:latest", work=True, steps="501"),
            dict(pbase, image="ok:latest", work=True, minutes="0.5"),
            {"name": "p", "agents_endpoints": "not a name"},
        ]
        results = run_core([["endpoint", f] for f in endpoints] + [["profile", f] for f in profiles])
        for f, r in zip(endpoints + profiles, results):
            with self.subTest(form=f):
                self.assertNotEqual(r["errors"], [], "the page let this through")
        # and hoplon refuses the same values, given directly
        for data in ({"name": "e", "base_url": "http://10.0.0.5:8000/v1", "model": "m"},
                     {"name": "e", "base_url": "https://x/v1", "model": "m", "key_env": "MY-KEY"},
                     {"name": "e", "base_url": "https://x/v1", "model": "m", "timeout": 3601},
                     {"name": "e", "base_url": "https://x/v1", "model": "m", "params": {"model": "x"}},
                     {"name": "e", "base_url": "https://x/v1", "model": "m", "headers": {"Authorization": "x"}}):
            with self.subTest(hoplon=data), self.assertRaises(G.HoplonError):
                G.Endpoint(data, "e.json")

    def test_the_commands_write_a_private_file_holding_exactly_the_json(self):
        [r] = run_core([["endpoint", self.FULL_ENDPOINT]])
        text = json.dumps(r["obj"], indent=2)
        [cmds] = run_core([["shell", "endpoint", "together", text]])
        lines = cmds.split("\n")
        self.assertEqual(lines[-1], "hoplon --bless ~/.config/hoplon/endpoints/together.json")
        with tempfile.TemporaryDirectory() as home:
            subprocess.run(["bash", "-c", "\n".join(lines[:-1])], env={"HOME": home, "PATH": os.environ["PATH"]},
                           check=True, timeout=30)
            path = os.path.join(home, ".config", "hoplon", "endpoints", "together.json")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), r["obj"])

    def test_a_line_like_the_heredoc_marker_cant_end_it_early(self):
        [cmds] = run_core([["shell", "profile", "p", '{\n"persona": "x"\n}\nHOPLON_JSON']])
        self.assertIn("<<'HOPLON_JSON_'", cmds)


if __name__ == "__main__":
    unittest.main()
