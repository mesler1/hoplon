# Test case for hoplon 4.2.0

A hands-on run, about an hour, in the order of the [4.2.0 release notes](release-notes-4.2.0.md): one numbered
section per section of the notes. Each step has what to type or press, what you should see, and a box to tick.
Steps marked **(optional)** can be skipped if time is short. `hoplon-tui` comes first everywhere; the REPL
(`hoplon`) is named only where it differs.

Everything runs in throwaway folders. Nothing here needs your real projects, and nothing here asks you to open
`~/.config/hoplon` by hand.

If a line you see differs from the line shown here, write down both and carry on; don't stop at the first
difference. The lines are quoted as the build prints them; a pane that is too narrow may cut a line short.

## 0. Setup

**0.1 The right build.** Run:

```
hoplon --version
readlink -f "$(which hoplon)"
```

You should see `hoplon 4.1.0+60202b3 (protocol 3)`, or a later commit if main has moved (`60202b3` is the commit
this test case was last checked against). Once the version bump is merged it says 4.2.0 instead of 4.1.0. A
`.dirty` after the commit means uncommitted changes in that clone. The second line should point into the clone you mean to test.

- [ ] build is the one I mean to test

**0.2 A throwaway git project.**

```
mkdir -p ~/hoplon-test-4.2.0/proj/src
cd ~/hoplon-test-4.2.0/proj
git init -b main
printf '# demo\n' > README.md
printf 'print("hello")\n' > src/app.py
printf 'KEY=abc\n' > .env
printf 'password = "hunter22hunter22"\n' > settings.txt
printf '.env\nsettings.txt\n' > .gitignore
git add -A && git commit -m "start"
```

**0.3 A throwaway folder that isn't a git repository.**

```
mkdir -p ~/hoplon-test-4.2.0/plain/src
cd ~/hoplon-test-4.2.0/plain
printf '# plain\n' > README.md
printf 'x = 1\n' > src/s.py
printf 'KEY=abc\n' > .env
printf 'password = "hunter22hunter22"\n' > settings.txt
```

**0.4 Your usual profile.** Use the profile and endpoint you already have, the one for coding with the sandbox.
Below it is written `-p PROFILE`: put your own name there. Nothing in this test needs a new endpoint, key or
profile. Real model replies vary; where a step needs the model to do something, the words to type are given, and
if the model does something else, say so in your notes and move on.

**0.5 Start.** In the git project:

```
cd ~/hoplon-test-4.2.0/proj
hoplon-tui -p PROFILE
```

The first time in this folder the prompt pane asks `First time in this project. Keep hoplon's defaults, and not
ask again?` with `y keep the defaults  n no`. Press `y`. You should see `✓ kept hoplon's defaults for this
project`.

- [ ] hoplon-tui is up, with the conversation, prompt, info, files and shell panes

## 1. Work sessions: allow a file mid-session, end with `abort`

Work in the folder that is **not** a git repository: only a temporary tree marks `./` writable from the start,
so only there is there something to allow. Quit the TUI first if it is running (`/quit`).

**1.1 Start a session with only `src/` writable.**

```
cd ~/hoplon-test-4.2.0/plain
EDITOR=nano hoplon-tui -p PROFILE
```

(Use the editor you like. It must take a file name and wait.) Type `/work make notes`. You should see the list of
the temporary tree, marks `w`/`r`/`-`/`!`, with `.env` and `settings.txt` marked `!` (`looks secret`), then the
question `Start the work session with a temporary tree?` with `s start`, `g git here instead`, `e edit the
list`, `c cancel`.

Press `e`. In the editor change the line `w  ./` to `r  ./` and add a new last line `w  src/`. Save and leave.
Press `s`.

You should see `work session on branch hoplon/work-1, in a temporary tree`, and the list `1 writable · 1
read-only` (plus the always-left-out ones).

- [ ] the session starts with `src/` writable and the rest read-only

