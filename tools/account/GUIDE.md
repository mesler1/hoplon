# Account tools: who you are and how much room you have

These read the user's own account on this host, and only theirs: there are no tools for other users or groups. Prefer them to proposing `id`, `groups`, `df` or `quota`.

- **Who am I, and which groups am I in?** `id` (with numeric IDs) or `groups` (names only).
- **Why can't I write here?** Check `id` for the group the file needs, then `home_space` (is the disk full?) and `quota` (is the user over their limit?). A disk can have room while the user's quota is used up, and the reverse.
- **How much room in my home?** `home_space` with `~` shows the filesystem's free space; `quota` shows the user's own limit, which is usually what matters on a shared system. `home_inodes` shows the count of files, since a quota can run out of files before space.
- **Other places**, such as `/scratch` or `/tmp`: `space` with that path. For a Lustre filesystem, the lustre tool set says more.

Say which number you are reading: the filesystem's free space and the user's quota are different things.
