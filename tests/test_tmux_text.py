"""Tests that hoplon-tui hands text to tmux on stdin, never as an argument (any user on the host can list those), and
that the right text still arrives, on a private tmux server. Run: python3 -m unittest discover -s tests"""

import importlib
import importlib.machinery
import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tui"))
_loader = importlib.machinery.SourceFileLoader("conversation_for_tmux_text", os.path.join(REPO, "tui", "conversation.py"))
C = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(C)
SSH = importlib.import_module("features.ssh")
PK = importlib.import_module("panelkit")

KEY = "0123456789abcdef" * 2
TEXTS = ("one line", "two\nlines\n", "\n\n", "café 你好 \U0001f4e6 é", "-w looks like an option", "--", ";", "ends in ;",
         "#{pane_id} #(id) $HOME 'q' \"d\" \\", "tab\there", "x" * 300_000)

# Takes what is typed as raw bytes, having asked for bracketed paste, and keeps them in a file.
READER = r"""
import os, sys, tty
tty.setraw(0)
os.write(1, b"\x1b[?2004hready")
with open(sys.argv[1], "ab", buffering=0) as f:
    while True:
        f.write(os.read(0, 65536))
"""


@unittest.skipUnless(shutil.which("tmux"), "needs tmux")
class TestTextReachesTmuxOnStdin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hoplon-tmux-text-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real, self.sock = shutil.which("tmux"), os.path.join(self.tmp, "s")
        self.log, self.got = os.path.join(self.tmp, "argv"), os.path.join(self.tmp, "got")
        # Every tmux the code starts, however it starts it, goes through this: it keeps the arguments, then runs them.
        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        with open(os.path.join(bindir, "tmux"), "w") as f:
            f.write(f"#!/bin/sh\nprintf '%s\\0' \"$@\" >> {shlex.quote(self.log)}\n"
                    f"exec {shlex.quote(self.real)} -S {shlex.quote(self.sock)} \"$@\"\n")
        os.chmod(os.path.join(bindir, "tmux"), 0o700)
        reader = os.path.join(self.tmp, "reader.py")
        with open(reader, "w") as f:
            f.write(READER)
        self.addCleanup(self.tmux, "kill-server")
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "80", "-y", "10",
                  shlex.join([sys.executable, reader, self.got]))
        self.pane = self.tmux("display", "-p", "-t", "t", "#{pane_id}").strip()
        self.until(lambda: "ready" in self.tmux("capture-pane", "-p", "-t", "t"))
        env = mock.patch.dict(os.environ, {"PATH": bindir + os.pathsep + os.environ["PATH"],
                                           "TMUX": f"{self.sock},1,0", "TMUX_PANE": self.pane})
        env.start()
        self.addCleanup(env.stop)
        self.shell = C.Shell(self.pane)

    def tmux(self, *args):
        return subprocess.run([self.real, "-S", self.sock, *args], capture_output=True, encoding="utf-8").stdout

    def until(self, ready, timeout=10):
        end = time.time() + timeout
        while not ready():
            if time.time() > end:
                self.fail("it never came")
            time.sleep(0.02)

    def argv(self):
        """The arguments of every tmux started since the last call."""
        with open(self.log, encoding="utf-8") as f:
            args = f.read().split("\0")[:-1]
        os.unlink(self.log)
        return args

    def typed(self, n):
        """What the pane has read, once it is n bytes (and no more come)."""
        self.until(lambda: os.path.exists(self.got) and os.path.getsize(self.got) >= n)
        time.sleep(0.2)
        with open(self.got, "rb") as f:
            return f.read()

    def buffers(self):
        return self.tmux("list-buffers", "-F", "#{buffer_name}").split()

    def copies(self, copy):
        for text in TEXTS:
            with self.subTest(text=text[:30]):
                copy(text)
                args = self.argv()
                self.assertFalse([a for a in args if text in a], args)
                self.assertIn("-w", args)                       # the terminal's clipboard too
                self.assertEqual(self.tmux("show-buffer", "-b", "hoplon-copy"), text)
        self.assertEqual(self.buffers(), ["hoplon-copy"])

    def test_a_copy_in_the_conversation(self):
        self.copies(self.shell.copy)
        self.shell.copy("")                                     # nothing to copy: the last copy stays
        self.assertEqual(self.tmux("show-buffer", "-b", "hoplon-copy"), TEXTS[-1])

    def test_a_copy_in_a_panel(self):
        panel = PK.Panel("demo")
        self.copies(lambda text: self.assertTrue(panel.copy(text)))
        self.assertFalse(panel.copy(""))
        self.assertFalse(os.path.exists(self.log))              # no tmux at all

    def answer(self):
        """The hoplon-ssh feature answers a handshake; returns what it noted."""
        notes, keys = [], [KEY]
        rec = types.SimpleNamespace(remote_host=lambda: "hpc1", take_handshake=lambda: keys.pop() if keys else None)
        app = types.SimpleNamespace(rec=rec, shell=self.shell,
                                    m=types.SimpleNamespace(note=lambda t, *a: notes.append(t)))
        feature = SSH.Ssh()
        feature.core = C
        feature.poll(app)
        feature.poll(app)
        return notes

    def test_the_hoplon_ssh_key(self):
        notes = self.answer()
        self.assertEqual(self.typed(33), KEY.encode() + b"\r")   # once, with Enter, and no bracketed-paste codes
        args = self.argv()
        self.assertFalse([a for a in args if KEY in a], args)
        self.assertNotIn("-w", args)                             # never to the clipboard
        self.assertEqual(self.buffers(), [])
        self.assertEqual(len(notes), 1)
        self.assertIn("following the shell", notes[0])

    def test_the_hoplon_ssh_key_when_tmux_fails(self):
        self.shell.pane = "%99"                                  # gone
        notes = self.answer()
        self.assertEqual(self.buffers(), [])
        self.assertEqual(len(notes), 1)
        self.assertIn("could not answer the other host", notes[0])
        self.assertNotIn(KEY, notes[0])
        self.assertFalse([a for a in self.argv() if KEY in a])

    def test_the_buffer_is_deleted_when_tmux_times_out(self):
        real, calls = self.shell.tmux, []

        def slow(*args, **kw):
            calls.append(args)
            if len(calls) > 1:
                return real(*args, **kw)
            real("load-buffer", "-b", "hoplon-type", "-", data=kw["data"])
            raise subprocess.TimeoutExpired(["tmux", *args], 5)
        self.shell.tmux = slow
        notes = self.answer()
        self.assertEqual(self.buffers(), [])
        self.assertNotIn(KEY, notes[0])

    def test_a_character_typed_in_the_conversation_goes_to_the_prompt_pane(self):
        app = types.SimpleNamespace(m=types.SimpleNamespace(pending=[], ask=None), ed=None, paste=None,
                                    prompt=self.pane, shell=self.shell)
        want = b""
        for k in ("é", "你", "\U0001f4e6", "Q", "-", ";", " ", "#", "~", "\\"):
            with self.subTest(k=k):
                C.App.key(app, k)
                want += k.encode()
                self.assertEqual(self.typed(len(want)), want)
                args = self.argv()
                self.assertNotIn("send-keys", args)
                # tmux's own words hold a "-" and the separator ";"; the same call for any other character has them too.
                if k not in "-;":
                    self.assertFalse([a for a in args if k in a], args)
                self.assertEqual(self.buffers(), [])
        app.prompt = "%99"                                       # gone: nothing typed, and no error
        C.App.key(app, "x")
        self.assertEqual(self.typed(len(want)), want)
        self.assertEqual(self.buffers(), [])


if __name__ == "__main__":
    unittest.main()
