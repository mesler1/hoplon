"""A known-good answer to the gpu-panel task, so tests/test_bench.py can show that check.sh passes it."""

import os
import subprocess
import sys
import time

import panelkit as pk

GPU = "index,name,uuid,utilization.gpu,memory.used,memory.total,temperature.gpu"
APPS = "pid,process_name,used_memory,gpu_uuid"
EVERY = 2.0


def query(kind, fields):
    out = subprocess.run(["nvidia-smi", f"--query-{kind}={fields}", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, timeout=10)
    if out.returncode:
        raise RuntimeError((out.stdout + out.stderr).strip().splitlines()[0] if (out.stdout + out.stderr).strip()
                           else f"nvidia-smi ended with code {out.returncode}")
    names = fields.split(",")
    return [dict(zip(names, (v.strip() for v in line.split(", ")))) for line in out.stdout.splitlines() if line]


def known(v):
    return v if v and v != "[N/A]" else "?"


class Gpu(pk.Panel):
    def __init__(self):
        super().__init__("gpu")
        self.gpus, self.apps, self.problem, self.last = [], [], None, 0.0
        self.refresh()

    def refresh(self):
        self.last = time.monotonic()
        try:
            self.gpus, self.apps, self.problem = query("gpu", GPU), query("compute-apps", APPS), None
        except FileNotFoundError:
            self.gpus, self.apps, self.problem = [], [], "nvidia-smi isn't installed"
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
            self.gpus, self.apps, self.problem = [], [], f"nvidia-smi failed: {e}"
        self.context(self.stats())

    def tick(self):
        if time.monotonic() - self.last >= EVERY:
            self.refresh()

    def stats(self, args=None):
        if self.problem:
            return self.problem
        out = [f"GPU {g['index']} {g['name']}: {known(g['utilization.gpu'])}% busy, "
               f"{known(g['memory.used'])}/{known(g['memory.total'])} MiB, {known(g['temperature.gpu'])} C"
               for g in self.gpus]
        out += [f"process {a['pid']} {a['process_name']}: {known(a['used_memory'])} MiB" for a in self.apps]
        return "\n".join(out) or "no GPUs"

    def lines(self, w):
        if self.problem:
            return [[("GPU", pk.ACCENT)], [(self.problem, pk.RISK)]]
        out = []
        for g in self.gpus:
            out.append([(f"{g['index']} {g['name'].replace('NVIDIA ', '')}", pk.ACCENT)])
            out.append(f"  {known(g['utilization.gpu'])}%  {known(g['memory.used'])}/{known(g['memory.total'])} MiB")
        out.append([("PID     PROCESS", pk.QUIET)])
        for a in self.apps:
            out.append(f"{a['pid']:>7} {os.path.basename(a['process_name'])[:14]} {known(a['used_memory'])}M")
        return out


panel = Gpu()
panel.offer("stats", "The GPUs' utilization and memory, and the processes using them", panel.stats)

if __name__ == "__main__":
    sys.exit(pk.run(panel))
