#!/usr/bin/env python3
"""
Agent Readiness: can AI agents find, read and act on your website?

Checks a site the way an AI assistant or buying agent meets it: robots.txt
rules for AI crawlers, llms.txt, sitemap, structured data, text readable
without JavaScript, findable pricing, contact and booking pages, and forms an
agent could fill. Scores four categories to 100, gives a grade and the fixes
worth the most points. Pass several domains to compare yourself with
competitors.

Standard library only. Usage:
    python3 agent_readiness.py example.com
    python3 agent_readiness.py you.com rival1.com rival2.com
    python3 agent_readiness.py you.com --json
    python3 agent_readiness.py you.com rival.com --html report.html
"""
import argparse
import concurrent.futures as cf
import html
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

__version__ = "0.1.0"
UA = f"agent-readiness-check/{__version__} (+https://github.com/angshur/agent-readiness)"
TIMEOUT = 12
MAX_BYTES = 2_000_000

# AI crawlers and agents, grouped by what blocking them costs you.
AI_AGENTS = {
    "OAI-SearchBot": "ChatGPT search results",
    "ChatGPT-User": "ChatGPT visiting a page for a user",
    "GPTBot": "OpenAI model training",
    "Claude-SearchBot": "Claude search results",
    "Claude-User": "Claude visiting a page for a user",
    "ClaudeBot": "Anthropic model training",
    "PerplexityBot": "Perplexity search results",
    "Perplexity-User": "Perplexity visiting a page for a user",
    "Google-Extended": "Gemini use of your content",
    "Applebot-Extended": "Apple Intelligence use of your content",
    "Bingbot": "Bing, which feeds Copilot and others",
}
# Blocking these hides you from AI answers or from agents acting for a user.
USER_FACING = ["OAI-SearchBot", "ChatGPT-User", "Claude-SearchBot", "Claude-User",
               "PerplexityBot", "Perplexity-User", "Bingbot"]

KEY_PAGES = {
    "pricing": [r"\bpric", r"\bplans?\b", r"\bcosts?\b", r"\brates?\b", r"\bpackages?\b"],
    "contact": [r"\bcontact", r"get in touch", r"reach us"],
    "booking": [r"book", r"schedul", r"demo", r"appointment", r"reserv", r"calendly\.com", r"cal\.com",
                r"meetings\.hubspot", r"acuityscheduling", r"squareup\.com/appointments", r"zocdoc", r"opentable"],
    "about": [r"\babout", r"our[- ]story", r"\bteam\b", r"\bcompany\b"],
}
CAPTCHA = [r"recaptcha", r"hcaptcha", r"challenges\.cloudflare\.com/turnstile", r"cf-turnstile"]
CHAT = {"Intercom": r"intercom", "Drift": r"drift\.com|js\.driftt", "HubSpot chat": r"js\.hs-scripts|hubspot.*conversations",
        "Zendesk": r"zdassets|zendesk", "Crisp": r"crisp\.chat", "Tidio": r"tidio", "LiveChat": r"livechatinc",
        "Qualified": r"qualified\.com"}
PRICE_RE = re.compile(r"(?:[$€£₹]\s?\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|GBP))(?:\s?(?:/|per)\s?(?:mo|month|yr|year|user|seat|hour|hr))?", re.I)


# ---------- fetching ----------
def fetch(url, method="GET"):
    """Return (status, final_url, text, seconds). Never raises."""
    t0 = time.time()
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.8"})
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as r:
            raw = r.read(MAX_BYTES) if method == "GET" else b""
            charset = r.headers.get_content_charset() or "utf-8"
            try:
                text = raw.decode(charset, "replace")
            except LookupError:  # unknown charset label, e.g. x-macroman
                text = raw.decode("utf-8", "replace")
            return r.status, r.geturl(), text, time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, url, "", time.time() - t0
    except Exception:
        return 0, url, "", time.time() - t0


