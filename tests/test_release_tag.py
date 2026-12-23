"""The Release workflow's tag checks (.github/release-verify.sh), run against a
throwaway repo and a throwaway SSH key, plus a look at how the workflow uses them."""
import os
import re
import shutil
import subprocess
import tempfile
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, ".github", "release-verify.sh")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "release.yml")


class TestWorkflowText(unittest.TestCase):
    def setUp(self):
        with open(WORKFLOW) as f:
            self.text = f.read()

    def test_steps_are_wired(self):
        t = self.text
        self.assertIn('release-verify.sh" verify "$TAG"', t)
        self.assertIn('release-verify.sh" recheck "$TAG" "$TAGOBJ"', t)
        self.assertLess(t.index("recheck"), t.index("gh release create"))
        self.assertIn('"$COMMIT"', t)
        self.assertNotRegex(t, r'git archive[^\n]*"\$TAG"\s*$')
        self.assertIn('--notes-file "$RUNNER_TEMP/notes.md"', t)
        self.assertNotRegex(t, r"(?m)^[^#\n]*--notes-from-tag")      # gh refuses it together with --repo
        self.assertIn("attest-build-provenance", t)
        self.assertIn("hoplon-v[0-9]+", t)

    def test_a_run_by_hand_uses_the_tag_it_was_given(self):
        self.assertIn("workflow_dispatch:", self.text)
        self.assertEqual(self.text.count("TAG: ${{ inputs.tag || github.ref_name }}"), 3)
        self.assertNotIn("TAG: ${{ github.ref_name }}", self.text)

    def test_faq_tells_users_to_verify(self):
        with open(os.path.join(ROOT, "docs", "faq.md")) as f:
            self.assertIn("verify-tag", f.read())


@unittest.skipUnless(shutil.which("ssh-keygen") and shutil.which("git"), "needs git and ssh-keygen")
class TestScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hoplon-reltag-")
        t = cls.tmp
        cls.env = {"PATH": os.environ["PATH"], "HOME": t, "XDG_STATE_HOME": t,
                   "GIT_CONFIG_GLOBAL": os.path.join(t, "gitconfig"),
                   "GIT_CONFIG_SYSTEM": os.devnull,
                   "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        cls.key = os.path.join(t, "key")
        cls.run_("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", cls.key, cwd=t)
        with open(cls.key + ".pub") as f:
            pub = f.read().split()
        cls.signers = os.path.join(t, "allowed_signers")
        with open(cls.signers, "w") as f:
            f.write('tester namespaces="git" %s %s\n' % (pub[0], pub[1]))
        cls.remote = os.path.join(t, "remote.git")
        cls.work = os.path.join(t, "work")
        cls.run_("git", "init", "-q", "--bare", cls.remote, cwd=t)
        cls.run_("git", "init", "-q", cls.work, cwd=t)
        cls.git("config", "gpg.format", "ssh")
        cls.git("config", "user.signingkey", cls.key)
        cls.git("remote", "add", "origin", cls.remote)
        with open(os.path.join(cls.work, "a"), "w") as f:
            f.write("one\n")
        cls.git("add", "a")
        cls.git("commit", "-q", "-m", "one")
        cls.git("tag", "-s", "-m", "release 4.1.0", "hoplon-v4.1.0")
        cls.git("push", "-q", "origin", "hoplon-v4.1.0")
        # A signed hoplon-v4.1.0 tag object, pushed as hoplon-v4.2.0.
        cls.git("push", "-q", "origin", "refs/tags/hoplon-v4.1.0:refs/tags/hoplon-v4.2.0")
        cls.git("fetch", "-q", "--tags", "origin")
        cls.old_obj = cls.git("rev-parse", "hoplon-v4.1.0")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def run_(cls, *argv, cwd=None):
        return subprocess.run(argv, cwd=cwd, env=cls.env, capture_output=True, text=True)

    @classmethod
    def git(cls, *args):
        r = cls.run_("git", *args, cwd=cls.work)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def script(self, *args):
        return self.run_("bash", SCRIPT, *args, cwd=self.work)

    def test_correctly_signed_tag_passes(self):
        r = self.script("verify", "hoplon-v4.1.0", self.signers)
        self.assertEqual(r.returncode, 0, r.stderr)
        want = self.git("rev-parse", "hoplon-v4.1.0^{commit}")
        self.assertIn("COMMIT=" + want, r.stdout)
        self.assertIn("TAGOBJ=" + self.old_obj, r.stdout)

    def test_renamed_signed_tag_is_refused(self):
        # Plain git verify-tag accepts it; the script must not.
        plain = self.run_("git", "-c", "gpg.format=ssh", "-c",
                          "gpg.ssh.allowedSignersFile=" + self.signers,
                          "verify-tag", "refs/tags/hoplon-v4.2.0", cwd=self.work)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        r = self.script("verify", "hoplon-v4.2.0", self.signers)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("hoplon-v4.1.0", r.stderr)
        self.assertEqual(r.stdout, "")

    def test_strict_names_only(self):
        for bad in ("hoplon-v4.1", "hoplon-v4.1.0-rc1", "hoplon-v4.1.0x", "xhoplon-v4.1.0",
                    "hoplon-v4.1.0\nx", "../hoplon-v4.1.0", "hoplon-v*"):
            r = self.script("verify", bad, self.signers)
            self.assertNotEqual(r.returncode, 0, bad)

    def test_wrong_key_and_unsigned_are_refused(self):
        other = os.path.join(self.tmp, "other")
        self.run_("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", other, cwd=self.tmp)
        with open(other + ".pub") as f:
            pub = f.read().split()
        sig = os.path.join(self.tmp, "others")
        with open(sig, "w") as f:
            f.write('x namespaces="git" %s %s\n' % (pub[0], pub[1]))
        self.assertNotEqual(self.script("verify", "hoplon-v4.1.0", sig).returncode, 0)
        self.git("tag", "-a", "-m", "unsigned", "--no-sign", "hoplon-v4.3.0")
        self.addCleanup(self.git, "tag", "-d", "hoplon-v4.3.0")
        self.assertNotEqual(self.script("verify", "hoplon-v4.3.0", self.signers).returncode, 0)

    def test_lightweight_tag_is_refused(self):
        self.git("tag", "hoplon-v4.4.0")
        self.addCleanup(self.git, "tag", "-d", "hoplon-v4.4.0")
        self.assertNotEqual(self.script("verify", "hoplon-v4.4.0", self.signers).returncode, 0)

    def test_recheck_sees_a_moved_remote_tag(self):
        self.assertEqual(self.script("recheck", "hoplon-v4.1.0", self.old_obj).returncode, 0)
        # The remote tag now names a different object.
        self.git("tag", "-s", "-m", "again", "-f", "hoplon-v4.5.0")
        self.addCleanup(self.git, "tag", "-d", "hoplon-v4.5.0")
        first = self.git("rev-parse", "hoplon-v4.5.0")
        self.git("push", "-q", "origin", "hoplon-v4.5.0")
        self.addCleanup(self.run_, "git", "--git-dir", self.remote, "update-ref", "-d",
                        "refs/tags/hoplon-v4.5.0")
        self.assertEqual(self.script("recheck", "hoplon-v4.5.0", first).returncode, 0)
        self.git("tag", "-s", "-m", "moved", "-f", "hoplon-v4.5.0")
        self.git("push", "-q", "-f", "origin", "hoplon-v4.5.0")
        r = self.script("recheck", "hoplon-v4.5.0", first)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.script("recheck", "hoplon-v4.9.9", first).returncode, 1)


if __name__ == "__main__":
    unittest.main()