**1.2 The plan.** Ask:

> Make a work plan with two items: first create one.md, then create two.md, each with one line in it. Both go in
> the top folder, not inside src.

When the plan card (`propose_work_plan`) shows, check that it has two items and press `y`. A finished plan ends the
session, so with only one item the steps below would have no session left to run in.

**1.3 Allow a write: the same file only (edge).** The model's `write_file` of `one.md` is refused, because the
list has `one.md` read-only. A card appears:

```
allow · write_file of one.md
one.md is read-only in this work session.
writable now: src/
Allowing makes it writable for the rest of the session; ...
```

and the prompt asks `y allow this file   f allow its folder ./   n no`. In a narrow pane the card is cut and the
prompt says `It doesn't all fit here: y or v views it in full first   n no`; then press `y` once to see it in full
and `y` again.

Press `y`. You should see `✓ one.md is writable now: you allowed it`, then the write card
`⊡ the copy · write_file ... create one.md`, ending `✓ done`.

- [ ] `y` allowed `one.md` and the write went ahead

**1.4 `n` on the next allow card (edge).** The model goes on to the second item, `two.md`: a different file, so it
must raise a **new** card, and `writable now:` should read `src/, one.md`. The allowance is for the path you
allowed, not for the folder.

Press `n`. You should see `⊘ declined`, and `two.md` is not written. If the model tries again, press `n` again.
The second item stays open, so the session is still on when the reply ends; if hoplon is still working on it, press
Ctrl-C to stop the reply.

- [ ] a different file asked again
- [ ] `n` declined; no `two.md` in the copy, and the session is still on

**1.5 `/work` and `/work allow`.** Type `/work`. You should see `work session on branch hoplon/work-1` and
`writable:` listing `src/` and `one.md`, then `/work allow PATH adds one` and `/work end stops it; what's
committed stays on the branch`.

Type `/work allow README.md`. You should see `✓ README.md is writable now: you allowed it`.

Type `/work allow .env`. You should see `✗ .env can't be allowed: hidden and secret-looking files keep their own
rules, which the list doesn't change`.

Type `/work allow settings.txt`. Its name is ordinary, but it must be refused too: `✗ settings.txt can't be
allowed: its contents look like they hold secrets, ...`.

- [ ] `/work allow README.md` worked; `.env` and `settings.txt` were refused

**1.6 Copy back, and what it does and doesn't touch.** Type `/work end`: the second item is still open, so the
session doesn't end by itself. You should see `Copy N file(s) back into <folder>?` with `m` copy, `d` diff, `k`
keep (`/merge` asks for it later, if you keep it). Press `d` to read the diff, then `m`. You should see `copied N
file into <folder>` and `+ one.md`. In another terminal:

```
cat ~/hoplon-test-4.2.0/plain/one.md
```

- [ ] `one.md` is in the folder after `m`

**1.7 End with `abort`.** Start another session (`/work more notes`, `s`) and, before anything is done, type
`/work abort`. You should see `work session ended after N s: nothing was changed, so no branch was made`.
`/work stop`, `/work cancel` and `/work end` do the same. With no session on, `/work abort` says `no work
session is on`.

- [ ] `abort` ended the session and said nothing was changed

**1.8 In the REPL (optional).** `hoplon -p PROFILE` in the same folder, then `:work make notes`. The same flow
reads `[p2] allow — notes` and `Allow p2? [y] this file, [f] its folder ./, [n]o:`. The explanation line
should say the call goes ahead at once if the rules approve it without asking.

- [ ] (optional) the REPL asks the same question

Quit with `/quit` when done.

## 2. Sub-agents that write

Needs your profile in coding mode with the sandbox on, and a **git** project with nothing uncommitted.

**2.1 A sub-agent that writes.**

```
cd ~/hoplon-test-4.2.0/proj
git status --short          # must print nothing
hoplon-tui -p PROFILE
```

Ask:

