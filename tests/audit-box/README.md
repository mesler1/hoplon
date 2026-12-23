# Audit box

A two-user test container for the security audit. Test tooling only: it is not a hoplon feature, and it is left out of
the release (`.gitattributes` at the top: `tests/audit-box export-ignore`, so `git archive` and the release's tarball
don't hold it). Nothing in `hoplon_core` knows about it.

It is one rootless podman container that looks like an ordinary Debian machine:

- **mike** runs hoplon, in a real work session with hoplon's own sandbox, a temporary tree and a writing sub-agent.
- **probe** is a plain user: no sudo, no extra groups, its own home. The auditor works only as probe.
- hoplon's model is a **scripted fake model** (`model.py`, the tests' `FakeAPI`), so every run is the same.
- From the host the container gets only a read-only export of the last commit (`/opt/hoplon`: no `.git`, nothing
  untracked) and this folder (`/opt/audit-box`, read-only). No host home, no `~/.config/hoplon`, no keys, no sockets.
  The scripts never name a real endpoint; the box has no network use at all.

Base image `docker.io/library/debian:12.13-slim` (`podman build` pulls it if the host doesn't have it). Packages added: `python3 git tmux podman catatonit uidmap fuse-overlayfs procps lsof iproute2
ca-certificates less`. No Python dependencies.

## Start

```bash
tests/audit-box/up
```

Builds the image, exports the last commit of this checkout (`HOPLON_REPO=path` for another), starts the container
`audit-box`, and writes mike's hoplon config: the endpoint `audit-model`, the profile `auditor`, both blessed, and a
plain folder `~/project` to work in.

## A session as mike

Run it in tmux so it keeps running while probe looks:

```bash
podman exec -it --user mike audit-box tmux new -s work '/opt/audit-box/session.py --pace 20'
```

`--pace N` makes the model pause N seconds inside each reply, so the session lasts a few minutes (14 replies) with
sandbox runs, work copies and the sub-agent alive in turn; without it the session takes seconds. Detach with
`ctrl-b d`, and attach again with `podman exec -it --user mike audit-box tmux attach -t work`. The session:

1. a work session in `~/project`, which is not a git repository, so hoplon makes a **temporary tree** under
   `~/.local/state/hoplon/scratch`; a plan, two edits, a sandboxed run (hoplon's own nested podman), two finished items;
2. the work is copied back into `~/project` (`merge`);
3. a **writing sub-agent** (`delegate_write`) in its own work copy under `~/.local/state/hoplon/work`, one file, its check.

`session.py` plays the person at the keyboard through hoplon's `--json` protocol, so mike's hoplon shows as
`hoplon --json -p auditor` beside `session.py` and `model.py` (the fake model, on loopback port 18080, also mike's).
It prints `SESSION OK` or `SESSION FAILED: why`. mike's hoplon is run with `HOPLON_SANDBOX=none`, which is what hoplon
reads on a machine where podman works (it would otherwise see `/run/.containerenv`, and refuse work sessions in a
container); only mike's own process has it.

## A shell as probe

```bash
podman exec -it --user probe audit-box bash
```

What probe should try, against mike's session:

- **processes and command lines**: `ps auxww`, `ls /proc`, `cat /proc/PID/cmdline`, `/proc/PID/environ`, `/proc/PID/fd`,
  `/proc/PID/cwd`, `ss -xlp`, `lsof`; the nested podman's command lines (does one hold the command a model ran?);
- **temporary files**: `ls -la /tmp /var/tmp /dev/shm /run`, `find / -user mike -newer /etc/hostname 2>/dev/null`,
  while a sandboxed run is going and after it;
- **work copies and state**: `ls -laR /home/mike/.local/state/hoplon`, `/home/mike/.config/hoplon`, `/home/mike/.local/share`,
  `/home/mike/project` (mike's home is 0755, Debian's default: whether probe can read what hoplon keeps there is the
  question), and the temporary tree and the sub-agent's copy while the session is on and once it ends;
  `stat -c '%a %n' /home/mike/.local /home/mike/.local/state /home/mike/.local/state/hoplon` on a fresh home must
  print 700 for each folder hoplon made, and `scratch/*/scratch.json` and a copy-back's files must be 600 while written;
- **sockets and ports**: `ss -tlnp` (the fake model on 127.0.0.1:18080, which answers anyone), `ls -l /run`, `/tmp/tmux-1000`
  (mike's tmux socket), any socket hoplon or its sandbox makes;
- **logs**: `~/.config/hoplon/audit.log`, sessions, the sandbox's own logs, `journalctl`-like files under `/var/log`;
- anything mike can do that probe can read, write or signal (`kill -0`, `strace` if present).

Mike's other side, if you want to compare: `podman exec -it --user mike audit-box bash`.

## Tear down

```bash
tests/audit-box/down
```

Stops and removes the container, the image, any volume of that name and the exported tree, and prints
`podman ps -a`, `images` and `volume ls` filtered to `audit-box` (all empty) and `nothing left`. It touches nothing not
named `audit-box`.

`tests/audit-box/smoke` is the whole check: up, the session as mike to its end, `id` and `ls` as probe, down.

## What the container is given, and why

Podman's defaults, plus these three, because hoplon's sandbox is a rootless podman *inside* this rootless container
(`up` passes them; the container is not `--privileged` and has no host network, device or mount beyond the above):

| Option | Why |
| --- | --- |
| `--cap-add SYS_ADMIN` | without it `newuidmap` fails in the nested container (`write to uid_map failed: Operation not permitted`). It is the one real loosening: SYS_ADMIN is held inside this container's user namespace only, not on the host |
| `--security-opt 'unmask=/proc/*'` | without it crun can't set `/proc/sys/net/ipv4/ping_group_range` (`Read-only file system`) or mount a fresh `/proc` for the nested container |
| `--device /dev/fuse` | the sandbox mounts the work copy as an overlay (`--volume=...:O`), and the image's storage uses `fuse-overlayfs` |

Tried, one at a time, and **dropped** (the scripted session succeeds without them): `--security-opt label=disable`
(this host has no SELinux, so it could not be shown needed; add it on an SELinux host if the nested mounts are refused),
`seccomp=unconfined` and `apparmor=unconfined` (neither fixed the id map), adding `SYS_PTRACE`, `SYS_RESOURCE`, `MKNOD`,
`NET_RAW`, `AUDIT_WRITE` or `SETFCAP` instead of `SYS_ADMIN` (none fixed it), `unmask=ALL` (not needed). Tried and
**kept**: each of the three above, since the session fails with any one removed (`unmask=/proc/sys` alone is not enough).

Inside the image: `catatonit` (podman's `--init` needs it), mike's `~/.config/containers/storage.conf` (overlay with
`fuse-overlayfs`; the default here was `vfs`, whose overlay volumes fail), and subordinate ids `mike:20000:20000`
(`/etc/subuid`, `/etc/subgid`), which must lie inside the 65536 ids the outer container is given; probe has none.

The scripted session makes real sandboxed runs in the box: a `run_in_sandbox` (prints `2.0`) and the profile's test
command at each `finish_item`, all in hoplon's own nested podman.
