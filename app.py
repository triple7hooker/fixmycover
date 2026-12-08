#!/usr/bin/env python3
"""FixMyCover — fixmycover.com (production site).

FixMyCover is a cover + interior checking/fixing service for
self-published authors on Amazon KDP, built by Randy Payne — an author
who lived the problem himself (his own hardcover came out two weeks
late, with the wrong picture, and no author name on the front).

The site does three things:
  * The home page (/) explains the three services, the clarity-first
    guarantee, and the flat price: $17.99 per book, one time.
  * The claim page (/check) lets an author claim the free cover check
    (the first 10 authors get one free). A claim is just contact and
    book details — name, email, book title, trim size, page count,
    paper type — saved to a local claims file. No cover files are
    uploaded here; we email the author back with where to send them.
  * When the Stripe payment link is configured (env var
    FIXMYCOVER_STRIPE_LINK), the price card on the home page shows the
    real checkout button. Until then it points at the free check.

Claims are the business's lifeblood, so each claim is recorded two
ways, mirroring the FixMyMerch site:
  1. Appended as one JSON object per line to claims/claims.jsonl next
     to this file — the durable on-disk record on any host with a
     persistent disk.
  2. ONE notification email to the owner, best-effort, on a background
     thread, when SMTP is configured through environment variables
     (same variables as FixMyMerch: SMTP_HOST / SMTP_PORT / SMTP_USER
     / SMTP_PASS / SMTP_FROM / NOTIFY_TO). On a free host whose disk
     resets on restart, the email is the record that survives — same
     arrangement as FixMyMerch's interest list. A failed email is
     logged to stderr only and can never break or delay a claim.
  The owner can also read all claims at /claims?key=<CLAIMS_KEY> when
  the CLAIMS_KEY environment variable is set; without it, that path
  does not exist (404).

Built on the Python standard library ONLY (http.server) — no Flask,
no pip installs — so any small host can run it with one command,
exactly like fixmymerch.com.

Run:  python3 app.py [--port 8766] [--host 127.0.0.1]
      PORT / HOST environment variables are also respected (hosts
      like Render set PORT automatically).
"""
import argparse
import html
import json
import os
import re
import secrets
import smtplib
import sys
import threading
from datetime import datetime
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# ---------------------------------------------------------------- config
BASE_DIR = Path(__file__).resolve().parent
LOGO_FILE = BASE_DIR / "assets" / "logo.png"
CLAIMS_DIR = BASE_DIR / "claims"
CLAIMS_FILE = CLAIMS_DIR / "claims.jsonl"

# The Stripe payment link for the FixMyCover product ($17.99 one-time)
# on Randy's existing Stripe account — the same account FixMyMerch
# uses. Set FIXMYCOVER_STRIPE_LINK in the host's environment (or paste
# the link here) once the product exists; see GO-LIVE.md.
STRIPE_LINK = os.environ.get("FIXMYCOVER_STRIPE_LINK", "").strip()

PRICE_TEXT = "$17.99"
FREE_CHECK_LIMIT = 10          # the first 10 authors get a free check
MAX_BODY_BYTES = 64 * 1024     # a claim form is tiny; cap it hard

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

TRIM_SIZES = [
    "5 x 8 in", "5.25 x 8 in", "5.5 x 8.5 in", "6 x 9 in",
    "6.14 x 9.21 in", "7 x 10 in", "8 x 10 in", "8.25 x 11 in",
    "8.5 x 11 in", "Not sure yet",
]
PAPER_TYPES = [
    "Not sure", "White (black & white interior)",
    "Cream (black & white interior)", "Standard color",
    "Premium color",
]

