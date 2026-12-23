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
  * The Works page (/the-works) sells AOBE Publishing's $499 complete
    publishing package — a separate service with its own black-and-gold
    page, linked from one card on the home page. Its pay button uses
    the WORKS_STRIPE_LINK constant below.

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
import hashlib
import html
import json
import os
import re
import secrets
import smtplib
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

# ---------------------------------------------------------------- config
BASE_DIR = Path(__file__).resolve().parent
LOGO_FILE = BASE_DIR / "assets" / "logo.png"
AOBE_EMBLEM_FILE = BASE_DIR / "assets" / "aobe-emblem.png"
AOBE_INC_LOGO_FILE = BASE_DIR / "assets" / "aobe-inc-logo.png"
BADGE_IMG_FILE = BASE_DIR / "assets" / "published-badge.webp"
HOODIE_IMG_FILE = BASE_DIR / "assets" / "badge-hoodie.webp"
STORE_AD_HOODIE_FILE = BASE_DIR / "assets" / "store-ad-hoodie.jpg"
STORE_AD_BADGE_FILE = BASE_DIR / "assets" / "store-ad-badge.jpg"
STORE_AD_MUG_FILE = BASE_DIR / "assets" / "store-ad-mug.jpg"
MOONSHINER_IMG_FILE = BASE_DIR / "assets" / "moonshiner.webp"
MOONSHINER_AUDIO_FILE = BASE_DIR / "assets" / "moonshiner-welcome.mp3"
PUBLISHING_LOGO_FILE = BASE_DIR / "assets" / "aobe-publishing-logo.webp"
WORKS_POSTER_FILE = BASE_DIR / "assets" / "the-works-hillbilly-poster.png"
CLAIMS_DIR = BASE_DIR / "claims"
CLAIMS_FILE = CLAIMS_DIR / "claims.jsonl"
REVIEWS_DIR = BASE_DIR / "reviews"
REVIEWS_FILE = REVIEWS_DIR / "reviews.jsonl"

# The Stripe payment link for the FixMyCover product ($17.99 one-time)
# on Randy's existing Stripe account — the same account FixMyMerch
# uses. Set FIXMYCOVER_STRIPE_LINK in the host's environment (or paste
# the link here) once the product exists; see GO-LIVE.md.
STRIPE_LINK = os.environ.get("FIXMYCOVER_STRIPE_LINK", "").strip()

