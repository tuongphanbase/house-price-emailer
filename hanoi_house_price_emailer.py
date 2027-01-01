#!/usr/bin/env python3
"""
Hanoi Apartment & House Listings -> Email
(runs on GitHub Actions, no local computer needed)

Sends the EXACT asking price of individual apartment/house listings
currently posted on Mogi.vn - not district averages. Runs in two phases
so the workflow can persist dedup state *between* them:

    python hanoi_house_price_emailer.py generate
        -> scrapes listing pages, writes the composed email
           (subject/html/text) under ./email/, and updates the
           "last sent" state file

    python hanoi_house_price_emailer.py send
        -> reads ./email/* and sends it via Gmail SMTP

SOURCE & SCOPE
--------------
  https://mogi.vn/ha-noi/mua-can-ho-chung-cu   (apartments for sale, Hanoi)
  https://mogi.vn/ha-noi/mua-nha               (houses for sale, Hanoi)

Both are large, paginated lists (Hanoi apartments alone run ~7,300+
listings, 15/page) sorted newest-first. Pulling literally "all of them"
every run means hundreds of pages and tens of thousands of rows - not
realistic for a single email or for staying polite to the site. Instead
this fetches a single page per category (whatever Mogi returns on the
first page of results, ~15 listings/category) - no pagination, by design.

HOW LISTINGS ARE PARSED
------------------------
Rather than depending on exact CSS classes/DOM structure (which broke
things once already in this project - see git history), each listing is
found by its URL, which always ends in "-idNNNNNNN" - that ID is stable
regardless of how the surrounding markup changes. The raw HTML is sliced
between consecutive listing IDs, and each slice is parsed for title,
district, area (m2), bedrooms/bathrooms, and price. If Mogi changes the
page structure enough that the ID pattern itself changes, or moves *where*
the price/area text sits in a way that breaks the regexes below, this
will simply report a lower match count (see the min-parsed-ratio warning
in cmd_generate) rather than emailing garbage.

SETUP
-----
1. Install dependencies:
     pip install requests beautifulsoup4 certifi

2. Create a Gmail "App Password":
     - https://myaccount.google.com/apppasswords (needs 2-Step Verification on)

3. Environment variables:
     export GMAIL_ADDRESS="youraddress@gmail.com"
     export GMAIL_APP_PASSWORD="16-char-app-password"
     export HOUSE_RECIPIENT="where-to-send@example.com"
     export SEND_ONLY_ON_CHANGE="false"        # optional, default false
     export TIMEZONE="Asia/Ho_Chi_Minh"        # optional, for the subject line
     export STATE_FILE="state/last_price.json" # optional, dedup state file
     export REPEAT_AFTER_DAYS="7"              # optional, days before an emailed listing can be sent again
     export ALLOW_INSECURE_SSL_FALLBACK="false"
     export APARTMENT_URL="https://mogi.vn/ha-noi/mua-can-ho-chung-cu"
     export HOUSE_URL="https://mogi.vn/ha-noi/mua-nha"

NOTE ON SCRAPING
-----------------
Worth checking https://mogi.vn/robots.txt before running this unattended
long-term. If `generate` reports a low parsed ratio, open one of the
listing URLs above and check whether the "-idNNNN" URL pattern and the
"X tỷ Y triệu" / "N m2" / "N PN" / "N WC" text tokens near each listing
still look the way LISTING_HREF_RE / parse_listing_chunk expect below.
"""

import hashlib
import io
import math
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, date, timezone
from html import escape, unescape
from urllib.parse import urljoin, urlparse

import certifi
import requests
import urllib3
from bs4 import BeautifulSoup

import botkit
import market_history

if os.environ.get("ALLOW_INSECURE_SSL_FALLBACK", "false").lower() == "true":
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
}
EMAIL_DIR = "email"
CHART_FILE = "chart.png"
STATE_FILE = os.environ.get("STATE_FILE", "state/last_price.json")
# A listing already emailed is not sent again for this many days, unless its
# price drops. Mogi's first page changes slowly, so a one-day memory meant the
# same listings went out every morning.
REPEAT_AFTER_DAYS = int(os.environ.get("REPEAT_AFTER_DAYS") or "7")
SEND_ONLY_ON_CHANGE = os.environ.get("SEND_ONLY_ON_CHANGE", "false").lower() == "true"
ALLOW_INSECURE_SSL_FALLBACK = os.environ.get("ALLOW_INSECURE_SSL_FALLBACK", "false").lower() == "true"
# Real Hanoi apartments/houses for SALE are never priced this low in triệu
# đồng - a listing showing e.g. "12 triệu" (~$460) for a 95m2 apartment is
# almost always a seller data-entry error on Mogi itself (typed "triệu"
# meaning "tỷ", or a leftover placeholder), not a scraping bug - confirmed
# by spot-checking the live page directly. Filtered out rather than shown
# as fact. Lower this if you genuinely want to see sub-threshold listings
# (e.g. very small/rural huyện listings can legitimately be cheaper).
# Set DEBUG_DUMP_CHUNKS=true to print the raw HTML of the first few
# listing chunks per district to stderr - useful for diagnosing parsing
# issues (like missing images) against the real markup, which hasn't been
# directly inspectable from outside a live run.
DEBUG_DUMP_CHUNKS = os.environ.get("DEBUG_DUMP_CHUNKS", "false").lower() == "true"

MIN_PLAUSIBLE_PRICE_TRIEU = float(os.environ.get("MIN_PLAUSIBLE_PRICE_TRIEU") or "300")
# Price ceiling in triệu đồng (1 tỷ = 1000 triệu) - hardcoded to 5 tỷ VND.
# Listings with no confirmed price (unparsed, or "Thỏa thuận"/negotiable)
# are excluded too, since they can't be confirmed to meet the ceiling.
# Set to 0 to disable and show listings at any price.
MAX_PRICE_TRIEU = 5000.0

# Category URL SUFFIXES - combined with each district slug below to build
# per-district listing URLs, e.g. https://mogi.vn/ha-noi/quan-cau-giay/mua-can-ho-chung-cu
# Fetching per-district pages (confirmed working URLs - see comment below)
# instead of paginating one citywide URL, since the citywide page's ?cp=N
# pagination turned out to not reliably return new results (see git
# history). Each district page returns its own first ~15 listings with no
# pagination needed, so combining a handful of districts easily clears 50.
CATEGORY_URL_SUFFIX = {
    "Căn hộ / Chung cư": "mua-can-ho-chung-cu",
    "Nhà": "mua-nha",
}

# Hanoi district slugs, confirmed against real mogi.vn URLs for at least
# quan-cau-giay, quan-hai-ba-trung, quan-ha-dong, and quan-dong-da (spot
# checked directly) - the rest follow the same "quan-x"/"huyen-x" naming
# convention used consistently across mogi.vn's district pages elsewhere
# on the site, but weren't each individually re-verified.
HANOI_DISTRICT_SLUGS = [
    ("Quận Ba Đình", "quan-ba-dinh"),
    ("Quận Cầu Giấy", "quan-cau-giay"),
    ("Quận Đống Đa", "quan-dong-da"),
    ("Quận Hai Bà Trưng", "quan-hai-ba-trung"),
    ("Quận Hoàn Kiếm", "quan-hoan-kiem"),
    ("Quận Hoàng Mai", "quan-hoang-mai"),
    ("Quận Long Biên", "quan-long-bien"),
    ("Quận Tây Hồ", "quan-tay-ho"),
    ("Quận Thanh Xuân", "quan-thanh-xuan"),
    ("Quận Hà Đông", "quan-ha-dong"),
    ("Quận Bắc Từ Liêm", "quan-bac-tu-liem"),
    ("Quận Nam Từ Liêm", "quan-nam-tu-liem"),
    ("Huyện Mê Linh", "huyen-me-linh"),
    ("Huyện Đông Anh", "huyen-dong-anh"),
    ("Huyện Gia Lâm", "huyen-gia-lam"),
    ("Huyện Sóc Sơn", "huyen-soc-son"),
    # No page of its own: since Dec 2026 mogi.vn's huyen-thanh-tri pages
    # redirect to its nationwide page (mostly TPHCM listings). Its listings
    # are looked for from the Hanoi page instead (see fetch_category_listings).
    ("Huyện Thanh Trì", None),
    ("Huyện Hoài Đức", "huyen-hoai-duc"),
    ("Huyện Chương Mỹ", "huyen-chuong-my"),
    ("Huyện Đan Phượng", "huyen-dan-phuong"),
    ("Huyện Thanh Oai", "huyen-thanh-oai"),
    ("Huyện Thường Tín", "huyen-thuong-tin"),
    ("Huyện Ba Vì", "huyen-ba-vi"),
    ("Huyện Phúc Thọ", "huyen-phuc-tho"),
    ("Huyện Quốc Oai", "huyen-quoc-oai"),
    ("Huyện Thạch Thất", "huyen-thach-that"),
    ("Thị Xã Sơn Tây", "thi-xa-son-tay"),
]

CATEGORIES = [(cat, None) for cat in CATEGORY_URL_SUFFIX]

# The communes a district became in Hanoi's July 2025 reorganisation, for the
# districts that no longer have a page. A listing that gives only one of these
# ("Xã Ngọc Hồi, Hà Nội") belongs to that district wherever it was found.
# (Some of them also took in a little of Huyện Thường Tín.)
NEW_COMMUNES = {
    "Huyện Thanh Trì": ("Xã Thanh Trì", "Xã Đại Thanh", "Xã Nam Phù", "Xã Ngọc Hồi"),
}
COMMUNE_DISTRICT = {c: district for district, communes in NEW_COMMUNES.items() for c in communes}

HANOI_URL = "https://mogi.vn/ha-noi"
HANOI_CITY_ID = 24  # "cid" in the filterData of every mogi.vn Hanoi page
CITY_ID_RE = re.compile(r'filterData\s*=\s*\{[^;]*?"cid":\s*(\d+)')
# The Hanoi page loads its side column (links to its districts) from here.
SIDEBAR_URL_RE = re.compile(r"TemplateSideBarUrl\s*=\s*'(/template/property_sidebar\?[^'\s]*)'")
MAX_AREA_LINKS = 6  # links followed for a district without a page

# Every listing's detail-page URL ends in -idNNNNNNN - that ID is used both
# to find where each listing "starts" in the raw HTML (slicing between
# consecutive matches) and to dedupe/hash listings run-to-run.
LISTING_HREF_RE = re.compile(r'href="([^"]*-id(\d+)/?)"')
AREA_RE = re.compile(r"([\d][\d.,]*)\s*m\s*2")
PN_RE = re.compile(r"(\d+)\s*PN")
WC_RE = re.compile(r"(\d+)\s*WC")
DISTRICT_RE = re.compile(r"((?:Quận|Huyện|Thị Xã)(?:\s+\S+){1,3}),\s*Hà Nội")
# Since Hanoi's July 2025 reorganisation some listings give only the new
# ward or commune ("Xã Ngọc Hồi, Hà Nội") with no Quận/Huyện. Those used to
# be dropped (a whole district page could vanish this way), so a
# "<Phường|Xã> ..., Hà Nội" address is accepted too and the district comes
# from the district page the listing was found on.
WARD_ONLY_RE = re.compile(r"((?:Phường|Xã)(?:\s+\S+){1,3}),\s*Hà Nội")
# Full street-level address, confirmed against a real listing page's
# structure: "<street>, Phường/Xã <ward>, Quận/Huyện/Thị Xã <district>, Hà
# Nội". Used for geocoding (see geocode_address) - falls back to just the
# district (less precise) if this doesn't match, since address wording
# can vary and this wasn't verified across many real listings.
FULL_ADDRESS_RE = re.compile(
    r"([^,<]+,\s*(?:Phường|Xã)\s+[^,<]+,\s*(?:Quận|Huyện|Thị Xã)\s+[^,<]+,\s*Hà Nội)"
)
OTHER_CITY_RE = re.compile(
    r"TPHCM|TP\.?\s*HCM|Tp\.?\s*Hồ Chí Minh|Thành phố Hồ Chí Minh|"
    r"Đà Nẵng|Hải Phòng|Cần Thơ|Bình Dương|Đồng Nai|Bà Rịa|Nha Trang|Khánh Hòa",
    re.IGNORECASE,
)
# Hard filter: known-certain phrasings for "mini apartment" listings (a
# distinct, informally-regulated housing type in Vietnam). Word order and
# spacing vary a lot in real listings, so this covers several orderings/
# abbreviations rather than one fixed phrase. \s* also matches zero spaces,
# so "chungcumini" (no spaces) still matches.
MINI_APARTMENT_RE = re.compile(
    r"chung\s*c[uư]\s*mini|"
    r"mini\s*chung\s*c[uư]|"
    r"c[aă]n\s*h[ôo]\s*mini|"
    r"mini\s*c[aă]n\s*h[ôo]|"
    r"\bCCMN\b|"
    r"\bCC\s*mini\b|"
    r"\bCH\s*mini\b",
    re.IGNORECASE,
)
# Soft heuristic: wording commonly seen in mini-apartment ads (individual
# "sổ hồng riêng từng phòng" - separate title deed per room/unit - and
# round-the-clock security marketed per-room, both signal a subdivided
# building rather than a normal apartment) combined with an unusually
# small area. Doesn't exclude the listing - just adds a review flag,
# since small legitimate studios do exist and keyword matching alone
# proved unreliable (see conversation - "CC Mini" was missed once already).
MINI_APARTMENT_HINT_RE = re.compile(
    r"sổ hồng riêng từng phòng|an ninh 24/24|khép kín riêng biệt", re.IGNORECASE
)
MINI_APARTMENT_HINT_MAX_AREA = 30  # m2
# Any character repeated 5+ times in a row is a strong, unambiguous spam
# signal - no legitimate Vietnamese listing title does this. Confirmed
# against a real listing ("Vinhomes SaiGon Parkkkkkkkkkkk") that had an
# implausible price (370 triệu for a premium Vinhomes development, which
# only ever sells in the tỷ range) - the title itself was the tell, not
# just the price.
SPAM_REPEATED_CHAR_RE = re.compile(r"(.)\1{4,}")
# A seller's phone number, as sellers write it in titles - and mogi.vn copies
# the title, number included, into the listing's address. Same pattern as
# tools/ban_do.py. Neither the number nor an address carrying it goes on the
# page or in the email.
PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[ .\-]*\d){8,10}(?!\d)")


