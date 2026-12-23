"""Day-by-day history of Hanoi asking prices, for the chart in the email.

The bot shows about 30 homes under the price ceiling, and which 30 changes all
the time. Their average price therefore moves when a home appears or goes
away, even if nobody changed a price: from October to December 2026 the median
house went from 109 to 62 triệu/m² only because dear listings expired. So the
chart follows two things that do mean something:

- an index of asking prices, 100 on the first day, that moves by the average
  change of the homes seen both now and before (same homes, compared with
  themselves);
- how many homes there are under the price ceiling.

A home whose own price changed also gets its own small chart.

The history is one JSON file on the house-price-state branch:

    {"days": {"2026-12-22": {"Nhà": {"index": 100.0, "count": 13}, ...}, ...},
     "homes": {"22757568": [["2026-11-10", 4960.0], ["2026-11-17", 4400.0]]}}

Until that file exists, market_history_seed.json is used: the same data for
October to December 2026, worked out from the listing pages in this repo's git
history.
"""

import json
import math
import os
import sys

import botchart

STATE_FILE = os.environ.get("MARKET_HISTORY_FILE") or "state/market_history.json"
SEED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "market_history_seed.json")

KEEP_DAYS = 400
CHART_DAYS = 90
MIN_SAME_HOMES = 5  # fewer homes than this say nothing about the market
MAX_STEP = 2        # a price that doubles or halves is a corrected typo, not a price change
CHART_HOMES = 2     # this many homes with their own chart
TITLE_LENGTH = 28


def _is_price(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def load(path=None, seed=None):
    for name in (path or STATE_FILE, seed or SEED_FILE):
        try:
            with open(name, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("days"), dict) and isinstance(data.get("homes"), dict):
                return data
        except FileNotFoundError:
            continue
        except (AttributeError, OSError, ValueError) as e:
            print(f"  could not read {name} ({e})", file=sys.stderr)
    return {"days": {}, "homes": {}}


def save(history, path=None):
    path = path or STATE_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, sort_keys=True)


def record_prices(history, listings, previous, today):
    """Move today's index by what the homes seen before did to their price.

    listings: every home of this run that passed the filters and the AI review.
    previous: the price history as it was before this run, {id: {"price_trieu",
    "last_seen"}}. Can run several times a day: each run compares with the one
    before it.
    """
    days, homes = history["days"], history["homes"]
    changes = {}
    for home in listings:
        price, before = home.get("price_trieu"), previous.get(home["id"]) or {}
        old = before.get("price_trieu")
        if not _is_price(price) or not _is_price(old) or not 1 / MAX_STEP < price / old < MAX_STEP:
            continue
        changes.setdefault(home["category"], []).append(math.log(price / old))
        if price != old:
            steps = homes.setdefault(home["id"], [[before.get("last_seen") or today, old]])
            steps.append([today, price])
    for category in {home["category"] for home in listings}:
        same = changes.get(category, [])
        last = [day[category]["index"] for _, day in sorted(days.items())
                if (day.get(category) or {}).get("index")]
        index = last[-1] if last else 100.0
        if len(same) >= MIN_SAME_HOMES:
            index *= math.exp(sum(same) / len(same))
        elif last:
            continue  # too few to compare: leave the day out instead of drawing "no change"
        days.setdefault(today, {}).setdefault(category, {})["index"] = round(index, 4)


def record_counts(history, counts, today):
    """The most homes seen in one run today, per category. The runs after the
    first can miss some when a page fails to load."""
    for category, count in counts.items():
        if count > 0:
            entry = history["days"].setdefault(today, {}).setdefault(category, {})
            entry["count"] = max(count, entry.get("count") or 0)


def prune(history, known_ids, today):
    from datetime import date, timedelta
    cutoff = (date.fromisoformat(today) - timedelta(days=KEEP_DAYS)).isoformat()
    history["days"] = {day: v for day, v in history["days"].items() if day >= cutoff}
    history["homes"] = {lid: steps for lid, steps in history["homes"].items() if lid in known_ids}


def panels(history, listings, categories, ceiling_text, today):
    """(panels, note): the price index and listing count of each category,
    then the homes in listings whose asking price changed most recently."""
    days = sorted(history["days"].items())
    panels = []
    for category in categories:
        name = category.split(" / ")[0].lower()
        for field, title, unit, decimals in (
                ("index", f"Giá rao {name}", "", 1),
                ("count", f"Số tin {name}{ceiling_text}", "tin", 0)):
            points = [(day, (v.get(category) or {}).get(field)) for day, v in days]
            panels.append(botchart.panel(title, [p for p in points if p[1]], unit=unit, decimals=decimals,
                                         days=CHART_DAYS, today=today,
                                         good="down" if field == "index" else None))
    changed = []
    for home in listings:
        steps = history["homes"].get(home["id"]) or []
        title = " ".join(home["title"].split())
        if len(title) > TITLE_LENGTH:
            title = title[:TITLE_LENGTH].rsplit(" ", 1)[0].rstrip(" ,.-–") + "…"
        panel = botchart.panel(title, steps, unit="triệu", days=CHART_DAYS, today=today, step=True, good="down")
        if panel and panel["low"] != panel["high"]:
            changed.append((steps[-1][0], panel))
    changed.sort(key=lambda c: c[0], reverse=True)
    panels += [panel for _, panel in changed[:CHART_HOMES]]
    note = ("Giá rao: ngày đầu là 100, chỉ so giá của cùng một căn với chính nó, "
            "nên tin mới đăng hay hết hạn không làm số này đổi.")
    return panels, note


def chart(history, listings, categories, ceiling_text, today):
    """botchart.email_chart()'s {"png", "html", "text"} for the email.
    listings: the homes in this email."""
    rows, note = panels(history, listings, categories, ceiling_text, today)
    return botchart.email_chart("housechart", rows, note=note)


def save_page(path, history, listings, categories, ceiling_text, today):
    """The same chart for the GitHub Page (docs/chart.json), on every run, with
    every home still listed. Written only when it changes; never stops the run."""
    try:
        rows, note = panels(history, listings, categories, ceiling_text, today)
        return botchart.save_page(path, rows, note=note)
    except Exception as e:  # noqa: BLE001
        print(f"Could not update {path}: {e}")
        return False