# ---------------------------------------------------------------- pages
CSS = """
:root{--ink:#1c2430;--muted:#5b6a7a;--brand:#16265c;--brand-dark:#0e193f;
--accent:#c8102e;--accent-dark:#a30d26;--bg:#f6f6f8;--card:#ffffff;
--line:#dcdce2;--warn:#b45309}
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,'Segoe UI',
Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--ink)}
header{background:#fff;border-bottom:3px solid var(--brand);
padding:26px 20px 20px;text-align:center}
.wrap{max-width:880px;margin:0 auto;padding:0 20px}
.logo-img{max-width:460px;width:100%;height:auto}
.tagline{margin-top:8px;color:var(--brand);font-size:19px;font-weight:700}
main .wrap{padding-top:26px;padding-bottom:40px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:22px 24px;margin-bottom:20px}
h1{font-size:26px;margin:0 0 10px}h2{font-size:20px;margin:0 0 10px}
p{line-height:1.55}.muted{color:var(--muted)}
.services{display:flex;gap:14px;flex-wrap:wrap;margin:14px 0 4px}
.service{flex:1;min-width:230px;background:#f2f4fa;border:1px solid var(--line);
border-radius:10px;padding:14px 16px}
.service b{color:var(--brand)}
.checks{list-style:none;padding:0;margin:10px 0 0}
.checks li{margin:0 0 12px;padding-left:28px;position:relative;line-height:1.5}
.checks li:before{content:"\\2713";position:absolute;left:0;top:0;
color:var(--accent-dark);font-weight:800}
label{display:block;font-weight:600;margin:14px 0 6px}
input[type=email],input[type=text],input[type=number],select{width:100%;
padding:10px 12px;font-size:15px;border:1px solid #b9bed6;border-radius:8px;
background:#fff}
button.go{margin-top:20px;background:var(--accent);color:#fff;border:0;
padding:13px 26px;font-size:16px;font-weight:700;border-radius:9px;cursor:pointer}
button.go:hover{background:var(--accent-dark)}
.price{font-size:30px;font-weight:800}
.err{background:#fdf0ec;border:1px solid #f0c4b4;color:#8a2b12;
border-radius:10px;padding:14px 16px;margin-bottom:18px}
footer{color:var(--muted);font-size:16px;line-height:1.6;padding:0 20px 30px;
text-align:center}
a.btn{display:inline-block;background:var(--brand);color:#fff;text-decoration:
none;padding:11px 20px;border-radius:9px;font-weight:700}
a.btn.buy{background:var(--accent);font-size:17px;padding:14px 30px}
a.btn.buy:hover{background:var(--accent-dark)}
.free{display:inline-block;background:var(--accent);color:#fff;font-weight:800;
border-radius:8px;padding:3px 12px;font-size:14px;letter-spacing:.4px;
vertical-align:middle;margin-left:8px}
.small{font-size:15px}
"""

PAGE_HEAD = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — FixMyCover</title>
<link rel="icon" type="image/png" href="/logo.png">
<style>{css}</style></head><body>
<header><div class="wrap"><img class="logo-img" src="/logo.png"
alt="FixMyCover">
<div class="tagline">Skip the headache. Your cover, fixed right the first time.</div>
</div></header><main><div class="wrap">
"""

PAGE_FOOT = """</div></main>
<footer><div class="wrap">FixMyCover &middot; fixmycover.com &middot;
Skip the headache. Your cover, fixed right the first time.<br>
Time saved is money made.</div></footer>
</body></html>"""


def _page(title: str, body: str) -> bytes:
    return (PAGE_HEAD.format(title=title, css=CSS) + body
            + PAGE_FOOT).encode("utf-8")


def free_checks_left() -> int:
    """Free checks remaining = the launch limit minus claims on file.
    A claim that cannot be read does not silently eat a free slot."""
    try:
        n = sum(1 for ln in CLAIMS_FILE.read_text(encoding="utf-8").splitlines()
                if ln.strip())
    except FileNotFoundError:
        n = 0
    return max(0, FREE_CHECK_LIMIT - n)


def price_card() -> str:
    if STRIPE_LINK:
        buy = (f'<p><a class="btn buy" href="{html.escape(STRIPE_LINK)}" '
               f'target="_blank" rel="noopener">Get my book fixed — '
               f'{PRICE_TEXT}</a></p>'
               '<p class="muted small">Secure checkout by Stripe.</p>')
    else:
        buy = ('<p><a class="btn buy" href="/check">Start with the free '
               'cover check</a></p>'
               '<p class="muted small">Paid checkout opens at launch — '
               'the first 10 authors get their cover check free.</p>')
    return f"""