def public_link(listing):
    """The listing's mogi.vn address, or None when it carries a phone number."""
    url = listing.get("url") or ""
    return None if not url or PHONE_RE.search(url) else url


def public_title(listing):
    """The title without phone numbers in it."""
    title = listing.get("title") or ""
    if not PHONE_RE.search(title):
        return title or "(không có tiêu đề)"
    title = PHONE_RE.sub(" ", title)
    title = re.sub(r"\s+([,.])", r"\1", " ".join(title.split())).strip(" -–,._")
    return title or "(không có tiêu đề)"


def wrap_link(href, inner, attrs=""):
    """<a href=...>inner</a>, or just inner when there is no address."""
    return f'<a href="{escape(href)}"{attrs}>{inner}</a>' if href else inner
TY_TRIEU_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*tỷ(?:\s*(\d+(?:[.,]\d+)?)\s*triệu)?")
TRIEU_ONLY_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*triệu")

# Posting-date text seen on listing cards: "Hôm nay", "Hôm qua", "N ngày
# trước", "N tuần trước", "N tháng trước", or an explicit "dd/mm/yyyy".
# Listings without a matched date are treated as unknown age, not dropped.
POSTED_RELATIVE_RE = re.compile(
    r"\b(Hôm nay|Hôm qua|(\d+)\s*(ngày|tuần|tháng|năm)\s*trước)\b"
)
POSTED_EXPLICIT_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")

# Listings aren't shown if their post is older than this many days - an old
# post's asking price may no longer reflect the current market (or the unit
# may already be sold). Set to 0 to disable age filtering entirely.
MAX_LISTING_AGE_DAYS = int(os.environ.get("MAX_LISTING_AGE_DAYS") or "365")

# Max chunk size (chars of raw HTML) to look at per listing, used as a
# fallback when a listing has no "next listing ID" to bound it against
# (typically the last listing found on a page) - in that case there's
# nothing to stop the chunk at, so it's capped here instead. Too large and
# unrelated page content (sidebar/footer/related-listings widgets) can leak
# into the chunk and get mistaken for this listing's price/area - this bit
# us once already (a real "6,7 tỷ" listing showed an unrelated "4 tỷ 200
# triệu" instead). Too small and a genuinely verbose card gets truncated
# before reaching its own price. 1500 is a guess without visibility into
# the real markup size - watch for listings missing area/price/date after
# changing this and adjust up if fields start going missing, or down if
# implausible cross-contaminated values (like the one above) keep appearing.
MAX_CHUNK_CHARS = 1500


def load_last_hash(path=STATE_FILE):
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return json.load(f).get("hash")
    except (json.JSONDecodeError, OSError) as e:
        print(f"  could not read {path} ({e}) - starting with empty dedup state", file=sys.stderr)
        return None


def _today_str():
    """Today's date (YYYY-MM-DD) in TIMEZONE - the date stored against each
    listing that gets emailed."""
    tz_name = os.environ.get("TIMEZONE", "Asia/Ho_Chi_Minh")
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(tz_name))
    except Exception:
        now = datetime.now()
    return now.strftime("%Y-%m-%d")


def load_recently_sent(path=STATE_FILE, days=REPEAT_AFTER_DAYS):
    """Returns {listing_id: "YYYY-MM-DD" it was emailed} for every listing
    emailed in the last `days` days, across runs and days. Also reads the
    older one-day format ({"date": ..., "sent_ids": [...]}) so the first
    run after an update keeps what that day already sent."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        print(f"  could not read {path} ({e}) - treating every listing as new", file=sys.stderr)
        return {}
    sent = dict(data.get("sent") or {})
    if not sent and data.get("sent_ids"):
        sent = {lid: data.get("date") or _today_str() for lid in data["sent_ids"]}
    cutoff = (date.fromisoformat(_today_str()) - timedelta(days=days)).isoformat()
    return {lid: day for lid, day in sent.items() if day and day > cutoff}


def save_last_hash(price_hash, sent=None, path=STATE_FILE):
    """Saves the listings hash and {listing_id: date emailed} (see load_recently_sent)."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        json.dump({
            "hash": price_hash,
            "sent": dict(sorted((sent or {}).items())),
            "updated": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }, f)


# Separate file from STATE_FILE - price history needs to cover every listing
# seen, not just the ones emailed, to detect a real drop, so it's pruned by
# age instead.
PRICE_HISTORY_FILE = os.environ.get("PRICE_HISTORY_FILE", "state/price_history.json")
PRICE_HISTORY_MAX_AGE_DAYS = 30  # entries not seen in this long are dropped, to keep the file bounded


def load_price_history(path=PRICE_HISTORY_FILE):
    """Returns {listing_id: {"price_trieu": float, "last_seen": "YYYY-MM-DD"}}
    for every listing seen in a previous run within PRICE_HISTORY_MAX_AGE_DAYS."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        print(f"  could not read {path} ({e}) - treating price history as empty", file=sys.stderr)
        return {}


def save_price_history(history, path=PRICE_HISTORY_FILE):
    """Saves history, pruning entries not seen in over
    PRICE_HISTORY_MAX_AGE_DAYS days first so the file doesn't grow forever."""
    cutoff = (datetime.now().date() - timedelta(days=PRICE_HISTORY_MAX_AGE_DAYS)).isoformat()
    pruned = {lid: v for lid, v in history.items() if v.get("last_seen", "") >= cutoff}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        json.dump(pruned, f, ensure_ascii=False)
    return pruned


def hash_data(data):
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


FETCH_RETRY_DELAY_SECONDS = 5


def fetch_page_response(url, attempts=2):
    """GET a page. A timeout, a dropped connection or a 429/5xx answer is
    retried once after a short wait, so one slow page doesn't make a whole
    district disappear from the email. (Retries and the TLS fallback live in
    botkit.http_get, shared by all the bots.)"""
    return botkit.http_get(
        url, headers=HEADERS, timeout=15, attempts=attempts,
        wait=lambda attempt, resp: FETCH_RETRY_DELAY_SECONDS,
        verify=certifi.where(), insecure_fallback=ALLOW_INSECURE_SSL_FALLBACK,
    )


def fetch_page(url, attempts=2):
    return fetch_page_response(url, attempts=attempts).text


def landed_elsewhere(resp, url):
    """True when mogi.vn answered `url` with a page for some other place: it
    sends retired districts to its nationwide page."""
    final_url = getattr(resp, "url", None)
    if final_url:
        parent = urlparse(url).path.rsplit("/", 1)[0] + "/"
        if not urlparse(final_url).path.startswith(parent):
            return True
    city = CITY_ID_RE.search(resp.text)
    return bool(city) and int(city.group(1)) != HANOI_CITY_ID


