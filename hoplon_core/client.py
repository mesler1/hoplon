# hoplon_core/client.py: the model endpoint (a handler: the model request).
#
# Endpoint (a profile's server, model and key) and Client, which sends a conversation and reads the reply: no
# redirects, no proxies unless asked, replies capped in size.
#
# Uses: base

HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def _is_loopback(host):
    if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _trusted_adc_script():
    """Locate and validate the shipped contrib/gcp-adc-token script.
    Refuses symlinks, non-executable files, files or ancestor directories owned by another user,
    and files or non-sticky ancestor directories writable by group or others."""
    contrib = bundled_dir("contrib")
    if not contrib:
        raise HoplonError("Google Cloud ADC helper script (contrib/gcp-adc-token) not found", EXIT_PROFILE)
    path = os.path.join(contrib, "gcp-adc-token")
    try:
        st = os.lstat(path)
    except OSError:
        raise HoplonError(f"Google Cloud ADC helper script not found at {path}", EXIT_PROFILE) from None
    if not stat.S_ISREG(st.st_mode):
        raise HoplonError(f"ADC script {path} must be a regular file (not a symlink)", EXIT_PROFILE)
    if not os.access(path, os.X_OK):
        raise HoplonError(f"ADC script {path} is not executable (chmod u+x)", EXIT_PROFILE)
    uid = os.geteuid()
    if st.st_uid not in (0, uid) or (st.st_mode & 0o022):
        raise HoplonError(f"ADC script {path} must be owned by you or root and not writable by group or others",
                          EXIT_PROFILE)
    real = os.path.realpath(path)
    checked = set()
    for start in dict.fromkeys((os.path.dirname(os.path.abspath(path)), os.path.dirname(real))):
        d = start
        while True:
            if d in checked:
                break
            checked.add(d)
            try:
                ds = os.stat(d)
            except OSError as e:
                raise HoplonError(f"cannot inspect ADC script directory {d}: {e.strerror or e}",
                                  EXIT_PROFILE) from None
            if ds.st_uid not in (0, uid) or (others_can_write(ds) and not ds.st_mode & stat.S_ISVTX):
                raise HoplonError(f"ADC script directory {d} is owned by another user or writable by others; refused",
                                  EXIT_PROFILE)
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
    return real