<div class="card">
<h2>The price, in plain words</h2>
<p class="price">{PRICE_TEXT} per book. One time. Not monthly.</p>
<p>One payment covers that book's cover check and fix, its interior
check, and every format of that book — Kindle, paperback, and
hardcover. If Amazon bounces a cover we built, we fix it again free,
as many times as it takes, until KDP accepts it. There are no other
charges and nothing renews.</p>
{buy}
</div>
"""


def landing_page() -> bytes:
    left = free_checks_left()
    if left > 0:
        free_offer = f"""
<div class="card">
<h2>Launch offer: the first 10 authors get a FREE cover check
<span class="free">FREE</span></h2>
<p>To open the doors, the first 10 authors who claim a cover check get
it free — we measure your cover against KDP's template and tell you
straight what's right and what's wrong with it. No card, no catch.
<b>{left} of the 10 free checks are still open.</b></p>
<p><a class="btn" href="/check">Claim my free cover check</a></p>
</div>
"""
    else:
        free_offer = """
<div class="card">
<h2>Launch offer: all 10 free cover checks are claimed</h2>
<p>The 10 free launch checks are gone — but the full service is open
below, at the same flat price it will always be.</p>
</div>
"""
    body = f"""
<div class="card">
<h1>The hardest part of self-publishing is the cover format. We fix it.</h1>
<p>Amazon KDP's cover template — spine width, bleed, safe zones,
barcode area — bounces more good books than bad writing ever did.
FixMyCover checks your cover and your interior, fixes what KDP would
bounce, and hands back a file measured to pass the first time.</p>
<div class="services">
<div class="service"><b>1. Cover check &amp; fix</b><br>First we check
your artwork is sharp enough to print. If it is, we size your cover to
KDP's exact template — spine, bleed, safe zones, barcode area — for
Kindle, paperback, and hardcover.</div>
<div class="service"><b>2. Interior check</b><br>Font and letter size,
embedded fonts, margins, gutter, page numbers. The small stuff that gets whole
books bounced.</div>
<div class="service"><b>3. Format matching</b><br>All your formats
wearing the same cover, with your name on every front — Kindle,
paperback, and hardcover, matched.</div>
</div>
</div>

<div class="card">
<h2>The guarantee, in plain words</h2>
<ul class="checks">
<li><b>Clarity is checked first — before any fix.</b> If your artwork
is too blurry to ever print clean, we tell you before any fix starts.
No charge, no false hope. We never promise a fix your artwork can't
deliver.</li>
<li><b>Measured right the first time.</b> If your artwork can print,
we size it to KDP's exact template. Our goal is simple: it passes on
your first upload.</li>
<li><b>If KDP bounces it anyway, we fix it again free.</b> Unlimited
re-fixes for that book, as many times as it takes, until KDP accepts
it. No extra charge, ever.</li>
</ul>
</div>

<div class="card">
<h2>Why this exists — the founder's own hardcover</h2>
<p>My name is Randy Payne. I wrote <i>Know Your Job, Do Your Job</i>.
When I published it, the cover formatting nearly broke me — my
hardcover came out <b>two weeks late, with the wrong picture</b>, and I
got so frustrated fighting Amazon's template that I <b>took my own
name off the front cover</b> just to get it done.</p>
<p>I built the thing I needed back then. It's called FixMyCover. The
format-matching service exists because of that hardcover: every format
of your book should wear the same cover, with your name on every
front. Like mine should have been.</p>
</div>