def slugify(name):
    """"Huyện Thanh Trì" -> "huyen-thanh-tri", as in mogi.vn's addresses."""
    name = unicodedata.normalize("NFD", name.lower().replace("đ", "d"))
    name = "".join(c for c in name if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", name).strip("-")


def area_slugs(district):
    """Address parts that can only mean this district or its new communes.
    "phuong-..." is left out on purpose: Phường Thanh Trì is in Hoàng Mai."""
    base = re.sub(r"^(quan|huyen|thi-xa)-", "", slugify(district))
    slugs = {base} | {f"{kind}-{base}" for kind in ("quan", "huyen", "thi-xa", "xa")}
    return slugs | {slugify(c) for c in NEW_COMMUNES.get(district, ())}


def area_links(html, district, suffix):
    """Addresses mogi.vn itself links to in `html` for this district and
    category: its own page if there is one, else pages of its communes."""
    slugs = area_slugs(district)
    whole, parts = [], []
    for href in re.findall(r'href="([^"\s]+)"', html):
        link = urlparse(urljoin(HANOI_URL, unescape(href)))
        path = link.path.strip("/").split("/")
        if link.scheme != "https" or link.netloc != "mogi.vn" or path[0] != "ha-noi" \
                or len(path) not in (3, 4) or path[2] != suffix:
            continue
        url = f"https://mogi.vn/{'/'.join(path)}"
        if len(path) == 3 and path[1] not in slugs and any(
                path[1].startswith(s + "-") for s in slugs if s.startswith(("quan-", "huyen-", "thi-xa-"))):
            # mogi.vn's new address for a retired district, e.g.
            # /ha-noi/huyen-thanh-tri-ha-noi/mua-nha (seen 22 Dec 2026).
            whole.append(url)
        elif len(path) == 3 and path[1] in slugs:
            (parts if path[1].startswith("xa-") else whole).append(url)
        elif len(path) == 4 and re.search(r"-wid\d+$", path[3]) and (
                path[1] in slugs or re.sub(r"-wid\d+$", "", path[3]) in slugs):
            parts.append(url)
    return list(dict.fromkeys(whole or parts))[:MAX_AREA_LINKS]


def with_sidebar(html):
    """The page plus the side column its own script loads, when that answers."""
    m = SIDEBAR_URL_RE.search(html)
    if not m:
        return html
    try:
        return html + fetch_page(urljoin(HANOI_URL, m.group(1)))
    except requests.RequestException as e:
        print(f"  could not read the side column of the Hanoi page: {e}", file=sys.stderr)
        return html


def parse_posted_date(text, today=None):
    """Returns (label, date) for a listing's posting date, or (None, None)
    if no recognizable date text was found. `today` should be a date
    object (defaults to the real current date) - passed explicitly so this
    stays testable/deterministic.
    """
    if today is None:
        today = datetime.now().date()

    m = POSTED_RELATIVE_RE.search(text)
    if m:
        label = m.group(1)
        if label == "Hôm nay":
            return "Hôm nay", today
        if label == "Hôm qua":
            return "Hôm qua", today - timedelta(days=1)
        n, unit = m.group(2), m.group(3)
        n = int(n)
        days = {"ngày": 1, "tuần": 7, "tháng": 30, "năm": 365}[unit]
        return f"{n} {unit} trước", today - timedelta(days=n * days)

    m2 = POSTED_EXPLICIT_DATE_RE.search(text)
    if m2:
        d, mo, y = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        try:
            dt = date(y, mo, d)
            return dt.strftime("%d/%m/%Y"), dt
        except ValueError:
            return None, None

    return None, None


def parse_price_trieu(text):
    """Returns price in triệu đồng (float), the string 'Thỏa thuận' for
    negotiable listings, or None if no price could be found at all."""
    lower = text.lower()
    if "thỏa thuận" in lower or "thoả thuận" in lower:
        return "Thỏa thuận"
    m = TY_TRIEU_RE.search(text)
    if m:
        ty = float(m.group(1).replace(",", "."))
        trieu = float(m.group(2).replace(",", ".")) if m.group(2) else 0.0
        return ty * 1000 + trieu
    m2 = TRIEU_ONLY_RE.search(text)
    if m2:
        return float(m2.group(1).replace(",", "."))
    return None


def format_price(price_trieu):
    if price_trieu is None:
        return "—"
    if isinstance(price_trieu, str):
        return price_trieu
    if price_trieu >= 1000:
        ty = int(price_trieu // 1000)
        trieu = price_trieu - ty * 1000
        return f"{ty} tỷ {trieu:.0f} triệu" if trieu else f"{ty} tỷ"
    return f"{price_trieu:.0f} triệu"


# Sanity-check thresholds for flag_suspicious() below - a last line of
# defense that runs on the final built listing, independent of whatever
# specific bug pattern the earlier parsing filters were written against.
# This exists because every bug found in this script so far (a title/price
# belonging to the wrong listing, an unrelated city's listing slipping
# through, a chung-cư-mini variant not yet in MINI_APARTMENT_RE) was only
# caught by a human looking at the actual sent email - this catches the
# same *shape* of problem (an implausible number, an internal
# inconsistency) without needing to know the exact new wording in advance.
MIN_PRICE_PER_M2_TRIEU = 15   # Hanoi apartments/houses are essentially
MAX_PRICE_PER_M2_TRIEU = 500  # never priced outside this per-m2 range


def flag_suspicious(l):
    """Returns a list of short warning strings for anything about this
    listing that looks off, or an empty list if it looks fine. Does not
    remove the listing - just marks it for a human to double-check."""
    warnings = []
    price = l["price_trieu"]

    if isinstance(price, (int, float)) and l["area"]:
        try:
            area = float(l["area"].replace(",", "."))
            if area > 0:
                per_m2 = price / area
                if per_m2 < MIN_PRICE_PER_M2_TRIEU or per_m2 > MAX_PRICE_PER_M2_TRIEU:
                    warnings.append(f"giá/m² bất thường ({per_m2:.0f} triệu/m²)")
        except ValueError:
            pass

    if isinstance(price, (int, float)) and l["title"]:
        title_price = parse_price_trieu(l["title"])
        if isinstance(title_price, (int, float)) and abs(title_price - price) > max(50, price * 0.05):
            warnings.append(f"giá trong tiêu đề ({format_price(title_price)}) khác giá hiển thị")

    if l.get("has_mini_hint"):
        area_val = None
        if l["area"]:
            try:
                area_val = float(l["area"].replace(",", "."))
            except ValueError:
                pass
        if area_val is None or area_val <= MINI_APARTMENT_HINT_MAX_AREA:
            warnings.append("có thể là chung cư mini (từ ngữ + diện tích nhỏ)")

    return warnings


def split_listing_chunks(html):
    """Slice the raw page HTML into one chunk per listing, using each
    listing's -idNNNN URL as the boundary (dedupes the image-link +
    title-link pair that both point at the same listing).

    Each chunk starts at the enclosing tag's opening '<', not at the
    href="..." match position itself - starting mid-tag (right at the
    href attribute) produces malformed HTML once sliced, which made
    BeautifulSoup mis-parse the fragment and occasionally return the
    wrong <a> tag entirely (a real bug: one listing's title/price ended up
    completely mismatched with its own - correct - URL). Rewinding to the
    preceding '<' keeps the opening <a ...> tag intact.
    """
    matches = list(LISTING_HREF_RE.finditer(html))
    seen = {}
    order = []
    for m in matches:
        href, listing_id = m.group(1), m.group(2)
        if listing_id not in seen:
            tag_start = html.rfind("<", 0, m.start())
            if tag_start == -1:
                tag_start = m.start()
            seen[listing_id] = tag_start
            order.append((listing_id, href, tag_start))

    chunks = []
    for i, (lid, href, start) in enumerate(order):
        next_start = order[i + 1][2] if i + 1 < len(order) else len(html)
        end = min(next_start, start + MAX_CHUNK_CHARS)
        chunks.append((lid, href, html[start:end]))
    return chunks


def parse_listing_chunk(lid, href, chunk_html, category, page_district=None, reasons=None):
    """Parse one listing card. Returns None for a listing that must be
    dropped; when `reasons` (a dict) is given, the reason is counted there
    ("other city", "mini apartment", "spam title", "no Hanoi address")."""
    def drop(reason):
        if reasons is not None:
            reasons[reason] = reasons.get(reason, 0) + 1
        return None

    soup = BeautifulSoup(chunk_html, "html.parser")
    # Normalize to NFC (composed accents) before any regex matching below -
    # all the Vietnamese regex literals in this file are written in NFC,
    # but scraped HTML can use NFD (decomposed accents, e.g. "tỷ" as
    # separate base-letter + combining-mark codepoints) which looks
    # identical when displayed but silently fails to match an NFC regex.
    # This was a real, previously-unfixed gap (an earlier version of this
    # script normalized text; this rewrite didn't carry that over) and is
    # the likely explanation for at least one observed title/price
    # mismatch bug that a same-looking test string couldn't reproduce.
    text = unicodedata.normalize("NFC", re.sub(r"\s+", " ", soup.get_text(" ")).strip())

    # District-scoped Hanoi URLs turned out to occasionally include
    # cross-city content anyway (spotted a real Quận Bình Thạnh, TPHCM
    # listing coming through a /ha-noi/... page - likely a
    # suggested/sponsored listing bleeding in). Guard against it two ways:
    # require a confirmed "..., Hà Nội" district match, AND explicitly
    # reject if another major city is mentioned at all.
    if OTHER_CITY_RE.search(text):
        return drop("other city")
    if MINI_APARTMENT_RE.search(text):
        return drop("mini apartment")

    title_tag = soup.find("a")
    title = title_tag.get_text(" ", strip=True) if title_tag else None
    # image alt text is often the real title when the <a> wraps only an <img>,
    # but Mogi prefixes alt text with "Hình ảnh " (lit. "Image") - strip that
    # off since it's not part of the actual listing title.
    if (not title or len(title) < 3) and soup.find("img", alt=True):
        title = soup.find("img", alt=True)["alt"]
        title = re.sub(r"^Hình ảnh\s+", "", title).strip()
    if title:
        title = unicodedata.normalize("NFC", title)
    if title and SPAM_REPEATED_CHAR_RE.search(title):
        return drop("spam title")

    area_m = AREA_RE.search(text)
    pn_m = PN_RE.search(text)
    wc_m = WC_RE.search(text)
    district_m = DISTRICT_RE.search(text)
    if district_m:
        district = district_m.group(1).strip()
        full_address_m = FULL_ADDRESS_RE.search(text)
        address = full_address_m.group(1).strip() if full_address_m else f"{district}, Hà Nội"
    else:
        ward_m = WARD_ONLY_RE.search(text)
        ward = ward_m.group(1).strip() if ward_m else None
        district = COMMUNE_DISTRICT.get(ward) or page_district
        if not (ward and district):
            return drop("no Hanoi address")
        address = f"{ward}, Hà Nội"
    # Price extraction has to reconcile two real, conflicting listing
    # patterns found in production:
    #   (a) price ONLY appears within the title text itself (e.g. "...Giá
    #       6,7 tỷ" or "112m2 chỉ 13 tỷ 3pn 2vs") - nowhere else in the
    #       chunk has a price at all.
    #   (b) title contains a fake, clickbait-low price ("...chỉ 1 tỷ...")
    #       while the REAL price lives in a separate, dedicated price
    #       field elsewhere on the page (confirmed against a real listing:
    #       Matrix One GĐ1-2, title said "1 tỷ", real page showed "10 tỷ").
    # These can't be told apart by content alone, but position works: a
    # price found OUTSIDE the title is more likely the authoritative
    # dedicated field, so it's preferred whenever one exists; the title's
    # own number is only used as a last resort when nothing else is found
    # anywhere in the chunk (case (a)).
    price_search_text = text
    if title:
        idx = text.find(title)
        if idx != -1:
            price_search_text = text[idx + len(title):]
    price = parse_price_trieu(price_search_text)
    if price is None and title:
        price = parse_price_trieu(title)
    posted_label, posted_date = parse_posted_date(text)
    # Soft hint (not a hard exclusion): wording common in mini-apartment ads,
    # computed from the full chunk text since these phrases rarely appear
    # in the title alone - see MINI_APARTMENT_HINT_RE comment above.
    has_mini_hint = bool(MINI_APARTMENT_HINT_RE.search(text))
    # Full-ish text snippet for AI review context - lets the AI judge price
    # plausibility against the actual description (floors, elevator,
    # frontage, etc.), not just a fixed price/m2 threshold. Capped to keep
    # the AI prompt a reasonable size across 50+ listings.
    raw_snippet = text[:400]

    # Thumbnail image - try src first, then common lazy-load attribute
    # names (real markup unverified, so this is a best-effort guess at
    # what attribute actually holds the real URL vs. a blank placeholder).
    image_url = None
    img_tag = soup.find("img")
    if img_tag:
        for attr in ("src", "data-src", "data-original", "data-lazy-src", "data-lazy"):
            val = img_tag.get(attr)
            if val and not val.startswith("data:"):  # skip inline base64 placeholder pixels
                image_url = val
                break
    if image_url and not image_url.startswith("http"):
        image_url = f"https://mogi.vn{image_url}" if image_url.startswith("/") else None

    url = href if href.startswith("http") else f"https://mogi.vn{href}"

    return {
        "id": lid,
        "category": category,
        "title": title or "(không có tiêu đề)",
        "url": url,
        "image_url": image_url,
        "district": district,
        "address": address,
        "area": area_m.group(1) if area_m else None,
        "bedrooms": pn_m.group(1) if pn_m else None,
        "bathrooms": wc_m.group(1) if wc_m else None,
        "price_trieu": price,
        "posted_label": posted_label,
        "posted_date": posted_date.isoformat() if posted_date else None,
        "has_mini_hint": has_mini_hint,
        "raw_snippet": raw_snippet,
    }


def passes_filters(l, age_cutoff):
    price = l["price_trieu"]
    if isinstance(price, (int, float)) and price < MIN_PLAUSIBLE_PRICE_TRIEU:
        return False
    if age_cutoff is not None and l["posted_date"] and date.fromisoformat(l["posted_date"]) < age_cutoff:
        return False
    if MAX_PRICE_TRIEU > 0:
        if not (isinstance(price, (int, float)) and price <= MAX_PRICE_TRIEU):
            return False
    return True


# Hardcoded target - keep fetching one district at a time per category
# until this many listings SURVIVE filtering (price plausibility/age/
# budget), or all districts in HANOI_DISTRICT_SLUGS have been checked
# (a natural cap - no separate safety limit needed since that list is
# finite). No env vars needed - the number is fixed here.
MIN_LISTINGS_PER_CATEGORY = 50
PAGE_REQUEST_DELAY_SECONDS = 1.0


MAX_PAGES_PER_DISTRICT = 5  # try ?cp=2..5 within each district page too


def fetch_category_listings(category, age_cutoff=None, no_page=None):
    """Fetches up to MAX_PAGES_PER_DISTRICT pages per Hanoi district for the
    given category, moving to the next district once a district's own
    pagination stops returning new listings (or the per-district page cap
    is hit), continuing across districts until MIN_LISTINGS_PER_CATEGORY
    listings have survived filtering, or districts run out.

    A district mogi.vn has no page for (none listed, or its page now opens
    another place) is looked for from the Hanoi page: first the addresses that
    page links to for the district, then, if there are none, the listings on
    the Hanoi page itself that are in the district. `no_page` (a dict) gets
    {district: {"found": listings read, "new": it used to have a page}}.
    """
    suffix = CATEGORY_URL_SUFFIX[category]
    listings = []
    seen_ids = set()
    valid_count = 0
    no_page = {} if no_page is None else no_page
    city_pages = {}  # Hanoi pages read so far, in case several districts need them
    side_links = []  # the Hanoi page with its side column, once read

    def get(url, keep=False):
        if url in city_pages:
            return city_pages[url]
        if listings:  # be polite between requests, skip delay before the very first
            time.sleep(PAGE_REQUEST_DELAY_SECONDS)
        resp = fetch_page_response(url)
        if keep:
            city_pages[url] = resp
        return resp

    def read_pages(name, base_url, page_district=None, only_district=None):
        """Reads a page and the ones after it into `listings`. With
        `only_district`, keeps only that district's listings. Returns False
        when mogi.vn no longer has the page or opens some other place."""
        nonlocal valid_count
        # Listings skipped for being elsewhere must stay available to their own district.
        looked_at = set() if only_district else seen_ids
        for page in range(1, MAX_PAGES_PER_DISTRICT + 1):
            if valid_count >= MIN_LISTINGS_PER_CATEGORY:
                break

            url = base_url if page == 1 else f"{base_url}?cp={page}"
            try:
                resp = get(url, keep=bool(only_district))
            except requests.RequestException as e:
                print(f"  [{category}] failed to fetch {name} p{page} ({url}): {e}",
                      file=sys.stderr)
                gone = getattr(e.response, "status_code", None) in (404, 410)
                return page > 1 or not gone
            if landed_elsewhere(resp, url):
                print(f"  [{category}] {name}: {url} opens another place "
                      f"({getattr(resp, 'url', None)}) - not read", file=sys.stderr)
                return page > 1

            chunks = split_listing_chunks(resp.text)
            if not chunks:
                if page == 1:
                    print(f"  [{category}] {name}: 0 listing IDs found (page structure "
                          f"may have changed, or genuinely no listings) - skipping", file=sys.stderr)
                break

            new_here = 0
            dropped_excluded = 0
            elsewhere = 0
            drop_reasons = {}
            for lid, href, chunk_html in chunks:
                if lid in looked_at:
                    continue
                looked_at.add(lid)
                new_here += 1  # counts as "new" for pagination-progress purposes even if dropped below
                if only_district and lid in seen_ids:
                    continue

                if DEBUG_DUMP_CHUNKS and len(listings) < 3:
                    print(f"\n=== DEBUG raw chunk HTML for listing {lid} ===\n{chunk_html}\n=== END DEBUG ===\n",
                          file=sys.stderr)

                district = page_district
                if only_district and urlparse(href).path.strip("/").split("/")[0] in area_slugs(only_district):
                    district = only_district
                parsed = parse_listing_chunk(lid, href, chunk_html, category,
                                             page_district=district, reasons=drop_reasons)
                if parsed is None:
                    dropped_excluded += 1
                    continue
                if only_district and parsed["district"] != only_district:
                    elsewhere += 1
                    continue
                seen_ids.add(lid)
                listings.append(parsed)
                if passes_filters(parsed, age_cutoff):
                    valid_count += 1

            why = ", ".join(f"{k}: {v}" for k, v in sorted(drop_reasons.items()))
            status = f", {dropped_excluded} dropped ({why})" if dropped_excluded else ""
            if elsewhere:
                status += f", {elsewhere} in other districts"
            print(f"  [{category}] {name} p{page}: {new_here} new listing(s) found"
                  f"{status} (total kept so far: {len(listings)}, {valid_count} passing filters)")

            if new_here == 0:
                # this district's own pagination isn't returning anything new either -
                # move on to the next district rather than wasting more requests here
                break
        return True

    def read_district_without_page(name):
        city_url = f"{HANOI_URL}/{suffix}"
        try:
            city_page = get(city_url, keep=True)
        except requests.RequestException as e:
            print(f"  [{category}] {name}: failed to fetch the Hanoi page ({city_url}): {e}", file=sys.stderr)
            return
        before = len(listings)
        if not side_links:
            side_links.append(with_sidebar(city_page.text))
        for link in area_links(side_links[0], name, suffix):
            print(f"  [{category}] {name}: trying {link}, linked from the Hanoi page")
            read_pages(name, link, page_district=name)
        if len(listings) == before:
            print(f"  [{category}] {name}: no page of its own on mogi.vn, looking through the Hanoi page")
            read_pages(f"{name} (Hanoi page)", city_url, only_district=name)

    for district_name, slug in HANOI_DISTRICT_SLUGS:
        if valid_count >= MIN_LISTINGS_PER_CATEGORY:
            break
        if slug and read_pages(district_name, f"{HANOI_URL}/{slug}/{suffix}", page_district=district_name):
            continue
        before = len(listings)
        read_district_without_page(district_name)
        note = no_page.setdefault(district_name, {"found": 0, "new": bool(slug)})
        note["found"] += len(listings) - before

    if valid_count < MIN_LISTINGS_PER_CATEGORY:
        print(f"  [{category}] WARNING: only {valid_count}/{MIN_LISTINGS_PER_CATEGORY} listings "
              f"passed filters after checking all {len(HANOI_DISTRICT_SLUGS)} district(s) "
              f"(up to {MAX_PAGES_PER_DISTRICT} page(s) each).", file=sys.stderr)

    return listings


def _price_sort_key(l):
    p = l["price_trieu"]
    if isinstance(p, (int, float)):
        return (0, p)
    # unpriced ("Thỏa thuận" or unparsed) sorts after all priced listings
    return (1, 0)


def sort_listings_by_price(listings):
    # sort within each category (cheapest first), keeping categories grouped
    # in the same order as CATEGORIES
    by_category = {cat: [] for cat, _ in CATEGORIES}
    for l in listings:
        by_category.setdefault(l["category"], []).append(l)
    sorted_listings = []
    for cat, _ in CATEGORIES:
        sorted_listings.extend(sorted(by_category.get(cat, []), key=_price_sort_key))
    return sorted_listings


def group_by_district(listings):
    """Groups an already price-sorted list of listings by district,
    preserving price order within each district. Unknown districts are
    grouped together under None and always sorted last.
    """
    groups = {}
    for l in listings:
        groups.setdefault(l["district"], []).append(l)

    def sort_key(district):
        return (district is None, district or "")

    return [(d, groups[d]) for d in sorted(groups, key=sort_key)]


def fetch_all_listings():
    age_cutoff = None
    if MAX_LISTING_AGE_DAYS > 0:
        age_cutoff = datetime.now().date() - timedelta(days=MAX_LISTING_AGE_DAYS)

    all_listings = []
    empty_categories = []
    no_page = {}
    for category, _ in CATEGORIES:
        print(f"Fetching {category} - targeting {MIN_LISTINGS_PER_CATEGORY} listings after "
              f"filters, checking up to {len(HANOI_DISTRICT_SLUGS)} district page(s) ...")
        found = fetch_category_listings(category, age_cutoff=age_cutoff, no_page=no_page)
        if not found:
            empty_categories.append(category)
        all_listings.extend(found)
    notes = no_page_notes(no_page)
    if not all_listings:
        report_status("error", " ".join(["Không lấy được tin nhà nào từ Mogi, không gửi email."] + notes))
    else:
        if empty_categories:
            notes.insert(0, f"Không lấy được tin nào ở mục: {', '.join(empty_categories)}.")
        if notes:
            report_status("warning", " ".join(notes))
    return all_listings


def no_page_notes(no_page):
    """What to tell the dashboard about districts without a mogi.vn page: one
    that has just lost its page, and one no listing could be found for."""
    just_lost = [d for d, note in no_page.items() if note["new"]]
    nothing = [d for d, note in no_page.items() if not note["found"]]
    notes = []
    if just_lost:
        notes.append(f"Mogi chuyển trang của {', '.join(just_lost)} sang nơi khác, cần tìm địa chỉ mới.")
    if nothing:
        notes.append(f"Không tìm được tin nào ở {', '.join(nothing)} (Mogi không còn trang riêng cho khu này).")
    return notes


def report_status(level, message):
    """
    Leave a note for the emailer dashboard: a GitHub Actions annotation
    titled "bot-status". Use "error" when no listing came back and no email
    was sent, "warning" when a whole category came back empty or
    a district has no page on Mogi any more.
    """
    text = " ".join(str(message).split()).replace("%", "%25")
    print(f"::{level} title=bot-status::{text}", flush=True)


def build_listing_card_html(l):
    price_str = escape(format_price(l["price_trieu"]))
    price_drop_html = ""
    if l.get("price_drop"):
        prev_str = escape(format_price(l["price_drop"]["previous"]))
        price_drop_html = (
            f'<span style="display:inline-block;background:#EDF0FC;color:#3B5BDB;font-weight:600;'
            f'font-size:12px;padding:2px 9px;border-radius:999px;margin-left:6px;">'
            f'&#9660; trước {prev_str}</span>'
        )
    details = []
    if l["area"]:
        details.append(f"{escape(l['area'])} m²")
    if l["bedrooms"]:
        details.append(f"{escape(l['bedrooms'])} PN")
    if l["bathrooms"]:
        details.append(f"{escape(l['bathrooms'])} WC")
    detail_str = " · ".join(details) if details else "—"
    district_str = escape(l["district"]) if l["district"] else "Không rõ quận/huyện"
    posted_str = escape(l["posted_label"]) if l["posted_label"] else "?"

    warnings = flag_suspicious(l)
    warning_html = ""
    if warnings:
        warning_text = escape("Cần kiểm tra: " + "; ".join(warnings))
        warning_html = f"""
<tr><td colspan="2" style="padding:0 20px 16px;">
  <table role="presentation" cellpadding="0" cellspacing="0" style="background:#FCF2DF;border-radius:6px;width:100%;">
    <tr><td style="padding:8px 12px;font-size:12px;color:#9A5B06;font-weight:500;">{warning_text}</td></tr>
  </table>
</td></tr>"""

    images = l.get("images") or ([l["image_url"]] if l.get("image_url") else [])
    map_image_url = l.get("map_image_url")
    map_link = f"https://www.google.com/maps?q={l['lat']},{l['lon']}" if l.get("lat") is not None else None

    def link_for(img):
        return map_link if (map_image_url and img == map_image_url and map_link) else public_link(l)

    if images:
        if len(images) == 1:
            img_html = (
                f'<img src="{escape(images[0])}" alt="" '
                f'style="max-width:100%;height:auto;display:block;border-radius:10px 10px 0 0;">'
            )
            block = ' style="display:block;"'
            image_row = f'<tr><td colspan="2" style="padding:0;">{wrap_link(link_for(images[0]), img_html, block)}</td></tr>'
        else:
            # Horizontally-scrollable strip for multiple photos - fixed
            # height with auto width per image keeps each photo's natural
            # aspect ratio (no cropping) while letting them sit side by
            # side and scroll instead of stacking full-width top to
            # bottom. overflow-x:auto works in Gmail web/app but degrades
            # in some clients (e.g. Outlook desktop) to a static row -
            # not catastrophic, just loses the scroll interaction there.
            thumbs = "".join(
                wrap_link(link_for(img),
                          f'<img src="{escape(img)}" alt="" '
                          f'style="height:180px;width:auto;display:inline-block;border-radius:8px;'
                          f'margin-right:8px;vertical-align:top;">')
                for img in images
            )
            image_row = f"""
<tr><td colspan="2" style="padding:12px 12px 0;">
  <div style="overflow-x:auto;white-space:nowrap;-webkit-overflow-scrolling:touch;">{thumbs}</div>
</td></tr>"""
    else:
        image_row = ""

    return f"""
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" class="email-card" style="background:#ffffff;border:1px solid #E2E4E8;border-radius:8px;margin-bottom:12px;overflow:hidden;">
{image_row}
<tr>
  <td colspan="2" style="padding:14px 16px 4px;vertical-align:top;">
    {wrap_link(public_link(l), f'<span class="email-text" style="color:#1D2129;font-weight:600;font-size:15px;line-height:1.4;">{escape(public_title(l))}</span>', ' style="text-decoration:none;"')}<br>
    <span class="email-muted" style="color:#596170;font-size:13px;line-height:1.6;">{district_str} · {detail_str}</span><br>
    <span class="email-muted" style="color:#6E7581;font-size:12px;">đăng {posted_str}</span>
  </td>
</tr>
<tr>
  <td colspan="2" style="padding:8px 16px 14px;vertical-align:top;">
    <span style="display:inline-block;background:#E5F3EB;color:#1A7F4B;font-weight:600;font-size:14px;padding:2px 10px;border-radius:999px;font-variant-numeric:tabular-nums;">{price_str}</span>{price_drop_html}
  </td>
</tr>
{warning_html}
</table>"""


GITHUB_PAGE_PATH = "docs/index.html"
# The GitHub Pages URL of this repo (Settings -> Pages -> Source: main branch,
# /docs folder): https://<username>.github.io/<repo>/. Inside Actions it is
# built from GITHUB_REPOSITORY, so it follows a username change; set
# GITHUB_PAGE_URL to override.
def _default_page_url():
    owner, _, name = (os.environ.get("GITHUB_REPOSITORY") or "tuongphanbase/house-price-emailer").partition("/")
    return f"https://{owner.lower()}.github.io/{name}/"


GITHUB_PAGE_URL = os.environ.get("GITHUB_PAGE_URL") or _default_page_url()


def build_listing_card_page_html(l):
    """Same content as build_listing_card_html, but as a real webpage
    card (CSS Grid/hover states available - not constrained to
    table-based email-safe markup)."""
    price_str = escape(format_price(l["price_trieu"]))
    details = []
    if l["area"]:
        details.append(f"{escape(l['area'])} m²")
    if l["bedrooms"]:
        details.append(f"{escape(l['bedrooms'])} PN")
    if l["bathrooms"]:
        details.append(f"{escape(l['bathrooms'])} WC")
    detail_str = " · ".join(details) if details else "—"
    district_str = escape(l["district"]) if l["district"] else "Không rõ quận/huyện"
    posted_str = escape(l["posted_label"]) if l["posted_label"] else "?"

    warnings = flag_suspicious(l)
    warning_html = ""
    if warnings:
        warning_text = escape("Cần kiểm tra: " + "; ".join(warnings))
        warning_html = f'<div class="warn">{warning_text}</div>'

    images = l.get("images") or ([l["image_url"]] if l.get("image_url") else [])
    map_image_url = l.get("map_image_url")
    map_link = f"https://www.google.com/maps?q={l['lat']},{l['lon']}" if l.get("lat") is not None else None

    def link_for(img):
        return map_link if (map_image_url and img == map_image_url and map_link) else public_link(l)

    number_badge = f'<span class="map-number-badge">#{l["map_number"]}</span> ' if l.get("map_number") else ""
    link = public_link(l)
    if link:
        body_open = f'<a class="card-body-link" href="{escape(link)}" target="_blank" rel="noopener">'
        body_close = "</a>"
    else:
        # data-id lets tools/ban_do.py follow the listing without its address.
        body_open, body_close = (f'<div class="card-body-link" data-id="{escape(str(l.get("id", "")))}" '
                     f'data-kind="{"canho" if l.get("category") == "Căn hộ / Chung cư" else "nha"}">'), "</div>"

    if images:
        gallery_html = "".join(
            wrap_link(link_for(img), f'<img src="{escape(img)}" alt="" loading="lazy">', ' target="_blank" rel="noopener"')
            for img in images
        )
        gallery_html = f'<div class="gallery">{gallery_html}</div>'
    else:
        gallery_html = '<div class="gallery gallery-empty"></div>'

    return f"""
<div class="card">
  {gallery_html}
  {body_open}
    <div class="card-body">
      <div class="card-title">{number_badge}{escape(public_title(l))}</div>
      <div class="card-meta">{district_str} · {detail_str}</div>
      <div class="card-meta faint">đăng {posted_str}</div>
      {warning_html}
      <div class="price">{price_str}</div>
    </div>
  {body_close}
</div>"""


def build_github_page_html(listings, timestamp):
    priced = [l for l in listings if isinstance(l["price_trieu"], (int, float))]
    kpis = [("Tổng số tin", str(len(listings)))]
    for category, _ in CATEGORIES:
        cat_priced = [l for l in priced if l["category"] == category]
        if cat_priced:
            cheapest = min(cat_priced, key=lambda l: l["price_trieu"])
            kpis.append((f"{category} rẻ nhất", format_price(cheapest["price_trieu"])))
    geocoded_for_kpi = [l for l in listings if l.get("lat") is not None]
    if listings:
        kpis.append(("Có vị trí trên bản đồ", f"{len(geocoded_for_kpi)}/{len(listings)}"))
    kpi_html = "".join(
        f'<div class="kpi"><div class="kpi-value">{escape(v)}</div><div class="kpi-label">{escape(k)}</div></div>'
        for k, v in kpis
    )

    geocoded = [l for l in listings if l.get("lat") is not None]
    for i, l in enumerate(geocoded, start=1):
        l["map_number"] = i
    map_markers_json = json.dumps([
        {
            "lat": l["lat"], "lon": l["lon"], "number": l["map_number"],
            "title": public_title(l), "price": format_price(l["price_trieu"]),
            "url": public_link(l) or "", "category": l["category"],
        }
        for l in geocoded
    ], ensure_ascii=False)
    map_section = ""
    if geocoded:
        map_section = f"""
<section>
  <h2><span class="pill">Bản đồ</span> <span class="muted">{len(geocoded)}/{len(listings)} tin có vị trí - số trên bản đồ khớp với số trên mỗi tin bên dưới</span></h2>
  <div id="map"></div>
</section>
<script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.min.js"></script>
<script>
document.addEventListener('DOMContentLoaded', function() {{
  if (typeof L === 'undefined') {{
    console.error('Leaflet failed to load - map skipped, rest of page still works.');
    var mapEl = document.getElementById('map');
    if (mapEl) mapEl.outerHTML = '<p class="muted">Không tải được bản đồ (lỗi mạng) - xem danh sách bên dưới.</p>';
    return;
  }}
  const markers = {map_markers_json};
  const map = L.map('map');
  L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    maxZoom: 19,
  }}).addTo(map);
  const bounds = [];
  markers.forEach(m => {{
    const label = L.divIcon({{
      className: 'price-pin',
      html: '<div class="price-pin-label">#' + m.number + ' · ' + m.price.replace(/</g, '&lt;') + '</div><div class="price-pin-arrow"></div>',
      iconSize: null,
      iconAnchor: [0, 0],
    }});
    const marker = L.marker([m.lat, m.lon], {{icon: label}}).addTo(map);
    marker.bindPopup(
      '<strong>#' + m.number + ' - ' + m.title.replace(/</g, '&lt;') + '</strong><br>' +
      m.price + (m.url ? '<br><a href="' + m.url + '" target="_blank" rel="noopener">Xem tin</a>' : '')
    );
    bounds.push([m.lat, m.lon]);
  }});
  if (bounds.length > 0) map.fitBounds(bounds, {{padding: [30, 30]}});
}});
</script>"""

    sections = []
    for category, _ in CATEGORIES:
        cat_listings = [l for l in listings if l["category"] == category]
        if not cat_listings:
            continue
        cards = "\n".join(build_listing_card_page_html(l) for l in cat_listings)
        sections.append(f"""
<section>
  <h2><span class="pill">{escape(category)}</span> <span class="muted">{len(cat_listings)} tin · giá tăng dần</span></h2>
  <div class="grid">{cards}</div>
</section>""")
    body = map_section + "\n".join(sections) if sections else '<p class="muted">Không có tin đăng nào kỳ này.</p>'

    return f"""<!DOCTYPE html>
<html lang="vi" data-rt-toi>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Nhà & căn hộ Hà Nội</title>
<script>
  // Same light/dark choice as the other tuongphanbase pages, else the system's.
  (function(){{
    let t = null; try{{ t = localStorage.getItem('fleet_theme'); }}catch(e){{}}
    document.documentElement.setAttribute('data-theme', t || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
  }})();
</script>
<link rel="stylesheet" href="../emailer-dashboard/theme.css">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css">
<style>
  /* Colours, fonts and the app bar come from ../emailer-dashboard/theme.css, shared by every page. */
  #map {{ height:420px; border-radius:var(--radius-lg); border:1px solid var(--border); z-index:0; }}
  .price-pin {{ background:transparent; border:none; }}
  .price-pin-label {{
    position:absolute; transform:translate(-50%, -100%);
    background:var(--brand); color:#fff; font-weight:600; font-size:12px;
    padding:3px 7px; border-radius:4px; white-space:nowrap; font-variant-numeric:tabular-nums;
  }}
  .price-pin-arrow {{
    position:absolute; transform:translate(-50%, -2px);
    width:0; height:0; border-left:5px solid transparent; border-right:5px solid transparent;
    border-top:6px solid var(--brand);
  }}
  .wrap {{ max-width:1100px; margin:0 auto; padding:20px 24px 48px; }}
  .kpi-strip {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(170px, 1fr)); background:var(--bg); border:1px solid var(--border); border-radius:var(--radius-lg); margin-bottom:24px; }}
  .kpi {{ padding:12px 16px; border-left:1px solid var(--border); }}
  .kpi:first-child {{ border-left:none; }}
  .kpi-value {{ font-size:18px; font-weight:600; font-variant-numeric:tabular-nums; }}
  .kpi-label {{ font-size:12px; color:var(--text-secondary); margin-top:2px; }}
  h2 {{ font-size:15px; font-weight:600; margin:0 0 12px; display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; }}
  .pill {{ font-weight:600; }}
  .muted {{ color:var(--text-secondary); font-weight:400; font-size:13px; }}
  section {{ margin-bottom:32px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:12px; }}
  .card {{ display:block; background:var(--bg); border:1px solid var(--border); border-radius:var(--radius-lg); overflow:hidden; }}
  .card:hover {{ border-color:var(--border-strong); }}
  .card-body-link {{ display:block; text-decoration:none; color:inherit; }}
  .gallery {{ display:flex; overflow-x:auto; scroll-snap-type:x mandatory; background:var(--surface-alt); }}
  .gallery a {{ flex:0 0 100%; display:block; scroll-snap-align:start; }}
  .gallery img {{ height:180px; width:100%; object-fit:cover; display:block; }}
  .gallery-empty {{ height:120px; }}
  .card-body {{ padding:12px 14px 14px; }}
  .card-title {{ font-weight:600; font-size:14px; line-height:1.4; margin-bottom:4px; }}
  .map-number-badge {{
    display:inline-block; background:var(--brand); color:#fff; font-size:11px; font-weight:600;
    padding:0 6px; border-radius:4px; vertical-align:1px; margin-right:2px; font-variant-numeric:tabular-nums;
  }}
  .card-meta {{ color:var(--text-secondary); font-size:13px; line-height:1.5; }}
  .card-meta.faint {{ color:var(--text-tertiary); font-size:12px; }}
  .warn {{ background:var(--warning-tint); color:var(--warning); font-size:12px; font-weight:500; padding:6px 10px; border-radius:var(--radius-md); margin-top:8px; }}
  .price {{
    margin-top:8px; display:inline-block; background:var(--success-tint); color:var(--success);
    font-weight:600; font-size:14px; padding:2px 10px; border-radius:var(--radius-pill); font-variant-numeric:tabular-nums;
  }}
  footer {{ color:var(--text-tertiary); font-size:12px; margin-top:32px; line-height:1.6; }}
  @media (max-width:640px) {{
    .wrap {{ padding:16px 16px 40px; }}
    .kpi {{ border-left:none; border-top:1px solid var(--border); }}
    .kpi:first-child {{ border-top:none; }}
  }}
</style>
<link rel="stylesheet" href="/retro/retro.css?v=3">
<script src="/retro/retro.js?v=3" defer></script>
</head>
<body>
<header class="appbar">
  <a class="appbar-name" href="../emailer-dashboard/">tuongphanbase</a>
  <nav class="appbar-tabs" aria-label="Trang">
    <a href="../emailer-dashboard/">Bot</a>
    <a href="../emailer-dashboard/prices.html">Giá hôm nay</a>
    <a href="../emailer-dashboard/projects.html">Dự án</a>
  </nav>
</header>
<div class="wrap">
  <div class="page-head">
    <div>
      <h1>Nhà & căn hộ Hà Nội</h1>
      <div class="page-sub">Cập nhật {escape(timestamp)} · {len(listings)} tin đăng</div>
    </div>
  </div>
  <div class="kpi-strip">{kpi_html}</div>
  <section id="history" hidden></section>
  {body}
  <footer>
    Nguồn: từng tin đăng thực tế trên Mogi.vn (không phải giá trung bình) · Trang tự động, chỉ mang tính tham khảo, không phải lời khuyên đầu tư.
  </footer>
</div>
<script src="../emailer-dashboard/botchart.js"></script>
<script>if(window.BotChart) BotChart.mount(document.getElementById('history'), {{repo: 'house-price-emailer'}});</script>
</body>
</html>"""


def build_chart_html(chart):
    """The price-history chart as a card, on white in dark mode too because the image is."""
    if not chart:
        return ""
    return f"""
<tr><td style="padding:14px 0 0;">
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="background:#ffffff;border:1px solid #E2E4E8;border-radius:8px;">
<tr><td style="padding:14px;">
  <div style="color:#1D2129;font-weight:600;font-size:15px;margin:0 0 8px;">Giá rao thay đổi thế nào</div>
  {chart["html"]}
</td></tr>
</table>
</td></tr>"""


def build_html(listings, timestamp, chart=None):
    if not listings:
        body = """
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" class="email-card" style="background:#ffffff;border:1px solid #E2E4E8;border-radius:8px;">
<tr><td style="padding:20px;color:#596170;font-size:14px;">Không lấy được tin đăng nào kỳ này. Kiểm tra trực tiếp nguồn hoặc xem log để biết chi tiết.</td></tr>
</table>"""
    else:
        sections = []
        for category, _ in CATEGORIES:
            cat_listings = [l for l in listings if l["category"] == category]
            if not cat_listings:
                continue
            cards = "\n".join(build_listing_card_html(l) for l in cat_listings)
            sections.append(f"""
<table role="presentation" cellpadding="0" cellspacing="0" style="margin:24px 0 10px;">
<tr>
  <td class="email-text" style="color:#1D2129;font-weight:600;font-size:16px;">{escape(category)}</td>
  <td class="email-muted" style="padding-left:8px;color:#596170;font-size:13px;">{len(cat_listings)} tin · giá tăng dần</td>
</tr>
</table>
{cards}""")
        body = "\n".join(sections)

    return f"""\
<html>
<head>
<meta charset="utf-8">
<meta name="color-scheme" content="light dark">
<style>
  @media (prefers-color-scheme: dark) {{
    .email-bg {{ background:#121316 !important; }}
    .email-card {{ background:#1B1D21 !important; border-color:#2F3238 !important; }}
    .email-text {{ color:#E8EAED !important; }}
    .email-muted {{ color:#A3A9B3 !important; }}
  }}
</style>
</head>
<body style="margin:0; padding:0; background:#F4F5F7; font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica Neue,Arial,sans-serif; color:#1D2129;" class="email-bg">
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" class="email-bg" style="background:#F4F5F7;padding:24px 12px;">
<tr><td align="center">
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:640px;text-align:left;">
<tr><td style="padding-bottom:4px;">
  <div class="email-text" style="margin:0;color:#1D2129;font-size:20px;font-weight:600;line-height:1.3;">Nhà & căn hộ Hà Nội</div>
  <p class="email-muted" style="margin:2px 0 0;color:#596170;font-size:13px;">Cập nhật {escape(timestamp)} · {len(listings)} tin đăng ·
    <a href="{escape(GITHUB_PAGE_URL)}" style="color:#3B5BDB;">Xem đầy đủ, ảnh rõ hơn</a>
  </p>
</td></tr>{build_chart_html(chart)}
<tr><td>
{body}
</td></tr>
<tr><td class="email-muted" style="padding:16px 4px 0;color:#6E7581;font-size:12px;line-height:1.6;">
Nguồn: từng tin đăng thực tế trên Mogi.vn (không phải giá trung bình) · Email tự động, chỉ mang tính tham khảo, không phải lời khuyên đầu tư.
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


def build_plain_text(listings, timestamp, chart=None):
    lines = [f"Tin dang ban nha & can ho Ha Noi - cap nhat {timestamp}", f"{len(listings)} tin dang",
             f"Xem day du (anh ro hon): {GITHUB_PAGE_URL}", ""]
    if chart:
        lines += ["Giá rao thay đổi thế nào:"] + chart["text"] + [""]
    for category, _ in CATEGORIES:
        cat_listings = [l for l in listings if l["category"] == category]
        if not cat_listings:
            continue
        lines.append(f"=== {category} ({len(cat_listings)} tin) - sap xep theo gia tang dan ===")
        for l in cat_listings:
            details = []
            if l["area"]:
                details.append(f"{l['area']} m2")
            if l["bedrooms"]:
                details.append(f"{l['bedrooms']} PN")
            if l["bathrooms"]:
                details.append(f"{l['bathrooms']} WC")
            detail_str = ", ".join(details) if details else "—"
            district_str = l["district"] or "Khong ro quan/huyen"
            posted_str = l["posted_label"] or "?"
            lines.append(f"  {public_title(l)}")
            lines.append(f"    {district_str} | {detail_str} | {format_price(l['price_trieu'])} | dang {posted_str}")
            if public_link(l):
                lines.append(f"    {public_link(l)}")
            warnings = flag_suspicious(l)
            if warnings:
                lines.append(f"    !! CAN KIEM TRA: {'; '.join(warnings)}")
        lines.append("")
    return "\n".join(lines)


def resolve_timestamp():
    timezone_name = os.environ.get("TIMEZONE", "Asia/Ho_Chi_Minh")
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(timezone_name))
    except Exception:
        now = datetime.now()
    return now, now.strftime("%H:%M %d/%m/%Y")


LISTINGS_JSON_PATH = os.path.join(EMAIL_DIR, "listings.json")
AI_PROMPT_PATH = os.path.join(EMAIL_DIR, "ai_prompt.txt")
AI_RESPONSE_PATH = os.path.join(EMAIL_DIR, "ai_response.json")
AI_VERDICTS = {"ok", "reject"}


def build_ai_prompt(listings):
    """Builds the prompt file for the AI review step (run as a separate
    GitHub Actions step calling Copilot CLI directly - see workflow).
    Asks for a strict JSON verdict per listing so apply_ai_verdicts() can
    parse it without needing to understand free-form text.
    """
    compact = [
        {
            "id": l["id"],
            "title": l["title"],
            "district": l["district"],
            "area_m2": l["area"],
            "price": format_price(l["price_trieu"]),
            "listing_text": l.get("raw_snippet", ""),
        }
        for l in listings
    ]
    prompt = f"""You are reviewing a list of Hanoi real-estate listings scraped from a
property site. For EACH listing, decide if it is a genuine, normal house
or apartment FOR SALE in Hanoi at a plausible price, or if it should be
rejected because it is:
- a "chung cư mini" / mini-apartment / subdivided-room listing (any wording,
  not just the literal words "mini" or "CCMN" - use judgment on the title)
- located outside Hanoi
- not actually a real-estate sale listing (spam, ad, duplicate, nonsense title)
- priced in a way that is clearly inconsistent with the listing's own
  description - e.g. a multi-story house with an elevator, a large frontage,
  or a large area priced at only a few hundred triệu đồng is almost always a
  data-entry error (the "price" field probably picked up the wrong number
  during scraping, or the seller mistyped it), not a real bargain. Use your
  knowledge of realistic Hanoi property prices and the "listing_text" field
  (the actual scraped description) to judge this, not just the area/price
  ratio alone - a small area with a normal price is fine, but a price wildly
  below what the description implies (floors, elevator, frontage, location)
  should be rejected even if you can't independently know the "correct" price.

Respond with ONLY a JSON array, no markdown formatting, no code fences, no
explanation before or after. Each element must be exactly:
{{"id": "<id>", "verdict": "ok" or "reject", "reason": "<short reason, max 8 words>"}}

Include every id from the input exactly once. Here is the input:

{json.dumps(compact, ensure_ascii=False)}
"""
    with open(AI_PROMPT_PATH, "w", encoding="utf-8") as f:
        f.write(prompt)


def apply_ai_verdicts(listings):
    """Reads the AI review response (if present) and drops any listing the
    AI marked "reject". Designed to fail OPEN, not closed: if the response
    file is missing, unparseable, or incomplete, this falls back to keeping
    everything as-is (the existing rule-based filters and flag_suspicious()
    remain the safety net either way) rather than blocking the whole email
    over a malformed AI response - this step's output was never verified
    against a real run, so it needs to degrade gracefully.
    """
    if not os.path.exists(AI_RESPONSE_PATH):
        print("  No AI response file found - skipping AI review step (rule-based "
              "filters and flag_suspicious() still apply).", file=sys.stderr)
        return listings

    with open(AI_RESPONSE_PATH, encoding="utf-8") as f:
        raw = f.read().strip()

    if not raw:
        print("  AI response file is empty - skipping AI review step for this run.", file=sys.stderr)
        return listings

    # Strip markdown code fences if the model wrapped its JSON in them
    # despite being asked not to - common enough to guard against.
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())

    verdicts = None
    try:
        verdicts = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        pass

    if verdicts is None:
        # Calling Copilot CLI directly (not through a wrapper action) means
        # the raw output can have banner/log text before or after the
        # actual JSON - try pulling out the first [...] array found
        # anywhere in the text as a fallback before giving up entirely.
        m = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if m:
            try:
                verdicts = json.loads(m.group(0))
            except (json.JSONDecodeError, TypeError):
                pass

    if verdicts is None:
        print(f"  WARNING: could not parse AI response as JSON - skipping AI "
              f"review step for this run. Raw response (first 300 chars): {raw[:300]!r}",
              file=sys.stderr)
        return listings

    if not isinstance(verdicts, list):
        print(f"  WARNING: AI response parsed as JSON but wasn't the expected list-of-objects "
              f"shape - skipping AI review step for this run.", file=sys.stderr)
        return listings

    # The prompt contains seller-written listing text, so the response can
    # be steered by a prompt injection. Only trust the narrow shape we asked
    # for: a known listing id (as a string) with verdict "ok" or "reject".
    # Anything else (unknown ids, other verdicts, non-string fields, repeat
    # entries for an id already decided) is ignored, so the worst a hostile
    # response can do is keep or drop listings we already had.
    known_ids = {l["id"] for l in listings}
    verdict_by_id = {}
    ignored = 0
    for v in verdicts:
        if not isinstance(v, dict):
            ignored += 1
            continue
        lid, verdict = v.get("id"), v.get("verdict")
        if (not isinstance(lid, str) or lid not in known_ids or lid in verdict_by_id
                or not isinstance(verdict, str) or verdict.strip().lower() not in AI_VERDICTS):
            ignored += 1
            continue
        reason = v.get("reason")
        # Reasons are only ever printed to the log - keep them short and on
        # one line so they can't fake a GitHub Actions "::command::" line.
        reason = re.sub(r"[\x00-\x1f\x7f]+", " ", reason)[:80] if isinstance(reason, str) else ""
        verdict_by_id[lid] = {"verdict": verdict.strip().lower(), "reason": reason}
    if ignored:
        print(f"  Note: ignored {ignored} malformed/unknown entr{'y' if ignored == 1 else 'ies'} "
              f"in the AI response.", file=sys.stderr)

    rejected = []
    kept = []
    for l in listings:
        v = verdict_by_id.get(l["id"])
        if v and v["verdict"] == "reject":
            rejected.append((l, v["reason"]))
        else:
            kept.append(l)

    if rejected:
        print(f"  AI review rejected {len(rejected)} listing(s):", file=sys.stderr)
        for l, reason in rejected[:10]:
            print(f"    [{l['category']}] {format_price(l['price_trieu'])} - {l['title'][:50]} - {reason}",
                  file=sys.stderr)
        if len(rejected) > 10:
            print(f"    ... and {len(rejected) - 10} more", file=sys.stderr)

    unmatched = len(listings) - len(verdict_by_id.keys() & {l["id"] for l in listings})
    if unmatched:
        print(f"  Note: AI response didn't cover {unmatched} listing(s) - those were kept "
              f"(fails open).", file=sys.stderr)

    return kept


def cmd_prepare():
    """Phase 1: fetch listings, apply the existing rule-based filters, and
    write listings.json + the AI review prompt. Run cmd_build after an
    external AI review step has (optionally) written ai_response.json.
    """
    if os.path.exists(EMAIL_DIR):
        for f in os.listdir(EMAIL_DIR):
            os.remove(os.path.join(EMAIL_DIR, f))
    os.makedirs(EMAIL_DIR, exist_ok=True)

    listings = fetch_all_listings()

    implausible = [
        l for l in listings
        if isinstance(l["price_trieu"], (int, float)) and l["price_trieu"] < MIN_PLAUSIBLE_PRICE_TRIEU
    ]
    if implausible:
        print(f"  Dropping {len(implausible)} listing(s) with implausible price "
              f"(< {MIN_PLAUSIBLE_PRICE_TRIEU} triệu - likely seller data-entry error, "
              f"not a real sale price):", file=sys.stderr)
        for l in implausible[:10]:
            print(f"    [{l['category']}] {format_price(l['price_trieu'])} - {l['title'][:60]}", file=sys.stderr)
        if len(implausible) > 10:
            print(f"    ... and {len(implausible) - 10} more", file=sys.stderr)
    listings = [l for l in listings if l not in implausible]

    if MAX_LISTING_AGE_DAYS > 0:
        today = datetime.now().date()
        cutoff = today - timedelta(days=MAX_LISTING_AGE_DAYS)
        too_old = [
            l for l in listings
            if l["posted_date"] and date.fromisoformat(l["posted_date"]) < cutoff
        ]
        if too_old:
            print(f"  Dropping {len(too_old)} listing(s) posted more than "
                  f"{MAX_LISTING_AGE_DAYS} day(s) ago (price may be stale):", file=sys.stderr)
            for l in too_old[:10]:
                print(f"    [{l['category']}] posted {l['posted_label']} - {l['title'][:60]}", file=sys.stderr)
            if len(too_old) > 10:
                print(f"    ... and {len(too_old) - 10} more", file=sys.stderr)
        listings = [l for l in listings if l not in too_old]

    if MAX_PRICE_TRIEU > 0:
        over_budget = [
            l for l in listings
            if not (isinstance(l["price_trieu"], (int, float)) and l["price_trieu"] <= MAX_PRICE_TRIEU)
        ]
        if over_budget:
            print(f"  Dropping {len(over_budget)} listing(s) over budget or with unconfirmed price "
                  f"(ceiling: {format_price(MAX_PRICE_TRIEU)}):", file=sys.stderr)
            for l in over_budget[:10]:
                print(f"    [{l['category']}] {format_price(l['price_trieu'])} - {l['title'][:60]}", file=sys.stderr)
            if len(over_budget) > 10:
                print(f"    ... and {len(over_budget) - 10} more", file=sys.stderr)
        listings = [l for l in listings if l not in over_budget]

    listings = sort_listings_by_price(listings)
    print(f"Total parsed after rule-based filters: {len(listings)} listing(s).")

    priced = [l for l in listings if l["price_trieu"] is not None]
    if listings and len(priced) / len(listings) < 0.5:
        print(
            f"  WARNING: only {len(priced)}/{len(listings)} listings had a parseable price - "
            "Mogi may have changed its price text format. Check parse_price_trieu().",
            file=sys.stderr,
        )

    with open(LISTINGS_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(listings, f, ensure_ascii=False)
    build_ai_prompt(listings)
    print(f"Wrote {len(listings)} listing(s) to {LISTINGS_JSON_PATH} and the AI review "
          f"prompt to {AI_PROMPT_PATH}. Run the AI review step (see README), then run "
          f"'build'.")


OG_IMAGE_RE = re.compile(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', re.IGNORECASE)
# Broad scan (not tied to any specific DOM structure) for any Mogi CDN
# image URL appearing anywhere in the page - catches gallery photos even
# if they're loaded into the DOM via JavaScript after page load (a strict
# <img src=...> scrape would miss those, but if the URLs are embedded
# anywhere in the raw HTML/JS - e.g. in a hydration data blob - this
# still finds them as plain text).
GALLERY_IMAGE_RE = re.compile(r'https://cloud\.mogi\.vn/images/[^\s"\'<>\\]+\.(?:jpg|jpeg|png|webp)', re.IGNORECASE)
MAX_IMAGES_PER_LISTING = 6
DETAIL_PAGE_REQUEST_DELAY = 0.5


GEOCODE_REQUEST_DELAY = 1.0  # Nominatim usage policy requires max 1 req/sec
GEOCODE_HEADERS = {
    # Nominatim's usage policy requires a real identifying User-Agent
    # (not a browser UA) - see https://operations.osmfoundation.org/policies/nominatim/
    "User-Agent": "hanoi-house-price-emailer/1.0 (personal hobby project)"
}
_geocode_cache = {}


MAP_TILE_ZOOM = 12  # lower = more zoomed out, shows relative position in Hanoi
MAP_TILES_DIR = "docs/maps"
# OSM's tile usage policy requires a valid identifying User-Agent and asks
# that bulk/automated use be kept light - see
# https://operations.osmfoundation.org/policies/tiles/. Fetching one tile
# per listing (not a multi-tile mosaic) with a real delay between requests
# is meant to stay well within "light personal use."
TILE_REQUEST_DELAY = 1.0
MARKER_COLOR = (220, 38, 38)  # red, matches the pin color used elsewhere


def deg2tile(lat, lon, zoom):
    """Standard Web Mercator slippy-map tile math. Returns
    (xtile, ytile, px, py) - the tile containing (lat, lon), plus the
    pixel position of that exact point within the 256x256 tile image."""
    lat_rad = math.radians(lat)
    n = 2.0 ** zoom
    xtile_f = (lon + 180.0) / 360.0 * n
    ytile_f = (1.0 - math.log(math.tan(lat_rad) + 1 / math.cos(lat_rad)) / math.pi) / 2.0 * n
    xtile, ytile = int(xtile_f), int(ytile_f)
    px = int((xtile_f - xtile) * 256)
    py = int((ytile_f - ytile) * 256)
    return xtile, ytile, px, py


def build_map_image(lat, lon, listing_id, label="Hà Nội"):
    """Fetches a single OSM tile covering (lat, lon), draws a marker at
    the precise pixel position plus a text label (district name, falls
    back to "Hà Nội"), and saves it to MAP_TILES_DIR. Returns the
    relative path (e.g. 'maps/123.png') on success, None on any failure -
    a missing map image for one listing shouldn't break the whole build.
    Uses tile.openstreetmap.org directly (the standard, heavily-used OSM
    tile infrastructure - the same servers the interactive Leaflet map
    already relies on) instead of a third-party "static map" script,
    since staticmap.openstreetmap.de was confirmed to have a real history
    of outages (see conversation/commit history for the research).

    The label exists because at MAP_TILE_ZOOM's city-scale view, the tile
    itself only shows local street/ward names (e.g. "Xuân Đỉnh", "Mai
    Dịch") with nothing confirming it's Hanoi to someone who doesn't
    already recognize those names - a real point of confusion a user
    raised. Drawing the label directly onto the image fixes that
    regardless of which specific area the tile happens to show.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        print("    Pillow not installed - run 'pip install Pillow' (see requirements.txt). "
              "Skipping map image generation.", file=sys.stderr)
        return None

    xtile, ytile, px, py = deg2tile(lat, lon, MAP_TILE_ZOOM)
    tile_url = f"https://tile.openstreetmap.org/{MAP_TILE_ZOOM}/{xtile}/{ytile}.png"
    try:
        resp = requests.get(tile_url, headers=GEOCODE_HEADERS, timeout=10)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"    failed to fetch map tile for listing {listing_id}: {e}", file=sys.stderr)
        return None

    try:
        img = Image.open(io.BytesIO(resp.content)).convert("RGB")
        draw = ImageDraw.Draw(img)

        # PIL's built-in default font has no glyphs for Vietnamese
        # diacritics (renders as tofu boxes - confirmed by testing). DejaVu
        # Sans has full coverage and ships with fonts-dejavu-core, commonly
        # preinstalled on Ubuntu (GitHub Actions' runner OS) - but that's
        # not guaranteed on every image, so this tries a couple of common
        # paths and falls back to PIL's default (readable for the price
        # pins elsewhere, which are ASCII/numeric) rather than crashing.
        font = None
        for font_path in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ):
            try:
                font = ImageFont.truetype(font_path, 15)
                break
            except OSError:
                continue
        if font is None:
            print("    DejaVu Sans font not found - falling back to PIL's default font "
                  "(Vietnamese diacritics may not render correctly).", file=sys.stderr)
            try:
                font = ImageFont.load_default(size=15)
            except TypeError:
                font = ImageFont.load_default()

        text = label or "Hà Nội"
        text_bbox = draw.textbbox((0, 0), text, font=font)
        text_w, text_h = text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1]
        pad = 5
        box_w, box_h = text_w + pad * 2, text_h + pad * 2

        # Place the label in the quadrant opposite the marker - without
        # this, a label fixed to one corner could have its opaque
        # background fully paint over (hide) a marker that happened to
        # land in that same corner. Confirmed this actually happens with
        # a real coordinate before adding this fix.
        label_on_left = not (px < 128)
        label_on_top = not (py < 128)
        box_x = 4 if label_on_left else 256 - box_w - 4
        box_y = 4 if label_on_top else 256 - box_h - 4
        box = [box_x, box_y, box_x + box_w, box_y + box_h]
        draw.rectangle(box, fill=(255, 255, 255, 230))
        draw.rectangle(box, outline=(200, 200, 200), width=1)
        draw.text((box_x + pad, box_y + pad - text_bbox[1]), text, fill=(30, 30, 30), font=font)

        # Marker drawn AFTER the label so it's always visible on top,
        # even in the (now rare, opposite-quadrant) case they'd still
        # end up close together.
        r = 7
        draw.ellipse([px - r, py - r, px + r, py + r], fill=MARKER_COLOR, outline=(255, 255, 255), width=2)

        os.makedirs(MAP_TILES_DIR, exist_ok=True)
        rel_path = f"maps/{listing_id}.png"
        img.save(os.path.join("docs", rel_path))
        return rel_path
    except Exception as e:
        print(f"    failed to compose map image for listing {listing_id}: {e}", file=sys.stderr)
        return None


