"""A private XDG_STATE_HOME for the whole test run.

hoplon keeps work copies, temporary trees, projects.json and fixtures under $XDG_STATE_HOME/hoplon (default
~/.local/state/hoplon). A test that starts hoplon or hoplon-tui, or calls state_home(), work_home(), scratch_home() or
fixtures_home(), must never reach the real one: what it leaves there makes a later run's screens and counts differ.

Every test file imports this module first. It points XDG_STATE_HOME at a new temporary directory, removed when the run
ends; subprocesses (hoplon, hoplon-tui, their tmux servers) inherit it from os.environ. A test that wants its own
state folder sets XDG_STATE_HOME itself and wins. tests/test_isolated_state.py fails if a test file leaves it out."""
import atexit
import os
import shutil
import tempfile

# Listing leftovers asks every running hoplon-tui's tmux server what it holds, so tests get a tmux socket directory of
# their own: your sessions are never asked. It is the same from run to run, so that a later run can still end the test
# servers a killed one left (tests/test_tui.py, end_abandoned_test_servers).
TMUX = os.path.join("/tmp", f"hoplon-test-tmux-{os.getuid()}")
os.makedirs(TMUX, mode=0o700, exist_ok=True)
if os.lstat(TMUX).st_uid != os.getuid():
    TMUX = tempfile.mkdtemp(prefix="hoplon-test-tmux-")
os.environ["TMUX_TMPDIR"] = TMUX

PATH = tempfile.mkdtemp(prefix="hoplon-test-state-")
atexit.register(shutil.rmtree, PATH, True)
os.environ["XDG_STATE_HOME"] = PATH