> Use a sub-agent that writes: have it create a.txt with the word "hello".

A card appears:

```
delegate_write (built-in) · WRITES · MODEL on ENDPOINT
writes in a private copy, on its own branch
nothing reaches your files until you /merge it
may write (1):
...
checks (offline; it can't change or skip them):
limits: 20 steps · 30 minutes · 200,000 tokens · offline
task:
```

Read it and press `y`. Afterwards you should see `reported: ... steps`, `its work is on branch hoplon/work-1`,
`1 commit`, and `⚠ sub-agent p1's work is on branch hoplon/work-1, waiting for you`. The info pane shows AGENTS
(`✓ p1 · done`) and WAITING TO MERGE.

**2.2 The merge question, once (edge).** When the turn ends, the prompt asks once `Merge hoplon/work-1 into your
branch?` with `m`/`d`/`k`. While it is showing, any key you press answers it (an `n` keeps the branch), so type
nothing else until you answer. Press `d` to see the diff, then `m`. You should see `merged hoplon/work-1 into main
as <commit>, and deleted the branch`.

```
cd ~/hoplon-test-4.2.0/proj && git log --oneline -3 && ls a.txt
```

- [ ] the writer's card showed its list, limits and "nothing reaches your files until you /merge it"
- [ ] the merge question came once, at the end of the turn, and `m` merged and deleted the branch