# Hoàn Kiếm Lake, the traditional/commonly-cited center of Hanoi.
# Coordinates per Wikipedia's cited DMS (21°01'44"N 105°51'09"E).
HANOI_CENTER_LAT, HANOI_CENTER_LON = 21.02889, 105.85250
# 13 km (was 10) so Huyện Thanh Trì and its new communes (10-13 km from
# the lake, per tools/check_districts.py) can make it into the email.
MAX_DISTANCE_FROM_CENTER_KM = 13


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0  # Earth's radius in km
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def geocode_address(address):
    """Geocodes a Vietnamese address to (lat, lon) using OpenStreetMap's
    free Nominatim service - no API key needed. Returns None on any
    failure (no match, network error, rate limit) rather than raising,
    since a missing pin for one listing shouldn't break the whole map.
    Not verified against a real GitHub Actions run yet.
    """
    if address in _geocode_cache:
        return _geocode_cache[address]
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": address, "format": "json", "limit": 1, "countrycodes": "vn"},
            headers=GEOCODE_HEADERS,
            timeout=10,
        )
        resp.raise_for_status()
        results = resp.json()
        if not results:
            _geocode_cache[address] = None
            return None
        latlon = (float(results[0]["lat"]), float(results[0]["lon"]))
        _geocode_cache[address] = latlon
        return latlon
    except (requests.RequestException, ValueError, KeyError, IndexError) as e:
        print(f"    geocoding failed for {address!r}: {e}", file=sys.stderr)
        _geocode_cache[address] = None
        return None


