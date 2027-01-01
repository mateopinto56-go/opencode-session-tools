"""Minimal client for the local OpenCode service API (loopback only, standard library only).

The service description is a JSON file {"url": "http://127.0.0.1:PORT", "password": "..."}.
Default location: ~/.local/state/opencode/service.json (override with OPENCODE_SERVICE_JSON).
The credential is sent only to that local service and is never printed or logged.
"""
import base64, http.client, json, os, re, socket, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path


class ServiceError(Exception):
    def __init__(self, text, uncertain=False):
        super().__init__(text)
        self.uncertain = uncertain   # True: the service may have accepted the request, although no good reply came back


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect so the Authorization header can never be sent to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def session_path(sid, suffix=""):
    """/api/session/<id><suffix> with the id validated and percent-encoded."""
    if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
        raise ServiceError("invalid session id (only letters, digits, _ and - are allowed)")
    return "/api/session/" + urllib.parse.quote(sid, safe="") + suffix


def service_file():
    return Path(os.environ.get("OPENCODE_SERVICE_JSON") or Path.home() / ".local/state/opencode/service.json")


def state_dir():
    d = Path(os.environ.get("OPENCODE_TOOLS_STATE") or Path.home() / ".local/state/opencode-session-tools")
    d.mkdir(parents=True, exist_ok=True)
    return d


class Api:
    def __init__(self, path=None, retries=3):
        path = Path(path or service_file())
        try:
            text = path.read_text()
        except FileNotFoundError:
            raise ServiceError("is OpenCode running? No service file at %s (OPENCODE_SERVICE_JSON changes the path)" % path) from None
        try:
            info = json.loads(text)
        except ValueError:
            info = None
        if not isinstance(info, dict) or not isinstance(info.get("url"), str):
            raise ServiceError('the service file %s must hold a JSON object with a "url"' % path)
        url = info["url"].rstrip("/")
        if not re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?$", url):
            raise ServiceError("the service is not local (only 127.0.0.1 or localhost is allowed)")
        self._url = url
        password = info.get("password", "")
        if not isinstance(password, str):
            raise ServiceError("the service file has a password that is not a string")
        token = base64.b64encode(("opencode:" + password).encode()).decode()
        self._headers = {"Authorization": "Basic " + token, "Content-Type": "application/json"}
        self.retries = retries

    def call(self, method, route, body=None, timeout=15, once=False):
        """once=True: do not repeat it after a 502 or a 504 either, because a second copy would do harm."""
        data = json.dumps(body).encode() if body is not None else None
        for i in range(self.retries):
            try:
                req = urllib.request.Request(self._url + route, data=data, method=method, headers=self._headers)
                with _OPENER.open(req, timeout=timeout) as resp:
                    raw = resp.read()
                return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                e.close()
                if once and e.code in (502, 504):   # a gateway gave up waiting: the request may have gone through
                    raise ServiceError(last, uncertain=True) from None
                if e.code not in (429, 502, 503, 504):
                    raise ServiceError(last) from None
            except (OSError, http.client.HTTPException) as e:   # also a cut reply and, before Python 3.10, a slow one
                reason = getattr(e, "reason", e)
                last = type(reason).__name__
                if isinstance(reason, ConnectionRefusedError):
                    last = "is OpenCode running? Nothing answers at %s" % self._url
                # never repeat a POST that may already have been accepted
                if method != "GET" and not isinstance(reason, ConnectionRefusedError):
                    # urllib wraps in URLError what fails before the reply: only a cut or a timeout there leaves a doubt
                    never_left = isinstance(e, urllib.error.URLError) and not isinstance(reason, (ConnectionError, TimeoutError, socket.timeout))
                    raise ServiceError(last, uncertain=not never_left) from None
            except ValueError:
                raise ServiceError("response is not JSON", uncertain=method != "GET") from None
            if i + 1 < self.retries:
                time.sleep(0.5 * 2 ** i)
        raise ServiceError(last)

    def _data(self, route, kinds):
        """The "data" of a reply. A reply without it is an error: it does not mean that there is nothing."""
        reply = self.call("GET", route)
        data = reply.get("data") if isinstance(reply, dict) else None
        if not isinstance(data, kinds):
            raise ServiceError("unexpected reply from the service: no session data in it")
        return data

    def active_sessions(self):
        active = self._data("/api/session/active", (dict, list))
        if not all(isinstance(sid, str) for sid in active):
            raise ServiceError("unexpected reply from the service: the active sessions are not a list of ids")
        return active

    def session(self, sid):
        """The record of a session, or None if there is none: not found, and not active.
        OpenCode answers 400, not 404, to an ID that cannot be one of its own (they start with ses)."""
        try:
            return self._data(session_path(sid), dict)
        except ServiceError as e:
            if str(e) in ("HTTP 400", "HTTP 404") and sid not in self.active_sessions():
                return None
            raise