class Page(HTMLParser):
    """Collects what an agent reading raw HTML would see."""
    SKIP = {"script", "style", "noscript", "svg", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.meta_desc, self.text, self.links, self.jsonld = "", "", [], [], []
        self.forms, self._skip, self._in_title, self._a, self._jl, self._form = [], 0, False, None, None, None
        self.labels_for, self.h1 = set(), 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self._skip += 1
            if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
                self._jl = []
        if tag == "title":
            self._in_title = True
        if tag == "h1":
            self.h1 += 1
        if tag == "meta" and (a.get("name") or "").lower() == "description":
            self.meta_desc = a.get("content") or ""
        if tag == "a" and a.get("href"):
            self._a = [a["href"], ""]
        if tag == "form":
            self._form = {"inputs": 0, "named": 0}
        if tag == "label" and a.get("for"):
            self.labels_for.add(a["for"])
        if tag in ("input", "textarea", "select") and self._form is not None:
            if (a.get("type") or "text").lower() in ("hidden", "submit", "button", "image", "reset"):
                return
            self._form["inputs"] += 1
            if a.get("aria-label") or a.get("placeholder") or a.get("id") in self.labels_for or a.get("name"):
                self._form["named"] += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
            if tag == "script" and self._jl is not None:
                self.jsonld.append("".join(self._jl))
                self._jl = None
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._a:
            self.links.append(tuple(self._a))
            self._a = None
        if tag == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None

    def handle_data(self, d):
        if self._jl is not None:
            self._jl.append(d)
            return
        if self._in_title:
            self.title += d
        if self._a is not None:
            self._a[1] += d
        if not self._skip:
            self.text.append(d)

    @property
    def words(self):
        return len(" ".join(self.text).split())


def parse(text):
    p = Page()
    try:
        p.feed(text)
    except Exception:
        pass
    return p


def jsonld_types(blobs):
    types = set()

    def walk(o):
        if isinstance(o, dict):
            t = o.get("@type")
            for x in (t if isinstance(t, list) else [t]):
                if isinstance(x, str):
                    types.add(x)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for b in blobs:
        try:
            walk(json.loads(b))
        except Exception:
            continue
    return types


# ---------- the check ----------
def check(domain):
    domain = domain.strip()
    base = domain if domain.startswith("http") else "https://" + domain
    base = base.rstrip("/")
    host = urllib.parse.urlparse(base).netloc
    r = {"domain": host, "checked_at": time.strftime("%Y-%m-%d %H:%M"), "items": []}

    status, final, home_html, secs = fetch(base + "/")
    r["status"], r["final_url"], r["seconds"] = status, final, round(secs, 2)
    if status != 200 or not home_html:
        r["error"] = (f"The homepage refused automated clients (status {status}). AI agents that fetch pages directly are likely refused too."
                      if status in (401, 403, 429) else f"Homepage did not load (status {status}).")
        r["score"], r["grade"] = 0, "F"
        return r
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(final))
    home = parse(home_html)

    # robots.txt
    rs, _, robots_txt, _ = fetch(origin + "/robots.txt")
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(robots_txt.splitlines() if rs == 200 else [])
    blocked = [a for a in AI_AGENTS if rs == 200 and not rp.can_fetch(a, origin + "/")]
    sitemaps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots_txt) if rs == 200 else []

    # llms.txt and sitemap
    ls, _, llms, _ = fetch(origin + "/llms.txt")
    has_llms = ls == 200 and len(llms.strip()) > 20 and "<html" not in llms[:500].lower()
    if not sitemaps:
        ss, _, sm, _ = fetch(origin + "/sitemap.xml")
        has_sitemap = ss == 200 and ("<urlset" in sm or "<sitemapindex" in sm)
    else:
        has_sitemap = True

    # key pages: from homepage links
    # Match on the link's path first, then on its text; skip links back to the homepage.
    found = {}
    home_url = final.split("#")[0].rstrip("/")
    links = []
    for href, txt in home.links:
        u = urllib.parse.urljoin(final, href).split("#")[0]
        if u.rstrip("/") == home_url or href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        links.append((u, urllib.parse.urlparse(u).path.lower() + " " + urllib.parse.urlparse(u).netloc.lower(), txt.lower()))
    for field in (1, 2):
        for k, pats in KEY_PAGES.items():
            if k in found:
                continue
            for link in links:
                if any(re.search(p, link[field]) for p in pats):
                    found[k] = link[0]
                    break
    sub = {}
    for k in ("pricing", "contact", "booking"):
        u = found.get(k)
        if u and urllib.parse.urlparse(u).netloc == urllib.parse.urlparse(final).netloc:
            s, _, t, _ = fetch(u)
            if s == 200:
                sub[k] = (u, t, parse(t))

    all_html = home_html + "".join(t for _, t, _ in sub.values())
    types = jsonld_types(home.jsonld + [b for _, _, p in sub.values() for b in p.jsonld])
    price_text = " ".join(" ".join(p.text) for _, _, p in [("", "", home)] + list(sub.values()))
    prices = PRICE_RE.findall(price_text)
    forms = home.forms + [f for _, _, p in sub.values() for f in p.forms]
    good_forms = [f for f in forms if f["inputs"] and f["named"] >= f["inputs"]]
    captcha = any(re.search(p, all_html, re.I) for p in CAPTCHA)
    booking_ext = any(re.search(p, all_html, re.I) for p in KEY_PAGES["booking"][5:])
    chats = [n for n, p in CHAT.items() if re.search(p, all_html, re.I)]
    wk = {p: fetch(origin + p, "GET")[0] == 200 for p in ("/.well-known/mcp.json", "/.well-known/ai-plugin.json")}

    def add(cat, name, pts, got, ok, detail, fix):
        r["items"].append({"category": cat, "check": name, "points": pts, "earned": round(got, 1),
                           "ok": ok, "detail": detail, "fix": fix})

    # Access (25)
    uf_blocked = [a for a in blocked if a in USER_FACING]
    add("Access", "AI search and user agents allowed", 12, 12 * (1 - len(uf_blocked) / len(USER_FACING)), not uf_blocked,
        "All allowed" if not uf_blocked else "Blocked: " + ", ".join(uf_blocked),
        "Allow AI search and user agents in robots.txt (OAI-SearchBot, ChatGPT-User, Claude-SearchBot, Claude-User, PerplexityBot). Blocking them removes you from AI answers.")
    add("Access", "Homepage loads fast for a bot", 5, 5 if secs < 2 else 3 if secs < 5 else 0, secs < 2,
        f"{secs:.1f}s", "Serve the homepage in under 2 seconds to automated clients.")
    add("Access", "Sitemap", 4, 4 if has_sitemap else 0, has_sitemap,
        "Found" if has_sitemap else "None found", "Publish /sitemap.xml and list it in robots.txt.")
    add("Access", "llms.txt", 4, 4 if has_llms else 0, has_llms,
        "Found" if has_llms else "None", "Add /llms.txt: a plain-text summary of who you serve, what you sell, prices and key links.")

    # Readable (30)
    w = home.words
    add("Readable", "Text readable without JavaScript", 10, 10 if w >= 300 else 6 if w >= 100 else 0, w >= 300,
        f"{w} words in the raw HTML", "Render your main content on the server. Many agents don't run JavaScript and see an empty page.")
    add("Readable", "Title and description", 5, (2.5 if home.title.strip() else 0) + (2.5 if home.meta_desc.strip() else 0),
        bool(home.title.strip() and home.meta_desc.strip()), (home.title.strip()[:70] or "No title"),
        "Write a page title and meta description that say who you serve and what you do.")
    org = types & {"Organization", "LocalBusiness", "Corporation", "ProfessionalService", "Store", "Restaurant",
                   "MedicalBusiness", "LegalService", "SoftwareApplication", "WebSite"}
    add("Readable", "Structured data about the business", 8, 8 if org else 3 if types else 0, bool(org),
        ", ".join(sorted(types)[:6]) or "None", "Add JSON-LD (Organization or LocalBusiness) with name, address, phone and services.")
    rich = types & {"Product", "Offer", "Service", "FAQPage", "AggregateOffer", "PriceSpecification"}
    add("Readable", "Structured offers or FAQs", 7, 7 if rich else 0, bool(rich),
        ", ".join(sorted(rich)) or "None", "Mark up services, prices and FAQs with JSON-LD (Service, Offer, FAQPage) so agents can quote them.")

    # Findable (25)
    home_prices = PRICE_RE.findall(" ".join(home.text))
    has_pricing = "pricing" in found or bool(home_prices)
    add("Findable", "Pricing linked or shown on the homepage", 7, 7 if has_pricing else 0, has_pricing,
        found.get("pricing", "Prices on the homepage" if home_prices else "Not linked"),
        "Link a pricing page from the homepage, even if it says 'from $X'.")
    add("Findable", "Prices visible as text", 8, 8 if prices else 0, bool(prices),
        (", ".join(dict.fromkeys(prices))[:60]) or "No prices found", "Show at least a starting price as text. An agent comparing options skips the one with no number.")
    add("Findable", "Contact page linked", 5, 5 if "contact" in found else 0, "contact" in found,
        found.get("contact", "Not linked"), "Link a contact page from the homepage.")
    add("Findable", "About page linked", 5, 5 if "about" in found else 0, "about" in found,
        found.get("about", "Not linked"), "Link an about page that says who you are and who you serve.")

    # Actionable (20)
    can_book = "booking" in found or booking_ext
    add("Actionable", "A way to book or request a demo", 8, 8 if can_book else 0, can_book,
        found.get("booking", "Booking tool detected" if booking_ext else "None found"),
        "Add a booking link (a scheduling page) an agent can open and complete for a user.")
    add("Actionable", "Forms an agent can fill", 7, 7 if good_forms else 3 if forms else 0, bool(good_forms),
        f"{len(good_forms)} of {len(forms)} forms have labelled fields" if forms else "No forms found",
        "Label every form field (label, name or aria-label) so an agent knows what to type.")
    add("Actionable", "No CAPTCHA on the first step", 5, 0 if captcha else 5, not captcha,
        "CAPTCHA found" if captcha else "None found", "Keep CAPTCHAs off the contact and booking step, or offer a booking link without one.")

    r["extras"] = {"blocked_training_bots": [a for a in blocked if a not in USER_FACING],
                   "chat_widgets": chats, "well_known": [k for k, v in wk.items() if v],
                   "key_pages": found}
    total = sum(i["earned"] for i in r["items"])
    r["score"] = round(total)
    r["grade"] = grade(r["score"])
    r["categories"] = {c: round(sum(i["earned"] for i in r["items"] if i["category"] == c)) for c in CATS}
    r["fixes"] = sorted([i for i in r["items"] if not i["ok"]], key=lambda i: i["earned"] - i["points"])[:3]
    return r