<div class="card">
<h2>Already published it anyway? We can still fix it.</h2>
<p>Plenty of authors hit the same wall I did — and did the same thing
I did. They got frustrated, said "heck with it," and published anyway:
wrong picture, name missing off the front, no page numbers, an
interior they know isn't right. If that's your book, it is <b>not</b> stuck that way.</p>
<p>KDP lets you replace the cover and the interior on a book that's
already published. Your book <b>stays on sale</b> with the old files
while Amazon reviews the new ones, and you do <b>not</b> need a new
ISBN. Send us the cover you wish you'd published with — or just tell
us what's wrong with the one that's up — and we rebuild it to KDP's
exact template for your format and page count. Interiors too: if you
published with margins, fonts, or missing page numbers you know are off, we check and fix
those as well.</p>
<p>Same price as everything else here: $17.99 per book, one time.
Same promise: if KDP bounces a file we built, we fix it again free
until it's accepted. It's exactly what we're doing with my own
hardcover.</p>
<p><b>And the whole time we are fixing it, your book stays live and
on sale.</b> Nothing comes down, nothing pauses — the fix happens
first, and your book only changes when the new files are approved.</p>
</div>
""" + free_offer + price_card()
    return _page("KDP Cover & Interior Fixing for Self-Publishers", body)


def check_page(error: str = "") -> bytes:
    err = (f'<div class="err"><b>That didn\'t go through:</b> '
           f'{html.escape(error)}</div>') if error else ""
    left = free_checks_left()
    if left <= 0:
        body = """
<div class="card">
<h1>All 10 free cover checks are claimed</h1>
<p>The launch offer is full. The full FixMyCover service — cover
check and fix, interior check, and format matching — is $17.99 per
book, one time. See the home page for exactly what that covers.</p>
<p><a class="btn" href="/">Back to the home page</a></p>
</div>
"""
        return _page("Free Cover Check", body)
    trim_opts = "".join(
        f'<option value="{html.escape(t)}">{html.escape(t)}</option>'
        for t in TRIM_SIZES)
    paper_opts = "".join(
        f'<option value="{html.escape(p)}">{html.escape(p)}</option>'
        for p in PAPER_TYPES)
    body = f"""
<div class="card">
<h1>Claim your free cover check <span class="free">FREE</span></h1>
<p>The first 10 authors get a free cover check: we measure your cover
against KDP's exact template and tell you straight what's right and
what's wrong with it — sharp enough to print, spine, bleed, safe
zones, barcode area. <b>{left} of the 10 free checks are still
open.</b></p>
<p>No card, no catch. Fill this in and we'll email you back with
where to send your cover files.</p>
{err}
<form method="post" action="/check">
<label for="name">Your name</label>
<input type="text" id="name" name="name" required maxlength="120"
placeholder="Your name">
<label for="email">Your email</label>
<input type="email" id="email" name="email" required
placeholder="you@example.com">
<p class="muted small">We use your email to send you your check
results and answer you back. No spam. If you ever want off the list,
just reply and say so, and we will remove you.</p>
<label for="book_title">Book title</label>
<input type="text" id="book_title" name="book_title" required
maxlength="200" placeholder="The title on your cover">
<label for="trim_size">Trim size</label>
<select id="trim_size" name="trim_size">{trim_opts}</select>
<label for="page_count">Page count <span class="muted">(if you know it — it sets the spine width)</span></label>
<input type="number" id="page_count" name="page_count" min="1"
max="2000" placeholder="e.g. 200">
<label for="paper_type">Paper type <span class="muted">(if you know it)</span></label>
<select id="paper_type" name="paper_type">{paper_opts}</select>
<button class="go" type="submit">Claim my free cover check</button>
</form>
</div>
"""
    return _page("Claim Your Free Cover Check", body)


def thanks_page(name: str, email: str) -> bytes:
    first = html.escape(name.split()[0]) if name.split() else "there"
    body = f"""
