# Lustre tools: space and quotas on Lustre filesystems

These read Lustre filesystems from this host's Lustre client. Prefer them to proposing `lfs df` or `lfs quota`.

- **Which filesystems are there?** Start with `mounts`; use its mount points as `path` below.
- **Is it full?** `df` for one filesystem (or `df_all`), `inodes` for the count of files. Read the summary line, but look at single OSTs too: one full OST makes writes that land on it fail with "No space left on device" while the total still has room.
- **Am I over quota?** `my_quota` with the mount point: the user's own quota and their primary group's. There are no tools for other users, other groups or project quotas.
- In quota output, `quota` is the soft limit and `limit` the hard one, `grace` is the time left once over the soft limit, and a `*` marks a limit passed. 0 means no limit.

If a tool times out or reports an inactive device, a Lustre server is likely down or slow: say so, and don't call it again and again.

These tools only make requests of the local Lustre client (the kernel), which talks to the Lustre servers itself; the programs open no network connections of their own, so they are declared as using none.
