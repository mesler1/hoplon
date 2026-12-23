#!/usr/bin/env python3
"""Run once as mike, in the box: writes the scripted model's endpoint and a profile into mike's hoplon config, blesses
both (the way the tests do, since `hoplon --bless` needs a person at a terminal), and makes the project folder the
session works in: a plain folder, not a git repository, so the work session runs in a temporary tree.

    setup.py [PORT]        PORT: where model.py listens (default 18080)"""

import importlib.machinery
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.environ.get("HOPLON_TREE") or ("/opt/hoplon" if os.path.isdir("/opt/hoplon") else os.path.join(HERE, "..", ".."))
port = sys.argv[1] if len(sys.argv) > 1 else "18080"

loader = importlib.machinery.SourceFileLoader("hoplon_mod", os.path.join(TREE, "hoplon"))
spec = importlib.util.spec_from_loader("hoplon_mod", loader)
G = importlib.util.module_from_spec(spec)
loader.exec_module(G)

home = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "hoplon")
cfg = G.Config(home)
files = {
    "endpoints/audit-model.json": {"name": "audit-model", "base_url": f"http://127.0.0.1:{port}/v1",
                                   "model": "audit-model", "context_limit": 100000},
    "profiles/auditor.json": {"name": "auditor", "endpoint": "audit-model", "coding": True, "sandbox": {},
                              "work": {"test": "python3 -c 'import calc'"}},
}
for rel, body in files.items():
    path = os.path.join(home, rel)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "w") as f:
        json.dump(body, f, indent=2)
    os.chmod(path, 0o600)
    kind = "endpoint" if "base_url" in body else "profile"
    cfg.set_blessed(path, {"kind": kind, "name": body["name"], "hash": G.hash_file(path)})

project = os.path.expanduser("~/project")
for rel, text in {
    "calc.py": "def add(a, b):\n    return a + b\n",
    "README": "A small calculator.\n",
    "lib/__init__.py": "",
}.items():
    path = os.path.join(project, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
print(f"mike: hoplon config in {home}, project in {project}")