def fetch_listing_images(url):
    """Fetches a listing's own detail page and returns a list of image
    URLs (og:image first - confirmed reliably present on every listing -
    followed by any other gallery photos found via the broad CDN-URL
    scan, deduplicated, capped at MAX_IMAGES_PER_LISTING). Returns an
    empty list on any fetch error rather than raising, since a missing
    gallery shouldn't block the whole email.
    """
    try:
        html = fetch_page(url)
    except requests.RequestException as e:
        print(f"    failed to fetch detail page for images ({url}): {e}", file=sys.stderr)
        return []

    images = []
    og_match = OG_IMAGE_RE.search(html)
    if og_match:
        images.append(og_match.group(1))

    for m in GALLERY_IMAGE_RE.finditer(html):
        img_url = m.group(0)
        if img_url not in images:
            images.append(img_url)
        if len(images) >= MAX_IMAGES_PER_LISTING:
            break

    return images


def cmd_build():
    """Phase 2: read listings.json, apply the AI review verdict (if
    ai_response.json is present - written by the AI review workflow step),
    apply flag_suspicious() to whatever remains, fetch each remaining
    listing's photo gallery, and write the final email.
    """
    if not os.path.exists(LISTINGS_JSON_PATH):
        print(f"{LISTINGS_JSON_PATH} not found - run 'prepare' first.", file=sys.stderr)
        sys.exit(1)
    with open(LISTINGS_JSON_PATH, encoding="utf-8") as f:
        listings = json.load(f)

    listings = apply_ai_verdicts(listings)
    print(f"Total after AI review: {len(listings)} listing(s).")
    fetched_any = bool(listings)

    # Price drops first, against every listing seen in the last
    # PRICE_HISTORY_MAX_AGE_DAYS: a listing already emailed whose price fell
    # is worth sending again.
    price_history = load_price_history()
    history = market_history.load()
    market_history.record_prices(history, listings, dict(price_history), _today_str())
    drops_found = 0
    for l in listings:
        prev = price_history.get(l["id"])
        price_now = l["price_trieu"]
        if (
            prev is not None
            and isinstance(prev.get("price_trieu"), (int, float))
            and isinstance(price_now, (int, float))
            and price_now < prev["price_trieu"]
        ):
            l["price_drop"] = {"previous": prev["price_trieu"], "current": price_now}
            drops_found += 1
        if isinstance(price_now, (int, float)):
            price_history[l["id"]] = {"price_trieu": price_now, "last_seen": _today_str()}
    known = save_price_history(price_history)
    if drops_found:
        print(f"  {drops_found} listing(s) have a lower price than last seen (shown with ▼ in the email).")

    # Don't repeat a listing emailed in the last REPEAT_AFTER_DAYS days,
    # across runs and days, unless its price dropped since.
    recently_sent = load_recently_sent()
    repeats = [l for l in listings if l["id"] in recently_sent and not l.get("price_drop")]
    if repeats:
        print(f"  Excluding {len(repeats)} listing(s) already sent in the last {REPEAT_AFTER_DAYS} days:",
              file=sys.stderr)
        for l in repeats[:10]:
            print(f"    [{l['category']}] {format_price(l['price_trieu'])} - {l['title'][:50]}", file=sys.stderr)
        if len(repeats) > 10:
            print(f"    ... and {len(repeats) - 10} more", file=sys.stderr)
    repeat_ids = {l["id"] for l in repeats}
    listings = [l for l in listings if l["id"] not in repeat_ids]
    print(f"Total after excluding recent repeats: {len(listings)} listing(s).")

    print(f"Geocoding {len(listings)} listing(s) via Nominatim (free, ~1 req/sec) ...")
    for i, l in enumerate(listings):
        if i > 0:
            time.sleep(GEOCODE_REQUEST_DELAY)
        latlon = geocode_address(l["address"])
        l["lat"], l["lon"] = latlon if latlon else (None, None)
    geocoded_count = sum(1 for l in listings if l["lat"] is not None)
    print(f"  Geocoded {geocoded_count}/{len(listings)} listing(s).")

    # Only keep listings CONFIRMED within MAX_DISTANCE_FROM_CENTER_KM of
    # central Hanoi - a listing that failed to geocode can't be confirmed
    # either way, so it's excluded too rather than assumed to pass.
    too_far = []
    for l in listings:
        if l["lat"] is None:
            too_far.append(l)
            continue
        dist = haversine_km(HANOI_CENTER_LAT, HANOI_CENTER_LON, l["lat"], l["lon"])
        l["distance_from_center_km"] = round(dist, 1)
        if dist > MAX_DISTANCE_FROM_CENTER_KM:
            too_far.append(l)
    if too_far:
        print(f"  Dropping {len(too_far)} listing(s) beyond {MAX_DISTANCE_FROM_CENTER_KM}km from "
              f"central Hanoi (or unconfirmed - geocoding failed):", file=sys.stderr)
        for l in too_far[:10]:
            dist_str = f"{l['distance_from_center_km']}km" if l.get("distance_from_center_km") is not None else "unknown"
            print(f"    [{l['category']}] {dist_str} - {l['title'][:50]}", file=sys.stderr)
        if len(too_far) > 10:
            print(f"    ... and {len(too_far) - 10} more", file=sys.stderr)
    listings = [l for l in listings if l not in too_far]
    print(f"Total within {MAX_DISTANCE_FROM_CENTER_KM}km of central Hanoi: {len(listings)} listing(s).")

    # The homes left out as repeats passed the distance check when they were emailed.
    counts = {}
    for l in listings + repeats:
        counts[l["category"]] = counts.get(l["category"], 0) + 1
    market_history.record_counts(history, counts, _today_str())
    market_history.prune(history, known, _today_str())
    market_history.save(history)
    ceiling = f" dưới {format_price(MAX_PRICE_TRIEU)}" if MAX_PRICE_TRIEU > 0 else ""
    market_history.save_page(os.path.join("docs", "chart.json"), history, listings + repeats,
                             [cat for cat, _ in CATEGORIES], ceiling, _today_str())

    # Listings were fetched but every one was already sent (or filtered out):
    # send nothing and leave the GitHub Page showing the last listings,
    # instead of an empty "0 tin" email and an empty page. When nothing could
    # be fetched at all, 'prepare' has already left an error note for the
    # emailer dashboard, so no empty email goes out either.
    if not fetched_any:
        print("No listings this run - nothing to send; the GitHub Page keeps the last listings.")
        with open(os.path.join(EMAIL_DIR, "meta.json"), "w") as f:
            json.dump({"send": False}, f)
        return
    if not listings:
        print("No new listings since the last email - nothing to send; the GitHub Page keeps the last listings.")
        with open(os.path.join(EMAIL_DIR, "meta.json"), "w") as f:
            json.dump({"send": False}, f)
        return

    print(f"Fetching photo galleries for {len(listings)} listing(s) (up to "
          f"{MAX_IMAGES_PER_LISTING} each) ...")
    for i, l in enumerate(listings):
        if i > 0:
            time.sleep(DETAIL_PAGE_REQUEST_DELAY)
        l["images"] = fetch_listing_images(l["url"])
    total_images = sum(len(l["images"]) for l in listings)
    no_image_count = sum(1 for l in listings if not l["images"])
    print(f"  Got {total_images} image(s) total ({no_image_count} listing(s) with none found).")

    to_map = [l for l in listings if l["lat"] is not None]

    # Clean up map images from previous runs before generating new ones -
    # listing IDs differ run to run (different listings pass the filters
    # each time), so without this docs/maps/ would just grow forever and
    # never shrink, bloating the repo over time.
    if os.path.isdir(MAP_TILES_DIR):
        current_ids = {l["id"] for l in to_map}
        removed = 0
        for fname in os.listdir(MAP_TILES_DIR):
            if fname.endswith(".png") and fname[:-4] not in current_ids:
                os.remove(os.path.join(MAP_TILES_DIR, fname))
                removed += 1
        if removed:
            print(f"  Removed {removed} stale map image(s) from previous run(s).")

    print(f"Generating {len(to_map)} map image(s) from OSM tiles (~1 req/sec) ...")
    map_ok = 0
    for i, l in enumerate(to_map):
        if i > 0:
            time.sleep(TILE_REQUEST_DELAY)
        label = f"{l['district']}, Hà Nội" if l.get("district") else "Hà Nội"
        rel_path = build_map_image(l["lat"], l["lon"], l["id"], label=label)
        if rel_path:
            map_ok += 1
            map_url = GITHUB_PAGE_URL.rstrip("/") + "/" + rel_path
            l["images"] = [map_url] + list(l["images"])
            l["map_image_url"] = map_url
    print(f"  Generated {map_ok}/{len(to_map)} map image(s).")

    flagged = [(l, flag_suspicious(l)) for l in listings]
    flagged = [(l, w) for l, w in flagged if w]
    if flagged:
        print(f"  {len(flagged)} listing(s) flagged for review in the email itself (shown in an amber note):",
              file=sys.stderr)
        for l, warnings in flagged[:10]:
            print(f"    [{l['category']}] {format_price(l['price_trieu'])} - {l['title'][:50]} - "
                  f"{'; '.join(warnings)}", file=sys.stderr)
        if len(flagged) > 10:
            print(f"    ... and {len(flagged) - 10} more", file=sys.stderr)

    hash_input = [{"id": l["id"], "price_trieu": l["price_trieu"]} for l in listings]
    price_hash = hash_data(hash_input)
    last_hash = load_last_hash()

    if listings and SEND_ONLY_ON_CHANGE and price_hash == last_hash:
        print("Listings unchanged since last run and SEND_ONLY_ON_CHANGE=true - skipping email.")
        with open(os.path.join(EMAIL_DIR, "meta.json"), "w") as f:
            json.dump({"send": False}, f)
        return

    now, timestamp = resolve_timestamp()
    subject = f"Tin dang nha & can ho Ha Noi - {now.strftime('%d/%m/%Y %H:%M')} ({len(listings)} tin)"
    ceiling = f" dưới {format_price(MAX_PRICE_TRIEU)}" if MAX_PRICE_TRIEU > 0 else ""
    chart = market_history.chart(history, listings, [cat for cat, _ in CATEGORIES], ceiling, _today_str())
    html_body = build_html(listings, timestamp, chart)
    text_body = build_plain_text(listings, timestamp, chart)
    page_html = build_github_page_html(listings, timestamp)

    with open(os.path.join(EMAIL_DIR, "subject.txt"), "w") as f:
        f.write(subject)
    with open(os.path.join(EMAIL_DIR, "body.html"), "w") as f:
        f.write(html_body)
    with open(os.path.join(EMAIL_DIR, "body.txt"), "w") as f:
        f.write(text_body)
    if chart["png"]:
        with open(os.path.join(EMAIL_DIR, CHART_FILE), "wb") as f:
            f.write(chart["png"])
    with open(os.path.join(EMAIL_DIR, "meta.json"), "w") as f:
        json.dump({"send": True, "listing_count": len(listings)}, f)

    os.makedirs(os.path.dirname(GITHUB_PAGE_PATH), exist_ok=True)
    with open(GITHUB_PAGE_PATH, "w", encoding="utf-8") as f:
        f.write(page_html)

    sent = dict(recently_sent)
    sent.update({l["id"]: _today_str() for l in listings})
    save_last_hash(price_hash, sent=sent)
    # Since 30/12/2026 the workflow sends no email of its own: the new
    # listings go to docs/digest.json, and emailer-dashboard's morning summary
    # lists those of the last day.
    botkit.add_digest_items(digest_items(listings), link=("Xem đầy đủ, có ảnh", GITHUB_PAGE_URL))
    print(f"Built email ({len(listings)} listings). Saved to ./{EMAIL_DIR}/ "
          f"({len(sent)} listing(s) won't be sent again for {REPEAT_AFTER_DAYS} days unless the price drops).")
    print(f"Wrote GitHub Page to {GITHUB_PAGE_PATH}")