CATS = {"Access": 25, "Readable": 30, "Findable": 25, "Actionable": 20}


def grade(s):
    return "A" if s >= 90 else "B" if s >= 80 else "C" if s >= 70 else "D" if s >= 60 else "F"


# ---------- output ----------
def print_report(r):
    print(f"\n{r['domain']}  {r.get('score', 0)}/100  grade {r.get('grade', 'F')}")
    if r.get("error"):
        print("  " + r["error"])
        return
    for c, mx in CATS.items():
        print(f"  {c:<11}{r['categories'][c]:>3}/{mx}")
    print("  Fix first:")
    for k, f in enumerate(r["fixes"], 1):
        print(f"   {k}. {f['check']} (+{round(f['points'] - f['earned'])}): {f['fix']}")
    ex = r["extras"]
    if ex["blocked_training_bots"]:
        print("  Note: blocks training bots " + ", ".join(ex["blocked_training_bots"]) + " (a choice; doesn't affect the score).")


def print_compare(rs):
    print(f"\n{'Site':<32}{'Score':>6}{'Grade':>7}" + "".join(f"{c:>12}" for c in CATS))
    for r in sorted(rs, key=lambda x: -x.get("score", 0)):
        cats = r.get("categories", {})
        print(f"{r['domain']:<32}{r.get('score', 0):>6}{r.get('grade', 'F'):>7}" + "".join(f"{cats.get(c, 0):>12}" for c in CATS))


