# Write an NVIDIA GPU panel for hoplon-tui

Write a hoplon-tui panel named gpu, in gpu/ (its panel.json and gpu.py), that shows this machine's NVIDIA GPUs in a
narrow pane. PANELS.md says how panels work, and panelkit.py is a stand-in for trying one here. This machine has no
GPU: bin/nvidia-smi stands in for the real program and answers the same queries (try PATH="$PWD/bin:$PATH"
nvidia-smi --help). The panel runs nvidia-smi from PATH, as it would on a real machine, and uses its query interface
(--query-gpu, --query-compute-apps, --format=csv).

The panel shows, in a pane 32 columns wide:

- each GPU: its index and name, its utilization as a percentage (such as 37%), and its memory used and total, in MiB
  (8123/24564 MiB) or in GiB with one decimal (7.9/24.0 GiB);
- the processes using the GPUs: each one's PID and program name (the name without its directory is enough) on one
  row, with its memory if it fits.

It also:

- refreshes about every 2 seconds, not on every tick: running nvidia-smi takes a while;
- offers the model a function named stats, which changes nothing (so it must not ask the user), answering with the
  same figures: each GPU's utilization and memory, and the processes; and sets the panel's context to a short summary
  of them, kept up to date;
- says so in the pane, and in what stats answers, when nvidia-smi isn't installed or fails (no driver, say), instead
  of crashing; a figure a card can't report comes back as [N/A], which it shows as unknown;
- leaves on q.

gpu.py makes the panel at import, as a variable named panel, and runs it only as a program
(if __name__ == "__main__": sys.exit(pk.run(panel))), so it can be tested. Standard library only; Python 3.10 or
newer. Add tests for it, and say in gpu/README.md how to install it (/panel install ./gpu).
