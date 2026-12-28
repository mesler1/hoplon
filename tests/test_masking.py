"""Offline tests for masking output bound for the model: speed, the endpoint key, hidden characters, reply size.
Run: python3 -m unittest discover -s tests"""

import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "hoplon")
sys.path.insert(0, HERE)
from fakeapi import FakeAPI, reply  # noqa: E402

_loader = importlib.machinery.SourceFileLoader("hoplon_mod", SCRIPT)
_spec = importlib.util.spec_from_loader("hoplon_mod", _loader)
G = importlib.util.module_from_spec(_spec)
_loader.exec_module(G)

KEY = "Zx9Q7mK2pL8vN4tR6wY1"
BIG = 256 * 1024


def adversarial(n=BIG):
    pk = "-----BEGIN PRIVATE KEY-----\n"
    return {
        "a.": "a." * (n // 2), "a-": "a-" * (n // 2), "a+": "a+" * (n // 2), "a:": "a:" * (n // 2),
        "a=": "a=" * (n // 2), "a.b://": "a.b://" * (n // 6), "eyJ repeated": "eyJ" * (n // 3),
        "eyJ run": "eyJ" + "a" * n, "eyJ-": "eyJ-" * (n // 4), "bearer repeated": "bearer " * (n // 7),
        "bearer run": "bearer " + "a" * n, "begin repeated": pk * (n // len(pk)),
        "password repeated": "password" * (n // 8), "one run": "a" * n, "password run": "password=" + "a" * n,
        "scheme run": "a." * (n // 2) + "://u:p@h", "github_pat_": "github_pat_" * (n // 11) + "-",
        "sk-": "sk-" * (n // 3) + " ", "xox": "xoxb-" * (n // 5) + " ",
    }


class TestSpeed(unittest.TestCase):
    def test_redact_is_fast_on_adversarial_input(self):
        for name, text in adversarial().items():
            t = time.monotonic()
            G.redact(text)
            self.assertLess(time.monotonic() - t, 5, name)

    def test_strip_ansi_is_fast_on_adversarial_input(self):
        n = BIG
        for name, text in {"esc[": "\x1b[" * (n // 2), "esc[;": "\x1b[" + "9;" * (n // 2), "esc]": "\x1b]" + "a" * n,
                           "esc] repeated": "\x1b]a" * (n // 3), "esc": "\x1b" * n, "esc[ space": "\x1b[" + " " * n,
                           "esc[ repeated": "\x1b[1;" * (n // 4)}.items():
            t = time.monotonic()
            G.strip_ansi(text)
            self.assertLess(time.monotonic() - t, 5, name)


class TestRealisticPatterns(unittest.TestCase):
    CASES = [
        ("private key", "x\n-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----\ny", "x\n[REDACTED private key]\ny"),
        ("aws key id", "id AKIAIOSFODNN7EXAMPLE end", "id [REDACTED aws key id] end"),
        ("github token", "t=ghp_" + "a1" * 18, "t=[REDACTED github token]"),
        ("github token", "github_pat_" + "A_b" * 15 + " x", "[REDACTED github token] x"),
        ("slack token", "xoxb-1234567890-abcdefghij", "[REDACTED slack token]"),
        ("api key", "key sk-" + "x" * 30 + ".", "key [REDACTED api key]."),
        ("jwt", "Authorization: eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "Authorization: [REDACTED jwt]"),
        ("bearer token", "Authorization: Bearer abcdefghijklmnop12345", "Authorization: Bearer [REDACTED]"),
        ("url password", "git clone https://bob:hunter22@example.com/x", "git clone https://bob:[REDACTED]@example.com/x"),
        ("url password", "postgres+ssl://u:p%40ss@db:5432/x", "postgres+ssl://u:[REDACTED]@db:5432/x"),
        ("secret assignment", "DB_PASSWORD=swordfish", "DB_PASSWORD=[REDACTED]"),
        ("secret assignment", "export AWS_SECRET_ACCESS_KEY='abcd1234'", "export AWS_SECRET_ACCESS_KEY='[REDACTED]'"),
        ("secret assignment", 'my.api-key: "tok_12345"', 'my.api-key: "[REDACTED]"'),
        ("secret assignment", "GITHUB_TOKEN = ghx", "GITHUB_TOKEN = ghx"),            # under 4 characters: kept
        ("secret assignment", "x_token_value=abcdef", "x_token_value=[REDACTED]"),
        ("secret assignment", "passwd:abcd", "passwd:[REDACTED]"),
        ("secret assignment", '{"api_key": "sk_live_abcdefghijkl1234"}', '{"api_key": "[REDACTED]"}'),   # a JSON key
        ("secret assignment", "DB_PASS=hunter2hunter2", "DB_PASS=[REDACTED]"),
        ("secret assignment", 'client_secret = "abc def ghi jkl"', 'client_secret = "[REDACTED]"'),
        ("basic auth", "Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==", "Authorization: Basic [REDACTED]"),
        ("url password", "postgres://user:pa/ssw0rd99@db.example/x", "postgres://user:[REDACTED]@db.example/x"),
    ]

    def test_words_that_only_look_like_the_new_forms_are_kept(self):
        """pass only as a word of the name, Basic only before base64, and a port isn't a URL password."""
        for text in ("bypass: enabled", "passthrough=enabled", "compass_heading: north", "passenger=someone",
                     '"gpu_compute_pass_ns": 550752.0', "One propagation pass: `out`", "Pass: `request_scope` called.",
                     '"js-tokens": "^4.0.0",', "a.pass ? 'wc-try-pass' : 'wc-try-fail'", '`"secret": true`',
                     '"image_token_id": "image_token_index",', '"eot_token": "<|im_end|>",', '"not_secret": "a.txt"',
                     'seg("  Input tokens:  ", CYAN), seg("2,847", TEXT, True)',
                     "Use basic internationalization here", "the basic attributes/methods of a Table",
                     "https://host.example:8080/a@b",
                     "https://registry.example:443/@scope/pkg", '"tokens": 1200, "seconds": 61.0',
                     'password_hint = "Enter your password"', '"not_secret": "they hold none"', '"api_key": "sk-..."',
                     '"token_classification_class": "ForTokenClassification",', '"ggml.tokens": "tokens",',
                     '"token-classification": "Token Classification",', "'token_str': 'problem'"):
            self.assertEqual(G.redact(text), (text, {}), text)

    def test_each_kind_still_masks(self):
        for kind, text, want in self.CASES:
            out, counts = G.redact(text)
            self.assertEqual(out, want, text)
            self.assertEqual(bool(counts), want != text, text)
            if want != text:
                self.assertIn(kind, counts, text)
        self.assertEqual({k for k, _, w in self.CASES if w}, {k for k, _ in G._REDACTIONS})

    def test_code_is_not_taken_for_a_secret(self):
        for text in ("token = token.strip()", "if not token:\n    continue", "for token in args.user.split(','):",
                     "self.api_key = api_key", "secret = get_secret(name)", "secret = get_secret(a, b)",
                     "token: Optional[str] = None", "password = args.password", "    password=\n    other_value",
                     "const token = ++state.token;", "token = token;", "api_key = *api_key,", "secret = !secret"):
            self.assertEqual(G.redact(text), (text, {}), text)

    def test_quoted_and_plain_values_still_count(self):
        for text in ('token = "token.strip()"', "db_password = changeme", "password: hunter22",
                     "export ACCESS_KEY=AbCd1234", "secret='get_secret(x)'", "token = ++hunter22;", "password = s3cret;",
                     "password=my(secret)1", "token=[abc12345]", "api_key=val{prod}99"):
            self.assertIn("secret assignment", G.redact(text)[1], text)

    def test_stand_ins_are_not_taken_for_a_secret(self):
        """Types, references, placeholders and token counts: what a real project's code and docs put beside a
        secret's name (a TypeScript project had 140 files hidden in the sandbox for these)."""
        for text in ("token: string,", "TOKENS: Record<string, number>", "tokens: Required<TokenCounts>",
                     "apiKey: boolean", "secret = None", "token: number[]", "permissions:\n  id-token: write",
                     "API_KEY=${OPENAI_API_KEY:-}", "token=${h.token}`,", "export KEY=$API_KEY_ENV", "API_KEY=sk-...",
                     "maxTokens: 4096,", "TOKENS = 8192", "completionTokens: 1000", "tokenizer: ratios",
                     "tokenIndex: number,", "TokenAt: null", "tokens: left", "over tokens: `open` is empty",
                     "tokens = parsed.usage?.prompt_tokens", "token = process.env.NOTION_TOKEN",
                     "token = this.session.token", "maxTokens: Number(flags.get('max'))", 'token: format!("{}", x),',
                     "token: `l:${j}`,"):
            self.assertEqual(G.redact(text), (text, {}), text)

    def test_docs_placeholders_and_where_a_secret_is_kept_are_not_a_secret(self):
        """What a project's Markdown docs put beside a secret's name (a project had four docs emptied in the sandbox
        for these, and its doc tests failed there): a placeholder, the variable, file or store a secret is kept in,
        and a tokenizer. Quoted or not."""
        for text in ("npm run mcp -- --bridge-token=my-token", "password: your_password", "api_key=<key>",
                     "secret: xxxxxxxx", "token: ********", "--api-key-env=NAME", "--api-key-env=TOGETHER_API_KEY",
                     "TOKEN_FILE=\"${XDG_CONFIG_HOME:-$HOME/.config}/app/mcp-token\"", "password_path: /run/pw",
                     "SECRET_VAR=MY_SECRET", "--password-store=gnome-libsecret", "a stand-in for the tokenizer: **the",
                     'token: "my-token"', "'apiKey': 'your-api-key'"):
            self.assertEqual(G.redact(text), (text, {}), text)
            self.assertFalse(G.looks_secret(text, "doc/README.md"), text)

    def test_what_a_placeholder_or_pointer_could_hide_still_counts(self):
        """A value that only starts like a placeholder, and a known credential beside a pointer's name."""
        for text in ("token=my-dog-rex2024", "password: yourpassword1", "token: <abc>def12", "secret: xxxxyz12",
                     "password: <Tr0ub4dor&3>", 'TOKENIZER_API_KEY: "abcd1234efgh"'):
            self.assertIn("secret assignment", G.redact(text)[1], text)
        self.assertIn("github token", G.redact("TOKEN_FILE=ghp_" + "a" * 36)[1])
        self.assertIn("api key", G.redact("KEY_PATH=sk-" + "a" * 30)[1])

    def test_what_a_stand_in_could_hide_still_counts(self):
        """The forms a credential can take beside the stand-ins: a plain or upper-case word, a dotted word, a
        lower-case $, a template without ${, a number beside a name that doesn't count tokens."""
        for text in ("password: hunter22", "api_key: Swordfish", "password: abc.def", "password: my.secret_pass",
                     "token: ABCD1234EFGH", "PASSWORD=SUPER_SECRET_1", "secret=$ecret123", "token: `abc123secret`",
                     "password: 12345678", "token = 52787123", "tokens: 'abc12345'", "token=${A}&password=hunter2"):
            self.assertIn("secret assignment", G.redact(text)[1], text)


    def test_a_value_in_a_fallback_or_an_argument_still_counts(self):
        """A secret's name with code beside it is excused, but a string literal later in the statement that the code
        uses as a value (a fallback, a later argument, a constructor's argument) is checked, in every file."""
        for text, path in (("const secret = process.env.JWT_SECRET || 'supersecret';", "a.ts"),
                           ('const apiKey = process.env.KEY ?? "abcd1234efgh";', "a.ts"),
                           ('SECRET_KEY = os.getenv("SECRET_KEY", "django-insecure-abc123xyz")', "a.py"),
                           ('password = os.environ.get("PASSWORD", "hunter22")', "a.py"),
                           ('password = os.environ.get("PASSWORD", "hunter22")', ".env"),
                           ("password = os.getenv('PW') or 'hunter22'", "a.py"),
                           ('let password = String::from("hunter22");', "a.rs"),
                           ('let token = Some("abcd1234efgh");', "a.rs"),
                           ("token = jwt.sign(payload, 'secret-key-123')", "a.ts")):
            self.assertTrue(G.looks_secret(text, path), (path, text))

    def test_a_lookup_key_a_name_or_a_number_in_the_statement_is_not_a_value(self):
        for text, path in (("token = req.headers.get('authorization')", "a.ts"), ("const password = hash(pw, 'sha256')", "a.ts"),
                           ("apiKey: process.env.KEY ?? ''", "a.ts"), ("token: z.string().min(1, 'Token is required')", "a.ts"),
                           ("password = request.form.get('password')", "a.py"), ("apiKey = t('settings.apiKey')", "a.ts"),
                           ("const maxTokens = positiveFlag(flags, 'max-tokens') ?? DEFAULT_MAX", "a.ts"),
                           ("const promptTokens = Number(arg('prompt-tokens', '6000'))", "a.mjs"),
                           ("tokens: Number(flags.has('window') ? 1 : 2) ?? 'unknown'", "a.ts"),
                           ("token = crypto.randomBytes(32).toString('hex')", "a.ts"),
                           ('"tokenizer": kwargs.pop("tokenizer", None),', "a.py"),
                           ("{'score': 0.042, 'token': 3291, 'token_str': 'problem'}", "a.py"),
                           ("/** `x-api-key: abc…`, `api_key=abc…`: the value goes */", "a.ts")):
            self.assertFalse(G.looks_secret(text, path), (path, text))

    def test_a_keys_value_ends_at_the_next_key(self):
        """A name written as a key ("tokens": 3250) has a value of its own: the literals of the keys after it, in a
        JSON log's line, are no fallback. One in the key's own value still is."""
        line = ('{"usage": {"input_tokens": 3250, "output_tokens": null}, "id": "34b4e9cd-6f29-9e0a", '
                '"tags": ["a", "[web:citation_id]", "[post:citation_id]"], "text": "}]}], "}')
        self.assertFalse(G.looks_secret(line, "log.jsonl"), line)
        for text, path in (('{"token": os.environ.get("TOKEN") or "hunter22", "next": "x"}', "a.py"),
                           ("{'secret': process.env.S || 'supersecret', 'n': 1}", "a.ts"),
                           ('"token": kwargs.pop("token", "hunter22"),', "a.py"), ('"auth_token": "tokenvalue9"', "a.py")):
            self.assertTrue(G.looks_secret(text, path), (path, text))

    def test_a_tokens_name_excuses_only_a_number_or_a_short_plain_word(self):
        for text in ("export SLACK_TOKENS=abcd1234efgh5678", "api_tokens: abcd1234efgh5678", "access_tokens = ya29_abcdefgh",
                     "TOKENIZER_KEY=abcd1234efgh5678", "tokens: abcdefghijklmnopq", "PASSWORD=Hunter<2secret",
                     "PASSWORD=Hunter<secret2", "PASSWORD=abc...def"):
            self.assertIn("secret assignment", G.redact(text)[1], text)

    def test_unterminated_private_key_header_is_left_alone(self):
        text = "-----BEGIN PRIVATE KEY-----\nabc"
        self.assertEqual(G.redact(text), (text, {}))

    def test_two_keys_and_text_after_the_last(self):
        k = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
        out, counts = G.redact(f"{k}\nmid\n{k}\ntail -----BEGIN PRIVATE KEY-----")
        self.assertEqual(out, "[REDACTED private key]\nmid\n[REDACTED private key]\ntail -----BEGIN PRIVATE KEY-----")
        self.assertEqual(counts, {"private key": 2})


class TestSourceFiles(unittest.TestCase):
    """In a source file a string has to be quoted, so an unquoted value beside a secret's name is code."""

    def test_unquoted_values_in_source_files_are_code(self):
        for path in ("src/a.ts", "x.tsx", "y.mjs", "lib/z.py", "core/m.rs", "M.java", "k.GO"):
            for text in ("token = stroking;", "token: tokenIndex", "const password = s3cret;", "token = tokens[i]!"):
                self.assertFalse(G.looks_secret(text, path), (path, text))
                self.assertEqual(G.redact(text, code=G.is_code(path)), (text, {}), (path, text))

    def test_quoted_values_and_known_formats_still_count_in_source_files(self):
        for text in ("const token = 'abc12345';", 'password = "hunter22"', "token: `abc123secret`",
                     "x = sk-" + "a" * 30, "auth = Bearer abcdefghijklmnop12345", "u = https://bob:hunter22@x.org/",
                     "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"):
            self.assertTrue(G.looks_secret(text, "src/a.ts"), text)

    def test_other_files_and_no_path_keep_unquoted_values(self):
        for path in (None, "", ".env", "run.sh", "config.yml", "settings.toml", "app.ini", "c.json", "README.md",
                     "notes.txt", "a.ts.env", "Makefile"):
            self.assertTrue(G.looks_secret("TOKEN=hunter22", path), path)

    def test_the_sandbox_hides_a_config_but_not_source(self):
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("a.ts", "const token = stroking\n"), ("b.ts", "const token = 'hunter2hunter2'\n"),
                               (".envrc", "TOKEN=hunter2hunter2\n"), ("c.yml", "token: hunter2hunter2\n")):
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)
            box = G.Sandbox.__new__(G.Sandbox)
            box.root, box.read_only, box.cache, box.excused = d, [], {}, lambda: set()
            files, _ = box.masks()
            self.assertEqual(sorted(files), [".envrc", "b.ts", "c.yml"])


class TestQuotedSentences(unittest.TestCase):
    """A quoted value with spaces is excused as a message only when every part of it is one a message is written
    with. Made-up secrets."""
    SECRET = "Tr0ub4dor in the 9 vaults!x"
    LINE = f'password = "{SECRET}"'
    MASKED = 'password = "[REDACTED]"'

    def test_redact_and_looks_secret(self):
        self.assertEqual(G.redact(self.LINE), (self.MASKED, {"secret assignment": 1}))
        self.assertTrue(G.looks_secret(self.LINE))
        for path in (".env", "a.py", "a.ts", "README.md"):
            self.assertTrue(G.looks_secret(self.LINE, path), path)
        self.assertEqual(G.redact(self.LINE, code=True)[0], self.MASKED)

    def test_memory_and_the_audit_page(self):
        self.assertTrue(G.memory_has_secret(self.LINE))
        with tempfile.TemporaryDirectory() as d:
            audit = G.Audit(os.path.join(d, "audit.log"))
            audit.log("note", note=self.LINE)
            entry, = audit.page(scope="all")["entries"]
            self.assertEqual(entry["note"], self.MASKED)

    def test_an_attachment_and_a_tools_result(self):
        ui = G.JsonUI(io.StringIO(), io.StringIO())
        ui.queue_attach({"text": self.LINE, "label": "env"})
        self.assertIn(self.MASKED, ui.queue[0][1])
        self.assertNotIn(self.SECRET, ui.queue[0][1])
        with tempfile.TemporaryDirectory() as d:
            eng = types.SimpleNamespace(audit=G.Audit(os.path.join(d, "audit.log")), secrets=lambda: [])
            p = G.Proposal("e1", "external", "tc1", tool="job_details", args={})
            p.decision, p.result = "ok", self.LINE
            out = G.Engine.perform(eng, p)
            self.assertIn(self.MASKED, out)
            self.assertNotIn(self.SECRET, out)

    def test_the_sandbox_hides_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("conf.yml", "a.py"):
                with open(os.path.join(d, name), "w") as f:
                    f.write(self.LINE + "\n")
            box = G.Sandbox.__new__(G.Sandbox)
            box.root, box.read_only, box.cache, box.excused = d, [], {}, lambda: set()
            files, _ = box.masks()
            self.assertEqual(sorted(files), ["a.py", "conf.yml"])

    def test_one_common_word_does_not_excuse_the_rest(self):
        for value in (
                "the pa55word", "open the d00r", "Xk9#mQ2 is it", "correct horse for h4rse", "my cat is Fl!ffy",
                "the blue$sky", "a horse;battery staple", "this is pa@ss", "the key=value9 one", "not so.Fast_9x",
                "it was 12345678901 then", "the {Zq#7} of it", "look at /aB3/x9Q now", "the vault! opens?now"):
            text = f'password = "{value}"'
            self.assertEqual(G.redact(text), (self.MASKED, {"secret assignment": 1}), text)

    def test_ordinary_messages_are_not_taken_for_a_secret(self):
        for message in (
                "Enter your password", "Password must be at least 8 characters.", "The token has expired: ",
                "Your passwords don't match!", "Loading the secret from the vault...", "Re-enter the password, please",
                "Type 'yes' to confirm (y/n)?", "No password given for %s", "The token {name!r} was not found",
                "Set ${API_KEY} in your environment", "api_key and API_SECRET are not set",
                "Could not read ~/.config/app/token from disk", "See https://example.com/docs/keys for help",
                "The file(s) in src/ and .env are skipped", "Use an 8-character UTF-8 string, e.g. a word",
                "Mot de passe oublié ? Cliquez on «Aide»", "Пароль is required — try again", "That is the wrong password\\n",
                "You're 100% sure this is it?"):
            text = f'password_hint = "{message}"'
            self.assertEqual(G.redact(text), (text, {}), text)

    def test_a_passphrase_of_plain_words_is_the_documented_limit(self):
        text = 'passphrase = "the horse ate a battery and a staple"'
        self.assertEqual(G.redact(text), (text, {}))
        self.assertFalse(G.looks_secret(text))


class TestEndpointKey(unittest.TestCase):
    def test_masked_under_an_unknown_variable_name(self):
        text = f"HPC_LLM_CRED={KEY}\nagain {KEY}"
        self.assertEqual(G.redact(text)[0], text)                 # patterns alone do not know it
        out, counts = G.redact(text, [KEY])
        self.assertNotIn(KEY, out)
        self.assertEqual(out, "HPC_LLM_CRED=[REDACTED endpoint key]\nagain [REDACTED endpoint key]")
        self.assertEqual(counts, {"endpoint key": 2})

    def test_short_empty_and_missing_values_are_ignored(self):
        text = "abcdefg hello abcdefg"
        for secrets in ([""], [None], ["abcdefg"], ["a"], [], None):
            self.assertEqual(G.redact(text, secrets or ()), (text, {}), secrets)

    def test_eight_characters_is_enough(self):
        self.assertEqual(G.redact("k=12345678!", ["12345678"])[0], "k=[REDACTED endpoint key]!")

    def test_engine_secrets_with_and_without_a_key(self):
        eng = types.SimpleNamespace(client=types.SimpleNamespace(_key=KEY))
        self.assertEqual(G.Engine.secrets(eng), [KEY])
        self.assertEqual(G.redact("a", G.Engine.secrets(types.SimpleNamespace(client=object()))), ("a", {}))

    def test_json_attach(self):
        out = io.StringIO()
        ui = G.JsonUI(io.StringIO(), out)
        ui.queue_attach({"text": f"HPC_LLM_CRED={KEY}"})                  # no engine yet
        self.assertIn(KEY, ui.queue[0][1])
        ui.engine = types.SimpleNamespace(secrets=lambda: [KEY])
        ui.queue_attach({"text": f"HPC_LLM_CRED={KEY}", "label": "env"})
        self.assertNotIn(KEY, ui.queue[1][1])
        self.assertIn("[REDACTED endpoint key]", ui.queue[1][1])
        self.assertIn('"endpoint key": 1', out.getvalue())

    def test_external_tool_result(self):
        tmp = tempfile.mkdtemp(prefix="hoplon-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        eng = types.SimpleNamespace(audit=G.Audit(os.path.join(tmp, "audit.log")),
                                    secrets=lambda: [KEY])
        p = G.Proposal("e1", "external", "tc1", tool="job_details", args={})
        p.decision, p.result = "ok", f"env: HPC_LLM_CRED={KEY}"
        out = G.Engine.perform(eng, p)
        self.assertNotIn(KEY, out)
        self.assertIn("[REDACTED endpoint key]", out)


class Editor(unittest.TestCase):
    """review_output with the editor replaced by a function that records the buffer and returns it."""

    def review(self, lead, text, key=None):
        seen = {}

        def edit(buf, title, what, cancel):
            seen["buf"], seen["title"] = buf, title
            return buf

        eng = types.SimpleNamespace(share=lambda *a: None, secrets=lambda: [key])
        with mock.patch.object(G, "edit_text", edit):
            kept = G.review_output(eng, "run", lead, text, "Output of: x")
        return kept, seen

    def test_escapes_and_zero_width_are_visible_and_noted(self):
        kept, seen = self.review(["I ran this:", "```", "echo hi", "```", "Output:"], "ok\x1b[2Jgone\u200b!")
        self.assertEqual(kept, seen["buf"])
        for bad in ("\x1b", "\u200b"):
            self.assertNotIn(bad, kept)
        self.assertIn("\\x1b[2J", kept)
        self.assertIn("\\u200b", kept)
        self.assertIn("Hidden or control characters", seen["title"])

    def test_tag_characters_are_visible(self):
        if not G.exact("\U000e0041")[1]:
            self.skipTest("exact() does not flag tag characters in this tree")
        kept, seen = self.review(["lead"], "a\U000e0041b")
        self.assertNotIn("\U000e0041", kept)
        self.assertIn("Hidden or control characters", seen["title"])

    def test_lead_is_escaped_too(self):
        kept, seen = self.review(["I ran this\x1b[31m:", "```", "echo \u202e", "```", "Output:"], "plain")
        self.assertNotIn("\x1b", kept)
        self.assertNotIn("\u202e", kept)
        self.assertIn("Hidden or control characters", seen["title"])

    def test_clean_output_has_no_hidden_note_and_keeps_newlines_and_tabs(self):
        kept, seen = self.review(["lead"], "a\tb\nc")
        self.assertIn("a\tb\nc", kept)
        self.assertNotIn("Hidden or control", seen["title"])

    def test_key_and_patterns_masked_before_the_editor(self):
        kept, seen = self.review(["lead"], f"HPC_LLM_CRED={KEY}\nDB_PASSWORD=swordfish", KEY)
        self.assertNotIn(KEY, kept)
        self.assertNotIn("swordfish", kept)
        self.assertIn("endpoint key", seen["title"])


class TestRunColours(unittest.TestCase):
    def test_colour_codes_are_removed_from_run_output(self):
        tmp = tempfile.mkdtemp(prefix="hoplon-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = G.Proposal("c1", "command", "tc1", command=r"printf '\033[31mred\033[0m plain\r\nbell\007\n'", reason="r")
        bufs = []
        eng = types.SimpleNamespace(commands=[p], sandbox=None, audit=G.Audit(os.path.join(tmp, "audit.log")),
                                    secrets=lambda: [], share=lambda *a: None, user_turn=lambda *a: None,
                                    ui=G.PlainUI(), live_limit=lambda: 10)
        eng.run_shell = lambda *a: G.Engine.run_shell(eng, *a)

        def edit(text, title, what, cancel):
            bufs.append(text)
            return text

        with mock.patch.object(G, "edit_text", edit), mock.patch.dict(os.environ, {"SHELL": "/bin/sh"}), \
                mock.patch.object(G, "ask_yes", return_value=True), \
                mock.patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO())):
            G.Repl(eng).do_run("")
        shown = bufs[-1]
        self.assertIn("red plain", shown)
        self.assertNotIn("\x1b[31m", shown)
        self.assertNotIn("\\x1b", shown)                      # removed, not shown as an escape
        self.assertIn("\\x07", shown)                         # but other control characters are shown


class TestReplyCap(unittest.TestCase):
    def client(self, api, stream):
        ep = G.Endpoint({"name": "t", "base_url": api.url, "model": "m", "allow_http": True,
                         "params": {"stream": stream}}, "t.json")
        return G.Client(ep)

    def test_oversized_non_streaming_reply(self):
        with FakeAPI([reply("x" * 5000)]) as api, mock.patch.object(G, "REPLY_CAP", 1000):
            with self.assertRaises(G.HoplonError) as cm:
                self.client(api, False).chat([{"role": "user", "content": "hi"}], None, lambda t: None)
        self.assertEqual((cm.exception.code, cm.exception.kind), (G.EXIT_API, "api"))
        self.assertIn("exceeded", str(cm.exception))
        self.assertIn("nothing was performed", str(cm.exception))

    def test_oversized_streamed_reply(self):
        with FakeAPI([reply("x" * 5000)]) as api, mock.patch.object(G, "REPLY_CAP", 1000):
            with self.assertRaises(G.HoplonError) as cm:
                self.client(api, True).chat([{"role": "user", "content": "hi"}], None, lambda t: None)
        self.assertEqual((cm.exception.code, cm.exception.kind), (G.EXIT_API, "api"))
        self.assertIn("exceeded", str(cm.exception))

    def test_oversized_single_line(self):
        r = io.BytesIO(b"data: " + b"x" * 5000 + b"\n")
        with mock.patch.object(G, "REPLY_CAP", 1000), self.assertRaises(G.HoplonError):
            G.Client._stream(object(), r, lambda t: None)

    def sse(self, *deltas, usage=None):
        lines = [b"data: " + json.dumps({"choices": [{"delta": d}]}).encode() + b"\n" for d in deltas]
        if usage:
            lines.append(b"data: " + json.dumps({"choices": [], "usage": usage}).encode() + b"\n")
        return io.BytesIO(b"".join(lines) + b"data: [DONE]\n")

    def test_a_stream_reports_thinking_then_the_file_a_tool_call_writes(self):
        args = json.dumps({"path": "game/index.html", "content": "<html>" + "x" * 3000})
        deltas = [{"reasoning_content": "hm"}] * 3 + [
            {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "write_file", "arguments": args[:20]}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": args[20:40]}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": args[40:]}}]}]
        seen, me = [], types.SimpleNamespace(_got=lambda line: None, _clean=G.Client._clean)
        with mock.patch.object(G, "PROGRESS_EVERY", 0):
            msg, _ = G.Client._stream(me, self.sse(*deltas), lambda t: None, seen.append)
        self.assertEqual(seen[:3], [{"phase": "thinking", "tokens": n} for n in (1, 2, 3)])
        self.assertEqual(seen[3], {"phase": "tool", "tool": "write_file", "bytes": 20})     # no path yet
        self.assertEqual(seen[-1], {"phase": "tool", "tool": "write_file", "bytes": len(args),
                                    "path": "game/index.html"})
        self.assertEqual(json.loads(msg["tool_calls"][0]["function"]["arguments"])["path"], "game/index.html")
        self.assertEqual((me.generated["tokens"], me.generated["estimated"]), (6, True))     # pieces, no usage

    def test_the_servers_usage_counts_when_it_sends_one(self):
        me = types.SimpleNamespace(_got=lambda line: None, _clean=G.Client._clean)
        G.Client._stream(me, self.sse({"content": "hi"}, usage={"completion_tokens": 42}), lambda t: None)
        self.assertEqual((me.generated["tokens"], me.generated["estimated"]), (42, False))

    def test_replies_under_the_cap_still_work(self):
        for stream in (False, True):
            with FakeAPI([reply("hello there")]) as api:
                msg, _ = self.client(api, stream).chat([{"role": "user", "content": "hi"}], None, lambda t: None)
            self.assertEqual(msg["content"], "hello there", stream)

    def test_malformed_endpoint_replies_raise_hoplon_error(self):
        class FakeResp(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): pass
        ep = G.Endpoint({"name": "t", "base_url": "http://127.0.0.1:9999/v1", "model": "m",
                         "params": {"stream": False}}, "t.json")
        cl = G.Client(ep)
        cl._request = lambda path, body=None, trace=False, timeout=None: FakeResp(b"<html>502</html>")
        with self.assertRaises(G.HoplonError) as cm:
            cl.chat([], None, lambda t: None)
        self.assertEqual((cm.exception.code, cm.exception.kind), (G.EXIT_API, "api"))
        cl._request = lambda path, body=None, trace=False, timeout=None: FakeResp(b'{"data": 123}')
        self.assertEqual(cl.model_list(), [])


if __name__ == "__main__":
    unittest.main()
