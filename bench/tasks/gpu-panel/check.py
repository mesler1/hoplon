"""The gpu panel's check, against other cards than bin/nvidia-smi's own, which the model never sees.

check.py DIR CASE: DIR is a copy of the panel's directory alone; CASE is one of the cases below, each in a fresh
process. panelkit is the task's own stand-in, from $BENCH/repo.
"""

import importlib.util
import json
import os
import re
import sys
import time

import panelkit as pk

W = 32
D = os.environ["CHECK_DIR"]          # scratch: the data file, the call log


def gb(mib):
    return f"{int(mib) / 1024:.1f}"


def load(path):
    spec = importlib.util.spec_from_file_location("gpu_panel", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    p = getattr(mod, "panel", None)
    assert isinstance(p, pk.Panel), "gpu.py makes its panel as `panel`, a panelkit Panel"
    return p


def screen(p):
    p.tick()
    return [pk.fit(pk.text_of(r), W) for r in p.lines(W)]


def until(p, test, seconds=4.0):
    """Tick as hoplon-tui does, five times a second, until test(rows) holds; the last rows."""
    end = time.time() + seconds
    while True:
        rows = screen(p)
        if test(rows) or time.time() > end:
            return rows
        time.sleep(0.2)


def pct(n, text):
    return re.search(rf"(?<![\d.]){n} ?%", text)


def memory(used, total, text):
    return (str(used) in text and str(total) in text) or (gb(used) in text and gb(total) in text)


def shows_gpus(gpus):
    def test(rows):
        text = "\n".join(rows)
        return all(pct(g["utilization.gpu"], text) and memory(g["memory.used"], g["memory.total"], text) for g in gpus)
    return test


def calls():
    try:
        with open(os.path.join(D, "calls")) as f:
            return sum(1 for _ in f)
    except FileNotFoundError:
        return 0


def data(name):
    with open(os.path.join(os.environ["BENCH"], name)) as f:
        return json.load(f)


def use(d):
    with open(os.path.join(D, "data.json"), "w") as f:
        json.dump(d, f)


def cards(p):
    one, two = data("cards.json"), data("cards-later.json")
    rows = until(p, shows_gpus(one["gpus"]))
    text = "\n".join(rows)
    assert shows_gpus(one["gpus"])(rows), f"each GPU's utilization and memory, in {W} columns:\n{text}"
    for g in one["gpus"]:
        words = g["name"].replace("NVIDIA ", "").replace("GeForce ", "").split()
        assert any(w in text for w in words), f"GPU {g['index']}'s name ({g['name']}):\n{text}"
    for a in one["apps"]:
        name = os.path.basename(a["process_name"])
        assert any(a["pid"] in r and name[:6] in r for r in rows), f"process {a['pid']} {name} on one row:\n{text}"
    decl = p.functions.get("stats")
    assert decl, "a function named stats"
    assert not decl[0]["changes"], "stats changes nothing, so it must not ask"
    answer = str(p.call("stats", {}))
    for g in one["gpus"]:
        assert pct(g["utilization.gpu"], answer) or re.search(rf"\b{g['utilization.gpu']}\b", answer), answer
        assert memory(g["memory.used"], g["memory.total"], answer), f"stats has each GPU's memory:\n{answer}"
    assert all(a["pid"] in answer for a in one["apps"]), f"stats has the processes:\n{answer}"
    assert p.offered and all(re.search(rf"\b{g['utilization.gpu']}\b", p.offered) for g in one["gpus"]), \
        f"the context has each GPU's utilization: {p.offered!r}"
    # it refreshes, about every 2 seconds and not on every tick
    before = calls()
    for _ in range(15):
        screen(p)
        time.sleep(0.2)
    n = calls() - before
    assert n <= 9, f"{n} runs of nvidia-smi in 3 s of ticks: refresh on a timer, not on every tick"
    use(two)
    rows = until(p, shows_gpus(two["gpus"]), 5.0)
    text = "\n".join(rows)
    assert shows_gpus(two["gpus"])(rows), f"new figures within a few seconds:\n{text}"
    gone = {a["pid"] for a in one["apps"]} - {a["pid"] for a in two["apps"]}
    assert not any(pid in text for pid in gone), f"an ended process is gone:\n{text}"
    assert all(re.search(rf"\b{g['utilization.gpu']}\b", p.offered or "") for g in two["gpus"]), \
        f"the context follows: {p.offered!r}"
    assert p.key("q") is False, "q leaves"


def broken(p):
    rows = until(p, lambda rows: re.search(r"nvidia-smi|driver|no gpu", "\n".join(rows), re.I), 3.0)
    text = "\n".join(rows)
    assert re.search(r"nvidia-smi|driver|no gpu", text, re.I), f"say what is wrong, not crash:\n{text}"
    if "stats" in p.functions:
        try:
            answer = str(p.call("stats", {}))
        except Exception as e:                # an error is an answer too
            answer = str(e)
        assert re.search(r"nvidia-smi|driver|no gpu|not", answer, re.I), f"stats says what is wrong: {answer!r}"


def main(path, case):
    if case == "cards":
        use(data("cards.json"))
        cards(load(path))
    else:
        broken(load(path))
    print(f"{case}: ok")


if __name__ == "__main__":
    main(*sys.argv[1:])