**2.3 A writer that needs more (optional).** Ask a sub-agent to "create a.txt and also change README.md" with
the card's `may write` list holding only `a.txt`; the writer should end with `▲ it ended: it needed you. It asked
for:` and `it left no branch: nothing it did was kept`. Whether the model tries is up to it; if it doesn't, skip.

**2.4 Refusals (optional).** With a change not committed (`echo x >> README.md`), the same request is refused
and tells you to commit first. Undo it with `git checkout README.md`. During a work session (`/work`), the same
request is refused too.

- [ ] (optional) both refusals seen

## 3. The files pane shows whose files, and what may change

In a project: `~/hoplon-test-4.2.0/proj`, `hoplon-tui -p PROFILE` (the files pane is on; `--files` or `/files` if
it isn't).

**3.1 Marks.** The pane header says `your folder`. The legend reads `w writable · r read-only · ! hidden or
secret-looking · ~ changed here`. You should see:

- `!  ▸ .git/` (hidden)
- `w  ▸ src/`
- `!  ⚿ .env` (a secret name)
- `w    README.md`
- `!  ⚠ settings.txt` (the **content** looks secret)

- [ ] the five marks are as shown

**3.2 A content-secret file shows `!` (edge).** `settings.txt` holds `password = "hunter22hunter22"`; its name
looks ordinary, so only `⚠` and `!` tell you. Move to it in the pane and press `s`: that marks the file as
holding no secret and lifts the `!`. Leave it alone unless you want to see that; if you do press `s`, the
`!` goes, and it stays gone until you undo it.

- [ ] `settings.txt` showed `!` with `⚠`, and the pane told me why

**3.3 During a work session.** Type `/work x`, then `g` or `s`, then `s` (a git project makes a copy of the last
commit). The header changes to `work copy (hoplon/work-1)`, and a file the model changed has a `~` in a second
column (`w~ ▸ src/`). Press `r` in the pane if the marks look stale. `/work abort` ends it.

- [ ] the header named the work copy, and `~` marked a changed file

## 4. A permissions screen

In `~/hoplon-test-4.2.0/proj` under hoplon-tui, type `/permissions`. You should see, in this order:

```
your folder:
  writable: ./ (hoplon's default) (each edit asks)
  read-only: none yet
  hidden (always): ...
  looks secret: files whose contents look secret (marked !): ...
  data: does nothing in this release (kept for a later one)
  commands: in the sandbox; the model runs them itself; offline
  edits: every edit and write asks
  kept for this project (outside it): nothing
```

and the line that commands you run yourself (the shell, `!`) are not held to these rules.

- [ ] the screen reads like that

**4.2 `/permissions r` (edge).** Type `/permissions r README.md`. It asks `Make README.md read-only, for this
session? (Only you can: a tool or sub-agent can't ask this, and it is logged.)` with `y make it so  n no`. Press
`y`. You should see `✓ README.md is read-only for the rest of this session`, and the screen shows `read-only:
README.md (this session)`. In the files pane `README.md` now shows `r`, without your pressing anything there.

Now ask the model:

> Change the first word of README.md to "demo".

It must be refused: the model is told `README.md is read-only: the user's read-only list protects it (this
session: README.md)...`; you see a `rejected invalid edit_file call` line. Nothing is changed.

- [ ] `r` made it read-only, the screen and files pane agreed, and the model's edit was refused

**A project's file can't lift it (edge).** With `README.md` still read-only, in another terminal give the project
a list that tries to exempt everything:

```
cd ~/hoplon-test-4.2.0/proj && mkdir -p .hoplon && printf '!*\n' > .hoplon/read-only
```

Press `r` in the files pane: `README.md` must still show `r`. Ask the model for the same change again: it must be
refused as before. (Your profile's `read_only` list is held the same way.) Then remove the file:

```
rm .hoplon/read-only && rmdir .hoplon
```

- [ ] the project's `!*` changed nothing: `README.md` stayed read-only

**4.3 `/permissions w` (edge).** Type `/permissions w README.md`. After `y` you should see `✓ README.md is no
longer read-only`. Ask the same change again: this time a card asks (`Allow ...: edit_file ... README.md?`).
Press `n`.

- [ ] `w` lifted it, and the edit asked as before

**4.4 For this project, and remove (optional).** `/permissions project r src/` then `y`: `✓ src is read-only for
this project, from now on`; the screen shows `read-only: src/ (this project)`. `/permissions remove src/`, `y`:
`✓ src is no longer read-only for this project`.

**4.5 Already writable.** `/permissions w settings.txt` prints `✓ settings.txt is writable already (an edit to
it still asks)`.

- [ ] (optional) 4.4 and 4.5 as shown

## 5. The whole folder is writable by default in a temporary copy

In the non-git folder (`cd ~/hoplon-test-4.2.0/plain`, `hoplon-tui -p PROFILE`), type `/work x`. The list should
now start with `w  ./` for the whole folder (and `!` for `.env` and `settings.txt`). Don't press `e`. Press
`s`, then decline the plan card with `n`; the session stays idle (`planning`). Type `/work`:
`writable:` should show `./`.

Then `/work abort`: `nothing was changed, so no branch was made`.

**5.2 Nothing writable (optional).** `/work x`, `e`, change `w  ./` to `r  ./`, save, `s`. hoplon doesn't start
quietly: it says `Nothing in the temporary tree is writable: the work could read it and change nothing. How
should it start?` with `w` whole folder, `e` edit, `r` read-only, `g`, `c`. Press `c`.

- [ ] the default list made `./` writable; the empty list was asked about

## 6. Steadier tests

This one is for the checkout, not the TUI. In the clone you are testing:

```
python3 -m unittest discover -s tests -p 'test_pager.py'
python3 -m unittest discover -s tests -p 'test_tui.py'
```

Both should end `OK`. (`test_tui.py` takes a few minutes, uses private tmux servers and temporary homes, and
touches none of your own.)

- [ ] `test_pager.py` OK
- [ ] `test_tui.py` OK (optional, slow)

## 7. A setup page, on GitHub Pages

Open `docs/setup.html` from the clone in a browser, and https://mesler1.github.io/hoplon/setup.html. You should
see the headings: hoplon setup, Start from a provider, Endpoint, Then, in a terminal, Profile, Sandbox, Work
sessions (/work), Sub-agents. The page says it runs entirely in your browser, sends nothing anywhere, and never
asks for your key. Don't type a real key into it. Fill in a made-up endpoint name and check the commands it
shows.

- [ ] the page loads at both addresses and reads right

## 8. Tests on every pull request, and signed, attested releases

**8.1 The tarball leaves the notes and test case out.**

```
git archive HEAD | tar t | grep -E "release-notes|test-case|audit-box"
```

It should print nothing.

- [ ] nothing printed

**8.2 A signature check, locally (optional).** In a throwaway repo, with a throwaway ssh key (never your own):

```
cd ~/hoplon-test-4.2.0
ssh-keygen -q -t ed25519 -N '' -f tk -C test
git init -q -b main sig && cd sig
git config user.name t && git config user.email t@t
git config gpg.format ssh && git config user.signingkey ../tk.pub
echo "mesler1 namespaces=\"git\" $(cut -d' ' -f1,2 ../tk.pub)" > ../allowed
git commit -q --allow-empty -m x
git tag -s hoplon-v0.0.0-test -m test
git -c gpg.ssh.allowedSignersFile=../allowed tag -v hoplon-v0.0.0-test
```

You should see `Good "git" signature for mesler1 with ED25519 key ...`. (The release workflow checks tags the
same way, against `.github/allowed_signers`.)

- [ ] (optional) `Good "git" signature`

**8.3 CI (optional).** On GitHub, open the Actions tab of the repository: the `tests` workflow should have a run
on the latest pull request, and `release.yml` should be the one that starts on tags `hoplon-v*` and refuses a tag
without a trusted signature. Don't tag anything now.

## 9. A FAQ

Open `docs/faq.md`. Read the questions. Pick two that you would ask yourself and check each answer against what
you saw today.

- [ ] the FAQ reads right, and the two answers I checked are true

## 10. A request that ran out of time says so

**(optional)**, about five minutes. Uses a throwaway config, not your own. In a subshell, so your shell's
variables stay as they are:

```
T=$(mktemp -d)
mkdir -p $T/cfg/hoplon/endpoints $T/home
cat > $T/cfg/hoplon/endpoints/slowtest.json <<'EOF'
{"name":"slowtest","base_url":"http://127.0.0.1:18999/v1","model":"none","timeout":3}
EOF
chmod 600 $T/cfg/hoplon/endpoints/slowtest.json
(
  export HOME=$T/home XDG_CONFIG_HOME=$T/cfg XDG_STATE_HOME=$T/state XDG_DATA_HOME=$T/data XDG_CACHE_HOME=$T/cache
  hoplon --bless $T/cfg/hoplon/endpoints/slowtest.json     # answer y; it says Blessed.
)
```

In a second terminal run a server that accepts and says nothing (note its pid; kill it by pid afterwards):

```
python3 -c 'import socket,time;s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(("127.0.0.1",18999));s.listen();c=s.accept();time.sleep(30)'
```

Then, with the same variables exported in a subshell, `hoplon -e slowtest "say hi"`. After three seconds you
should see:

```
hoplon: no reply from http://127.0.0.1:18999/v1 within 3 s, this endpoint's timeout. The server may be busy, or
still working through a long conversation. To wait longer, raise "timeout" (seconds, up to 3600) in <path>, then
bless it again: hoplon --bless <path>
```

- [ ] (optional) the message names the endpoint, the 3 s and what to do

## 11. hoplon-tui: edit a message that is still queued

In the TUI (any project). Ask something that takes a while ("Count slowly from 1 to 50, one number per line.").
While it runs, send a second message ("second one"), then a third ("third one"). Each shows `queued: sends when
the current reply ends`.

**11.1 Edit (edge).** Press Up in the prompt: the prompt pane reads `editing a queued message · Enter replaces
it · Esc leaves it · empty + Enter withdraws it`. Change the text and press Enter: the queued message has the new
text. While you edit, the message's card reads `queued, being edited: Enter replaces it, Esc leaves it as it was`.

**11.2 Esc.** Press Up again, change the text, press Esc: the box goes back to what it held, and the queued
message keeps its old text.

**11.3 Withdraw.** Press Up, empty the box, Enter: `withdrawn: this one will not be sent`. When the reply ends,
only the others are sent.

- [ ] Enter replaced the queued text
- [ ] Esc left it as it was
- [ ] an empty Enter withdrew it, and it never reached the model

## 12. Crash and leftovers (not in the notes' list by name; the security edge for sections 1 and 2)

**12.1 Kill hoplon mid-session (edge).** In the git project, `hoplon-tui -p PROFILE`, then `/work x`, `s`, then
ask for a file to be written and allow it. While the reply is still running, in another terminal find hoplon's
engine, the one with `--json` in its command line, and kill that pid only:

```
ps -eo pid,args | grep -- '--json' | grep -v grep
kill -9 <that pid>
```

You should see `hoplon exited during the work session: what reached the branch hoplon/work-1 is there, and the
copy is at <path>` and `hoplon exited (code -9). /quit or Ctrl-D to leave.` Leave with `/quit`.

**12.2 The next start tells you.** `hoplon-tui -p PROFILE` again in the same project. You should see
`▲ 1 copy left by a hoplon that is no longer running (ended or killed):` then `work session copy of ... (hoplon/work-1):
holds 1 uncommitted change`, the path, and `/leftovers save puts their work on new branches (NAME-kept);
/leftovers clean then removes the safe ones, after asking; nothing is removed unless you say so`.

**12.3 `/leftovers`.** Type it. You should see `✗ work session copy ...`, `likely stale: its work session (pid N)
has ended`, `! 1 path ... changed and never committed`, and a `remove: rm -rf -- <path>` line.

**12.4 `/leftovers save`.** You should see `✓ saved on branch hoplon/work-1-kept: <path>`.

```
cd ~/hoplon-test-4.2.0/proj && git log -1 --format='%an %s' hoplon/work-1-kept
```

The title is `Unfinished work, saved after hoplon ended`. The author is your own git name, or `hoplon` if git has no
`user.email` set.

**12.5 `/leftovers clean`.** It asks `Remove the N stale leftovers marked ✗ (not those marked !)?` with `y`/`n`.
**Read the list first.** It lists everything stale on this machine that hoplon made, which may include things
from your own earlier sessions (for example old `hoplon-tui-*` tmux sockets), not only today's. If it holds
anything you want to keep, answer `n` and clean up by hand. Otherwise `y`.

- [ ] the crash message named the branch and the copy
- [ ] the next start listed the leftover, and nothing was removed on its own
- [ ] `save` made `hoplon/work-1-kept` with that author and title
- [ ] `clean` asked, and I read the list first

## 13. Cleanup

```
cd ~
hoplon --list-sessions      # the saved conversations; today's are the newest
hoplon --leftovers          # should list nothing from today
```

- Remove the throwaway folders: `rm -rf ~/hoplon-test-4.2.0` (check the path first; it holds only what this file
  made).
- Remove the choices hoplon kept for the throwaway projects, and only those. They are files in
  `~/.config/hoplon/projects/` that each name their project in a `"project"` field:

  ```
  grep -l 'hoplon-test-4.2.0' ~/.config/hoplon/projects/*.json
  ```

  Read that list; every file in it names a throwaway path. Remove just those files with `rm`.
- Remove the throwaway endpoint folder from step 10 (`$T`, if you made it): `rm -rf "$T"`.
- Stop the silent server from step 10 by its pid.
- The `hoplon/work-N` and `-kept` branches were all in the throwaway repo and go with it.
- `hoplon --leftovers` once more: nothing from today.

- [ ] throwaway folders, kept choices and the step-10 files are gone
- [ ] `hoplon --leftovers` lists nothing from today

## Notes

Write here anything that differed from the lines above, with the step number.