# The Stripe payment link for The Works by AOBE Publishing ($499
# one-time publishing package, sold on /the-works). Swap the
# placeholder for the real link when it exists — one line.
WORKS_STRIPE_LINK = "https://buy.stripe.com/bJe9AT3vM2d450CdJA0gw06"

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
.sponsor{margin-top:18px}
.sponsor-chip{display:inline-block;background:#14100a;
border:2px solid #c9a227;border-radius:10px;padding:12px 22px 10px}
.sponsor-chip img{display:block;max-width:170px;width:100%;height:auto;
margin:0 auto}
.sponsor-line{color:#e8c766;font-size:12px;font-weight:700;
letter-spacing:2px;margin-top:7px;text-align:center}
a.btn{display:inline-block;background:var(--brand);color:#fff;text-decoration:
none;padding:11px 20px;border-radius:9px;font-weight:700}
a.btn.buy{background:var(--accent);font-size:17px;padding:14px 30px}
a.btn.buy:hover{background:var(--accent-dark)}
.free{display:inline-block;background:var(--accent);color:#fff;font-weight:800;
border-radius:8px;padding:3px 12px;font-size:14px;letter-spacing:.4px;
vertical-align:middle;margin-left:8px}
.small{font-size:15px}
textarea{width:100%;padding:10px 12px;font-size:15px;border:1px solid #b9bed6;
border-radius:8px;background:#fff;font-family:inherit}
.review{border-top:1px solid var(--line);padding:14px 0 4px}
.review:first-of-type{border-top:0}
.stars{color:var(--warn);font-size:17px;letter-spacing:2px}
.case{background:#f2f4fa;border:1px solid var(--line);border-radius:10px;
padding:14px 16px;margin:0 0 12px}
.case b{color:var(--brand)}
.adminbox{background:#fff8ec;border:1px solid #ecd9ac;border-radius:10px;
padding:14px 16px;margin:0 0 14px}
button.mini{margin-top:8px;margin-right:8px;background:var(--brand);color:#fff;
border:0;padding:8px 14px;font-size:14px;font-weight:700;border-radius:8px;
cursor:pointer}
button.mini.danger{background:var(--accent)}
button.mini.danger:hover{background:var(--accent-dark)}

/* AOBE Alert billboard (ported from AOBE Stats, Dec 17, 2026):
   the owner's headline banner -- bright gold, electric-blue
   headline type, on every page while a message is set (or while
   an alert/test has taken the board over). Cycle paced by the
   script rendered with the banner: flash burst, the message runs
   only if wider than the bar, then a long still hold. */
.billboard{background:linear-gradient(180deg,#ffe066 0%,#ffc933 55%,#f5a300 100%);
color:#0070f0;font-weight:900;
font-size:clamp(20px,4.6vw,32px);line-height:1.22;
letter-spacing:.01em;overflow:hidden;
border-bottom:3px solid #b97e00;
display:flex;align-items:stretch;padding:0}
.billboard .bb-logo{background:#000;object-fit:contain;
align-self:stretch;flex:0 1 auto;
width:clamp(72px,19vw,190px);min-width:56px}
.billboard .bb-mid{flex:1 1 auto;min-width:0;overflow:hidden;
text-align:center;padding:14px 10px}
.billboard .bb-in{display:inline-block;white-space:nowrap;
will-change:transform}
.billboard.bb-run .bb-in{
transform:translateX(calc(-1 * var(--bbshift,0px)));
transition:transform var(--bbdur,6s) linear}
.billboard.bb-flash{animation:bbflash 2.9s linear 1}
.billboard .bb-lead{background:#b00020;color:#ffffff;
border-radius:6px;padding:1px 10px;margin-right:4px;
white-space:nowrap}
.billboard .bb-details{color:#0057c2;white-space:nowrap}
.billboard.bb-amber,.billboard.bb-weather,.billboard.bb-test{
border-bottom:4px solid #b00020}
.billboard.bb-amber.bb-flash,.billboard.bb-weather.bb-flash,
.billboard.bb-test.bb-flash{animation-duration:2.2s}
@keyframes bbflash{
0%{opacity:1}12%{opacity:.1}24%{opacity:1}
36%{opacity:.1}48%{opacity:1}60%{opacity:.1}
72%{opacity:1}84%{opacity:.1}96%,100%{opacity:1}}
@media (prefers-reduced-motion:reduce){
.billboard,.billboard .bb-in{animation:none;transition:none}}

/* Narrow screens (Dec 17, 2026 fix): at phone widths the caps
   and the headline type step down together, so a short owner
   message fits the fenced middle whole and sits still. With
   the desktop sizes the greeting overflowed the middle at
   ~540px and ~380px, so its first letters were clipped at the
   fence (reading as slid under the left cap) whenever it ran.
   Down here the caps also stop flex-shrinking (flex:0 0 auto),
   so the middle's width is exactly what the pacing script
   measures. Long alert headlines still run, fenced as ever. */
@media (max-width:640px){
.billboard{font-size:19px}
.billboard .bb-logo{flex:0 0 auto;width:clamp(48px,13vw,80px);
min-width:44px}
.billboard .bb-mid{padding:14px 8px}}
@media (max-width:440px){
.billboard{font-size:15.5px}
.billboard .bb-logo{flex:0 0 auto;width:44px;min-width:40px}
.billboard .bb-mid{padding:12px 7px}}
/* Reduced motion: a message too wide for the middle wraps
   inside the fence instead of clipping at it. */
@media (prefers-reduced-motion:reduce){
.billboard .bb-in{white-space:normal}}
"""

PAGE_HEAD = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta property="og:image" content="https://aobepublishing.com/aobe-publishing-logo.webp">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="https://aobepublishing.com/aobe-publishing-logo.webp">
<title>{title} — FixMyCover</title>
<link rel="icon" type="image/png" href="/logo.png">
<style>{css}</style><!-- Google tag (gtag.js) -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-F1NNMTEV93"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){{dataLayer.push(arguments);}}
  gtag('js', new Date());
  gtag('config', 'G-F1NNMTEV93');
</script>
<script>(function(){{try{{var i=new Image();i.src='https://aobestats.com/beacon?d='+location.hostname+'&p='+encodeURIComponent(location.pathname)+'&t='+Date.now();}}catch(e){{}}}})();</script>
</head><body>
<header><div class="wrap"><img class="logo-img" src="/logo.png"
alt="FixMyCover">
<div class="tagline">Skip the headache. Your cover, fixed right the first time.</div>
</div></header><main><div class="wrap">
"""

# Sponsor credit (owner direction, Dec 15, 2026): every page footer on
# both sites this app serves carries the parent-company line with the
# gold AOBE logo. The logo is gold on transparent, so it sits on a dark
# chip — the same black-and-gold handling as the Works header — never
# bare on the light footer, where it would look like a broken box.
SPONSOR_CREDIT = """<div class="sponsor"><div class="sponsor-chip">
<img src="/aobe-inc-logo.png" alt="AOBE Inc.">
<div class="sponsor-line">Sponsored by AOBE Inc.</div></div></div>"""

PAGE_FOOT = """</div></main>
<footer><div class="wrap">FixMyCover &middot; fixmycover.com &middot;
Skip the headache. Your cover, fixed right the first time.<br>
Time saved is money made.
""" + SPONSOR_CREDIT + """</div></footer>
</body></html>"""


def _page(title: str, body: str) -> bytes:
    head = PAGE_HEAD.format(title=title, css=CSS)
    head = head.replace("<body>", "<body>\n" + billboard_html(), 1)
    return (head + body + PAGE_FOOT).encode("utf-8")


# The Works page (/the-works) is a separate service — AOBE Publishing —
# so it gets its own black-and-gold dress instead of the FixMyCover
# header: black band, the AOBE emblem, gold accents. The base CSS is
# reused; WORKS_CSS only overrides what makes the page distinct.
WORKS_CSS = """
.works-head{background:#000;border-bottom:4px solid #c9a227;
padding:30px 20px 24px;text-align:center}
.works-emblem{max-width:420px;width:100%;height:auto}
.works-name{color:#e8c766;font-size:15px;font-weight:800;
letter-spacing:4px;margin-top:10px}
.works-of{color:#cfc4a5;font-size:14px;margin-top:6px}
.works-of a{color:#e8c766}
.works .checks li:before{color:#8a6d1a}
.works .price{color:#8a6d1a}
.goldcard{border:2px solid #c9a227}
.steps{margin:10px 0 0;padding-left:24px}
.steps li{margin:0 0 12px;line-height:1.55}
.works a.btn.buy{background:#14100a;border:2px solid #c9a227;
color:#e8c766}
.works a.btn.buy:hover{background:#c9a227;color:#000}
"""


def _works_page(title: str, body: str) -> bytes:
    head = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta property="og:image" content="https://aobepublishing.com/aobe-publishing-logo.webp">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="https://aobepublishing.com/aobe-publishing-logo.webp">
<title>{title}</title>
<link rel="icon" type="image/png" href="/logo.png">
<style>{css}{works_css}</style><!-- Google tag (gtag.js) -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-F1NNMTEV93"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){{dataLayer.push(arguments);}}
  gtag('js', new Date());
  gtag('config', 'G-F1NNMTEV93');
</script>
</head><body class="works">
<header class="works-head"><div class="wrap">
<img class="works-emblem" src="/aobe-emblem.png" alt="AOBE Publishing">
<div class="works-name">AOBE PUBLISHING</div>
<div class="works-of">A publishing service of
<a href="/">FixMyCover</a> &middot;
<a href="/">Back to the home page</a></div>
</div></header><main><div class="wrap">
""".format(title=title, css=CSS, works_css=WORKS_CSS)
    foot = """</div></main>
<footer><div class="wrap">AOBE Publishing &middot; A publishing
service of FixMyCover &middot; fixmycover.com<br>
Questions? Email <a href="mailto:thestandardgloryshop@gmail.com">
thestandardgloryshop@gmail.com</a>
""" + SPONSOR_CREDIT + """</div></footer>
<script>(function(){try{var i=new Image();i.src='https://aobestats.com/beacon?d='+location.hostname+'&p='+encodeURIComponent(location.pathname)+'&t='+Date.now();}catch(e){}})();</script>
</body></html>"""
    head = head.replace('<header class="works-head">',
                        billboard_html() + '<header class="works-head">', 1)
    return (head + body + foot).encode("utf-8")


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
        buy = (f'<p><b>Before you pay, read "How it works" near the '
               f'top of this page</b> — every step, in order, '
               f'including what happens right after you pay.</p>'
               f'<p><a class="btn buy" href="{html.escape(STRIPE_LINK)}" '
               f'target="_blank" rel="noopener">Get my book fixed — '
               f'{PRICE_TEXT}</a></p>'
               '<p class="muted small">Secure checkout by Stripe. The '
               'moment you pay, your order is in — we email you where '
               'to send your artwork. That is step 3 of "How it '
               'works," above.</p>')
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


def audio_card() -> str:
    link = os.environ.get("FIXMYCOVER_AUDIO_STRIPE_LINK", "").strip()
    if link:
        buy = (f'<p><a class="btn buy" href="{html.escape(link)}" '
               f'target="_blank" rel="noopener">Get my audiobook — '
               f'$299</a></p>'
               '<p class="muted small">Secure checkout by Stripe. '
               'After you pay, we email you the next step — picking '
               'your voice from real samples and sending us your '
               'finished book file.</p>')
    else:
        buy = ('<p><a class="btn buy" href="/check">Tell us you want '
               'the audiobook</a></p>'
               '<p class="muted small">Claim a free cover check and '
               'mention the audiobook — we will email you the order '
               'link.</p>')
    return f"""
<div class="card">
<h2>NEW — Add an audiobook: $299 flat</h2>
<p>We turn your finished book into a full audiobook. You pick the
voice from real samples — deep, warm, bright, your call. We narrate
every chapter, listen through the whole book to catch mistakes, fix
what we hear, and build the opening credits, closing credits, and the
free listening sample every store requires. Then <b>we hand you the
finished audiobook</b> — every file in the exact format the stores ask
for, plus a plain-words sheet showing where to upload it and which
box to tick. You can put it on sale anywhere that accepts AI-narrated
audiobooks: <b>Spotify, Google Play Books, Kobo</b>, and the
distributors that carry them, like Author's Republic.</p>
<p><b>One thing straight, before you pay:</b> Audible does not accept
AI-narrated audiobooks made outside Amazon — not from us, and not
from you. Over there it is human narrators, or Amazon's own AI voices
if they invite you. So the audiobook we make cannot go on Audible,
and we will not pretend it can. Everywhere else, it can — and it is
labeled honestly as AI-narrated, in plain words, so your listeners
know exactly what they are getting.</p>
<p class="price">$299 per book. One time. Not monthly.</p>
<p>A human narrator charges $1,500 and up for the same book. Ours is
$299, flat — the whole book, start to finish, on sale in the stores
above.</p>
{buy}
</div>
"""


def how_it_works_card() -> str:
    return """
<div class="card">
<h2>How it works — exactly what happens, in order</h2>
<ol class="checks">
<li><b>You pay $17.99</b> — one time, for one book — using the button
in the price section below. (Or claim a free cover check while any
are left — no card at all.)</li>
<li><b>You fill out a short form</b> — your book's title, its formats,
trim size, and page count. About two minutes.</li>
<li><b>We email you back</b> and tell you exactly where to send your
cover artwork. Nothing is uploaded to this website, and there is no
account to create.</li>
<li><b>First thing, we check your artwork is sharp enough to
print.</b> If it is not — and it cannot be fixed — we tell you
straight, and if you paid, <b>we refund your $17.99 in full</b>. We
never keep money for a fix we cannot do.</li>
<li><b>If it can print, we build your corrected cover</b> to KDP's
exact template and email the print-ready file back to you, with
plain instructions for uploading it.</li>
<li><b>If Amazon ever bounces a file we built,</b> we fix it again
free — as many times as it takes, until KDP accepts it.</li>
</ol>
<p>That's the whole thing. No subscription, nothing else to buy,
and you hear from a person — not a portal.</p>
</div>
"""


def works_page() -> bytes:
    audio_link = os.environ.get("FIXMYCOVER_AUDIO_STRIPE_LINK",
                                "").strip()
    if audio_link:
        audio_buy = (
            f'<p><a class="btn buy" href="{html.escape(audio_link)}" '
            f'target="_blank" rel="noopener">Add the audiobook — '
            f'$299</a></p>'
            '<p class="muted small">Secure checkout by Stripe. After '
            'you pay, we email you the next step — picking your voice '
            'from real samples and sending us your finished book '
            'file.</p>')
    else:
        audio_buy = (
            '<p><a class="btn buy" '
            'href="mailto:thestandardgloryshop@gmail.com">Email us to '
            'add the audiobook — $299</a></p>')
    body = f"""
<div style="text-align:center;margin:4px 0 10px"><img src="/aobe-publishing-logo.webp" alt="AOBE Publishing" style="width:min(680px,96%);height:auto"></div>
<div class="card" style="background:#fff6d8;border:2px solid #e8b93c">
<div style="display:flex;flex-wrap:wrap;gap:18px;align-items:center">
<img src="/moonshiner-bible.webp" alt="The AOBE Publishing moonshiner"
style="width:230px;max-width:60vw;border-radius:14px">
<div style="flex:1;min-width:240px">
<div style="background:#ffffff;border:2px solid #d9c27a;
border-radius:14px;padding:12px 14px;font-size:19px">
&ldquo;Well, hey there, neighbor! Thanks for stoppin' by AOBE
Publishing. You wrote the book — now let's get it published proper.
Print, ebook, or audio, we do it all right here. Come on in, let us
help!&rdquo;
</div>
<p style="margin:10px 0 4px"><b>Hear him say it:</b></p>
<audio controls src="/moonshiner-welcome.mp3"
style="width:100%;max-width:340px"></audio>
</div>
</div>
<h1 style="margin-top:14px">AOBE Publishing</h1>
<p style="font-size:21px;font-weight:700">Your book, published
right — print, ebook, and audiobook, all under one roof.</p>
</div>

<div style="text-align:center;margin:10px 0 4px">
<img src="/the-works-hillbilly-poster.png" alt="The Works — You wrote the book. Now get it published. $499 one time." style="width:100%;max-width:720px;height:auto;display:block;margin:0 auto;border-radius:12px">
</div>

<div style="text-align:center;margin:6px 0 2px">
<img src="/published-badge.webp" alt="Get That Book Published —
AOBE Publishing"
style="width:min(560px,94%);height:auto;border-radius:14px">
</div>
<div style="background:#16283f;border:3px solid #ffc933;border-radius:16px;padding:20px 16px;text-align:center;margin:10px 0 14px">
<p style="color:#ffc933;font-weight:900;letter-spacing:.22em;font-size:13px;margin:0 0 4px">THE AOBE STORE</p>
<p style="color:#ffffff;font-weight:900;font-size:34px;margin:0 0 14px;letter-spacing:.02em">GEAR UP.</p>
<div style="text-align:center;margin-bottom:14px">
<a href="https://the-standard-athletics.printify.me/product/36158538" target="_blank" rel="noopener"><img src="/badge-hoodie.webp" alt="AOBE Publishing badge on a light blue hoodie" style="width:min(420px,88%);height:auto;border-radius:10px"></a>
</div>
<p style="color:#ffffff;font-size:16px;margin:0 0 14px">Hoodies, tees, cups, hats and more — over 1,000 designs, printed when you order.</p>
<p style="margin:0"><a href="https://the-standard-athletics.printify.me" target="_blank" rel="noopener" style="background:#ffc933;color:#16283f;font-weight:900;font-size:19px;padding:12px 30px;border-radius:10px;text-decoration:none;display:inline-block;letter-spacing:.03em">SHOP THE STORE</a></p>
</div>

<div style="background:#16283f;border:3px solid #ffc933;border-radius:16px;padding:20px 16px;text-align:center;margin:10px 0 14px">
<p style="color:#ffc933;font-weight:900;letter-spacing:.22em;font-size:13px;margin:0 0 4px">FREE FOR AUTHORS</p>
<p style="color:#ffffff;font-weight:900;font-size:34px;margin:0 0 14px;letter-spacing:.02em">CALLING ALL AUTHORS.</p>
<p style="color:#ffffff;font-size:16px;margin:0 0 14px">Our free Facebook group for writers — authors helping authors. Ask questions, share your wins, and see what's working for other authors. No spam, no scams, and no competing publishers fishing in the room.</p>
<p style="margin:0"><a href="https://www.facebook.com/groups/1734410638246826" target="_blank" rel="noopener" style="background:#ffc933;color:#16283f;font-weight:900;font-size:19px;padding:12px 30px;border-radius:10px;text-decoration:none;display:inline-block;letter-spacing:.03em">JOIN THE GROUP</a></p>
</div>

<div class="card goldcard">
<h2>The Works — Complete Publishing Package</h2>
<p style="font-size:21px;font-weight:700">You write the book. We do
everything else.</p>
<p>Your book on sale everywhere books are sold. You collect the
royalties. <b>$499, once. No tiers. No upsells. No fine print.</b></p>
<p>Short on cash? At checkout you can split the $499 into smaller
payments over time with Affirm or Klarna.</p>
</div>

<div class="card">
<h2>What's included</h2>
<ul class="checks">
<li><b>Cover formatting</b> — your cover built or fixed to exact
print spec</li>
<li><b>Interior formatting</b> — your manuscript set as a clean,
print-ready book</li>
<li><b>Ebook edition</b> — formatted and included</li>
<li><b>The barcode on the back of the book</b> — included for your
paperback, hardcover, and ebook</li>
<li><b>Print-on-demand setup everywhere</b> — Amazon, Barnes &amp;
Noble, Walmart, and bookstores and libraries through the Ingram
network</li>
<li><b>Your proof copies to approve before anything goes live</b> —
nothing publishes without your yes</li>
</ul>
</div>

<div class="card">
<h2>The plain promises</h2>
<p><b>100% of your royalties go to you.</b> Ingram pays the publisher
monthly; we pass every cent your book earned straight to you with a
statement showing every sale. We keep $0 of your royalties. Our money
is the $499 — once.</p>
<p><b>Author copies at print price + shipping.</b> We add nothing. A
typical book costs about $4.37 a copy to print, and your copies reach
you in about a week — not the 3+ weeks Amazon makes authors wait.</p>
<p><b>The barcodes are ours, and here is what that means:</b> the
barcodes come from AOBE Publishing's own set, so AOBE Publishing is
listed
as the publisher of record on your book — the same arrangement as any
traditional publisher. Your book, your words, and your copyright stay
100% yours.</p>
<p><b>We cannot promise sales.</b> No honest publisher can. We put
your book everywhere it can be sold, done right. Selling is real work
that no package can guarantee.</p>
<p><b>If your files cannot be made print-ready</b> — for example,
cover art too blurry to print — we tell you before we start, and we
do not keep money for work we did not do.</p>
</div>

<div class="card">
<h2>How royalties work</h2>
<p>Say your paperback sells for $12.99. The store keeps its wholesale
share and the printer takes the print cost. What is left is your
royalty: about $3.18 a copy at a 40% store discount, about $1.24 at
55%. The discount is a dial we set WITH you before anything goes live
— lower discount means more per copy; the standard 55% is what gets
bookstores willing to stock it. We show you this math up front, in
writing.</p>
</div>

<div class="card">
<h2>What happens after you pay</h2>
<ol class="steps">
<li><b>You pay $499</b> — once. There are no other charges from us.
Ever.</li>
<li><b>Within one business day, we email you</b> at the address you
use at checkout: exactly where to send your manuscript and cover
files, and the short list of what we need from you (your title, the
author name as it should appear, and how you want your royalties paid
to you).</li>
<li><b>We do the work:</b> cover, interior, and ebook formatting,
your barcode assigned, and your book set up on the Ingram network.</li>
<li><b>You approve the proof files.</b> Nothing goes live without
your yes.</li>
<li><b>Your book goes on sale everywhere.</b> Order your own copies
any time at print price + shipping.</li>
<li><b>Every month your book earns,</b> you get your royalty
statement and 100% of what it earned.</li>
</ol>
</div>

<div class="card">
<h2>We don't leave you on your own</h2>
<p>When your book is done, we don't wave goodbye.</p>
<p>Your book goes on sale everywhere books are sold. We give you
the links to every place your book is sold, so you can put them in
your ads and your posts and send people straight to your book.</p>
<p>And if you need help, you message us and ask. We'll give you
information on where you can market your book and how to get it in
front of readers.</p>
<p><b>All of it is in The Works. If you're getting The Works, you
get the works.</b></p>
</div>

<div class="card goldcard">
<h2>Start The Works</h2>
<p class="price">$499. One time. Not monthly.</p>
<p><a class="btn buy" href="{html.escape(WORKS_STRIPE_LINK)}"
target="_blank" rel="noopener">Start The Works — $499</a></p>
<p><b>Can't pay $499 all at once? You don't have to.</b> At
checkout, Affirm and Klarna let you split it into smaller payments
over time — and we get started on your book right away.</p>
<p class="muted small">Secure checkout by Stripe. Everything above —
what's included, the plain promises, and exactly what happens after
you pay — is the whole deal, in writing, before you pay a cent.</p>
</div>

<div class="card">
<h2>Your book in Spanish — $499 flat</h2>
<p>Have a book in English? We put it into Spanish and publish the
Spanish edition the same way as the English one:</p>
<ul class="checks">
<li><b>We do the translation here</b> — in-house, by our own
team</li>
<li><b>Its own barcode</b> from AOBE Publishing's set, in print and
ebook</li>
<li><b>Orderable everywhere</b> the English edition is</li>
<li><b>You approve the Spanish text</b> before anything is printed
or posted — nothing goes out without your yes</li>
<li><b>The same royalty deal</b> — 100% of what is yours stays
yours</li>
</ul>
<p>It is a second full publishing job at the same flat price. No
bundle math, no fine print.</p>
<p><a class="btn buy"
href="mailto:thestandardgloryshop@gmail.com">Email us to start your
Spanish book — $499</a></p>
<p class="muted small">We reply within one business day with exactly
what happens next and your checkout link — before you pay a
cent.</p>
</div>

<div class="card">
<h2>Add an audiobook — $299 flat</h2>
<p>For your English book or your Spanish book — the add-on price is
the same $299 for either one.</p>
<p>We make the finished audio files. You pick the voice from real
samples. We narrate every chapter, listen through the whole book to
catch mistakes, fix what we hear, and build the opening credits,
closing credits, and the free listening sample every store
requires.</p>
<p>You can sell the finished files almost everywhere audiobooks are
sold. One honest exception: <b>Audible</b> only takes audio made
inside Amazon's own system, so Audible is the one store these files
cannot go to.</p>
{audio_buy}
</div>

<div class="card">
<h2>Got a book that's audio only?</h2>
<p>If your book exists as audio and was never printed, we can turn
it into a print book. The typing-out of your audio is <b>included in
The Works price</b> — no extra charge. You read and approve the
written words before anything is printed. Nothing prints without
your yes.</p>
</div>

<div class="card">
<h2>Questions?</h2>
<p>Email
<a href="mailto:thestandardgloryshop@gmail.com">
thestandardgloryshop@gmail.com</a> — a person answers, not a
portal.</p>
<p>Just need a cover fixed? That is our sister service:
<a href="https://fixmycover.com/">FixMyCover</a> — $17.99 a
book.</p>
</div>
"""
    return _works_page("AOBE Publishing — Print, Ebook, and "
                       "Audiobook Publishing", body)


def works_bridge_card() -> str:
    return """
<style>
.works-bridge{background:#000;border:4px solid #d4af37;border-radius:14px;
padding:26px 22px;margin:28px 0;text-align:center;
box-shadow:0 0 0 4px #000,0 0 22px rgba(212,175,55,.55);
animation:wbPulse 1.6s ease-in-out infinite}
@keyframes wbPulse{0%,100%{box-shadow:0 0 0 4px #000,0 0 14px rgba(212,175,55,.45)}
50%{box-shadow:0 0 0 4px #000,0 0 34px rgba(212,175,55,.95)}}
.works-bridge .wb-arrows{color:#f0d16e;font-size:30px;line-height:1;
letter-spacing:14px;animation:wbBounce 1s ease-in-out infinite}
@keyframes wbBounce{0%,100%{transform:translateY(0)}50%{transform:translateY(7px)}}
.works-bridge h2{color:#f0d16e;margin:10px 0 8px;font-size:30px}
.works-bridge p{color:#f5f5f5;font-size:17px}
.works-bridge .wb-btn{display:inline-block;background:#d4af37;color:#000;
font-weight:bold;font-size:21px;padding:14px 26px;border-radius:10px;
text-decoration:none;margin-top:8px}
.works-bridge .wb-btn:hover{background:#f0d16e}
</style>
<div class="works-bridge">
<div class="wb-arrows">&#9660;&#9660;&#9660;</div>
<h2>Publishing a new book?</h2>
<p><b>The Works by AOBE Publishing</b> — everything done for you,
$499 flat, 100% of royalties to you. Cover, interior, ebook, ISBNs,
and print-on-demand setup everywhere books are sold.</p>
<p><a class="wb-btn" href="/the-works">&#9654;&#9654; SEE THE WORKS &#9664;&#9664;</a></p>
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

{how_it_works_card()}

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
""" + audio_card() + free_offer + results_card() + price_card() \
        + works_bridge_card()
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


# ------------------------------------------------------ reviews store
# Public reviews: anyone can submit praise or a complaint. A review
# does NOT appear on the site until the owner approves it on the
# owner page (/reviews-admin, same key as /claims). The owner can
# approve, edit, or delete any review there. Stored as JSON lines,
# same arrangement as claims.

def read_reviews() -> list:
    try:
        lines = REVIEWS_FILE.read_text(encoding="utf-8").splitlines()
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


def write_reviews(rows: list) -> None:
    REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    with _CLAIMS_LOCK:
        with REVIEWS_FILE.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")


def save_review(review: dict) -> None:
    rows = read_reviews()
    rows.append(review)
    write_reviews(rows)


def _stars(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        n = 5
    n = max(1, min(5, n))
    return "★" * n + "☆" * (5 - n)


def results_card() -> str:
    approved = [r for r in read_reviews()
                if r.get("status") == "approved"]
    if approved:
        items = ""
        for r in approved:
            book = (f' — <i>{html.escape(r.get("book", ""))}</i>'
                    if r.get("book") else "")
            items += (f'<div class="review"><span class="stars">'
                      f'{_stars(r.get("rating", 5))}</span><br>'
                      f'{html.escape(r.get("text", ""))}<br>'
                      f'<span class="muted small">— '
                      f'{html.escape(r.get("name", ""))}{book}</span>'
                      f'</div>')
        reviews_html = f"""
<h2 style="margin-top:22px">What authors say</h2>
{items}
"""
    else:
        reviews_html = """
<p class="muted">No reviews posted yet — the first two jobs were the
owner's own books, above. If we fixed yours, your words belong here,
good or bad.</p>
"""
    return f"""
<div class="card">
<h2>Proof it works — our first two jobs</h2>
<p>FixMyCover's first two jobs were the owner's own family's books.
No hired testimonials — the results, in plain words:</p>
<div class="case"><b><i>Jesus Never Fails</i> by Pamela A. Payne</b>
(134 pages, 6×9). The paperback cover passed Amazon's print check
<b>the first time it was uploaded</b>. The hardcover passed on the
first fix. All three formats — Kindle, paperback, hardcover — are
live on Amazon now.</div>
<div class="case"><b><i>Know Your Job, Do Your Job</i> by Randy
Payne</b> (208 pages, 6×9). The hardcover now wears the <b>same cover
as the paperback</b>, with the author's name back on the front where
it belongs. The interior was rebuilt with <b>page numbers you can
actually read</b> — big, clear, on every page — after the original
printing shipped with numbers so small and broken up that whole
sections had none.</div>
{reviews_html}
<p><a class="btn" href="/review">Leave a review — praise or vent</a></p>
<p class="muted small">Reviews are read by the owner before they
appear here. Praise and complaints both get posted — that's the
deal. Spam and abuse don't.</p>
</div>
"""


def review_page(error: str = "") -> bytes:
    err = (f'<div class="err"><b>That didn\'t go through:</b> '
           f'{html.escape(error)}</div>') if error else ""
    star_opts = "".join(
        f'<option value="{n}"{" selected" if n == 5 else ""}>'
        f'{"★" * n}{"☆" * (5 - n)}</option>' for n in (5, 4, 3, 2, 1))
    body = f"""
<div class="card">
<h1>Leave a review</h1>
<p>Did FixMyCover fix your book? Say so. Did we get something wrong?
Say that too — plain words help the next author, and they help us.
Your review is read by the owner before it appears on the site.</p>
{err}
<form method="post" action="/review">
<label for="rname">Your name</label>
<input type="text" id="rname" name="name" required maxlength="120"
placeholder="Your name">
<label for="rbook">Your book title <span class="muted">(if you want it shown)</span></label>
<input type="text" id="rbook" name="book" maxlength="200"
placeholder="Book title">
<label for="rrating">Your rating</label>
<select id="rrating" name="rating">{star_opts}</select>
<label for="rtext">Your review</label>
<textarea id="rtext" name="text" required maxlength="2000" rows="6"
placeholder="What happened with your book — good or bad, in plain words."></textarea>
<button class="go" type="submit">Send my review</button>
</form>
</div>
"""
    return _page("Leave a Review", body)


def review_thanks_page(name: str) -> bytes:
    first = html.escape(name.split()[0]) if name.split() else "there"
    body = f"""
<div class="card">
<h1>Thank you, {first}.</h1>
<p>Your review is in. The owner reads every review before it appears
on the site — praise and complaints both get posted. Watch the home
page; yours will be there once it's read.</p>
<p><a class="btn" href="/">Back to the home page</a></p>
</div>
"""
    return _page("Review Received", body)


def reviews_admin_page(key: str) -> bytes:
    rows = read_reviews()
    if not rows:
        listing = "<p>No reviews yet.</p>"
    else:
        parts = []
        for r in reversed(rows):
            rid = html.escape(str(r.get("id", "")))
            status = r.get("status", "pending")
            toggle = "unapprove" if status == "approved" else "approve"
            toggle_label = ("Take off the site" if status == "approved"
                            else "Approve — put it on the site")
            star_opts = "".join(
                f'<option value="{n}"'
                f'{" selected" if str(r.get("rating", 5)) == str(n) else ""}>'
                f'{n} stars</option>' for n in (5, 4, 3, 2, 1))
            parts.append(f"""
<div class="adminbox">
<b>{html.escape(r.get('name', ''))}</b>
{' — <i>' + html.escape(r.get('book', '')) + '</i>' if r.get('book') else ''}
· {_stars(r.get('rating', 5))} · <b>{html.escape(status.upper())}</b>
· <span class="muted small">{html.escape(r.get('when', ''))}</span><br>
{html.escape(r.get('text', ''))}
<form method="post" action="/reviews-admin?key={html.escape(key)}">
<input type="hidden" name="id" value="{rid}">
<input type="hidden" name="action" value="{toggle}">
<button class="mini" type="submit">{toggle_label}</button>
</form>
<form method="post" action="/reviews-admin?key={html.escape(key)}">
<input type="hidden" name="id" value="{rid}">
<input type="hidden" name="action" value="edit">
<label>Name</label>
<input type="text" name="name" value="{html.escape(r.get('name', ''), quote=True)}" maxlength="120">
<label>Book title</label>
<input type="text" name="book" value="{html.escape(r.get('book', ''), quote=True)}" maxlength="200">
<label>Rating</label>
<select name="rating">{star_opts}</select>
<label>Review text</label>
<textarea name="text" rows="4" maxlength="2000">{html.escape(r.get('text', ''))}</textarea>
<button class="mini" type="submit">Save edits</button>
</form>
<form method="post" action="/reviews-admin?key={html.escape(key)}"
onsubmit="return confirm('Delete this review for good?')">
<input type="hidden" name="id" value="{rid}">
<input type="hidden" name="action" value="delete">
<button class="mini danger" type="submit">Delete</button>
</form>
</div>
""")
        listing = "".join(parts)
    body = f"""
<div class="card">
<h1>Reviews — owner page</h1>
<p>Every review ever sent, newest first. Approve puts it on the
site; edits save in place; delete removes it for good.</p>
{listing}
</div>
"""
    return _page("Reviews — Owner", body)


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


# ------------------------------------------------------------- billboard
# AOBE Alert billboard (ported from AOBE Stats, Dec 17, 2026).
#
# One headline in front of every visitor on BOTH domains this app
# serves (fixmycover.com and aobepublishing.com) -- the owner's
# message, set from /admin/billboard behind the admin key, with
# Randy's AOBE Alert logo bookending the beginning and the END of
# the banner at full height, fenced message in the middle, and the
# same flash / run / sit-still attention cycle as Stats (no speed
# reading: flash burst, the message runs only if wider than the
# bar, then a long hold -- 10s base plus ~1s per 2-3 words).
#
# On top of the owner's message sits the community alert layer,
# identical to Stats: qualifying Colorado alerts OVERRIDE the
# owner's message (test mode, then AMBER, then severe weather),
# with the official headline VERBATIM and a Details link to the
# official record; when the alert ends, the owner's message comes
# back on its own. Verify-or-show-nothing: an alert is displayed
# only after its official record has been fetched and validated.
# * Weather: National Weather Service,
#   https://api.weather.gov/alerts/active?area=CO -- status
#   Actual, severity Severe or Extreme, event ending in Warning.
# * AMBER: FEMA IPAWS EAS Atom feed, SAME event code CAE +
#   Colorado FIPS 08, then the linked CAP message validated
#   (status Actual, CAE code, 008-prefixed SAME geocode).
# Polling runs on its own daemon thread (~every 60 seconds, first
# poll ~30s after boot); page requests NEVER touch these feeds.
# Fail-proofing mirrors Stats: one retry per fetch, legs isolated
# (a failed leg keeps its last verified alert), a persisted
# snapshot re-adopted after a restart while fresh, a stale-poller
# warning on the admin page, and any billboard failure degrades
# to no banner -- never a broken page.
#
# This app is standard-library only, so the durable store is a
# JSON file next to this file (billboard/settings.json) -- the
# same on-disk pattern as claims and reviews. If the store has
# never been written, the owner's message defaults to the seeded
# Christmas message below; clearing the board stores an empty
# message, which is different from never-set and stays blank.

BILLBOARD_DIR = BASE_DIR / "billboard"
BILLBOARD_SETTINGS_FILE = BILLBOARD_DIR / "settings.json"
BILLBOARD_LOGO_FILE = BASE_DIR / "assets" / "aobe-alert-logo.webp"
_BILLBOARD_DEFAULT_MESSAGE = "Merry Christmas and God Bless"
_BILLBOARD_KEY = "billboard_message"
_BILLBOARD_TTL = 20.0
_billboard_cache = {"value": "", "at": 0.0}
_billboard_logo_cache = {"ok": False, "at": 0.0}
_BB_ADMIN_DIGEST = hashlib.sha256(b"Payne777").hexdigest()

try:
    DENVER = ZoneInfo("America/Denver")
except Exception:  # pragma: no cover -- zoneinfo data missing
    DENVER = timezone.utc


def _bb_admin_ok(key) -> bool:
    return bool(key) and secrets.compare_digest(
        hashlib.sha256(key.encode()).hexdigest(), _BB_ADMIN_DIGEST)


def _bb_store_read() -> dict:
    try:
        data = json.loads(
            BILLBOARD_SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_BB_STORE_LOCK = threading.Lock()


def _bb_setting_get(key, default=""):
    data = _bb_store_read()
    value = data.get(key, default)
    return value if isinstance(value, str) else default


def _bb_setting_set(key, value):
    with _BB_STORE_LOCK:
        data = _bb_store_read()
        data[key] = value
        try:
            BILLBOARD_DIR.mkdir(parents=True, exist_ok=True)
            tmp = BILLBOARD_SETTINGS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(BILLBOARD_SETTINGS_FILE)
        except OSError as e:
            sys.stderr.write(
                f"FixMyCover billboard: store write failed: {e}\n")


def _billboard_logo_ok():
    now = time.time()
    if now - _billboard_logo_cache["at"] < _BILLBOARD_TTL:
        return _billboard_logo_cache["ok"]
    try:
        ok = BILLBOARD_LOGO_FILE.is_file()
    except Exception:
        ok = False
    _billboard_logo_cache.update(ok=ok, at=now)
    return ok


def _billboard_get(force=False):
    now = time.time()
    if not force and now - _billboard_cache["at"] < _BILLBOARD_TTL:
        return _billboard_cache["value"]
    stored = _bb_setting_get(_BILLBOARD_KEY, None)
    value = _BILLBOARD_DEFAULT_MESSAGE if stored is None else stored
    _billboard_cache.update(value=value, at=now)
    return value


def _billboard_set(message):
    message = (message or "").strip()[:300]
    _bb_setting_set(_BILLBOARD_KEY, message)
    _billboard_cache.update(value=message, at=time.time())


# ------------------------------------------------------------ alert tone
# The owner's tone switch (Randy, Dec 17, 2026; ported from AOBE
# Stats the same day). ONE tone that we create, and in the same
# /admin/billboard panel where the owner types the message and
# clicks save, ONE more switch -- tone ON or tone OFF. No sound
# choices, no other options. His three rulings:
# * DEFAULT IS OFF. A fresh sign is silent on real alerts until
#   the owner turns the tone on.
# * THE TEST ALWAYS SOUNDS. The public self-test plays the tone
#   even with the switch off (browser permitting), so the test
#   proves the sound. Real alerts follow the switch.
# * THE TONE SOUNDS LIKE AN ALERT -- harsh, buzzy, urgent -- but
#   it is our own generated tone, never the restricted EAS
#   broadcast signal.
#
# The tone is generated in the banner script below (Web Audio
# oscillators -- no audio file): 660 Hz alternating with 880 Hz
# every ~0.2s for about 2 seconds at takeover, then it stops --
# never for the life of the alert. Each note is a sawtooth plus a
# slightly detuned second sawtooth: that roughness is the buzz,
# as close in character to the real alert buzz as our own notes
# can get. The switch controls ONLY the sound: the emergency
# takeover itself has no switch and is untouched. Covered by
# claim 13 of the provisional filing.

_BILLBOARD_TONE_KEY = "billboard_tone"
_billboard_tone_cache = {"on": False, "at": 0.0}


def _billboard_tone_on(force=False):
    """The owner's tone switch. Default is OFF: the tone is on
    only when the store holds an explicit "on" -- no settings row
    means off. Reads ride the same short cache as the message so
    page loads never wait on the store."""
    now = time.time()
    if not force and now - _billboard_tone_cache["at"] < _BILLBOARD_TTL:
        return _billboard_tone_cache["on"]
    on = _bb_setting_get(_BILLBOARD_TONE_KEY) == "on"
    _billboard_tone_cache.update(on=on, at=now)
    return on


def _billboard_tone_set(on):
    _bb_setting_set(_BILLBOARD_TONE_KEY, "on" if on else "off")
    _billboard_tone_cache.update(on=bool(on), at=time.time())


_ALERT_POLL_S = 60.0
_ALERT_FIRST_POLL_S = 30.0
_ALERT_RETRY_PAUSE_S = 2.0
_ALERT_STALE_S = 900.0
_ALERT_UA = "AOBEAlert/1.0 (aobepublishing.com billboard alerts)"
_NWS_ALERTS_URL = "https://api.weather.gov/alerts/active?area=CO"
_IPAWS_FEED_URL = ("https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE"
                   "/rest/feed")
_ALERT_TEST_TEXT = (
    "THIS IS A TEST \u2014 This is a test of the AOBE Alert "
    "community alert billboard. If this were a real emergency, "
    "official information would appear here. This is only a test.")
_ALERT_TEST_SECONDS = 20 * 60
_TEST_UNTIL_KEY = "billboard_test_until"
_TEST_LOG_KEY = "billboard_test_log"
_ALERT_LAST_OK_KEY = "billboard_alert_last_ok"
_ALERT_LAST_POLL_KEY = "billboard_alert_last_poll"
_ALERT_SNAPSHOT_KEY = "billboard_alert_snapshot"
_ALERT_SNAPSHOT_MAX_AGE_S = 2 * _ALERT_POLL_S

_alert_lock = threading.Lock()
_alert_state = {"amber": None, "weather": None, "amber_count": 0,
                "weather_count": 0, "last_poll": 0.0, "last_ok": 0.0,
                "last_errors": ""}
_alert_last_gate = time.time() - (_ALERT_POLL_S
                                  - _ALERT_FIRST_POLL_S)
_alert_poll_lock = threading.Lock()
_alert_polling = False
_alert_rehydrated = False
_ALERT_BOOTED_AT = time.time()
_test_cache = {"until": 0.0, "at": 0.0}


def _alert_fetch(url, timeout=12):
    req = urllib.request.Request(
        url, headers={"User-Agent": _ALERT_UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _alert_fetch_retry(url, fetch):
    """Fetch with one immediate retry -- a single transient blip
    must not fail a whole leg for a full 5-minute cadence."""
    try:
        return fetch(url)
    except Exception:
        if _ALERT_RETRY_PAUSE_S:
            time.sleep(_ALERT_RETRY_PAUSE_S)
        return fetch(url)


def _alert_parse_ts(value):
    """ISO-8601 string -> epoch seconds, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _alert_expired(alert, now):
    exp = (alert or {}).get("expires")
    return bool(exp and exp <= now)


def _alerts_from_nws(payload):
    """Qualifying Colorado warnings from an api.weather.gov
    /alerts/active payload, best first (Extreme before Severe,
    then most recently sent). Headlines pass through verbatim."""
    out = []
    for feat in (payload or {}).get("features") or []:
        p = feat.get("properties") or {}
        if (p.get("status") or "").lower() != "actual":
            continue
        if p.get("severity") not in ("Severe", "Extreme"):
            continue
        event = p.get("event") or ""
        if not event.endswith("Warning"):
            continue
        headline = p.get("headline") or ""
        if not headline:
            continue
        out.append({
            "headline": headline,
            "url": p.get("@id") or feat.get("id") or "",
            "expires": _alert_parse_ts(p.get("expires")
                                       or p.get("ends")),
            "event": event,
            "severity": p.get("severity"),
            "sent": _alert_parse_ts(p.get("sent")) or 0.0})
    out.sort(key=lambda a: (0 if a["severity"] == "Extreme" else 1,
                            -a["sent"]))
    return out


_ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}


def _ipaws_entries(xml_text):
    """Entries of the IPAWS EAS Atom feed: event code, state FIPS
    list, and the link to the full CAP message."""
    root = ET.fromstring(xml_text)
    entries = []
    for e in root.findall("a:entry", _ATOM_NS):
        link_el = e.find("a:link", _ATOM_NS)
        states = [c.get("term") for c in e.findall("a:category",
                                                   _ATOM_NS)
                  if c.get("label") == "statefips"]
        entries.append({
            "event": (e.findtext("a:title", default="",
                                 namespaces=_ATOM_NS) or "").strip(),
            "link": link_el.get("href") if link_el is not None else "",
            "states": states})
    return entries


def _cap_text(root, name):
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == name:
            return (el.text or "").strip()
    return ""


def _alert_from_cap(xml_text):
    """One CAP message -> an AMBER alert dict, or None when the
    message is not a live child-abduction alert (wrong status,
    a cancel, no CAE event code, no Colorado geocode, or no
    headline to show verbatim)."""
    root = ET.fromstring(xml_text)
    if _cap_text(root, "status") != "Actual":
        return None
    if _cap_text(root, "msgType") not in ("Alert", "Update"):
        return None
    info = None
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == "info":
            info = el
            break
    if info is None:
        return None

    def info_text(name):
        for el in info.iter():
            if el.tag.rsplit("}", 1)[-1] == name:
                return (el.text or "").strip()
        return ""

    codes, geos = [], []
    for el in info.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "eventCode":
            vn = vv = ""
            for child in el:
                ctag = child.tag.rsplit("}", 1)[-1]
                if ctag == "valueName":
                    vn = (child.text or "").strip()
                elif ctag == "value":
                    vv = (child.text or "").strip()
            if vn == "SAME":
                codes.append(vv)
        elif tag == "geocode":
            vn = vv = ""
            for child in el:
                ctag = child.tag.rsplit("}", 1)[-1]
                if ctag == "valueName":
                    vn = (child.text or "").strip()
                elif ctag == "value":
                    vv = (child.text or "").strip()
            if vn == "SAME":
                geos.append(vv)
    if "CAE" not in codes:
        return None
    if not any(g.startswith("008") for g in geos):
        return None
    headline = info_text("headline")
    if not headline:
        return None
    return {"headline": headline,
            "url": "",
            "expires": _alert_parse_ts(info_text("expires")),
            "event": info_text("event") or "Child Abduction Emergency",
            "severity": info_text("severity") or "",
            "sent": _alert_parse_ts(_cap_text(root, "sent")) or 0.0,
            "identifier": _cap_text(root, "identifier")}


def _alert_last_ok_persisted():
    try:
        return float(_bb_setting_get(_ALERT_LAST_OK_KEY) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _alert_last_poll_persisted():
    try:
        return float(_bb_setting_get(_ALERT_LAST_POLL_KEY) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _alert_poller_stale(now=None):
    """(stale, minutes) -- is the alert watch itself down? Stale
    when no poll has completed in _ALERT_STALE_S, measured from
    the later of the last completed poll (memory or the durable
    record) and this process's boot."""
    now = now or time.time()
    with _alert_lock:
        last = _alert_state.get("last_poll") or 0.0
    last = max(last, _alert_last_poll_persisted())
    ref = max(last, _ALERT_BOOTED_AT)
    return (now - ref) > _ALERT_STALE_S, int((now - ref) // 60)


def _alert_maybe_rehydrate():
    """Adopt the last persisted alert snapshot, once per process,
    before the first post-boot poll lands -- and only while it is
    fresh (<= _ALERT_SNAPSHOT_MAX_AGE_S old)."""
    global _alert_rehydrated
    if _alert_rehydrated:
        return
    _alert_rehydrated = True
    try:
        with _alert_lock:
            if _alert_state.get("last_poll"):
                return
        raw = _bb_setting_get(_ALERT_SNAPSHOT_KEY)
        if not raw:
            return
        snap = json.loads(raw)
        if (time.time() - float(snap.get("at") or 0.0)
                > _ALERT_SNAPSHOT_MAX_AGE_S):
            return
        with _alert_lock:
            if _alert_state.get("last_poll"):
                return
            _alert_state.update(
                amber=snap.get("amber"),
                weather=snap.get("weather"),
                amber_count=snap.get("amber_count") or 0,
                weather_count=snap.get("weather_count") or 0)
    except Exception:
        pass


def _alerts_poll(fetch=None):
    """One poll of both feeds -> refresh the cached alert state.
    The legs are isolated and best-effort: one feed failing never
    blocks the other's alerts, a failed leg keeps its last
    verified state (alert AND count), and every failure is noted
    for the admin page. Every fetch gets one retry. A completed
    poll stamps last_poll in memory AND in the durable store, and
    persists an alert snapshot."""
    fetch = fetch or _alert_fetch
    now = time.time()
    errors = []
    with _alert_lock:
        prior = dict(_alert_state)
    weather = prior.get("weather")
    weather_count = prior.get("weather_count") or 0
    amber = prior.get("amber")
    amber_count = prior.get("amber_count") or 0
    try:
        payload = json.loads(_alert_fetch_retry(_NWS_ALERTS_URL,
                                                fetch))
        live = [a for a in _alerts_from_nws(payload)
                if not _alert_expired(a, now)]
        weather_count = len(live)
        weather = live[0] if live else None
    except Exception as exc:
        errors.append(f"weather: {exc}")
    try:
        entries = _ipaws_entries(
            _alert_fetch_retry(_IPAWS_FEED_URL, fetch))
        cands = [e for e in entries
                 if e["event"] == "CAE" and "08" in e["states"]
                 and e["link"]]
        amber_found = None
        verdicts = 0
        for e in cands[:3]:
            try:
                cap = _alert_from_cap(
                    _alert_fetch_retry(e["link"], fetch))
                verdicts += 1
            except Exception:
                # Unreadable: NO verdict from this entry.
                cap = None
            if cap and not _alert_expired(cap, now):
                cap["url"] = e["link"]
                amber_found = cap
                break
        if amber_found is not None:
            amber, amber_count = amber_found, 1
        elif cands and verdicts < len(cands[:3]):
            # A listed CAP could not be read at all and none
            # verified: never display anything unverified, and
            # never drop a verified alert over a network blip --
            # keep the last verified alert while its CAP link is
            # still listed, and say so via the error line.
            errors.append(
                "amber: a listed CAP could not be fetched; "
                "keeping the last verified alert, retrying "
                "next check")
            if (amber and amber.get("url")
                    in [e["link"] for e in cands]
                    and not _alert_expired(amber, now)):
                amber_count = 1
            else:
                amber, amber_count = None, 0
        else:
            # Every listed CAP gave a verdict -- none is a live
            # Colorado AMBER alert. Authoritative clear.
            amber, amber_count = None, 0
    except Exception as exc:
        errors.append(f"amber: {exc}")
    with _alert_lock:
        _alert_state.update(
            amber=amber, weather=weather, amber_count=amber_count,
            weather_count=weather_count, last_poll=now,
            last_errors="; ".join(errors))
        if not errors:
            _alert_state["last_ok"] = now
    try:
        _bb_setting_set(_ALERT_LAST_POLL_KEY, repr(now))
    except Exception:
        pass
    if not errors:
        try:
            _bb_setting_set(_ALERT_LAST_OK_KEY, repr(now))
        except Exception:
            pass
    try:
        _bb_setting_set(_ALERT_SNAPSHOT_KEY, json.dumps({
            "amber": amber, "weather": weather,
            "amber_count": amber_count,
            "weather_count": weather_count, "at": now}))
    except Exception:
        pass
    return dict(_alert_state)


def _alerts_maybe_poll():
    """Poller step: start a background poll when one is due
    (~every 60 seconds, first one ~30s after boot). Never blocks
    the caller."""
    global _alert_polling, _alert_last_gate
    now = time.time()
    if now - _alert_last_gate < _ALERT_POLL_S:
        return
    _alert_last_gate = now
    with _alert_poll_lock:
        if _alert_polling:
            return
        _alert_polling = True

    def _run():
        global _alert_polling
        try:
            _alerts_poll()
        except Exception:
            pass
        finally:
            with _alert_poll_lock:
                _alert_polling = False

    try:
        threading.Thread(target=_run, daemon=True,
                         name="aobe-alerts").start()
    except Exception:
        # A thread that never started must not wedge the flag.
        with _alert_poll_lock:
            _alert_polling = False


def _alert_poller_loop():
    """Dedicated watch thread (this app has no keeper): tick the
    gated poll step forever. The gate inside _alerts_maybe_poll
    holds the real cadence; this loop only wakes it up."""
    while True:
        try:
            _alerts_maybe_poll()
        except Exception:
            pass
        time.sleep(15)


def _start_alert_poller():
    threading.Thread(target=_alert_poller_loop, daemon=True,
                     name="aobe-alert-poller").start()


def _alert_test_until(force=False):
    now = time.time()
    if not force and now - _test_cache["at"] < 5.0:
        return _test_cache["until"]
    until = 0.0
    try:
        until = float(_bb_setting_get(_TEST_UNTIL_KEY) or 0.0)
    except (TypeError, ValueError):
        until = 0.0
    _test_cache.update(until=until, at=now)
    return until


def _alert_test_active(now=None):
    return _alert_test_until() > (now or time.time())


def _alert_test_start():
    until = time.time() + _ALERT_TEST_SECONDS
    _bb_setting_set(_TEST_UNTIL_KEY, repr(until))
    stamp = datetime.fromtimestamp(until - _ALERT_TEST_SECONDS,
                                   DENVER).strftime(
                                       "%b %d, %Y \u00b7 %I:%M %p %Z")
    _bb_setting_set(_TEST_LOG_KEY, stamp)
    _test_cache.update(until=until, at=time.time())
    print(f"[billboard] ALERT TEST started {stamp} "
          f"(auto-clears in {_ALERT_TEST_SECONDS // 60} min)",
          flush=True)


def _alert_test_stop():
    _bb_setting_set(_TEST_UNTIL_KEY, "0")
    _test_cache.update(until=0.0, at=time.time())
    print("[billboard] ALERT TEST cleared from admin", flush=True)


def _billboard_current(now=None):
    """(text, kind, lead, url) -- what the billboard shows right
    now. Priority: test mode, then AMBER, then weather, then the
    owner's message. Alert headlines are the feed's own words."""
    now = now or time.time()
    _alert_maybe_rehydrate()
    if _alert_test_active(now):
        return (_ALERT_TEST_TEXT, "test", "\u26a0 TEST", "")
    with _alert_lock:
        amber = _alert_state.get("amber")
        weather = _alert_state.get("weather")
    if amber and not _alert_expired(amber, now):
        return (amber["headline"], "amber", "\u26a0 AMBER ALERT",
                amber.get("url") or "")
    if weather and not _alert_expired(weather, now):
        return (weather["headline"], "weather",
                "\u26a0 WEATHER ALERT", weather.get("url") or "")
    return (_billboard_get(), "", "", "")


def _alert_admin_state(now=None):
    """Alert-layer state for /admin/billboard."""
    now = now or time.time()
    _alert_maybe_rehydrate()
    stale, stale_minutes = _alert_poller_stale(now)
    with _alert_lock:
        snap = dict(_alert_state)
    if not snap.get("last_ok"):
        snap["last_ok"] = _alert_last_ok_persisted()

    def label(ts):
        if not ts:
            return "never"
        return datetime.fromtimestamp(ts, DENVER).strftime(
            "%b %d \u00b7 %I:%M %p")

    def brief(alert):
        if not alert:
            return None
        return {"headline": alert["headline"],
                "event": alert.get("event") or "",
                "expires_label": label(alert.get("expires") or 0)}

    test_until = _alert_test_until()
    return {
        "last_poll_label": label(snap.get("last_poll") or 0),
        "last_ok_label": label(snap.get("last_ok") or 0),
        "poller_stale": stale,
        "stale_minutes": stale_minutes,
        "errors": snap.get("last_errors") or "",
        "amber": brief(snap.get("amber")),
        "weather": brief(snap.get("weather")),
        "amber_count": snap.get("amber_count") or 0,
        "weather_count": snap.get("weather_count") or 0,
        "test_active": test_until > now,
        "test_until_label": label(test_until),
        "test_last": _bb_setting_get(_TEST_LOG_KEY) or "never"}


_BILLBOARD_SCRIPT = """<script>
(function(){var b=document.querySelector('.billboard');if(!b)return;
var i=b.querySelector('.bb-in');if(!i)return;
var m=b.querySelector('.bb-mid');
function bbToneShouldPlay(kind,toneOn){return kind==="test"||(!!toneOn&&(kind==="amber"||kind==="weather"));}
var bbCtx=null,bbArmed=false;
function bbArmTone(){try{var AC=window.AudioContext||window.webkitAudioContext;
if(!AC)return;if(!bbCtx){bbCtx=new AC();}
if(bbCtx.state==="suspended"){bbCtx.resume();}
if(bbCtx.state==="running"){bbArmed=true;}}catch(e){}}
if(window.addEventListener){["pointerdown","keydown","touchstart"].forEach(
function(ev){window.addEventListener(ev,bbArmTone,{passive:true});});}
function bbPlayTone(){if(!bbArmed||!bbCtx||bbCtx.state!=="running")return;
try{var t0=bbCtx.currentTime+0.02;var step=0.2;
for(var k=0;k<10;k++){var f=(k%2===0)?660:880;var s=t0+k*step;
[1,1.012].forEach(function(mul,idx){var o=bbCtx.createOscillator();
var g=bbCtx.createGain();o.type="sawtooth";o.frequency.value=f*mul;
g.gain.setValueAtTime(0.0001,s);
g.gain.exponentialRampToValueAtTime(idx===0?0.20:0.10,s+0.015);
g.gain.exponentialRampToValueAtTime(0.0001,s+step-0.02);
o.connect(g);g.connect(bbCtx.destination);
o.start(s);o.stop(s+step);});}}catch(e){}}
if(bbToneShouldPlay(b.getAttribute("data-bb-kind"),
b.getAttribute("data-bb-tone")==="on")){bbPlayTone();}
if(window.matchMedia&&
matchMedia('(prefers-reduced-motion: reduce)').matches)return;
var shift=0,dur=0,hold=12000,timer=null;
function measure(){
b.classList.remove('bb-run');
if(m)m.style.textAlign='center';
var words=(i.textContent||'').trim().split(/\\s+/).filter(Boolean).length;
hold=10000+Math.round(words/2.5)*1000;
var pad=20;
if(m&&window.getComputedStyle){
var cs=window.getComputedStyle(m);
pad=(parseFloat(cs.paddingLeft)||0)+(parseFloat(cs.paddingRight)||0);}
var over=i.offsetWidth-((m?m.clientWidth:b.clientWidth)-pad);
shift=0;dur=0;
if(over>0){shift=over+10;dur=Math.max(4000,Math.round(shift/35)*1000);
(m||b).style.textAlign='left';
b.style.setProperty('--bbshift',shift+'px');
b.style.setProperty('--bbdur',(dur/1000)+'s');}}
function flash(){b.classList.remove('bb-run');void b.offsetWidth;
b.classList.add('bb-flash');timer=setTimeout(run,2900);}
function run(){b.classList.remove('bb-flash');
if(shift>0){void b.offsetWidth;b.classList.add('bb-run');}
timer=setTimeout(flash,dur+hold);}
function restart(){if(timer)clearTimeout(timer);measure();flash();}
restart();
window.addEventListener('load',restart);
var rsz=null;
window.addEventListener('resize',function(){
if(rsz)clearTimeout(rsz);rsz=setTimeout(restart,200);});
})();
</script>"""


def billboard_html() -> str:
    """The billboard banner for the top of every page, or "" when
    nothing is showing. Any failure in the billboard/alert path
    degrades to no banner at all -- the billboard must never take
    a page down with it."""
    try:
        text, kind, lead, url = _billboard_current()
    except Exception:
        return ""
    if not text:
        return ""
    logo = ""
    if _billboard_logo_ok():
        logo = ('<img class="bb-logo" src="/aobe-alert-logo.webp" '
                'alt="AOBE Alert" onerror="this.remove()">')
        logo_end = ('<img class="bb-logo" src="/aobe-alert-logo.webp" '
                    'alt="" aria-hidden="true" onerror="this.remove()">')
    else:
        logo_end = ""
    inner = ""
    if lead:
        inner += f'<span class="bb-lead">{html.escape(lead)}</span> '
    inner += html.escape(text)
    if url:
        inner += (f' <a class="bb-details" href="{html.escape(url, quote=True)}"'
                  ' target="_blank" rel="noopener">Details</a>')
    cls = "billboard" + (f" bb-{kind}" if kind else "")
    tone = "on" if _billboard_tone_on() else "off"
    return (f'<div class="{cls}" data-bb-kind="{html.escape(kind, quote=True)}"'
            f' data-bb-tone="{tone}">{logo}<span class="bb-mid">'
            f'<span class="bb-in">{inner}</span></span>{logo_end}</div>\n'
            + _BILLBOARD_SCRIPT)


def billboard_json() -> bytes:
    """Public, read-only status of the sign: the same state the
    HTML billboard is showing right now, as JSON, so other AOBE
    sites can carry the same sign. Built ONLY from
    _billboard_current() -- the one source of truth the pages
    render from -- so the JSON can never drift from the sign. The
    text is exactly what the sign shows, badge wording included
    (the "Details" link is page furniture, not sign text, and
    stays out). CORS is open: this is public information, printed
    on every page of the site."""
    try:
        text, kind, lead, _url = _billboard_current()
    except Exception:
        text, kind, lead = "", "", ""
    full = f"{lead} {text}" if lead else text
    with _alert_lock:
        last_poll = _alert_state.get("last_poll") or 0.0
    if not last_poll:
        last_poll = _alert_last_poll_persisted()
    updated = (datetime.fromtimestamp(last_poll, timezone.utc)
               .isoformat(timespec="seconds") if last_poll else "")
    return json.dumps({
        "state": kind or "message",
        "text": full,
        # The owner's tone switch: embeds apply the same rule
        # the banner script does -- the public test sounds the
        # tone (browser permitting); a real alert sounds it only
        # when "tone" is true; the owner's message never sounds
        # it.
        "tone": bool(_billboard_tone_on()),
        "updated": updated}).encode("utf-8")


def admin_billboard_page(key: str) -> bytes:
    """Owner page for the billboard: set/clear the message, see
    the alert layer's state, start/stop the alert test. Behind
    the same admin key as Stats' /admin/billboard."""
    state = _alert_admin_state()
    if state.get("poller_stale"):
        # The watch itself is down: kick the poller from here.
        # This only starts the background poll thread -- this
        # page never fetches a feed itself.
        _alerts_maybe_poll()
    current = _billboard_get(force=True)
    eff_text, eff_kind, eff_lead, _eff_url = _billboard_current()
    esc = html.escape
    if current:
        now_showing = (f'<div class="ttl">Now showing</div>'
                       f'<p><b>{esc(current)}</b></p>')
    else:
        now_showing = ('<p><b>The billboard is blank right now</b>'
                       ' \u2014 nothing is showing on the site.</p>')
    stale_html = ""
    if state["poller_stale"]:
        stale_html = (
            '<p style="color:#b00020;font-weight:800;font-size:17px">'
            '&#9888; ALERT POLLER STALE \u2014 no completed check in '
            f'over {state["stale_minutes"]} minutes. A live alert '
            'might not reach the board. The watch re-arms itself '
            'as pages load; if this warning is still here in 15 '
            'minutes, the server needs a look.</p>')
    if state["amber"]:
        amber_html = (f'AMBER: <b>{esc(state["amber"]["headline"])}</b>'
                      f' (until {esc(state["amber"]["expires_label"])})'
                      '<br>')
    else:
        amber_html = "AMBER: none active<br>"
    if state["weather"]:
        weather_html = (
            f'Weather: <b>{esc(state["weather"]["headline"])}</b>'
            f' ({state["weather_count"]} qualifying warning(s), '
            f'until {esc(state["weather"]["expires_label"])})<br>')
    else:
        weather_html = "Weather: no qualifying warning<br>"
    errors_html = (f'Last check had trouble: {esc(state["errors"])}<br>'
                   if state["errors"] else "")
    effective_html = ""
    if eff_text and eff_kind:
        effective_html = (f'On the board right now: <b>{esc(eff_lead)}</b>'
                          f' \u2014 {esc(eff_text)}')
    form_action = f'/admin/billboard?key={esc(key, quote=True)}'
    if _billboard_tone_on(force=True):
        tone_html = (
            '<form method="post" action="' + form_action + '">'
            '<p><b>Alert tone:</b> ON \u2014 when an alert takes the '
            'billboard over, the sign sounds its alert tone (where '
            'a visitor\u2019s browser allows sound). The monthly '
            'test sounds the tone either way, so the sound itself '
            'stays proven.</p>'
            '<p><button class="mini" type="submit" name="action" '
            'value="tone_off">Turn alert tone OFF</button></p>'
            '</form>')
    else:
        tone_html = (
            '<form method="post" action="' + form_action + '">'
            '<p><b>Alert tone:</b> OFF \u2014 alerts take the '
            'billboard over in silence. The monthly test sounds '
            'the tone either way, so the sound itself stays '
            'proven.</p>'
            '<p><button class="mini" type="submit" name="action" '
            'value="tone_on">Turn alert tone ON</button></p>'
            '</form>')
    test_html = ""
    if state["test_active"]:
        test_html = ('<p><b>A test is running now</b> \u2014 it clears '
                     f'itself at {esc(state["test_until_label"])}, or '
                     'stop it early:</p>')
    form_action = f'/admin/billboard?key={esc(key, quote=True)}'
    body = f"""
<div class="card"><h1>Billboard \u2014 the headline on every page</h1>
<p>Whatever you type here shows at the top of <b>every page</b> on
both sites \u2014 big, gold, headline-style \u2014 until you clear it.
It flashes a few times to catch the eye, then stays up long enough
to read at an easy pace \u2014 no speed reading \u2014 on a loop.</p>
{now_showing}
<form method="post" action="{form_action}">
<p><textarea name="message" rows="3" maxlength="300"
style="width:100%;font-size:17px;padding:10px;box-sizing:border-box">{esc(current)}</textarea></p>
<p><button class="mini" type="submit" name="action" value="set">Set billboard</button>
<button class="mini danger" type="submit" name="action" value="clear">Clear billboard</button></p>
</form>
{tone_html}
<p class="muted">Changes go live right away and stay up through
restarts and redeploys until you clear them.</p></div>
<div class="card"><h2>Community alert layer \u2014 AMBER + weather</h2>
<p>When a real alert is active for Colorado, it <b>takes the
billboard over</b> \u2014 AMBER alerts first, then severe weather
warnings \u2014 with the official headline word for word. When the
alert ends, your message above comes back on its own. Weather comes
from the National Weather Service; AMBER alerts come from FEMA
IPAWS (the EAS feed). Both are checked about every minute.</p>
{stale_html}
<p>Last check: <b>{esc(state['last_poll_label'])}</b>
(last full success: {esc(state['last_ok_label'])})<br>
{amber_html}{weather_html}{errors_html}{effective_html}</p>
<h2>Alert test</h2>
<p>The test puts the board into alert mode with a clearly marked
TEST message for 20 minutes, then clears itself. Run it about once
a month so the board is proven, not just promised. Last test run:
<b>{esc(state['test_last'])}</b>.</p>
{test_html}
<form method="post" action="{form_action}">
<p><button class="mini" type="submit" name="action" value="test_start">Start alert test</button>
<button class="mini danger" type="submit" name="action" value="test_stop">Stop test</button></p>
</form></div>
"""
    return _page("Billboard admin", body)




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
        # Forgiving paths (Dec 14, 2026): a link typed or pasted into a
        # Facebook comment picks up capitals (autocapitalize) or a
        # trailing period from the sentence around it, and the exact
        # routes below sent those visitors to the "Not found" page --
        # Randy hit it from his own hillbilly ad comment. Lowercase the
        # path and drop trailing periods so those links still land.
        # The query string is untouched, so /claims and /reviews-admin
        # keys stay case-sensitive.
        path = path.lower().rstrip(".")
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host in ("aobepublishing.com", "www.aobepublishing.com"):
            # AOBE Publishing's own front door (domain registered
            # Dec 14, 2026): the publishing page IS this site's home.
            if path in ("/", "/index.html", "/the-works", "/the-works/",
                        "/theworks", "/theworks/"):
                self._send(200, works_page())
                return
        if host in ("fixmycover.com", "www.fixmycover.com") and path in (
                "/the-works", "/the-works/", "/theworks", "/theworks/"):
            # The Works lives at aobepublishing.com now (Randy, Dec 14,
            # 2026). Old links -- the hillbilly ad, group posts -- land
            # there instead of on a page inside the cover site.
            self._send(301, b"", extra={
                "Location": "https://aobepublishing.com/"})
            return
        if path in ("/", "/index.html"):
            self._send(200, landing_page())
            return
        if path in ("/theworks", "/theworks/"):
            # No-dash alias (Randy, Dec 12, 2026): the hillbilly ad says
            # the address out loud, and nobody can hear a dash. Anyone
            # who types it without the dash lands on the same page.
            self._send(301, b"", extra={"Location": "/the-works"})
            return
        if path in ("/the-works", "/the-works/"):
            self._send(200, works_page())
            return
        if path in ("/check", "/check/"):
            self._send(200, check_page())
            return
        if path in ("/review", "/review/"):
            self._send(200, review_page())
            return
        if path in ("/reviews-admin", "/reviews-admin/"):
            # Owner-only review moderation, same key as /claims.
            # Without the key this path does not exist (404 below).
            key_env = os.environ.get("CLAIMS_KEY", "")
            key_given = parse_qs(parsed.query).get("key", [""])[0]
            if key_env and secrets.compare_digest(key_given, key_env):
                self._send(200, reviews_admin_page(key_given))
                return
        if path in ("/logo.png", "/favicon.ico") and LOGO_FILE.exists():
            self._send(200, LOGO_FILE.read_bytes(), "image/png",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/aobe-emblem.png",) and AOBE_EMBLEM_FILE.exists():
            self._send(200, AOBE_EMBLEM_FILE.read_bytes(), "image/png",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/aobe-inc-logo.png",) and AOBE_INC_LOGO_FILE.exists():
            self._send(200, AOBE_INC_LOGO_FILE.read_bytes(), "image/png",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/published-badge.webp",) and BADGE_IMG_FILE.exists():
            self._send(200, BADGE_IMG_FILE.read_bytes(), "image/webp",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/badge-hoodie.webp",) and HOODIE_IMG_FILE.exists():
            self._send(200, HOODIE_IMG_FILE.read_bytes(), "image/webp",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/store-ad-hoodie.jpg",) and STORE_AD_HOODIE_FILE.exists():
            self._send(200, STORE_AD_HOODIE_FILE.read_bytes(), "image/jpeg",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/store-ad-badge.jpg",) and STORE_AD_BADGE_FILE.exists():
            self._send(200, STORE_AD_BADGE_FILE.read_bytes(), "image/jpeg",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/store-ad-mug.jpg",) and STORE_AD_MUG_FILE.exists():
            self._send(200, STORE_AD_MUG_FILE.read_bytes(), "image/jpeg",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/moonshiner.webp", "/moonshiner-bible.webp") and MOONSHINER_IMG_FILE.exists():
            self._send(200, MOONSHINER_IMG_FILE.read_bytes(), "image/webp",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/the-works-hillbilly-poster.png",) and WORKS_POSTER_FILE.exists():
            self._send(200, WORKS_POSTER_FILE.read_bytes(), "image/jpeg",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/aobe-publishing-logo.webp",) and PUBLISHING_LOGO_FILE.exists():
            self._send(200, PUBLISHING_LOGO_FILE.read_bytes(), "image/webp",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/moonshiner-welcome.mp3",) and MOONSHINER_AUDIO_FILE.exists():
            self._send(200, MOONSHINER_AUDIO_FILE.read_bytes(), "audio/mpeg",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path in ("/aobe-alert-logo.webp",) and \
                BILLBOARD_LOGO_FILE.exists():
            self._send(200, BILLBOARD_LOGO_FILE.read_bytes(),
                       "image/webp",
                       {"Cache-Control": "public, max-age=604800"})
            return
        if path in ("/billboard.json", "/billboard.json/"):
            # Public read-only sign status (same state the banner
            # shows, tone switch included) for AOBE embeds.
            self._send(200, billboard_json(),
                       "application/json; charset=utf-8",
                       {"Access-Control-Allow-Origin": "*"})
            return
        if path in ("/admin/billboard", "/admin/billboard/"):
            # Owner-only billboard control, behind the admin key
            # (same key as Stats' /admin/billboard). Without the
            # key this page answers a plain 403.
            key_given = parse_qs(parsed.query).get("key", [""])[0]
            if _bb_admin_ok(key_given):
                self._send(200, admin_billboard_page(key_given))
            else:
                self._send(403, _page(
                    "Forbidden",
                    '<div class="card"><h1>Forbidden</h1>'
                    '<p>That page needs the admin key.</p></div>'))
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
        if parsed.path in ("/admin/billboard", "/admin/billboard/"):
            key_given = parse_qs(parsed.query).get("key", [""])[0]
            if not _bb_admin_ok(key_given):
                self._send(403, b"forbidden", "text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_BODY_BYTES:
                self._send(400, b"bad request", "text/plain")
                return
            raw = self.rfile.read(length).decode("utf-8", "replace")
            fields = {k: v[0].strip()
                      for k, v in parse_qs(raw).items()}
            action = fields.get("action", "")
            if action == "clear":
                _billboard_set("")
            elif action == "tone_on":
                _billboard_tone_set(True)
            elif action == "tone_off":
                _billboard_tone_set(False)
            elif action == "test_start":
                _alert_test_start()
            elif action == "test_stop":
                _alert_test_stop()
            else:
                _billboard_set(fields.get("message", ""))
            self._send(302, b"", extra={
                "Location": "/admin/billboard?key="
                            + quote(key_given)})
            return
        if parsed.path not in ("/check", "/check/", "/review",
                               "/review/", "/reviews-admin",
                               "/reviews-admin/"):
            self._send(404, b"not found", "text/plain")
            return
        err_page = (review_page if parsed.path in ("/review",
                                                   "/review/")
                    else check_page)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send(400, err_page(
                "the form came through empty or too large. "
                "Please try again."))
            return
        raw = self.rfile.read(length).decode("utf-8", "replace")
        fields = {k: v[0].strip() for k, v in parse_qs(raw).items()}

        if parsed.path in ("/review", "/review/"):
            # ---- a visitor leaving a review (praise or vent) ----
            rname = fields.get("name", "")[:120]
            rbook = fields.get("book", "")[:200]
            rtext = fields.get("text", "")[:2000]
            try:
                rrating = int(fields.get("rating", "5"))
                if not 1 <= rrating <= 5:
                    rrating = 5
            except ValueError:
                rrating = 5
            if not rname:
                self._send(400, review_page("please enter your name."))
                return
            if not rtext:
                self._send(400, review_page(
                    "please write your review — even one line helps."))
                return
            review = {"id": secrets.token_hex(6), "name": rname,
                      "book": rbook, "rating": rrating, "text": rtext,
                      "when": _now_stamp(), "status": "pending"}
            try:
                save_review(review)
            except OSError as e:
                sys.stderr.write(f"FixMyCover reviews: save failed: "
                                 f"{e}\n")
                self._send(500, review_page(
                    "something went wrong saving your review. Please "
                    "try again in a minute."))
                return
            self._send(200, review_thanks_page(rname))
            return

        if parsed.path in ("/reviews-admin", "/reviews-admin/"):
            # ---- owner moderation: approve / unapprove / edit / delete
            key_env = os.environ.get("CLAIMS_KEY", "")
            key_given = parse_qs(parsed.query).get("key", [""])[0]
            if not (key_env
                    and secrets.compare_digest(key_given, key_env)):
                self._send(404, b"not found", "text/plain")
                return
            rid = fields.get("id", "")
            action = fields.get("action", "")
            rows = read_reviews()
            target = next((r for r in rows if r.get("id") == rid),
                          None)
            if target is not None:
                if action == "approve":
                    target["status"] = "approved"
                elif action == "unapprove":
                    target["status"] = "pending"
                elif action == "delete":
                    rows = [r for r in rows if r.get("id") != rid]
                elif action == "edit":
                    target["name"] = fields.get("name", "")[:120] \
                        or target.get("name", "")
                    target["book"] = fields.get("book", "")[:200]
                    target["text"] = fields.get("text", "")[:2000] \
                        or target.get("text", "")
                    try:
                        rv = int(fields.get("rating", "5"))
                        if 1 <= rv <= 5:
                            target["rating"] = rv
                    except ValueError:
                        pass
                try:
                    write_reviews(rows)
                except OSError as e:
                    sys.stderr.write(f"FixMyCover reviews: admin "
                                     f"write failed: {e}\n")
            self._send(200, reviews_admin_page(key_given))
            return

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
    REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    _start_alert_poller()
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
