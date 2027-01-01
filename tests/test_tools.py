import base64, contextlib, datetime as dt, http.server, importlib.machinery, importlib.util, io, json, os, pty, select, signal, subprocess, sys, tempfile, threading, time, types, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"
sys.path.insert(0, str(ROOT / "lib"))
import ost_client  # noqa: E402

PASSWORD = "test-password"


def load(name):
    """A program in bin/ as a module (they have no .py extension)."""
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(BIN / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader)); loader.exec_module(module)
    return module


class Server:
    """A local HTTP server in a thread of its own."""

    def __init__(self, handler, host="127.0.0.1"):
        handler.log_message = lambda *a: None
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://%s:%d" % (host, self.server.server_address[1])

    def close(self):
        self.server.shutdown(); self.server.server_close()


class Fake(Server):
    """A fake local OpenCode service that records requests."""

    def __init__(self):
        self.active = {}
        self.sessions = {}
        self.missing = {}   # the sessions that do not exist, with the code that OpenCode answers: 404, or 400 if the ID does not start with ses
        self.paused = set()
        self.requests = []
        self.active_delay = 0
        self.empty_commands = False   # True: answer commands with 204 and no body, like the published API
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def _auth(self):
                want = "Basic " + base64.b64encode(("opencode:" + PASSWORD).encode()).decode()
                if self.headers.get("Authorization") != want:
                    self.send_response(401); self.end_headers(); return False
                return True

            def _send(self, obj):
                data = json.dumps(obj).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(data)

            def do_GET(self):
                if not self._auth():
                    return
                outer.requests.append(("GET", self.path, None))
                if self.path == "/api/session/active":
                    time.sleep(outer.active_delay)
                    return self._send({"data": outer.active})
                if self.path.startswith("/api/session/"):
                    sid = self.path.rsplit("/", 1)[1]
                    if sid in outer.missing:
                        self.send_response(outer.missing[sid]); self.end_headers(); return
                    return self._send({"data": outer.sessions.get(sid, {})})
                self.send_response(404); self.end_headers()

            def do_POST(self):
                if not self._auth():
                    return
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                outer.requests.append(("POST", self.path, body))
                if self.path.endswith("/command"):
                    if outer.empty_commands:
                        self.send_response(204); self.end_headers(); return
                    sid = self.path.split("/")[3]
                    if body.get("text") == "resume":
                        outer.paused.discard(sid)
                        return self._send({"message": "Goal resumed"})
                    return self._send({"message": "Goal paused" if sid in outer.paused else "Goal active"})
                return self._send({"ok": True})

        super().__init__(H)


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.tmp = Path(tempfile.mkdtemp())
        self.svc = self.tmp / "service.json"
        self.svc.write_text(json.dumps({"url": self.fake.url, "password": PASSWORD}))
        self.env = {**os.environ, "OPENCODE_SERVICE_JSON": str(self.svc), "OPENCODE_TOOLS_STATE": str(self.tmp / "state")}

    def tearDown(self):
        self.fake.close()

    def run_tool(self, name, *args, env=None, timeout=60):
        return subprocess.run([sys.executable, str(BIN / name), *map(str, args)], capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=timeout)

    def posts(self):
        return [r for r in self.fake.requests if r[0] == "POST"]


class Sink(Server):
    """A second local server that records the headers it receives (the redirect target)."""

    def __init__(self):
        outer = self
        self.seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.seen.append(dict(self.headers)); self.send_response(200); self.end_headers(); self.wfile.write(b"{}")

            do_POST = do_GET

        super().__init__(H, "localhost")


class Redirector(Server):
    def __init__(self, target):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302); self.send_header("Location", target + self.path); self.end_headers()

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0))); self.do_GET()

        super().__init__(H)


class Client(Base):
    def test_redirects_are_never_followed_and_credentials_never_leave(self):
        sink = Sink(); red = Redirector(sink.url)
        try:
            self.svc.write_text(json.dumps({"url": red.url, "password": PASSWORD}))
            api = ost_client.Api(self.svc)
            with self.assertRaises(ost_client.ServiceError):
                api.active_sessions()
            with self.assertRaises(ost_client.ServiceError):
                api.call("POST", "/api/session/sess-a/prompt", {"text": "x"})
            self.assertEqual(sink.seen, [], "the redirect target must receive no request at all")
        finally:
            sink.close(); red.close()

    def test_a_proxy_in_the_environment_never_gets_the_credentials(self):
        proxy = Sink()
        try:
            env = {"http_proxy": proxy.url, "HTTP_PROXY": proxy.url, "no_proxy": "", "NO_PROXY": ""}
            r = self.run_tool("session-cap", "--cap", "1", env=env)
            self.assertEqual((r.returncode, proxy.seen), (0, []), r.stderr)
        finally:
            proxy.close()

    def test_session_id_is_validated_and_encoded(self):
        self.assertEqual(ost_client.session_path("sess-A_1", "/prompt"), "/api/session/sess-A_1/prompt")
        for bad in ("", "a/b", "../x", "a b", "a?x=1", "a%2fb", "x\n", None):
            with self.assertRaises(ost_client.ServiceError):
                ost_client.session_path(bad)

    def test_tools_reject_a_malicious_session_id_without_any_request(self):
        for tool, args in (("opencode-wake", ["--session", "../x", "--message", "m"]), ("opencode-goal-resume", ["a/b"])):
            r = self.run_tool(tool, *args)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual([x for x in self.fake.requests if "prompt" in x[1] or "command" in x[1]], [])

    def test_rejects_non_local_service(self):
        self.svc.write_text(json.dumps({"url": "http://example.test:1", "password": "x"}))
        with self.assertRaises(ost_client.ServiceError):
            ost_client.Api(self.svc)

    def test_repr_hides_credential(self):
        self.assertNotIn(PASSWORD, repr(ost_client.Api(self.svc)))

    def test_malformed_service_file_shape_is_a_clean_error(self):
        for content in ('[1, 2]', '{"url": "%s", "password": null}' % self.fake.url, "{}", '{"url": 1}', "not json"):
            self.svc.write_text(content)
            with self.assertRaises(ost_client.ServiceError):
                ost_client.Api(self.svc)
            r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi")
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            r = self.run_tool("session-cap")
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("the service file", r.stderr)

    def test_wrong_password_is_an_error(self):
        self.svc.write_text(json.dumps({"url": self.fake.url, "password": "nope"}))
        with self.assertRaises(ost_client.ServiceError):
            ost_client.Api(self.svc).active_sessions()

    def answer(self, reply, method="do_GET"):
        setattr(self.fake.server.RequestHandlerClass, method, reply)

    def test_reply_without_session_data_is_a_service_error(self):
        for reply in ({"sess-a": {"type": "busy"}}, {"error": "boom"}, [], {"data": None}, {"data": [{"id": "sess-a"}]}):
            with self.subTest(reply=reply):
                self.answer(lambda h: h._send(reply))
                r = self.run_tool("session-cap", "--cap", "1")
                self.assertEqual(r.returncode, 3, r.stdout + r.stderr); self.assertNotIn("Traceback", r.stderr)
                r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--if-busy", "skip")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr); self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.posts(), [])
        self.answer(lambda h: h._send({"data": {}}))
        self.assertEqual(self.run_tool("session-cap", "--cap", "1").returncode, 0)

    def test_session_record_without_data_is_a_service_error(self):
        self.answer(lambda h: h._send({"data": {"a": {}}} if h.path.endswith("/active") else {"model": "big"}))
        r = self.run_tool("session-cap", "--cap", "1", "--match", "big")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr); self.assertNotIn("Traceback", r.stderr)

    def test_reply_cut_short_or_too_slow_is_a_service_error(self):
        def cut(h):
            h.rfile.read(int(h.headers.get("Content-Length", 0)))
            h.send_response(200); h.send_header("Content-Length", "500"); h.end_headers(); h.wfile.write(b'{"data"')
        self.answer(cut); self.answer(cut, "do_POST")
        r = self.run_tool("session-cap", "--cap", "5")
        self.assertEqual(r.returncode, 3, r.stderr[-300:])   # 1 means that the cap is reached
        r = self.run_tool("opencode-goal-resume", "sess-a", "sess-b")
        self.assertEqual(r.returncode, 1); self.assertNotIn("Traceback", r.stderr)
        self.assertIn("error: sess-a", r.stderr); self.assertIn("error: sess-b", r.stderr)
        self.answer(lambda h: time.sleep(1))
        with self.assertRaises(ost_client.ServiceError):
            ost_client.Api(self.svc, retries=1).call("GET", "/api/session/active", timeout=0.2)

    def test_what_is_repeated_after_a_connection_error(self):
        """A GET always. A POST only if nobody was listening: a cut one may have been accepted."""
        cut, refused = (ost_client.urllib.error.URLError(e) for e in (ConnectionResetError(), ConnectionRefusedError()))
        for method, error, sleeps in (("GET", cut, [0.5, 1.0]), ("GET", refused, [0.5, 1.0]), ("POST", refused, [0.5, 1.0]), ("POST", cut, [])):
            with self.subTest(method=method, error=error), mock.patch.object(ost_client._OPENER, "open", side_effect=error) as tries, \
                 mock.patch.object(ost_client.time, "sleep") as sleep, self.assertRaises(ost_client.ServiceError):
                ost_client.Api(self.svc, retries=3).call(method, "/api/x")
            self.assertEqual([c.args[0] for c in sleep.call_args_list], sleeps); self.assertEqual(tries.call_count, len(sleeps) + 1)


