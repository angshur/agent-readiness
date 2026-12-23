"""Vercel function: GET /api/check?site=example.com&vs=rival1.com,rival2.com  ·  POST /api/check (optional email)

Runs the same checks as the CLI (agent_readiness.py) on up to 4 sites in parallel and
returns JSON. Safety for a public endpoint:
- only http/https on default ports, real domain names (no IP literals, no localhost)
- every request, including each redirect hop, must resolve to public IP addresses only
- at most 4 sites per call, short timeouts, a small per-instance rate limit
Optional lead capture: if LEADS_WEBHOOK_URL is set, an email the visitor chose to give
is POSTed there with the domain and score. Nothing is stored here.
"""
import concurrent.futures as cf
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import agent_readiness as ar  # noqa: E402

ar.TIMEOUT = 8
MAX_SITES = 4
RATE = {}  # ip -> [timestamps]; per warm instance only
RATE_LIMIT, RATE_WINDOW = 12, 600  # 12 calls per 10 minutes per IP
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[a-z]{2,63}$", re.I)


class Blocked(Exception):
    pass


def public_host(host):
    """True only if every address the host resolves to is a public one."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            return False
    return True


def safe_url(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or p.port not in (None, 80, 443) or p.username or p.password:
        raise Blocked(url)
    if not p.hostname or not public_host(p.hostname):
        raise Blocked(url)


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(SafeRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def safe_fetch(url, method="GET"):
    """Same contract as agent_readiness.fetch: (status, final_url, text, seconds). Never raises."""
    t0 = time.time()
    try:
        safe_url(url)
        req = urllib.request.Request(url, method=method, headers={"User-Agent": ar.UA, "Accept": "text/html,*/*;q=0.8"})
        with _OPENER.open(req, timeout=ar.TIMEOUT) as r:
            raw = r.read(ar.MAX_BYTES) if method == "GET" else b""
            charset = r.headers.get_content_charset() or "utf-8"
            try:
                text = raw.decode(charset, "replace")
            except LookupError:
                text = raw.decode("utf-8", "replace")
            return r.status, r.geturl(), text, time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, url, "", time.time() - t0
    except Exception:
        return 0, url, "", time.time() - t0


ar.fetch = safe_fetch


def clean_domain(s):
    s = (s or "").strip().lower()
    s = re.sub(r"^https?://", "", s).split("/")[0].split("?")[0].split("#")[0]
    if s.startswith("www."):
        s = s[4:]
    if not DOMAIN_RE.match(s):
        return None
    try:
        ipaddress.ip_address(s)
        return None
    except ValueError:
        return s


def limited(ip):
    now = time.time()
    hits = [t for t in RATE.get(ip, []) if now - t < RATE_WINDOW]
    hits.append(now)
    RATE[ip] = hits
    return len(hits) > RATE_LIMIT


def send_lead(email, sites):
    hook = os.environ.get("LEADS_WEBHOOK_URL")
    if not hook or not email or not EMAIL_RE.match(email):
        return False
    sites = [{"domain": clean_domain(str(x.get("domain", ""))), "score": x.get("score"), "grade": str(x.get("grade", ""))[:2]}
             for x in sites[:MAX_SITES] if isinstance(x, dict)]
    body = json.dumps({"email": email, "tool": "agent-readiness", "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "sites": sites}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(hook, data=body, method="POST", headers={"Content-Type": "application/json"}), timeout=5)
        return True
    except Exception:
        return False


def run(site, vs):
    main = clean_domain(site)
    if not main:
        return 400, {"error": "Enter a website address, like yourcompany.com."}
    rivals = []
    for v in (vs or "").split(","):
        d = clean_domain(v)
        if d and d != main and d not in rivals:
            rivals.append(d)
    sites = [main] + rivals[: MAX_SITES - 1]
    with cf.ThreadPoolExecutor(max_workers=len(sites)) as ex:
        results = list(ex.map(ar.check, sites))
    return 200, {"results": results, "lead_capture": bool(os.environ.get("LEADS_WEBHOOK_URL"))}


class handler(BaseHTTPRequestHandler):
    def _reply(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if "config" in q:
            return self._reply(200, {"lead_capture": bool(os.environ.get("LEADS_WEBHOOK_URL"))})
        ip = (self.headers.get("x-forwarded-for") or self.client_address[0] or "").split(",")[0].strip()
        if limited(ip):
            return self._reply(429, {"error": "Too many checks from here. Try again in a few minutes."})
        code, payload = run(q.get("site", [""])[0], q.get("vs", [""])[0])
        self._reply(code, payload)

    def do_POST(self):
        """Lead capture: {"email": ..., "sites": [{"domain","score","grade"}]}. Only works if LEADS_WEBHOOK_URL is set."""
        try:
            n = min(int(self.headers.get("content-length") or 0), 4096)
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._reply(400, {"ok": False})
        ip = (self.headers.get("x-forwarded-for") or self.client_address[0] or "").split(",")[0].strip()
        if limited(ip):
            return self._reply(429, {"ok": False})
        self._reply(200, {"ok": send_lead(str(data.get("email", ""))[:320], data.get("sites") or [])})