<div class="card">
<h1>You're in, {first}.</h1>
<p>Your free cover check is claimed. We'll email you at
<b>{html.escape(email)}</b> with where to send your cover files —
watch for a message from FixMyCover.</p>
<p>Once your files arrive, we check clarity first. If your artwork
can print clean, we measure everything against KDP's template and
tell you straight what's right and what's wrong. If it can't print
clean, we tell you that instead — before any fix, and at no charge.</p>
<p><a class="btn" href="/">Back to the home page</a></p>
</div>
"""
    return _page("Free Cover Check Claimed", body)


# ------------------------------------------------------- claims store
_CLAIMS_LOCK = threading.Lock()


def _now_stamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def save_claim(claim: dict) -> None:
    """Append the claim as one JSON line to the claims file. This is
    the on-disk record; the owner email (below) is the backup that
    survives a free host's disk reset."""
    CLAIMS_DIR.mkdir(parents=True, exist_ok=True)
    with _CLAIMS_LOCK:
        with CLAIMS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(claim) + "\n")


def read_claims() -> list:
    try:
        lines = CLAIMS_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def claims_text() -> str:
    """All claims as plain text, one per line:
    'email | name | book title | trim | pages | paper | timestamp'."""
    rows = read_claims()
    return "".join(
        f"{c.get('email','')} | {c.get('name','')} | "
        f"{c.get('book_title','')} | {c.get('trim_size','')} | "
        f"{c.get('page_count','')} | {c.get('paper_type','')} | "
        f"{c.get('when','')}\n" for c in rows)


# ------------------------------------------------- owner notification
# Same arrangement as FixMyMerch: configured only through environment
# variables; the send runs on a background thread after the claim is
# saved and can never break or visibly delay it.
#   NOTIFY_TO    where notifications go (default triple7hooker@gmail.com)
#   SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASS
#                the mailbox the notification is sent from. Port 465
#                uses SMTP over SSL; any other port (587) uses STARTTLS.
#   SMTP_FROM    From address (default: SMTP_USER)
# If any SMTP variable is missing, no email is attempted.

def _smtp_config():
    host = os.environ.get("SMTP_HOST", "").strip()
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "")
    if not host or not user or not password:
        return None
    try:
        port = int(os.environ.get("SMTP_PORT", "465"))
    except ValueError:
        port = 465
    return {"host": host, "port": port, "user": user, "password": password,
            "from": os.environ.get("SMTP_FROM", "").strip() or user,
            "to": os.environ.get("NOTIFY_TO", "").strip()
                  or "triple7hooker@gmail.com"}


def _send_owner_notification(claim: dict):
    cfg = _smtp_config()
    if cfg is None:
        return
    msg = EmailMessage()
    msg["From"] = cfg["from"]
    msg["To"] = cfg["to"]
    msg["Subject"] = (f"FixMyCover: free cover check claimed by "
                      f"{claim['name']}")
    msg.set_content("\n".join([
        "An author just claimed a free cover check on FixMyCover.",
        "",
        f"Name: {claim['name']}",
        f"Email: {claim['email']}",
        f"Book title: {claim['book_title']}",
        f"Trim size: {claim['trim_size']}",
        f"Page count: {claim['page_count'] or '(not given)'}",
        f"Paper type: {claim['paper_type']}",
        f"Free checks left after this claim: {free_checks_left()} of "
        f"{FREE_CHECK_LIMIT}",
        f"Date/time: {claim['when']}",
        "",
        "Reply to the author at their email above with where to send",
        "their cover files.",
        ""]))
    if cfg["port"] == 465:
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=20) as srv:
            srv.login(cfg["user"], cfg["password"])
            srv.send_message(msg)
    else:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=20) as srv:
            srv.starttls()
            srv.login(cfg["user"], cfg["password"])
            srv.send_message(msg)


def notify_owner_of_claim(claim: dict):
    """Fire the owner notification on a background daemon thread.
    Any failure is logged to stderr and otherwise invisible."""
    def _run():
        try:
            _send_owner_notification(claim)
        except Exception as e:  # notification must never break a claim
            sys.stderr.write(f"FixMyCover notify: owner email failed: {e}\n")
    threading.Thread(target=_run, daemon=True).start()