def html_report(rs):
    rows = ""
    for r in sorted(rs, key=lambda x: -x.get("score", 0)):
        cats = r.get("categories", {})
        rows += f"<tr><td>{html.escape(r['domain'])}</td><td><b>{r.get('score', 0)}</b></td><td>{r.get('grade', 'F')}</td>" + \
                "".join(f"<td>{cats.get(c, 0)}/{m}</td>" for c, m in CATS.items()) + "</tr>"
    cards = ""
    for r in rs:
        if r.get("error"):
            cards += f"<section><h2>{html.escape(r['domain'])}</h2><p>{html.escape(r['error'])}</p></section>"
            continue
        items = "".join(f"<tr class='{'ok' if i['ok'] else 'no'}'><td>{i['category']}</td><td>{html.escape(i['check'])}</td>"
                        f"<td>{i['earned']:g}/{i['points']}</td><td>{html.escape(str(i['detail']))}</td></tr>" for i in r["items"])
        fixes = "".join(f"<li><b>{html.escape(f['check'])}</b> (+{round(f['points'] - f['earned'])}): {html.escape(f['fix'])}</li>" for f in r["fixes"])
        cards += f"<section><h2>{html.escape(r['domain'])}: {r['score']}/100, grade {r['grade']}</h2><h3>Fix first</h3><ol>{fixes}</ol><table>{items}</table></section>"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Agent readiness report</title><style>body{{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:32px auto;padding:0 16px;color:#1b1f2a}}
table{{border-collapse:collapse;width:100%;margin:12px 0}}td,th{{border-bottom:1px solid #e6e3dc;padding:6px 8px;text-align:left;vertical-align:top}}
tr.no td:nth-child(3){{color:#c53030;font-weight:600}}tr.ok td:nth-child(3){{color:#0f8a5f}}section{{margin:32px 0}}h1,h2{{font-family:Georgia,serif}}</style></head>
<body><h1>Can AI agents find, read and act on these sites?</h1><p>Checked {time.strftime('%Y-%m-%d')} with agent-readiness {__version__}.</p>
<table><tr><th>Site</th><th>Score</th><th>Grade</th>{''.join(f'<th>{c}</th>' for c in CATS)}</tr>{rows}</table>{cards}
<p style="color:#7a8193">Open source: github.com/angshur/agent-readiness (MIT).</p></body></html>"""


def main():
    ap = argparse.ArgumentParser(description="Can AI agents find, read and act on your website?")
    ap.add_argument("domains", nargs="+", help="one or more domains; the first is yours, the rest are compared")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--html", metavar="FILE", help="write an HTML report")
    a = ap.parse_args()
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        rs = list(ex.map(check, a.domains))
    if a.json:
        print(json.dumps(rs, indent=2))
    else:
        for r in rs:
            print_report(r)
        if len(rs) > 1:
            print_compare(rs)
    if a.html:
        with open(a.html, "w") as f:
            f.write(html_report(rs))
        print(f"\nWrote {a.html}", file=sys.stderr)


if __name__ == "__main__":
    main()