def digest_items(listings):
    """New listings as items of the morning summary (botkit.add_digest_items)."""
    items = []
    for l in listings:
        bits = [l.get("category") or "", l.get("district") or "Không rõ quận"]
        if l.get("area"):
            bits.append(f"{l['area']} m²")
        bits.append(format_price(l["price_trieu"]))
        if l.get("price_drop"):
            bits.append("vừa giảm giá")
        items.append({"id": str(l["id"]), "title": public_title(l), "url": public_link(l) or GITHUB_PAGE_URL,
                      "meta": " · ".join(b for b in bits if b)})
    return items


def cmd_send():
    sender, app_password, recipient = botkit.require_env(
        "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "HOUSE_RECIPIENT")

    meta_path = os.path.join(EMAIL_DIR, "meta.json")
    if not os.path.exists(meta_path):
        print("No meta.json found - run 'generate' first.", file=sys.stderr)
        sys.exit(1)
    with open(meta_path) as f:
        meta = json.load(f)
    if not meta.get("send", False):
        print("Nothing to send this run (unchanged listings, or generate found none).")
        return

    draft = botkit.read_draft(EMAIL_DIR)
    images = []
    chart_path = os.path.join(EMAIL_DIR, CHART_FILE)
    if os.path.exists(chart_path):
        with open(chart_path, "rb") as f:
            images = [("housechart", f.read(), "bieu-do.png")]
    msg = botkit.build_email(draft["subject"], sender, recipient, draft["text"], draft["html"],
                             inline_images=images)
    botkit.send_email(msg, sender, app_password)
    print(f"Sent to {recipient}!")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("prepare", "build", "send"):
        print("Usage: python hanoi_house_price_emailer.py [prepare|build|send]", file=sys.stderr)
        print("  prepare - fetch listings, apply rule-based filters, write listings.json + AI prompt")
        print("  build   - apply AI review verdict (if present) and build the email")
        print("  send    - send the built email via Gmail SMTP")
        sys.exit(1)
    if sys.argv[1] == "prepare":
        cmd_prepare()
    elif sys.argv[1] == "build":
        cmd_build()
    else:
        cmd_send()


if __name__ == "__main__":
    main()