class Wake(Base):
    def test_sends_message_to_idle_session(self):
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hello")
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("sent", r.stdout)
        method, route, body = self.posts()[-1]
        self.assertEqual(route, "/api/session/sess-a/prompt"); self.assertIn("hello", body["text"]); self.assertNotIn("delivery", body)

    def test_busy_session_gets_queue_delivery(self):
        self.fake.active = {"sess-a": {}}
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi")
        self.assertIn("queued", r.stdout); self.assertEqual(self.posts()[-1][2]["delivery"], "queue")

    def test_busy_skip(self):
        self.fake.active = {"sess-a": {}}
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--if-busy", "skip")
        self.assertEqual(r.returncode, 10); self.assertEqual(self.posts(), [])

    def test_dry_run_sends_nothing(self):
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--dry-run")
        self.assertEqual(r.returncode, 0); self.assertIn("dry-run", r.stdout); self.assertEqual(self.posts(), [])

    def test_dry_run_works_with_a_read_only_state_directory(self):
        state = self.tmp / "state"; state.mkdir(); state.chmod(0o555)
        self.addCleanup(state.chmod, 0o755)
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertIn("dry-run", r.stdout)

    def logged(self, ago, times=1, **more):
        """A log with messages sent some minutes ago."""
        log = self.tmp / "state" / "wake-log.jsonl"; log.parent.mkdir(exist_ok=True)
        ts = (dt.datetime.now() - dt.timedelta(minutes=ago)).isoformat()
        log.write_text((json.dumps({"ts": ts, "session": "sess-a", "result": "sent", **more}) + "\n") * times)

    def test_default_guards_are_the_ones_in_the_help(self):
        wake = lambda *args: self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", *args).stdout.split()[0]
        for ago, result in ((23 * 60, "duplicate-key"), (25 * 60, "sent")):
            self.logged(ago, key="k1"); self.assertEqual(wake("--key", "k1"), result, ago)
        for ago, result in ((14, "debounced"), (16, "sent")):
            self.logged(ago); self.assertEqual(wake("--origin", "sess-a"), result, ago)
        for times, result in ((5, "sent"), (6, "daily-cap")):
            self.logged(0, times); self.assertEqual(wake(), result, times)

    def test_daily_cap(self):
        self.logged(24 * 60, 2)   # yesterday does not count
        for _ in range(2):
            self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--daily-cap", "2")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--daily-cap", "2")
        self.assertEqual(r.returncode, 10); self.assertIn("daily-cap", r.stdout); self.assertEqual(len(self.posts()), 2)

    def test_idempotency_key(self):
        self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k1")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k1")
        self.assertEqual(r.returncode, 10); self.assertIn("duplicate-key", r.stdout)
        self.assertEqual(self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k2").returncode, 0)

    def test_overlapping_runs_with_the_same_key_send_once(self):
        self.fake.active_delay = 3   # keeps the first run between its guards and its log entry while the second starts
        cmd = [sys.executable, str(BIN / "opencode-wake"), "--session", "sess-a", "--message", "hi", "--key", "k1"]
        runs = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env) for _ in range(2)]
        outs = [p.communicate(timeout=60) for p in runs]
        self.assertEqual(sorted(p.returncode for p in runs), [0, 10], outs)
        self.assertEqual(len(self.posts()), 1)

    def test_debounce_only_for_self_caused_events(self):
        self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--origin", "sess-a")
        self.assertIn("debounced", r.stdout)
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--origin", "sess-other")
        self.assertEqual(r.returncode, 0)

    def test_after_file_waits_then_sends(self):
        trigger = self.tmp / "done.flag"
        threading.Timer(1.5, lambda: trigger.write_text("x")).start()
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-file", trigger, "--timeout", "20")
        self.assertEqual(r.returncode, 0, r.stderr); self.assertTrue(trigger.exists(), "it did not wait")

    def test_after_line_matches_regex(self):
        log = self.tmp / "app.log"; log.write_text("BUILD FAILED before\n")
        done = threading.Event()

        def keep_writing():
            # the tool only reads what is appended after it has started, and a loaded machine can start it late
            while not done.wait(0.2):
                with open(log, "a") as fh:
                    fh.write("all fine\nBUILD FAILED now\n")

        writer = threading.Thread(target=keep_writing)
        writer.start()
        try:
            r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-line", log, "BUILD FAILED", "--timeout", "20")
        finally:
            done.set()
            writer.join()
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("BUILD FAILED now", self.posts()[-1][2]["text"])

    def test_after_pid_zero_and_combined_triggers_are_usage_errors(self):
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-pid", "0")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-pid", "99999", "--after-file", self.tmp / "x")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(self.posts(), [])
    def _wait_with_writes(self, log, rx, pieces, timeout=None, **const):
        # deterministic: each poll's sleep appends the next piece, so every piece lands in its own read
        from unittest import mock
        ow = load("opencode-wake")
        pieces = list(pieces)
        def sleep(_):
            if not pieces: raise TimeoutError("no match")
            piece = pieces.pop(0)
            with open(log, "ab") as fh: fh.write(piece if isinstance(piece, bytes) else piece.encode())
        args = types.SimpleNamespace(after_pid=None, after_file=None, after_line=(str(log), rx), timeout=timeout)
        for k, v in const.items(): setattr(ow, k, v)
        search = ow.re.search
        def spy(rx_, line, *a): self.searched.append(line); return search(rx_, line, *a)
        self.searched = []
        with mock.patch.object(ow.time, "sleep", sleep), mock.patch.object(ow.re, "search", spy):
            return ow.wait_event(args, ow.size(log))
    def test_after_line_matches_a_line_written_in_two_pieces(self):
        log = self.tmp / "app.log"; log.write_text("old\n")
        self.assertEqual(self._wait_with_writes(log, "^BUILD FAILED$", ["BUILD FA", "ILED\n"]), "BUILD FAILED")
    def test_after_line_drops_an_overlong_unfinished_line(self):
        # past MAX_TAIL the pending line is dropped whole: its end must not match on its own
        log = self.tmp / "app.log"; log.write_text("old\n")
        got = self._wait_with_writes(log, "^BUILD FAILED$", ["0123456789", "abc\nBUILD FA", "ILED\n"], MAX_TAIL=8)
        self.assertEqual(got, "BUILD FAILED")
        self.assertNotIn("0123456789abc", self.searched, "an overlong pending line was searched")
        log2 = self.tmp / "app2.log"; log2.write_text("old\n")
        with self.assertRaises(TimeoutError):
            self._wait_with_writes(log2, "^abc$", ["0123456789", "abc\n"], MAX_TAIL=8)
    def test_after_line_does_not_match_an_unfinished_line(self):
        log = self.tmp / "app.log"; log.write_text("old\n")
        with self.assertRaises(TimeoutError):
            self._wait_with_writes(log, "^BUILD FAILED$", ["BUILD FAILED", " TEMPORARILY\n"])
    def test_after_line_matches_a_last_line_without_a_newline(self):
        # the program wrote its last line, for example with printf, and ended: no newline will come
        log = self.tmp / "app.log"; log.write_text("old\n")
        self.assertEqual(self._wait_with_writes(log, "^BUILD FAILED$", ["fine\nBUILD FAILED", ""]), "BUILD FAILED")
    def test_after_line_reads_the_last_line_before_it_gives_up(self):
        log = self.tmp / "app.log"; log.write_text("old\n")
        with mock.patch("time.time", side_effect=[0, 0, 99]):   # the start, the first look, and past the timeout
            self.assertEqual(self._wait_with_writes(log, "^BUILD FAILED$", ["BUILD FAILED"], timeout=10), "BUILD FAILED")
    def test_after_line_empty_pattern_needs_new_data(self):
        # nothing written: an empty tail must not match a pattern such as ^$
        log = self.tmp / "app.log"; log.write_text("old\n")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-line", log, "^$", "--timeout", "2", "--dry-run")
        self.assertEqual(r.returncode, 124, r.stdout + r.stderr)

    def test_after_line_invalid_regex_is_usage_error(self):
        log = self.tmp / "app.log"; log.write_text("x\n")
        for rx in ("(", "a{4294967296}", "(" * 1000, "a{" + "9" * 4301 + "}"):
            r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-line", log, rx, "--timeout", "1")
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("invalid --after-line regex:", r.stderr)

    def test_after_pid_and_timeout(self):
        p = subprocess.Popen(["sleep", "30"])
        try:
            r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-pid", p.pid, "--timeout", "1")
            self.assertEqual(r.returncode, 124)
        finally:
            p.kill(); p.wait()
        q = subprocess.Popen(["true"]); q.wait()
        self.assertEqual(self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-pid", q.pid, "--timeout", "10").returncode, 0)

    def test_unusable_state_dir_is_error_exit_1(self):
        blocker = self.tmp / "not-a-dir"; blocker.write_text("x")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", env={"OPENCODE_TOOLS_STATE": str(blocker)})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.posts(), [])

    def test_service_down_is_error_exit_1(self):
        self.svc.write_text(json.dumps({"url": "http://127.0.0.1:1", "password": "x"}))
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi")
        self.assertEqual(r.returncode, 1)

    def test_damaged_wake_log_lines_ignored(self):
        import datetime as dt
        state = Path(self.env["OPENCODE_TOOLS_STATE"])
        state.mkdir(parents=True, exist_ok=True)
        self.env["TZ"] = "UTC"
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        lines = [
            "not json",
            "[1, 2]",
            json.dumps({"ts": 12345, "session": "sess-a", "result": "sent"}),
            json.dumps({"ts": "0001-01-01T00:00:00+01:00", "session": "sess-a", "result": "sent", "key": "k1"}),
            json.dumps({"ts": "2026-12-07T10:00:00+00:00", "session": "sess-a", "result": "sent"}),
            json.dumps({"ts": now_iso, "session": "sess-a", "result": "sent", "key": "k1"}),
        ]
        (state / "wake-log.jsonl").write_text("\n".join(lines) + "\n")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k1", "--dry-run")
        self.assertEqual(r.returncode, 10)
        self.assertIn("duplicate-key", r.stdout)
        self.assertNotIn("Traceback", r.stderr)
        r2 = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k2", "--dry-run")
        self.assertEqual(r2.returncode, 0)
        self.assertIn("dry-run", r2.stdout)
        self.assertNotIn("Traceback", r2.stderr)

    def test_record_with_a_time_zone_counts_for_the_guards(self):
        log = self.tmp / "state" / "wake-log.jsonl"; log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"session": "sess-a", "result": "sent", "key": "k1", "ts": dt.datetime.now().astimezone().isoformat()}) + "\n")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k1", "--dry-run")
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)
        self.assertIn("duplicate-key", r.stdout)

    def test_guard_window_out_of_range_is_a_usage_error(self):
        # a window that cannot be computed must stop the tool: ignoring it would turn the guard off
        log = self.tmp / "state" / "wake-log.jsonl"; log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"session": "sess-a", "result": "sent", "key": "k1", "ts": dt.datetime.now().isoformat()}) + "\n")
        for flag, guard in (("--key-hours", ("--key", "k1")), ("--debounce-min", ("--origin", "sess-a"))):
            for value in ("1e12", "1e300", "inf", "nan", "-1", "-0.5"):
                with self.subTest(flag=flag, value=value):
                    r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", *guard, flag, value)
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertIn(flag + " is out of range", r.stderr)
        self.assertEqual(self.fake.requests, [])

    def test_timeout_and_pid_out_of_range_are_usage_errors(self):
        for args in (("--after-file", self.tmp / "never", "--timeout", "nan"), ("--after-file", self.tmp / "never", "--timeout=-1"),
                     ("--after-pid", "3000000000"), ("--after-pid", "9" * 30)):
            with self.subTest(args=args[-1]):
                r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", *args, timeout=8)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn("--after-pid" if args[0] == "--after-pid" else "--timeout", r.stderr.splitlines()[-1])
        self.assertEqual(self.fake.requests, [])

    def test_zero_guard_window_turns_the_guard_off(self):
        log = self.tmp / "state" / "wake-log.jsonl"; log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"session": "sess-a", "result": "sent", "key": "k1", "ts": dt.datetime.now().isoformat()}) + "\n")
        for flag, guard in (("--key-hours", ("--key", "k1")), ("--debounce-min", ("--origin", "sess-a"))):
            with self.subTest(flag=flag):
                r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--dry-run", *guard, flag, "0")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_after_line_sees_new_lines_after_truncation(self):
        log = self.tmp / "rotated.log"; log.write_text("old line\n" * 200)
        done = threading.Event()

        def keep_truncating():
            # the tool notes the size when it starts, and a loaded machine can start it late: repeat long, then short
            while not done.wait(1):
                log.write_text("READY\n")
                if done.wait(1):
                    break
                log.write_text("old line\n" * 200)

        writer = threading.Thread(target=keep_truncating)
        writer.start()
        try:
            r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-line", log, "READY", "--timeout", "20")
        finally:
            done.set()
            writer.join()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_empty_trigger_or_key_is_a_usage_error(self):
        for args in (("--after-file", ""), ("--after-line", "", "x"), ("--key", "")):
            with self.subTest(args=args):
                r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "build finished", "--timeout", "1", *args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr); self.assertIn("is empty", r.stderr)
        self.assertEqual(self.posts(), [])

    @unittest.skipIf(os.geteuid() == 0, "root can write a read-only file")
    def test_nothing_is_sent_when_it_cannot_be_recorded(self):
        log = self.tmp / "state" / "wake-log.jsonl"; log.parent.mkdir(); log.write_text(""); log.chmod(0o444)
        for _ in range(2):
            r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k1")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr); self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.posts(), [])

    @unittest.skipIf(os.geteuid() == 0, "root can write a read-only file")
    def test_message_sent_but_not_recorded_is_said(self):
        log = self.tmp / "state" / "wake-log.jsonl"; log.parent.mkdir(); log.write_text("")
        H = self.fake.server.RequestHandlerClass; post = H.do_POST
        H.do_POST = lambda h: (log.chmod(0o444), post(h))
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "k1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertIn("could not be recorded", r.stderr)

    def test_message_that_may_have_arrived_is_not_sent_again(self):
        def not_json(h): h.send_response(200); h.end_headers(); h.wfile.write(b"<html>")
        cases = {"no reply": lambda h: None, "502": lambda h: (h.send_response(502), h.end_headers()),
                 "504": lambda h: (h.send_response(504), h.end_headers()), "not JSON": not_json}
        for n, (name, reply) in enumerate(cases.items()):
            with self.subTest(reply=name):
                def do_POST(h):
                    self.fake.requests.append(("POST", h.path, json.loads(h.rfile.read(int(h.headers["Content-Length"]))))); reply(h)
                self.fake.server.RequestHandlerClass.do_POST = do_POST
                wake = ("opencode-wake", "--session", "sess-%d" % n, "--message", "hi", "--key", "build-42")
                before = len(self.posts())
                r = self.run_tool(*wake)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr); self.assertIn("may have arrived", r.stderr)
                r = self.run_tool(*wake)
                self.assertEqual(r.returncode, 10, r.stdout + r.stderr); self.assertIn('"delivery": "unknown"', r.stdout)
                self.assertEqual(len(self.posts()) - before, 1)
                self.run_tool(*wake, "--key-hours", "0")
                self.assertEqual(len(self.posts()) - before, 2, "--key-hours 0 must send it anyway")

    def test_message_that_did_not_arrive_can_be_retried_with_the_same_key(self):
        wake = ("opencode-wake", "--session", "sess-a", "--message", "hi", "--key", "build-42")
        good = self.svc.read_text()
        self.svc.write_text(json.dumps({"url": "http://127.0.0.1:1", "password": "x"}))
        self.assertEqual(self.run_tool(*wake).returncode, 1)
        self.svc.write_text(good)
        H = self.fake.server.RequestHandlerClass; post = H.do_POST
        H.do_POST = lambda h: (h.rfile.read(int(h.headers["Content-Length"])), h.send_response(400), h.end_headers())
        self.assertEqual(self.run_tool(*wake).returncode, 1)
        H.do_POST = post
        self.assertEqual(self.run_tool(*wake).returncode, 0)

    def test_request_that_never_left_is_not_uncertain(self):
        for reason, uncertain in ((OSError(24, "Too many open files"), False), (ConnectionResetError(), True), (TimeoutError(), True)):
            with self.subTest(reason=reason), mock.patch.object(ost_client._OPENER, "open", side_effect=ost_client.urllib.error.URLError(reason)):
                with self.assertRaises(ost_client.ServiceError) as caught:
                    ost_client.Api(self.svc).call("POST", "/api/session/sess-a/prompt", {})
                self.assertEqual(caught.exception.uncertain, uncertain)

    def test_after_pid_sees_a_process_that_its_parent_has_not_collected(self):
        for command, timeout in ((["true"], 30), (["sleep", "1"], 2)):   # ended before the first look, and between two
            p = subprocess.Popen(command)
            try:
                if command == ["true"]:
                    time.sleep(0.5)
                r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-pid", p.pid, "--timeout", timeout)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            finally:
                p.wait()

    def test_after_line_reads_whole_a_character_written_in_two_pieces(self):
        log = self.tmp / "app.log"; log.write_text("old\n")
        with mock.patch("locale.getpreferredencoding", return_value="UTF-8"):
            got = self._wait_with_writes(log, "^compilaci\u00f3n fallida$", [b"compilaci\xc3", b"\xb3n fallida\r", b"\n"])
        self.assertEqual(got, "compilaci\u00f3n fallida")

    def test_after_line_with_a_file_that_cannot_be_read_is_a_usage_error(self):
        secret = self.tmp / "app.log"; secret.write_text("x\n"); secret.chmod(0)
        cases = [(self.tmp, 2), (self.tmp / "later.log", 124)] + ([(secret, 2)] if os.geteuid() else [])   # root can read everything
        for path, want in cases:
            with self.subTest(path=path.name):
                r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-line", path, "x", "--timeout", "1")
                self.assertEqual(r.returncode, want, r.stdout + r.stderr)
                self.assertEqual("does not exist yet" in r.stderr, want == 124)

    def test_invalid_session_id_is_reported_before_the_wait(self):
        for extra in (("--after-file", self.tmp / "never", "--timeout", "1"), ("--dry-run",)):
            r = self.run_tool("opencode-wake", "--session", "sess a", "--message", "hi", *extra)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr); self.assertIn("invalid session id", r.stderr)

    def test_a_session_that_does_not_exist_is_said_before_the_wait(self):
        self.fake.missing = {"ses_typo": 404, "session-example": 400}
        for sid in self.fake.missing:
            for args in (("--after-file", self.tmp / "never", "--timeout", "2"), ("--dry-run",), ()):
                with self.subTest(sid=sid, args=args):
                    r = self.run_tool("opencode-wake", "--session", sid, "--message", "hi", "--json", *args)
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertIn("no session with this ID", json.loads(r.stdout)["reason"])
        self.assertEqual(self.posts(), [])

    def test_a_session_deleted_during_the_wait_is_said(self):
        self.fake.missing = {}
        trigger = self.tmp / "done.flag"
        H = self.fake.server.RequestHandlerClass; get = H.do_GET

        def do_GET(h):   # it exists on the check before the wait, and not after it
            get(h); self.fake.missing = {"ses_a": 404}; trigger.write_text("x")
        H.do_GET = do_GET
        r = self.run_tool("opencode-wake", "--session", "ses_a", "--message", "hi", "--after-file", trigger, "--timeout", "20")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr); self.assertIn("no session with this ID", r.stdout)
        self.assertEqual(self.posts(), [])

    def test_a_log_that_cannot_be_written_is_said_before_the_wait(self):
        blocker = self.tmp / "not-a-dir"; blocker.write_text("x")
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-file", self.tmp / "never", "--timeout", "2",
                          env={"OPENCODE_TOOLS_STATE": str(blocker)})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_opencode_down_at_the_start_is_said_and_the_wait_goes_on(self):
        good, trigger = self.svc.read_text(), self.tmp / "done.flag"
        self.svc.write_text(json.dumps({"url": "http://127.0.0.1:1", "password": "x"}))
        cmd = [sys.executable, str(BIN / "opencode-wake"), "--session", "sess-a", "--message", "hi", "--after-file", str(trigger), "--timeout", "20"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        notice = p.stderr.readline()
        self.svc.write_text(good); trigger.write_text("x")   # OpenCode is started, and then the event happens
        out, err = p.communicate(timeout=60)
        self.assertIn("is OpenCode running? Nothing answers at http://127.0.0.1:1.", notice)
        self.assertEqual((p.returncode, len(self.posts())), (0, 1), out + err)

    def test_a_line_written_during_the_checks_counts(self):
        log = self.tmp / "app.log"; log.write_text("old\n")
        H = self.fake.server.RequestHandlerClass; get = H.do_GET

        def do_GET(h):
            with open(log, "a") as fh:
                fh.write("BUILD FAILED\n")
            H.do_GET = get
            get(h)
        H.do_GET = do_GET
        r = self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-line", log, "BUILD FAILED", "--timeout", "3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_process_that_was_not_running_is_not_said_to_have_ended(self):
        p = subprocess.Popen(["true"]); p.wait()
        self.run_tool("opencode-wake", "--session", "sess-a", "--message", "hi", "--after-pid", p.pid, "--timeout", "10")
        self.assertIn("process %d was not running when the wait started" % p.pid, self.posts()[-1][2]["text"])

    def test_process_state_that_means_ended(self):
        ow = load("opencode-wake")
        for state, ended in ((b"Z\n", True), (b"Z+\n", True), (b"Zs\n", True), (b"Zl\n", False), (b"Zsl+\n", False), (b"S\n", False), (b"", False)):
            with self.subTest(state=state), mock.patch.object(ow.subprocess, "run", return_value=mock.Mock(stdout=state)):
                self.assertEqual(ow.is_zombie(1), ended)
        for error in (FileNotFoundError("ps"), subprocess.TimeoutExpired("ps", 5)):   # ps cannot tell: keep waiting
            with self.subTest(error=error), mock.patch.object(ow.subprocess, "run", side_effect=error):
                self.assertEqual(ow.is_zombie(1), False)

    def test_ps_runs_on_one_look_of_every_ten(self):
        ow, sleeps, looks = load("opencode-wake"), [], []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 21:
                raise KeyboardInterrupt
        args = types.SimpleNamespace(timeout=0, after_pid=os.getpid(), after_file=None, after_line=None)
        with mock.patch.object(ow, "is_zombie", side_effect=lambda pid: looks.append(len(sleeps))), mock.patch.object(ow.time, "sleep", sleep), self.assertRaises(KeyboardInterrupt):
            ow.wait_event(args)
        self.assertEqual(looks, [0, 10, 20])


class GoalResume(Base):
    def test_resumes_only_paused_goals(self):
        self.fake.paused = {"sess-p"}
        r = self.run_tool("opencode-goal-resume", "sess-p", "sess-ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("resumed: sess-p", r.stdout); self.assertIn('skip (reply does not say "goal paused"): sess-ok', r.stdout)
        self.assertEqual([line.split("\t")[1] for line in (self.tmp / "state" / "resumed.log").read_text().splitlines()], ["sess-p"])
        resumes = [p for p in self.posts() if p[2].get("text") == "resume"]
        self.assertEqual([p[1] for p in resumes], ["/api/session/sess-p/command"])

    def test_dry_run_sends_nothing_and_reads_the_file_list(self):
        self.fake.paused = {"sess-p"}
        lst = self.tmp / "list.txt"; lst.write_text("# sessions\nsess-p  # first\n\nsess-p\n")
        r = self.run_tool("opencode-goal-resume", "--file", lst, "--dry-run")
        self.assertEqual(self.fake.requests, [], "a dry run must not contact the service at all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("sess-p"), 1); self.assertIn("would ask the goal status", r.stdout)

    def test_reply_without_status_is_an_error_not_a_skip(self):
        self.fake.paused = {"sess-p"}; self.fake.empty_commands = True
        r = self.run_tool("opencode-goal-resume", "sess-p")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("no goal status", r.stderr); self.assertNotIn("skip", r.stdout)
        self.assertEqual([p for p in self.posts() if p[2].get("text") == "resume"], [])

    def test_no_sessions_is_usage_error(self):
        self.assertEqual(self.run_tool("opencode-goal-resume").returncode, 2)

    def test_option_taken_as_session_id_is_usage_error(self):
        lst = self.tmp / "list.txt"; lst.write_text("sess-p\n--dry-run\n")
        for args in (("sess-p", "--", "--dry-run"), ("--file", lst)):
            r = self.run_tool("opencode-goal-resume", *args)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("cannot start with -", r.stderr)
            self.assertEqual(self.fake.requests, [], "nothing may be sent, not even for the valid id")

    def test_missing_service_file_is_1(self):
        self.env["OPENCODE_SERVICE_JSON"] = str(self.tmp / "missing-service.json")
        r = self.run_tool("opencode-goal-resume", "sess-p")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error:", r.stderr)
        self.assertIn("is OpenCode running? No service file at", r.stderr)
        self.assertNotIn("Errno", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_undecodable_file_flag_is_2(self):
        self.env["PYTHONUTF8"] = "1"
        path = self.tmp / "invalid-utf8.txt"
        path.write_bytes(b"\xff")
        r = self.run_tool("opencode-goal-resume", "--file", path)
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot read --file", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_missing_file_flag_is_2(self):
        r = self.run_tool("opencode-goal-resume", "--file", self.tmp / "missing.txt")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_no_goal_is_resumed_when_it_cannot_be_recorded(self):
        self.fake.paused = {"sess-a", "sess-b"}
        blocker = self.tmp / "not-a-dir"; blocker.write_text("x")
        r = self.run_tool("opencode-goal-resume", "sess-a", "sess-b", env={"OPENCODE_TOOLS_STATE": str(blocker)})
        self.assertEqual(self.fake.paused, {"sess-a", "sess-b"}, r.stdout)
        self.assertEqual(r.returncode, 1, r.stderr); self.assertNotIn("Traceback", r.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root can write a read-only file")
    def test_log_that_fails_halfway_does_not_stop_the_list(self):
        self.fake.paused = {"sess-a", "sess-b"}
        log = self.tmp / "state" / "resumed.log"; log.parent.mkdir(); log.write_text("")
        H = self.fake.server.RequestHandlerClass; post = H.do_POST
        H.do_POST = lambda h: (log.chmod(0o444), post(h))
        r = self.run_tool("opencode-goal-resume", "sess-a", "sess-b")
        self.assertEqual(r.returncode, 1, r.stderr); self.assertNotIn("Traceback", r.stderr)
        self.assertIn("resumed: sess-a", r.stdout); self.assertIn("resumed: sess-b", r.stdout)

    def test_passing_gateway_error_is_retried(self):
        for code in (502, 504):
            with self.subTest(code=code):
                self.fake.paused = {"sess-p"}
                H = self.fake.server.RequestHandlerClass; post = H.do_POST; left = [1]

                def do_POST(h):
                    if not left:
                        return post(h)
                    left.pop(); h.rfile.read(int(h.headers["Content-Length"])); h.send_response(code); h.end_headers()
                H.do_POST = do_POST
                r = self.run_tool("opencode-goal-resume", "sess-p")
                H.do_POST = post
                self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("resumed: sess-p", r.stdout)

    def test_status_with_empty_data_is_an_error_not_a_skip(self):
        for reply in ({"data": None}, {"data": ""}, {"data": {}}):
            with self.subTest(reply=reply):
                self.fake.server.RequestHandlerClass.do_POST = lambda h: (h.rfile.read(int(h.headers["Content-Length"])), h._send(reply))
                r = self.run_tool("opencode-goal-resume", "sess-p")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr); self.assertIn("no goal status", r.stderr)

    def test_status_next_to_empty_data_is_read(self):
        self.fake.server.RequestHandlerClass.do_POST = lambda h: (h.rfile.read(int(h.headers["Content-Length"])), h._send({"message": "Goal paused", "data": None}))
        r = self.run_tool("opencode-goal-resume", "sess-p")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertIn("resumed: sess-p", r.stdout)


class SessionCap(Base):
    def test_bad_environment_cap_is_a_usage_error(self):
        r = self.run_tool("session-cap", env={"SESSION_CAP": "abc"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("SESSION_CAP must be a whole number", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.fake.requests, [])

    def test_help_ignores_bad_environment_cap(self):
        r = self.run_tool("session-cap", "--help", env={"SESSION_CAP": "abc"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("SESSION_CAP", r.stdout)
        self.assertEqual(self.fake.requests, [])

    def test_explicit_cap_overrides_bad_environment_cap(self):
        r = self.run_tool("session-cap", "--cap", "7", "--json", env={"SESSION_CAP": "abc"})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["cap"], 7)

    def test_reads_cap_from_environment(self):
        r = self.run_tool("session-cap", "--json", env={"SESSION_CAP": "7"})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["cap"], 7)

    def test_room_and_cap(self):
        self.fake.active = {"a": {}, "b": {}}
        self.assertEqual(self.run_tool("session-cap", "--cap", "3").returncode, 0)
        r = self.run_tool("session-cap", "--cap", "2", "--json")
        self.assertEqual(r.returncode, 1); self.assertEqual(json.loads(r.stdout), {"working": 2, "cap": 2, "room": False})

    def test_match_filters_by_session_record(self):
        self.fake.active = {"a": {}, "b": {}, "c": {}}
        self.fake.sessions = {"a": {"model": "big-model"}, "b": {"model": "small"}, "c": {"model": "big-model"}}
        r = self.run_tool("session-cap", "--cap", "3", "--match", "big-model", "--json")
        self.assertEqual(json.loads(r.stdout)["working"], 2)

    def test_wait_gives_up_with_124(self):
        self.fake.active = {"a": {}}
        r = self.run_tool("session-cap", "--cap", "1", "--wait", "--max-min", "0.01", "--poll", "0.2")
        self.assertEqual(r.returncode, 124)

    def test_wait_returns_when_room_appears(self):
        self.fake.active = {"a": {}}
        threading.Timer(0.8, lambda: self.fake.active.clear()).start()
        r = self.run_tool("session-cap", "--cap", "1", "--wait", "--poll", "0.2")
        self.assertEqual(r.returncode, 0)

    def test_service_error_is_3(self):
        self.svc.write_text(json.dumps({"url": "http://127.0.0.1:1", "password": "x"}))
        self.assertEqual(self.run_tool("session-cap").returncode, 3)

    def test_wait_that_could_never_end_is_a_usage_error(self):
        self.fake.active = {"a": {}, "b": {}}
        cases = [("--cap", "0"), ("--cap=-1",), ("--cap", "2", "--max-min", "nan"), ("--cap", "2", "--max-min=-1"),
                 ("--cap", "2", "--poll", "nan"), ("--cap", "2", "--poll", "inf"), ("--cap", "2", "--poll=-1")]
        for args in cases:
            with self.subTest(args=args):
                r = self.run_tool("session-cap", "--wait", *args, timeout=8)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn(args[-2 if len(args) % 2 == 0 else -1].split("=")[0], r.stderr.splitlines()[-1])
        self.assertEqual(self.run_tool("session-cap", "--wait", env={"SESSION_CAP": "0"}, timeout=8).returncode, 2)
        self.assertEqual(self.fake.requests, [])

    def test_cap_zero_without_wait_still_says_the_cap_is_reached(self):
        self.assertEqual(self.run_tool("session-cap", "--cap", "0").returncode, 1)

    def test_poll_longer_than_max_min_does_not_delay_the_end(self):
        self.fake.active = {"a": {}}
        r = self.run_tool("session-cap", "--cap", "1", "--wait", "--max-min", "0.02", "--poll", "9999", timeout=20)
        self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
        self.assertEqual(len(self.fake.requests), 2, "one look at the start and one at the end")

    def test_match_sees_accents_as_written(self):
        self.fake.active = {"a": {}, "b": {}}
        self.fake.sessions = {"a": {"title": "Revisi\u00f3n"}, "b": {"title": "otra"}}
        r = self.run_tool("session-cap", "--cap", "1", "--match", "revisi\u00f3n", "--json", env={"PYTHONUTF8": "1"})
        self.assertEqual((r.returncode, json.loads(r.stdout)["working"]), (1, 1))

    def test_match_that_does_not_compile_is_a_usage_error(self):
        for rx in ("(", "a{4294967296}", "(" * 1000, "a{" + "9" * 4301 + "}"):
            r = self.run_tool("session-cap", "--match", rx)
            self.assertEqual(r.returncode, 2, r.stderr[-300:]); self.assertNotIn("Traceback", r.stderr)

    def test_match_leaves_out_a_session_that_ends_during_the_count(self):
        H = self.fake.server.RequestHandlerClass; get = H.do_GET
        for ended, want in ((True, 0), (False, 3)):
            with self.subTest(ended=ended):
                self.fake.active = {"a": {}, "b": {}}

                def do_GET(h):
                    if h.path != "/api/session/b":
                        return get(h)
                    if ended:
                        self.fake.active.pop("b", None)
                    h.send_response(404); h.end_headers()
                H.do_GET = do_GET
                r = self.run_tool("session-cap", "--cap", "5", "--match", ".", "--json")
                self.assertEqual(r.returncode, want, r.stdout + r.stderr)
                if ended:
                    self.assertEqual(json.loads(r.stdout)["working"], 1)


class QuotaWait(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("quota-wait")

    def test_available_account_means_no_wait(self):
        self.assertEqual(self.m.ready_at([{"windows": [{"exhausted": False}]}], 0), 0.0)

    def test_earliest_account_and_latest_window(self):
        accs = [{"windows": [{"exhausted": True, "resetAt": 100_000}, {"exhausted": True, "resetAt": 500_000}]},
                {"windows": [{"exhausted": True, "resetAt": 300_000}]}]
        self.assertEqual(self.m.ready_at(accs, 0), 300.0)

    def test_no_reset_data_is_none(self):
        self.assertIsNone(self.m.ready_at([{"windows": [{"exhausted": True}]}], 0))

    def test_account_without_windows_has_no_data(self):
        for account in ({"name": "a"}, {"name": "a", "windows": None}):
            self.assertIsNone(self.m.ready_at([account], 0))
            self.assertEqual(self.m.ready_at([account, {"windows": [{"exhausted": True, "resetAt": 9000}]}], 0), 9.0)
        self.assertEqual(self.m.ready_at([{"windows": []}], 0), 0.0)

    def test_parse_until(self):
        self.assertEqual(self.m.parse_until("+90", 0), 90.0)
        self.assertEqual(self.m.parse_until("150", 100), 50.0)

    def test_parse_until_accepts_z_on_old_python(self):
        from types import SimpleNamespace
        from unittest import mock

        def before_3_11(text):  # fromisoformat did not read the final Z until Python 3.11
            if text.endswith("Z"):
                raise ValueError("Invalid isoformat string: %r" % text)
            return dt.datetime.fromisoformat(text)
        with mock.patch.object(self.m, "dt", SimpleNamespace(datetime=SimpleNamespace(fromisoformat=before_3_11))):
            self.assertEqual(self.m.parse_until("1970-01-01T00:01:30Z", 0), 90.0)

    def run_cli(self, *args, timeout=30):
        return subprocess.run([sys.executable, str(BIN / "quota-wait"), *map(str, args)], capture_output=True, text=True, timeout=timeout)

    def test_cli_dry_run_reports_wait_and_caps_it(self):
        f = self.accounts(json.dumps([{"name": "secret-name", "windows": [{"exhausted": True, "resetAt": int((time.time() + 99999) * 1000)}]}]))
        r = self.run_cli("--accounts", f, "--max-wait", "100", "--margin", "5", "--dry-run", "--json")
        info = json.loads(r.stdout)
        self.assertEqual(info["wait_seconds"], 105); self.assertNotIn("secret-name", r.stdout)

    def test_cli_no_data_falls_back(self):
        f = self.accounts(json.dumps([{"windows": [{"exhausted": True}]}]))
        info = json.loads(self.run_cli("--accounts", f, "--no-data", "30", "--margin", "0", "--dry-run", "--json").stdout)
        self.assertEqual((info["wait_seconds"], info["source"]), (30, "no-data"))

    def test_cli_runs_command_once_after_zero_wait(self):
        out = Path(tempfile.mkdtemp()) / "runs.txt"
        r = self.run_cli("--until", "+0", "--margin", "0", "--", "sh", "-c", 'echo x >> "$1"; exit 4', "sh", out)
        self.assertEqual((r.returncode, out.read_text()), (4, "x\n"))

    def test_cli_default_margin_is_the_one_in_the_readme(self):
        self.assertEqual(json.loads(self.run_cli("--until", "+30", "--dry-run", "--json").stdout)["wait_seconds"], 150)

    def test_cli_shows_the_wait_before_waiting_when_output_is_a_file(self):
        out = Path(tempfile.mkdtemp()) / "out.txt"
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        with open(out, "w") as fh:
            p = subprocess.Popen([sys.executable, str(BIN / "quota-wait"), "--until", "+60", "--margin", "0"], stdout=fh, env=env)
        try:
            deadline = time.time() + 20
            while not out.read_text() and time.time() < deadline:
                time.sleep(0.05)
            self.assertIn("wait 60s", out.read_text()); self.assertIsNone(p.poll())
        finally:
            p.kill(); p.wait()

    def test_cli_usage_error(self):
        self.assertEqual(self.run_cli().returncode, 2)

    def test_cli_bad_until_is_quoted_as_typed(self):
        r = self.run_cli("--until", "tomorrowZ", "--dry-run")
        self.assertEqual(r.returncode, 2, r.stderr); self.assertIn("'tomorrowZ'", r.stderr)

    def test_cli_bad_input_is_a_usage_error(self):
        d = Path(tempfile.mkdtemp())
        (d / "broken.json").write_text("{")
        (d / "object.json").write_text("{}")
        (d / "strings.json").write_text('["a"]')
        (d / "windows.json").write_text('[{"windows": [1]}]')
        cases = [["--until", "tomorrow"], ["--until", "+abc"], ["--until", "+-30"]]
        cases += [["--accounts", d / n] for n in ("missing.json", "broken.json", "object.json", "strings.json", "windows.json")]
        for args in cases:
            r = self.run_cli(*args, "--dry-run")
            self.assertEqual(r.returncode, 2, (args, r.stdout, r.stderr))
            self.assertNotIn("Traceback", r.stderr)

    def accounts(self, text):
        f = Path(tempfile.mkdtemp()) / "a.json"
        f.write_text(text)
        return f

    def test_cli_numbers_that_would_skip_the_wait_are_usage_errors(self):
        no_data = self.accounts('[{"windows": [{"exhausted": true}]}]')
        until = ("--until", "+9")
        cases = [(until, "--max-wait=-5"), (until, "--max-wait=nan"), (until, "--margin=nan"),
                 (until, "--margin=inf"), (until, "--margin=-inf"), (until, "--no-data=-5"), (until, "--no-data=nan"),
                 (("--accounts", no_data), "--no-data=-5"), (("--accounts", no_data), "--no-data=nan"),
                 (("--until", "nan"), "--margin=0")]
        for source, option in cases:
            with self.subTest(source=source[0], option=option):
                r = self.run_cli(*source, option, "--", "echo", "RAN", timeout=8)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn("RAN", r.stdout); self.assertNotIn("Traceback", r.stderr)
                self.assertIn(source[1] if source[1] == "nan" else option.split("=")[0], r.stderr.splitlines()[-1])

    def test_cli_negative_margin_starts_early_or_at_once(self):
        def wait(*args):
            r = self.run_cli(*args, "--dry-run", "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)["wait_seconds"]
        self.assertEqual(wait("--until", "+30", "--margin", "-10"), 20)
        self.assertEqual(wait("--until", "+30", "--margin", "-30"), 0)
        self.assertEqual(wait("--until", "+30", "--max-wait", "20", "--margin", "-15"), 5)
        self.assertEqual(wait("--until", "+10", "--margin", "-30"), 0)
        self.assertEqual(wait("--until", "+30", "--max-wait", "10", "--margin", "-15"), 0)
        r = self.run_cli("--until", "+10", "--margin", "-30", "--", "sh", "-c", "exit 4", timeout=8)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)

    def test_cli_values_that_mean_no_limit_still_work(self):
        no_data = self.accounts('[{"windows": [{"exhausted": true}]}]')
        for args, want in ((("--until", "+90", "--max-wait", "inf"), 90), (("--until", "inf"), 21600),
                           (("--accounts", no_data, "--no-data", "inf"), 21600), (("--until", "+90", "--max-wait", "0"), 0)):
            with self.subTest(args=args[-1]):
                r = self.run_cli(*args, "--margin", "0", "--dry-run", "--json")
                self.assertEqual((r.returncode, json.loads(r.stdout or "{}").get("wait_seconds")), (0, want), r.stderr)

    def test_cli_command_that_cannot_start_is_127(self):
        start = time.monotonic()
        r = self.run_cli("--until", "+20", "--margin", "0", "--", "./no-such-command")
        self.assertEqual(r.returncode, 127, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr); self.assertIn("./no-such-command", r.stderr)
        self.assertLess(time.monotonic() - start, 15, "it must be reported before the wait")
        broken = Path(tempfile.mkdtemp()) / "job"   # it is found, but it only fails when it starts
        broken.write_text("#!/no/such/interpreter\n"); broken.chmod(0o755)
        r = self.run_cli("--until", "+0", "--", broken)
        self.assertEqual(r.returncode, 127, r.stdout + r.stderr); self.assertNotIn("Traceback", r.stderr)

    def test_cli_dry_run_does_not_need_the_command(self):
        self.assertEqual(self.run_cli("--until", "+20", "--dry-run", "--", "./no-such-command").returncode, 0)

    def test_cli_wait_too_long_to_sleep_is_a_usage_error(self):
        r = self.run_cli("--until", "inf", "--max-wait", "inf", "--dry-run")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr); self.assertNotIn("Traceback", r.stderr)

    def test_cli_reset_time_that_is_not_a_finite_number_counts_as_no_data(self):
        for value in ("NaN", "-Infinity", "9" * 400, "true"):
            with self.subTest(value=value[:9]):
                f = self.accounts('[{"windows": [{"exhausted": true, "resetAt": %s}]}]' % value)
                r = self.run_cli("--accounts", f, "--dry-run", "--json")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(json.loads(r.stdout)["source"], "no-data")

    NOW = [sys.executable, str(BIN / "quota-wait"), "--until", "+0", "--margin", "0", "--"]

    def signalled(self, signum, script, **popen):
        """Send signum to quota-wait only, once the command says READY; returns its exit code and the rest of the output.
        The output ends when every process that can write to it has ended, so a survivor is a timeout."""
        p = subprocess.Popen([*self.NOW, "sh", "-c", script], stdout=subprocess.PIPE, start_new_session=True, **popen)
        self.addCleanup(p.stdout.close)
        while p.stdout.readline() != b"READY\n":
            self.assertIsNone(p.poll())
        time.sleep(0.2)
        p.send_signal(signum)
        try:
            out = p.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:
            self.fail("the command, or a process it started, is still running")
        return p.returncode, out

    def test_signal_stops_the_command_and_what_it_started(self):
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(signum):
                # python, not "sleep &": a shell starts its background jobs with SIGINT ignored
                script = "echo READY; '%s' -c 'import time; time.sleep(25)'; echo NEXT" % sys.executable
                code, out = self.signalled(signum, script, stderr=subprocess.DEVNULL)
                self.assertEqual(code, 128 + signum); self.assertNotIn(b"NEXT", out)

    def test_signal_reaches_background_children_and_leaves_time_to_clean_up(self):
        code, out = self.signalled(signal.SIGTERM, "trap 'sleep 1; echo CLEAN; exit 0' TERM; sleep 25 & echo READY; wait")
        self.assertEqual((code, out), (128 + signal.SIGTERM, b"CLEAN\n"))

    def test_nohup_keeps_the_command_running(self):
        code, out = self.signalled(signal.SIGHUP, "echo READY; sleep 1; echo DONE",
                                   preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        self.assertEqual((code, out), (0, b"DONE\n"))

    def test_command_ended_by_a_signal_gives_128_plus_the_signal(self):
        self.assertEqual(self.run_cli("--until", "+0", "--margin", "0", "--", "sh", "-c", "kill -TERM $$").returncode, 143)

    def in_terminal(self, argv, keys):
        """Run argv in a terminal of its own and type keys after READY; returns the output and the wait status."""
        pid, fd = pty.fork()
        if pid == 0:
            os.execv(argv[0], argv)
        out, limit, typed = b"", time.time() + 20, False
        while time.time() < limit:
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    data = os.read(fd, 4096)
                except OSError:   # Linux: every process has closed the terminal
                    break
                if not data:
                    break
                out += data
            if b"READY" in out and not typed:
                time.sleep(0.3); os.write(fd, keys); typed = True
        else:
            os.kill(pid, signal.SIGKILL)
        os.close(fd)
        return out, os.waitpid(pid, 0)[1]

    def test_ctrl_c_reaches_the_command_once_and_leaves_time_to_clean_up(self):
        child = """import signal, sys, time
n = []
signal.signal(signal.SIGINT, lambda *a: n.append(1))
print("READY", flush=True)
while not n: time.sleep(0.05)
t = time.time()
while time.time() - t < 1.5: time.sleep(0.05)
print("SIGINT=%d" % len(n), flush=True); sys.exit(5)"""
        out, status = self.in_terminal([*self.NOW, sys.executable, "-c", child], b"\x03")
        self.assertIn(b"SIGINT=1", out); self.assertNotIn(b"Traceback", out)
        self.assertEqual((os.WIFEXITED(status), os.WEXITSTATUS(status)), (True, 5))

    def test_ctrl_c_also_stops_the_script_that_called_quota_wait(self):
        script = '"$@"; echo NEXT'
        out, _ = self.in_terminal(["/bin/bash", "-c", script, "script", *self.NOW, "sh", "-c", "echo READY; sleep 25"], b"\x03")
        self.assertIn(b"READY", out); self.assertNotIn(b"NEXT", out)

    def test_ctrl_c_that_already_ended_the_command_is_not_passed_on(self):
        with mock.patch("builtins.open"), mock.patch.object(self.m.os, "tcgetpgrp", return_value=os.getpgrp()), \
             mock.patch.object(self.m.os, "getpgid", side_effect=ProcessLookupError):   # macOS, for an ended process
            self.assertTrue(self.m.terminal_reaches(12345))

    def signalled_while_starting(self, signum, *command):
        """Run main() here, with signum arriving inside Popen; returns its exit code, its errors and the seconds it took."""
        real = subprocess.Popen

        def popen(argv, *args, **kwargs):
            child = real(argv, *args, **kwargs)
            if argv == list(command):   # not ps
                signal.raise_signal(signum)
            return child
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            self.addCleanup(signal.signal, s, signal.getsignal(s))
        errors, start = io.StringIO(), time.monotonic()
        with mock.patch.object(self.m.subprocess, "Popen", popen), contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(errors):
            code = self.m.main(["--until", "+0", "--margin", "0", "--", *command])
        return code, errors.getvalue(), time.monotonic() - start

    def test_signal_that_cannot_be_passed_on_is_not_a_start_error(self):   # the command belongs to another user, as with sudo
        with mock.patch.object(self.m.os, "kill", side_effect=PermissionError):
            code, errors, _ = self.signalled_while_starting(signal.SIGTERM, "sleep", "1")
        self.assertEqual((code, errors), (143, ""))

    def test_ctrl_c_while_the_command_starts_stops_it(self):
        with mock.patch.object(self.m, "terminal_reaches", return_value=True):
            code, _, seconds = self.signalled_while_starting(signal.SIGINT, "sleep", "8")
        self.assertEqual(code, 130); self.assertLess(seconds, 6, "the command ran to its end")

    def test_command_can_read_from_the_terminal(self):
        out, status = self.in_terminal([*self.NOW, "sh", "-c", "echo READY; read x; echo got-$x"], b"hello\n")
        self.assertIn(b"got-hello", out); self.assertEqual(status, 0)


if __name__ == "__main__":
    unittest.main()
