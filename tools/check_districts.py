"""Which Hanoi district pages does mogi.vn still have? Sends no email.

    python tools/check_districts.py --out districts.json

Opens the houses page of every district once and notes whether it still shows
that district. For districts without a page it lists the addresses the Hanoi
page links to for them, how many of their listings are on that page, and how
far their addresses are from the centre (the bot drops homes further than
MAX_DISTANCE_FROM_CENTER_KM or that can't be placed on the map).
"""
import argparse
import json
import os
import re
import sys
import time
from html import unescape
from urllib.parse import urljoin, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import requests  # noqa: E402

import hanoi_house_price_emailer as bot  # noqa: E402

CATEGORY = "Nhà"


def check_page(url, district):
    try:
        resp = bot.fetch_page_response(url)
    except requests.RequestException as e:
        return {"url": url, "result": "no answer", "error": f"{type(e).__name__}: {e}"[:300]}
    found = {"url": url, "opened": resp.url, "result": "ok", "listings": 0, "kept": 0}
    if bot.landed_elsewhere(resp, url):
        found["result"] = "another place"
        return found
    chunks = bot.split_listing_chunks(resp.text)
    kept = [p for p in (bot.parse_listing_chunk(*c, CATEGORY, page_district=district) for c in chunks) if p]
    found.update(listings=len(chunks), kept=len(kept),
                 addresses=sorted({p["address"] for p in kept})[:20])
    if not kept:
        found["result"] = "no listing kept"
    return found


def area_paths(html):
    """Every /ha-noi/<area>/ the site links to, to spot renamed districts."""
    paths = {urlparse(urljoin(bot.HANOI_URL, unescape(h))).path for h in re.findall(r'href="([^"\s]+)"', html)}
    return sorted(p for p in paths if p.startswith("/ha-noi/") and p.count("/") >= 3)


def distance(address):
    place = bot.geocode_address(address)
    return round(bot.haversine_km(bot.HANOI_CENTER_LAT, bot.HANOI_CENTER_LON, *place), 1) if place else None


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="districts.json")
    args = parser.parse_args()
    suffix = bot.CATEGORY_URL_SUFFIX[CATEGORY]
    report = {"districts": {}, "without_page": {}, "links_on_hanoi_page": []}
    for name, slug in bot.HANOI_DISTRICT_SLUGS:
        if slug:
            report["districts"][name] = check_page(f"{bot.HANOI_URL}/{slug}/{suffix}", name)
            time.sleep(bot.PAGE_REQUEST_DELAY_SECONDS)
    lost = [n for n, r in report["districts"].items() if r["result"] == "another place"]
    try:
        html = bot.with_sidebar(bot.fetch_page(f"{bot.HANOI_URL}/{suffix}"))
    except requests.RequestException as e:
        html = ""
        report["hanoi_page_error"] = f"{type(e).__name__}: {e}"[:300]
    report["links_on_hanoi_page"] = area_paths(html)
    on_page = [bot.parse_listing_chunk(*c, CATEGORY) for c in bot.split_listing_chunks(html)]
    for name in [n for n, slug in bot.HANOI_DISTRICT_SLUGS if not slug] + lost:
        found = {"links": [], "distance_km": {}}
        found["on_hanoi_page"] = sum(1 for p in on_page if p and p["district"] == name)
        for url in bot.area_links(html, name, suffix):
            time.sleep(bot.PAGE_REQUEST_DELAY_SECONDS)
            found["links"].append(check_page(url, name))
        for place in (name,) + bot.NEW_COMMUNES.get(name, ()):
            time.sleep(bot.GEOCODE_REQUEST_DELAY)
            found["distance_km"][place] = distance(f"{place}, Hà Nội")
        report["without_page"][name] = found

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    lines = [f"- {n}: {r['result']}, {r.get('kept', 0)}/{r.get('listings', 0)} listing(s) kept"
             for n, r in report["districts"].items()]
    for name, found in report["without_page"].items():
        lines.append(f"- **{name}** has no page. Linked from the Hanoi page: "
                     f"{', '.join(r['url'] + ' (' + r['result'] + ')' for r in found['links']) or 'nothing'}; "
                     f"on the Hanoi page itself: {found['on_hanoi_page']}; "
                     f"km from the centre: {found['distance_km']}")
    print("\n".join(lines))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### District pages\n\n" + "\n".join(lines) + "\n")
    for name in lost:
        print(f"::warning::mogi.vn sends the page of {name} to another place")


if __name__ == "__main__":
    main()