def _run_adc_script(script_path):
    """Run the ADC contrib script directly (no shell) with a minimal environment and bounded time/output.
    Returns a validated single-line bearer token; never echoes stdout or raw token bytes on error."""
    env = {"PATH": os.environ.get("PATH") or "/usr/bin:/bin",
           "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    if os.environ.get("LANG"):
        env["LANG"] = os.environ["LANG"]
    for name in ADC_ENV_VARS:
        val = os.environ.get(name)
        if val is not None:
            env[name] = val
    try:
        proc = subprocess.Popen([script_path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd="/", env=env, start_new_session=True, close_fds=True)
    except OSError as e:
        raise HoplonError(f"cannot run ADC script {script_path}: {e.strerror or e}", EXIT_PROFILE) from None
    out_fd, err_fd = proc.stdout.fileno(), proc.stderr.fileno()
    out_buf, err_buf = bytearray(), bytearray()
    live = {out_fd, err_fd}
    deadline = time.monotonic() + ADC_TIMEOUT
    timed_out = over = False

    def kill_group():
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    try:
        while live:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            ready = select.select(list(live), [], [], min(0.05, remaining))[0]
            for fd in ready:
                chunk = os.read(fd, 4096)
                if not chunk:
                    live.discard(fd)
                    continue
                if fd == out_fd:
                    if len(out_buf) + len(chunk) > ADC_TOKEN_CAP:
                        over = True
                        break
                    out_buf += chunk
                elif len(err_buf) < 4096:
                    err_buf += chunk[:4096 - len(err_buf)]
            if over:
                break
        if not timed_out and not over and proc.poll() is None:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        kill_group()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
    if timed_out:
        raise HoplonError(f"ADC token script timed out after {ADC_TIMEOUT} s", EXIT_PROFILE)
    if over:
        raise HoplonError("ADC token script output exceeded size limit", EXIT_PROFILE)
    if proc.returncode != 0:
        msg = one_line(redact(err_buf.decode("utf-8", "replace").strip())[0])[0][:300]
        detail = f": {msg}" if msg else ""
        raise HoplonError(f"ADC token script failed (exit {proc.returncode}){detail}", EXIT_PROFILE)
    try:
        token = out_buf.decode("utf-8").strip("\r\n")
    except UnicodeDecodeError:
        raise HoplonError("ADC token script returned non-UTF-8 output", EXIT_PROFILE) from None
    if not token or any(ord(c) <= 32 or ord(c) >= 127 for c in token):
        raise HoplonError("ADC token script returned an invalid token", EXIT_PROFILE)
    return token


class Endpoint:
    """Where requests go and how they are authenticated."""

    def __init__(self, data, path):
        self.path = path
        self.data = data
        if not isinstance(data, dict):
            raise HoplonError(f"{path}: an endpoint must be a JSON object", EXIT_PROFILE)
        unknown = set(data) - ENDPOINT_KEYS
        if unknown:
            hint = " (persona fields belong in a profile, under profiles/)" if unknown & PROFILE_KEYS else ""
            raise HoplonError(f"{path}: unknown endpoint fields: {', '.join(sorted(unknown))}{hint}", EXIT_PROFILE)
        for k in ("name", "base_url", "model"):
            if not isinstance(data.get(k), str) or not data[k]:
                raise HoplonError(f"{path}: '{k}' is required", EXIT_PROFILE)
        self.name, self.base_url = data["name"], data["base_url"].rstrip("/")
        self.aliases = data.get("aliases", {})
        if not (isinstance(self.aliases, dict) and all(isinstance(k, str) and ALIAS_NAME.fullmatch(k)
                                                       and isinstance(v, str) and MODEL_ID.fullmatch(v)
                                                       for k, v in self.aliases.items())):
            raise HoplonError(f"{path}: 'aliases' must map short names (a letter, then letters, digits, '_', '-') "
                              "to the server's model names", EXIT_PROFILE)
        if "auto" in self.aliases:
            raise HoplonError(f"{path}: 'auto' can't be an alias; it means the server's first model", EXIT_PROFILE)
        self.model = self.resolve(data["model"])        # "model" may name an alias too
        self.adc = data.get("adc", False)
        if type(self.adc) is not bool:
            raise HoplonError(f"{path}: 'adc' must be true or false", EXIT_PROFILE)
        key_sources = [k for k in ("key_env", "key_file") if k in data] + (["adc"] if self.adc else [])
        if len(key_sources) > 1:
            raise HoplonError(f"{path}: give at most one of key_env, key_file, or adc", EXIT_PROFILE)
        self.key_env, self.key_file = data.get("key_env"), data.get("key_file")
        for k in ("key_file", "ca_bundle", "proxy"):
            if k in data and not (isinstance(data[k], str) and data[k]):
                raise HoplonError(f"{path}: '{k}' must be a non-empty string", EXIT_PROFILE)
        if not isinstance(data.get("description", ""), str):
            raise HoplonError(f"{path}: 'description' must be a string", EXIT_PROFILE)
        if self.key_env is not None and not (isinstance(self.key_env, str) and ENV_NAME_RE.fullmatch(self.key_env)):
            raise HoplonError(f"{path}: 'key_env' must be a plain variable name (letters, digits, underscore)",
                             EXIT_PROFILE)
        self.limit_set = "context_limit" in data       # a setting is a ceiling: a model's smaller listed size wins
        self.context_limit = data.get("context_limit", DEFAULT_CONTEXT_LIMIT)
        if type(self.context_limit) is not int or not 1 <= self.context_limit <= CONTEXT_LIMIT_MAX:
            raise HoplonError(f"{path}: 'context_limit' must be a whole number of tokens from 1 to "
                             f"{CONTEXT_LIMIT_MAX:,}", EXIT_PROFILE)
        self.blessed_limit = self.context_limit     # for a model whose size the server doesn't say, an alias's too
        # Where the limit came from: "setting" (blessed with the endpoint), "model list" (the server said) or "default"
        # (a guess). Without a setting the server's list may still say (limit_pending): Engine.limit asks, once. What the
        # server says is never written back: it isn't blessed, so it isn't part of the endpoint.
        self.limit_source = "setting" if self.limit_set else "default"
        self.limit_pending = not self.limit_set
        self.timeout = data.get("timeout", 120)
        if type(self.timeout) not in (int, float) or not (math.isfinite(self.timeout) and
                                                          TIMEOUT_RANGE[0] <= self.timeout <= TIMEOUT_RANGE[1]):
            raise HoplonError(f"{path}: 'timeout' must be a number of seconds from {TIMEOUT_RANGE[0]} to "
                             f"{TIMEOUT_RANGE[1]}", EXIT_PROFILE)
        self.timeout = float(self.timeout)
        self.min_interval_set = "min_interval" in data
        self.min_interval = parse_min_interval(data["min_interval"], path) if self.min_interval_set else None
        self.ca_bundle = data.get("ca_bundle")
        self.headers = data.get("headers", {})
        self.params = data.get("params", {})
        if not isinstance(self.params, dict):
            raise HoplonError(f"{path}: 'params' must be an object of request settings", EXIT_PROFILE)
        self.params = dict(self.params)
        self.allow_http = data.get("allow_http", False)
        if type(self.allow_http) is not bool:
            raise HoplonError(f"{path}: 'allow_http' must be true or false", EXIT_PROFILE)
        self.vision = data.get("vision", False)       # its model takes images you attach
        if type(self.vision) is not bool:
            raise HoplonError(f"{path}: 'vision' must be true or false", EXIT_PROFILE)
        self.proxy = data.get("proxy")
        if not isinstance(self.headers, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                         for k, v in self.headers.items()):
            raise HoplonError(f"{path}: 'headers' must map names to strings", EXIT_PROFILE)
        for k, v in self.headers.items():
            if not HEADER_NAME.fullmatch(k):
                raise HoplonError(f"{path}: invalid header name {one_line(k)[0]!r}", EXIT_PROFILE)
            if any(c in "\r\n\x00" or (c != "\t" and not (32 <= ord(c) <= 255)) for c in v):
                raise HoplonError(f"{path}: invalid value for header '{k}'", EXIT_PROFILE)
        if any(k.lower() in ("authorization", "proxy-authorization", "cookie") for k in self.headers):
            raise HoplonError(f"{path}: credentials don't belong in an endpoint's headers; use key_env, key_file, or adc",
                             EXIT_PROFILE)
        for k in ("model", "messages", "tools"):
            if k in self.params:
                raise HoplonError(f"{path}: params may not set '{k}'", EXIT_PROFILE)
        if type(self.params.get("stream", True)) is not bool:
            raise HoplonError(f"{path}: params' 'stream' must be true or false", EXIT_PROFILE)
        if any(c in self.base_url for c in "\r\n\t "):
            raise HoplonError(f"{path}: base_url must not contain whitespace or control characters", EXIT_PROFILE)
        try:
            u = urllib.parse.urlsplit(self.base_url)
            _ = u.port
        except ValueError:
            raise HoplonError(f"{path}: base_url must be an http(s) URL", EXIT_PROFILE) from None
        if u.scheme not in ("https", "http") or not u.hostname or u.query or u.fragment:
            raise HoplonError(f"{path}: base_url must be an http(s) URL", EXIT_PROFILE)
        if u.username or u.password or "@" in u.netloc:
            raise HoplonError(f"{path}: base_url must not contain credentials", EXIT_PROFILE)
        if u.scheme == "http" and not (_is_loopback(u.hostname) or self.allow_http):
            raise HoplonError(f"{path}: plain HTTP to {u.hostname} needs \"allow_http\": true", EXIT_PROFILE)
        self.is_remote = not _is_loopback(u.hostname)
        if self.proxy is not None:
            try:
                pu = urllib.parse.urlsplit(str(self.proxy))
                _ = pu.port
            except ValueError:
                raise HoplonError(f"{path}: 'proxy' must be an http(s) URL", EXIT_PROFILE) from None
            if pu.scheme not in ("http", "https") or not pu.hostname:
                raise HoplonError(f"{path}: 'proxy' must be an http(s) URL", EXIT_PROFILE)

    @classmethod
    def load(cls, path):
        return cls.parse(read_bytes_or_missing(path, "endpoint"), path)

    @classmethod
    def parse(cls, raw, path):
        return cls(parse_json_bytes(raw, path), os.path.abspath(path))

    def resolve(self, name):
        """The server's model name for name: an alias of this endpoint is looked up first."""
        return self.aliases.get(name, name)

    def alias_of(self, model=None):
        """This endpoint's alias for a model (the current one by default), or None."""
        model = self.model if model is None else model
        return next((k for k, v in self.aliases.items() if v == model), None)

    def shown_model(self, model=None):
        """The model as hoplon shows it: "high (pro-model)" for an alias, with a long server name shortened."""
        model = self.model if model is None else model
        alias = self.alias_of(model)
        return f"{alias} ({short_model(model)})" if alias else model

    def destination_id(self):
        """Fingerprint where a conversation goes, without storing endpoint headers or proxy credentials: the server
        (scheme, host and port), and the proxy, CA bundle and headers that reach it. Not the model or the URL's
        path, so switching models on the same server doesn't need consent each time."""
        u = urllib.parse.urlsplit(self.base_url)
        port = u.port or {"https": 443, "http": 80}.get(u.scheme)
        fields = [u.scheme, (u.hostname or "").lower(), port, self.proxy, self.ca_bundle, self.headers]
        return hash_bytes(json.dumps(fields, sort_keys=True).encode())

    def key_source(self):
        """Where the key comes from, escaped for one line. Returns (text, flagged)."""
        if self.key_env:
            d, f = one_line(self.key_env)
            return f"environment variable ${d}", f
        if self.key_file:
            d, f = one_line(self.key_file)
            return f"file {d} (must be mode 0600)", f
        if self.adc:
            return f"Google Cloud ADC (contrib/gcp-adc-token, refreshed every {ADC_REFRESH_SECONDS // 60} min)", False
        return "none (no Authorization header is sent)", False

    def key(self):
        if self.adc:
            return _run_adc_script(_trusted_adc_script())
        if self.key_env:
            v = os.environ.get(self.key_env)
            if not v:
                raise HoplonError(f"endpoint '{self.name}' reads its key from ${self.key_env}, which is not set",
                                 EXIT_PROFILE)
            return v.strip()
        if self.key_file:
            p = os.path.expanduser(self.key_file)
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                fd = os.open(p, flags)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise HoplonError(f"key file {p} must not be a symlink", EXIT_PROFILE) from None
                raise HoplonError(f"key file {p}: {e.strerror or e}", EXIT_PROFILE) from None
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise HoplonError(f"key file {p} must be a regular file", EXIT_PROFILE)
                if st.st_mode & 0o077:
                    raise HoplonError(f"key file {p} must be mode 0600 (it is {stat.S_IMODE(st.st_mode):04o})",
                                     EXIT_PROFILE)
                if st.st_uid != os.getuid():
                    raise HoplonError(f"key file {p} is not owned by you", EXIT_PROFILE)
                with os.fdopen(fd, "rb") as f:
                    fd = None
                    raw = f.read(65537)
            except HoplonError:
                raise
            except OSError as e:
                raise HoplonError(f"key file {p}: {e.strerror or e}", EXIT_PROFILE) from None
            finally:
                if fd is not None:
                    os.close(fd)
            if len(raw) > 65536:
                raise HoplonError(f"key file {p} is too large", EXIT_PROFILE)
            try:
                return raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                raise HoplonError(f"key file {p} is not valid UTF-8", EXIT_PROFILE) from None
        return None

    def summary(self):
        """The review screen, every field escaped to one line. Returns (text, flagged)."""
        flags = []

        def one(v):
            d, f = one_line(str(v))
            flags.append(f)
            return d

        url = one(self.base_url)
        host = urllib.parse.urlsplit(self.base_url).hostname or ""
        if not host.isascii():
            try:
                url += f"  (punycode: {host.encode('idna').decode('ascii')})"
            except UnicodeError:
                url += "  (this host name cannot be converted to punycode)"
        key, kflag = self.key_source()
        lines = [f"  endpoint: {one(self.name)}", f"  url:      {url}", f"  model:    {one(self.shown_model())}",
                 f"  key from: {key}", f"  context:  " + (f"{self.context_limit} tokens" if self.limit_set else
                                 f"not set: the server's model list says, else {DEFAULT_CONTEXT_LIMIT} tokens")]
        flags.append(kflag)
        if self.allow_http:
            lines.append("  [!] allow_http: prompts, files and the key may travel unencrypted")
        if self.proxy:
            lines.append(f"  proxy:    {one(self.proxy)}")
        if self.ca_bundle:
            lines.append(f"  CA:       {one(self.ca_bundle)}")
        if self.headers:
            lines.append(f"  headers:  {', '.join(one(k) for k in sorted(self.headers))}")
        if self.params:
            lines.append(f"  params:   {json.dumps(self.params, sort_keys=True)}")
        if self.min_interval_set:
            pacing = "off (0 s)" if self.min_interval == 0 else f"{self.min_interval:g} s between requests"
            lines.append(f"  pacing:   {pacing}")
        for k in sorted(self.aliases):
            lines.append(f"  alias:    {one(k)} sends to {one(self.aliases[k])}")
        return "\n".join(lines), any(flags)

    def use_model(self, model, size, listed=True):
        """Switch to model, whose size the server's list gave as `size` (None: it didn't say; listed False: nobody
        asked, as for an alias, so Engine.limit may). A setting is a ceiling: the smaller of it and the model's size
        holds, so a setting made for a large model can't overrun a small one. Never the last model's size."""
        self.model = model
        self.context_limit, self.limit_source = self.blessed_limit, "setting" if self.limit_set else "default"
        self.limit_pending = not size and not listed
        self.listed_size(size)

    def listed_size(self, size):
        """The server's list gives the model this size (None: it didn't say): used unless a setting is smaller."""
        if size and (not self.limit_set or size < self.blessed_limit):
            self.context_limit, self.limit_source = size, "model list"

    def effective_min_interval(self, default=DEFAULT_MIN_INTERVAL):
        """Seconds between requests to this endpoint: its own setting if given, else default for remote (non-loopback)
        endpoints and 0 for loopback endpoints."""
        if self.min_interval_set:
            return self.min_interval
        return float(default) if self.is_remote else 0.0

    def info(self):
        return {"name": self.name, "base_url": self.base_url, "model": self.model, "alias": self.alias_of(),
                "vision": self.vision}


def alias_hint(ep, name):
    """What to add when a name that looks like an alias isn't one of this endpoint's."""
    if not name or not ALIAS_NAME.fullmatch(name):
        return ""
    have = f" (it has: {', '.join(sorted(ep.aliases))})" if ep.aliases else ""
    return f"{have}; add \"aliases\": {{\"{name}\": \"MODEL\"}} to the endpoint file and bless it again"


def short_model(model, n=32):
    """A server's model name, shortened for display: its last path part, cut to n characters."""
    tail = model.rsplit("/", 1)[-1] or model
    return tail if len(tail) <= n else tail[:n - 1] + "…"


# --------------------------------------------------------------------------
# HTTP client

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HoplonError(f"the endpoint answered with a redirect ({code}) to {newurl}; redirects are not "
                         "followed. Nothing more was sent.", EXIT_API, "api")


def _arguments(value):
    """A tool call's arguments as the JSON text the API specifies. A server that sends an object instead gets it
    encoded, so the session keeps text; anything but an object is then refused as a proposal (Gate.make_proposal)."""
    if value is None or value == "":
        return "{}"
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def too_big():
    err = HoplonError(f"the endpoint's reply exceeded the {REPLY_CAP // (1024 * 1024)} MB limit; "
                      "nothing was performed", EXIT_API, "api")
    err.error_kind = "bad_reply"
    return err


def parse_retry_after(header):
    """Parse an HTTP Retry-After header (seconds or HTTP-date), clamped to [0, RETRY_429_CAP], or None."""
    if not isinstance(header, str):
        return None
    s = header.strip()
    if not s:
        return None
    try:
        secs = float(s)
        if math.isfinite(secs) and secs >= 0:
            return min(secs, float(RETRY_429_CAP))
        return None
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        secs = dt.timestamp() - time.time()
        return max(0.0, min(secs, float(RETRY_429_CAP)))
    except (ValueError, TypeError, OverflowError):
        return None


def _classify_http(code):
    if code == 429:
        return "rate_limited"
    if code >= 500:
        return "server_error"
    return "client_error"


def _classify_exc(e):
    reason = getattr(e, "reason", e)
    if isinstance(e, (TimeoutError, socket.timeout)) or isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    if "timed out" in str(reason).lower():
        return "timeout"
    return "connection"


class Client:
    def __init__(self, endpoint, params=None, min_interval=None):
        self.p = endpoint
        self.params = {**endpoint.params, **(params or {})}    # a profile's params override the endpoint's
        self.min_interval = (float(min_interval) if min_interval is not None
                             else endpoint.effective_min_interval())
        self._sleep = time.sleep
        self._clock = time.monotonic
        self._adc_refresh = float(ADC_REFRESH_SECONDS)
        self._seen_keys = collections.deque(maxlen=ADC_SEEN_KEYS_KEEP)
        self._key = None
        self._key_fetched_at = None
        self._refresh_key()
        try:
            ctx = ssl.create_default_context(cafile=os.path.expanduser(endpoint.ca_bundle) if endpoint.ca_bundle else None)
        except (OSError, ssl.SSLError) as e:
            raise HoplonError(f"ca_bundle {endpoint.ca_bundle}: {e}", EXIT_PROFILE) from None
        proxies = {"http": endpoint.proxy, "https": endpoint.proxy} if endpoint.proxy else {}
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(proxies),  # environment proxies are ignored
            urllib.request.HTTPSHandler(context=ctx), NoRedirect())
        # Each chat request and its reply, exactly as sent and received, in memory only: a wrapper can show
        # them (the trace message). Header values that may be secret are left out.
        self.trace = collections.deque(maxlen=TRACE_KEEP)
        self.exchanges = 0
        self._ex = None
        self.generated = None
        self.finish_reason = None
        self.thinking = 0
        self.last_request = None
        self._last_sent = None
        self._paced_ms = 0
        self._http = None
        self._retries = 0
        self._ttft_ms = None
        self._on_retry = None
        self._on_pace = None

    def _record_key(self, key):
        self._key = key
        if key:
            if key in self._seen_keys:
                self._seen_keys.remove(key)
            self._seen_keys.append(key)

    def _refresh_key(self):
        self._record_key(self.p.key())
        self._key_fetched_at = self._clock()

    def _ensure_key(self):
        if not self.p.adc:
            return
        if self._key_fetched_at is None or (self._clock() - self._key_fetched_at) >= self._adc_refresh:
            self._refresh_key()

    def secrets(self):
        """All endpoint tokens held during this session (current plus recently rotated ADC tokens)."""
        out = list(self._seen_keys)
        if self._key and self._key not in out:
            out.append(self._key)
        return out

    def _pace(self):
        """Wait if needed so consecutive requests to this endpoint stay at least self.min_interval seconds apart."""
        self._paced_ms = 0
        if self.min_interval <= 0 or self._last_sent is None:
            return
        wait = self.min_interval - (self._clock() - self._last_sent)
        if wait <= 0:
            return
        t0 = self._clock()
        handled = self._on_pace(wait) if self._on_pace else False
        if not handled:
            self._sleep(wait)
        elapsed_ms = int(1000 * (self._clock() - t0))
        self._paced_ms = elapsed_ms if elapsed_ms > 0 else int(round(1000 * wait))

    def _request(self, path, body=None, trace=False, timeout=None):
        data = json.dumps(body).encode() if body is not None else None
        self._pace()
        attempt = 0
        auth_retried = False
        on_retry = self._on_retry if trace else None
        while True:
            self._ensure_key()
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                       "User-Agent": f"hoplon/{VERSION}"}
            headers.update(self.p.headers)
            if self._key:
                headers["Authorization"] = f"Bearer {self._key}"
            req = urllib.request.Request(self.p.base_url + path, data=data, headers=headers,
                                         method="POST" if data is not None else "GET")
            if trace:
                self.exchanges += 1
                shown = {k: "Bearer (your API key, not shown)" if k == "Authorization" else
                         "(set in the endpoint; not shown)" if k in self.p.headers
                         else v for k, v in headers.items()}
                self._ex = {"n": self.exchanges, "time": now(), "method": req.get_method(), "url": req.full_url,
                            "headers": shown, "request": IMAGE_DATA.sub(lambda m: f"{m.group(1)}[{len(m.group(2)) * 3 // 4} "
                                                                          "bytes of image, not shown]",
                                                                          data.decode("utf-8", "replace")) if data else "",
                            "status": "sending", "response": [], "response_bytes": 0, "started": time.time()}
                self.trace.append(self._ex)
            self._last_sent = self._clock()
            try:
                r = self.opener.open(req, timeout=timeout or self.p.timeout)
                self._http = getattr(r, "status", None)
                self._retries = attempt
                if trace:
                    self._ex["http"] = r.status
                return r
            except urllib.error.HTTPError as e:
                try:
                    detail = e.read(2000).decode("utf-8", "replace").strip()
                    hdrs = getattr(e, "headers", None)
                finally:
                    e.close()
                ra = parse_retry_after(hdrs.get("Retry-After")) if (e.code == 429 and hdrs is not None) else None
                if trace:
                    self._ex["http"] = e.code
                    self._got(detail)
                if self.p.adc and e.code == 401 and not auth_retried:
                    auth_retried = True
                    self._refresh_key()
                    continue
                if trace and e.code == 429 and attempt < RETRY_429_MAX:
                    attempt += 1
                    wait = ra if ra is not None else min(float(RETRY_429_CAP),
                                                         float(RETRY_429_DEFAULT * (2 ** (attempt - 1))))
                    if self._ex is not None:
                        self._ex.update(status="retry",
                                        error=f"HTTP 429; retrying in {wait:.0f} s ({attempt}/{RETRY_429_MAX})",
                                        ms=int(1000 * (time.time() - self._ex["started"])))
                    handled = on_retry(attempt, RETRY_429_MAX, wait, ra) if on_retry else False
                    if not handled:
                        self._sleep(wait)
                    continue
                err = HoplonError(f"endpoint returned HTTP {e.code}: {detail[:500]}", EXIT_API, "api")
                err.http = e.code
                err.error_kind = _classify_http(e.code)
                err.retry_after = ra
                err.retries = attempt
                raise err
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, UnicodeEncodeError) as e:
                reason = getattr(e, "reason", e)
                err = HoplonError(f"cannot reach {self.p.base_url}: {reason}", EXIT_API, "api")
                err.http = None
                err.error_kind = _classify_exc(e)
                err.retry_after = None
                err.retries = attempt
                raise err from None

    def models(self, timeout=None):
        try:
            with self._request("/models", timeout=timeout) as r:
                data = r.read(MODELS_CAP + 1)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise HoplonError(f"cannot reach {self.p.base_url}: {getattr(e, 'reason', e)}", EXIT_API, "api") from None
        if len(data) > MODELS_CAP:
            raise HoplonError("the server's model list is too large", EXIT_API, "api")
        try:
            return json.loads(data)
        except ValueError:
            raise HoplonError("the server's model list is not JSON", EXIT_API, "api") from None

    def model_list(self, timeout=None):
        """The models the server lists (GET /models), as [(name, context length or None)]. Names outside MODEL_ID
        are left out; vLLM's max_model_len (or a context_length) is taken as the context limit. The list may be
        OpenAI's {"data": [...]} or a bare [...] (Together's); a model whose "type" says it can't chat (Together lists
        embedding, image, rerank and other models alongside) is left out, so it doesn't use up the cap."""
        data = self.models(timeout)
        rows = data.get("data") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        out, seen = [], set()
        for m in rows:
            mid = m.get("id") if isinstance(m, dict) else None
            if isinstance(m, dict) and m.get("type") in NOT_CHAT_TYPES:
                continue
            if isinstance(mid, str) and MODEL_ID.fullmatch(mid) and mid not in seen:
                seen.add(mid)
                n = m.get("max_model_len")
                if n is None:
                    n = m.get("context_length")
                out.append((mid, n if type(n) is int and 0 < n <= CONTEXT_LIMIT_MAX else None))
                if len(out) >= MODELS_KEEP:
                    break
        return out

    def _got(self, text):
        """Keep what the endpoint sent, as it came, up to the reply cap."""
        ex = self._ex
        if ex is not None and ex["response_bytes"] <= REPLY_CAP:
            ex["response"].append(text)
            ex["response_bytes"] += len(text)

    def chat(self, messages, tools, on_text, max_tokens=None, on_progress=None, on_retry=None, on_pace=None):
        """Send one request. Returns (message, usage). on_progress, if given, hears what is arriving while the
        reply streams (progress_report), about twice a second; self.generated is then what the reply took."""
        self._ex = None
        self.generated = None
        self.finish_reason = None
        self.thinking = 0
        self.last_request = None
        self._http = None
        self._retries = 0
        self._ttft_ms = None
        self._paced_ms = 0
        self._on_retry = on_retry
        self._on_pace = on_pace
        started = time.time()
        try:
            msg, usage = self._chat(messages, tools, on_text, max_tokens, on_progress)
        except BaseException as e:
            if isinstance(e, HoplonError):
                if self._ex is not None:
                    self._ex.update(status="error", error=str(e), ms=int(1000 * (time.time() - self._ex["started"])))
                ek = getattr(e, "error_kind", None) or "bad_reply"
                http_code = getattr(e, "http", self._http)
                ra = getattr(e, "retry_after", None)
                retries = getattr(e, "retries", self._retries)
            else:
                ek, http_code, ra, retries = "halted", self._http, None, self._retries
            self.last_request = {
                "endpoint": self.p.name, "model": self.p.model, "http": http_code,
                "error_kind": ek, "retry_after": ra, "retries": retries,
                "ttft_ms": self._ttft_ms, "ms": int(1000 * (time.time() - started)),
                "tokens_in": None, "tokens_out": None, "finish_reason": self.finish_reason,
                **({"paced_ms": self._paced_ms} if self._paced_ms else {}),
            }
            raise
        finally:
            self._on_retry = None
            self._on_pace = None
        if self._ex is not None:
            self._ex.update(status="ok", message=msg, usage=usage, ms=int(1000 * (time.time() - self._ex["started"])))
            if self.finish_reason:
                self._ex["finish_reason"] = self.finish_reason
        tin = usage.get("prompt_tokens") if isinstance(usage, dict) and type(usage.get("prompt_tokens")) is int else None
        tout = completion_tokens(usage)
        self.last_request = {
            "endpoint": self.p.name, "model": self.p.model, "http": self._http or 200,
            "error_kind": None, "retry_after": None, "retries": self._retries,
            "ttft_ms": self._ttft_ms, "ms": int(1000 * (time.time() - started)),
            "tokens_in": tin, "tokens_out": tout, "finish_reason": self.finish_reason,
            **({"paced_ms": self._paced_ms} if self._paced_ms else {}),
        }
        return msg, usage

    def _chat(self, messages, tools, on_text, max_tokens=None, on_progress=None):
        params = dict(self.params)
        stream = bool(params.pop("stream", True))
        body = {"model": self.p.model, "messages": messages, "stream": stream}
        body.update(params)
        if tools:
            body["tools"] = tools
        if max_tokens:
            body["max_tokens"] = max_tokens
        started = time.time()
        with self._request("/chat/completions", body, trace=True) as r:
            req_started = (self._ex or {}).get("started", started)
            headers = getattr(r, "headers", None)
            ctype = (headers.get("Content-Type") or "").lower() if headers is not None else ""
            # Some endpoints/proxies ignore stream=true and return a plain JSON body (or an HTTP 200 JSON error).
            as_json = (not stream) or ("application/json" in ctype and "text/event-stream" not in ctype)
            if self._ex is not None:
                self._ex["stream"] = not as_json
            if as_json:
                try:
                    raw = r.read(REPLY_CAP + 1)
                except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                    err = HoplonError(f"cannot reach {self.p.base_url}: {getattr(e, 'reason', e)}",
                                      EXIT_API, "api")
                    err.error_kind = _classify_exc(e)
                    raise err from None
                self._got(raw.decode("utf-8", "replace"))
                if len(raw) > REPLY_CAP:
                    raise too_big()
                try:
                    data = json.loads(raw)
                except ValueError:
                    raise HoplonError(f"unexpected reply from endpoint: {raw[:300].decode('utf-8', 'replace')}",
                                     EXIT_API, "api") from None
                if isinstance(data, dict) and data.get("error"):
                    raise HoplonError(f"endpoint error: {str(data['error'])[:500]}", EXIT_API, "api")
                choices = data.get("choices") if isinstance(data, dict) else None
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    raise HoplonError(f"unexpected reply from endpoint: {str(data)[:300]}", EXIT_API, "api")
                fr = choices[0].get("finish_reason")
                self.finish_reason = fr if isinstance(fr, str) and fr else None
                msg = choices[0].get("message")
                if not isinstance(msg, dict):
                    raise HoplonError(f"unexpected reply from endpoint: {str(data)[:300]}", EXIT_API, "api")
                if msg.get("reasoning_content") or msg.get("reasoning"):
                    self.thinking = 1
                if isinstance(msg.get("content"), str) and msg["content"]:
                    on_text(msg["content"])
                done = completion_tokens(data.get("usage"))
                raw_calls = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
                if done is None:        # no usage reported: estimated from the reply, so every request is counted
                    calls = json.dumps(raw_calls or "")
                    done, guessed = max(1, (len(msg.get("content") or "") + len(calls)) // 4), True
                else:
                    guessed = False
                self._ttft_ms = int(1000 * (time.time() - req_started))
                self.generated = {"tokens": done, "estimated": guessed, "seconds": time.time() - req_started}
                return self._clean(msg.get("content"), raw_calls), data.get("usage")
            return self._stream(r, on_text, on_progress, req_started)

    def _stream(self, r, on_text, on_progress=None, req_started=None):
        content, calls, usage, size = [], {}, None, 0
        pieces, thinking, first, told = 0, 0, None, 0.0   # streamed pieces (about a token each), of them thinking
        finish_reason, saw_done, saw_data = None, False, False
        non_sse, non_sse_len = [], 0
        while True:
            try:
                raw = r.readline(REPLY_CAP + 1)
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                err = HoplonError(f"stream interrupted: {getattr(e, 'reason', e)}", EXIT_API, "api")
                err.error_kind = _classify_exc(e)
                raise err from None
            size += len(raw)
            if size > REPLY_CAP or len(raw) > REPLY_CAP:
                raise too_big()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").strip()
            if line:
                self._got(line)
            if not line.startswith("data:"):
                if line and not line.startswith((":", "event:", "id:", "retry:")) and non_sse_len < 8192:
                    non_sse.append(line)
                    non_sse_len += len(line)
                continue
            saw_data = True
            payload = line[5:].strip()
            if payload == "[DONE]":
                saw_done = True
                break
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                raise HoplonError(f"endpoint error: {str(chunk['error'])[:500]}", EXIT_API, "api")
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices")
            for ch in choices if isinstance(choices, list) else ():
                if not isinstance(ch, dict):
                    continue
                fr = ch.get("finish_reason")
                if isinstance(fr, str) and fr:
                    finish_reason = fr
                delta = ch.get("delta")
                if not isinstance(delta, dict):
                    delta = {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if delta.get("content") or reasoning or delta.get("tool_calls"):
                    pieces += 1
                    thinking += bool(reasoning)
                    if first is None:
                        first = time.time()
                        if req_started is not None:
                            self._ttft_ms = int(1000 * (first - req_started))
                if isinstance(delta.get("content"), str) and delta["content"]:
                    content.append(delta["content"])
                    on_text(delta["content"])
                else:
                    on_text("")             # reasoning or a tool call: no text, but a stop is seen here too
                tcs = delta.get("tool_calls")
                for tc in tcs if isinstance(tcs, list) else ():
                    if not isinstance(tc, dict):
                        continue
                    index = tc.get("index", 0)
                    if type(index) is not int:      # a list here can't be a key, a string can't be sorted with ints
                        index = 0
                    slot = calls.setdefault(index, {"id": None, "name": "", "args": []})
                    if isinstance(tc.get("id"), str) and tc["id"]:
                        slot["id"] = tc["id"]
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    if isinstance(fn.get("name"), str) and fn["name"]:
                        slot["name"] += fn["name"]
                    if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                        slot["args"].append(fn["arguments"])
                        slot["size"] = slot.get("size", 0) + len(fn["arguments"].encode("utf-8"))
                if on_progress and time.time() - told >= PROGRESS_EVERY and pieces:
                    told = time.time()
                    on_progress(progress_report(reasoning, delta, calls, pieces, thinking))
        if not saw_data:
            if non_sse:
                body = "".join(non_sse)
                try:
                    obj = json.loads(body)
                except ValueError:
                    obj = None
                if isinstance(obj, dict) and obj.get("error"):
                    raise HoplonError(f"endpoint error: {str(obj['error'])[:500]}", EXIT_API, "api")
                raise HoplonError(f"unexpected reply from endpoint: {body[:300]}", EXIT_API, "api")
            raise HoplonError("endpoint closed the stream without sending a reply", EXIT_API, "api")
        if not saw_done and finish_reason is None:
            raise HoplonError("stream ended before the reply finished", EXIT_API, "api")
        self.finish_reason = finish_reason
        self.thinking = thinking
        done = completion_tokens(usage)
        if pieces or done is not None:
            self.generated = {"tokens": done if done is not None else pieces, "estimated": done is None,
                              "seconds": time.time() - first if first else 0.0}
        tool_calls = [{"id": s["id"] or f"call_{i}", "type": "function",
                       "function": {"name": s["name"], "arguments": "".join(s["args"])}}
                      for i, s in sorted(calls.items())]
        return self._clean("".join(content) or None, tool_calls), usage

    @staticmethod
    def _clean(content, tool_calls):
        msg = {"role": "assistant", "content": content}
        clean_calls = [tc for tc in tool_calls
                       if isinstance(tc, dict) and isinstance(tc.get("function"), dict)
                       and isinstance(tc["function"].get("name"), str)]
        if clean_calls:
            msg["tool_calls"] = [{"id": tc["id"] if isinstance(tc.get("id"), str) and tc["id"] else f"call_{i}",
                                  "type": "function",
                                  "function": {"name": tc["function"]["name"],
                                               "arguments": _arguments(tc["function"].get("arguments"))}}
                                 for i, tc in enumerate(clean_calls)]
        return msg