# -------------------------------------------------------------- handler
class Handler(BaseHTTPRequestHandler):
    server_version = "FixMyCover/1.0"

    def log_message(self, fmt, *args):  # keep the console readable
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body: bytes, ctype="text/html; charset=utf-8",
              extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            self._send(200, landing_page())
            return
        if path in ("/check", "/check/"):
            self._send(200, check_page())
            return
        if path in ("/logo.png", "/favicon.ico") and LOGO_FILE.exists():
            self._send(200, LOGO_FILE.read_bytes(), "image/png",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/claims", "/claims/"):
            # Owner-only record of free-check claims. Without the
            # CLAIMS_KEY env var set — or with the wrong key — this
            # path simply does not exist (falls through to the 404).
            key_env = os.environ.get("CLAIMS_KEY", "")
            key_given = parse_qs(parsed.query).get("key", [""])[0]
            if key_env and secrets.compare_digest(key_given, key_env):
                self._send(200, claims_text().encode("utf-8"),
                           "text/plain; charset=utf-8")
                return
        self._send(404, _page("Not found",
                              '<div class="card"><h1>Not found</h1>'
                              '<p>That page is not here. '
                              '<a href="/">Back to the home page</a>.'
                              '</p></div>'))

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path not in ("/check", "/check/"):
            self._send(404, b"not found", "text/plain")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send(400, check_page(
                "the form came through empty or too large. "
                "Please try again."))
            return
        raw = self.rfile.read(length).decode("utf-8", "replace")
        fields = {k: v[0].strip() for k, v in parse_qs(raw).items()}

        name = fields.get("name", "")[:120]
        email = fields.get("email", "")[:200]
        book_title = fields.get("book_title", "")[:200]
        trim_size = fields.get("trim_size", "")
        paper_type = fields.get("paper_type", "")
        page_raw = fields.get("page_count", "")

        if not name:
            self._send(400, check_page("please enter your name."))
            return
        if not EMAIL_RE.match(email):
            self._send(400, check_page(
                "please enter a valid email address."))
            return
        if not book_title:
            self._send(400, check_page(
                "please enter your book title."))
            return
        if trim_size not in TRIM_SIZES:
            trim_size = "Not sure yet"
        if paper_type not in PAPER_TYPES:
            paper_type = "Not sure"
        page_count = ""
        if page_raw:
            try:
                n = int(page_raw)
                if 1 <= n <= 2000:
                    page_count = str(n)
            except ValueError:
                page_count = ""
        if free_checks_left() <= 0:
            self._send(400, check_page(
                "all 10 free cover checks have just been claimed. "
                "The full service is $17.99 per book — see the home "
                "page."))
            return

        claim = {"name": name, "email": email, "book_title": book_title,
                 "trim_size": trim_size, "page_count": page_count,
                 "paper_type": paper_type, "when": _now_stamp(),
                 "kind": "free-cover-check"}
        try:
            save_claim(claim)
        except OSError as e:
            sys.stderr.write(f"FixMyCover claims: save failed: {e}\n")
            self._send(500, check_page(
                "something went wrong saving your claim. Please try "
                "again in a minute."))
            return
        notify_owner_of_claim(claim)
        self._send(200, thanks_page(name, email))


def main():
    ap = argparse.ArgumentParser(description="FixMyCover website")
    ap.add_argument("--host", default=None,
                    help="default: $HOST, or 0.0.0.0 when $PORT is set, "
                         "else 127.0.0.1")
    ap.add_argument("--port", type=int, default=None,
                    help="default: $PORT, else 8766")
    args = ap.parse_args()
    host = args.host or os.environ.get("HOST") or (
        "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    port = args.port or int(os.environ.get("PORT", "8766"))
    CLAIMS_DIR.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"FixMyCover on http://{host}:{port}  "
          f"(free checks left: {free_checks_left()}, "
          f"stripe link: {'set' if STRIPE_LINK else 'not set'})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
