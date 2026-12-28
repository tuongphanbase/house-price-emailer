"""Gom số liệu cho trang bản đồ giá nhà (docs/ban-do/).

Chỉ đọc những gì bot đã lưu, không mở mogi.vn, không gửi gì:

- docs/index.html trong lịch sử git: mỗi lần bot chạy ra một trang tin, nên các
  bản cũ cho biết tin nào có từ ngày nào, giá bao nhiêu;
- state/price_history.json trên nhánh house-price-state: lần cuối bot còn thấy
  từng tin, kể cả khi trang tin không được viết lại;
- docs/ban-do/tin.json của lần trước, để không mất gì nếu lịch sử git bị cắt.

    python tools/ban_do.py            # viết docs/ban-do/tin.json
"""

import argparse
import html
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

VN = timezone(timedelta(hours=7))
PAGE = "docs/index.html"
OUT = os.path.join("docs", "ban-do", "tin.json")
STATE_REF = "origin/house-price-state"
STATE_PATH = "state/price_history.json"

# Cùng mức với flag_suspicious() của bot: ngoài khoảng này gần như chắc là gõ nhầm.
MIN_PER_M2, MAX_PER_M2 = 15, 500
SAME_HOME_GAP = 0.05  # hai tin giống hệt nhau mà giá lệch không quá 5%: coi là một căn

# Những ngày bot đổi cách tìm. Trang ghi lại để không ai tưởng thị trường đổi.
MILESTONES = [
    {"ngay": "2026-12-22", "chu": "Bot bắt đầu tìm xa hơn, nên một số quận, huyện chỉ có tin từ ngày này."},
]

CARD_LINK = re.compile(r'class="card-body-link" href="([^"]+)"')
# A card whose address carried a phone number has no link, only the listing id.
CARD_ID = re.compile(r'class="card-body-link" data-id="(\d+)"')
CARD_META = re.compile(r'<div class="card-meta[^"]*">(.*?)</div>', re.S)
CARD_TITLE = re.compile(r'<div class="card-title">(.*?)</div>', re.S)
CARD_PRICE = re.compile(r'<div class="price">(.*?)</div>', re.S)
TAG = re.compile(r"<[^>]+>")
NUMBER_BADGE = re.compile(r"^\s*#\d+\s*")
TY = re.compile(r"(\d+(?:[.,]\d+)?)\s*tỷ(?:\s*(\d+(?:[.,]\d+)?)\s*triệu)?")
TRIEU = re.compile(r"(\d+(?:[.,]\d+)?)\s*triệu")
# Số điện thoại người bán hay viết trong tiêu đề. "(?!...)" để không nuốt giá hay diện tích.
PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[ .\-]*\d){8,10}(?!\d)")
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]+")
# Mục "Nhà" của mogi.vn có lẫn căn hộ, và giá mỗi m² của hai loại không so được với nhau.
APARTMENT = re.compile(r"căn\s*hộ|chung\s*cư|\b(?:ch)?cc\b|\bcăn\s*\d\s*(?:pn|ngủ)", re.I)


def text(fragment):
    return " ".join(html.unescape(TAG.sub(" ", fragment)).split())


def number(value):
    return float(value.replace(",", "."))


def price_trieu(label):
    m = TY.search(label)
    if m:
        return round(number(m.group(1)) * 1000 + (number(m.group(2)) if m.group(2) else 0), 1)
    m = TRIEU.search(label)
    return number(m.group(1)) if m else None


def clean_title(title):
    title = EMOJI.sub(" ", PHONE.sub(" ", NUMBER_BADGE.sub("", title)))
    return re.sub(r"\s+([,.])", r"\1", " ".join(title.split())).strip(" -–,._") or "Không có tiêu đề"


def posted_date(label, seen):
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", label)
    if m:
        d, mo, y = map(int, m.groups())
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return None
    low = label.lower()
    if "hôm nay" in low:
        return seen
    if "hôm qua" in low:
        return (date.fromisoformat(seen) - timedelta(days=1)).isoformat()
    return None


def read_page(page, seen):
    """Các tin trên một bản của trang tin, {id: tin}."""
    found = {}
    for card in page.split('<div class="card">')[1:]:
        link, title, price = CARD_LINK.search(card), CARD_TITLE.search(card), CARD_PRICE.search(card)
        bare = None if link else CARD_ID.search(card)
        meta = [text(m) for m in CARD_META.findall(card)]
        if not ((link or bare) and title and price and meta):
            continue
        url = html.unescape(link.group(1)) if link else ""
        lid = re.search(r"-id(\d+)/?$", url) if link else bare
        value = price_trieu(text(price.group(1)))
        if not lid or value is None or (link and not url.startswith("https://mogi.vn/")):
            continue
        facts = [p.strip() for p in meta[0].split("·")]
        home = {"id": lid.group(1), "url": url or None, "ten": clean_title(text(title.group(1))),
                "muc": muc(url, card), "quan": facts[0], "gia": value}
        for fact in facts[1:]:
            m = re.fullmatch(r"([\d.,]+)\s*(m²|m2|PN|WC)", fact)
            if m:
                key = {"PN": "pn", "WC": "wc"}.get(m.group(2), "dt")
                home[key] = number(m.group(1)) if key == "dt" else int(m.group(1))
        posted = posted_date(" ".join(meta[1:]), seen)
        if posted:
            home["dang"] = posted
        found[home["id"]] = home
    return found


def muc(url, card):
    """canho or nha. Without an address, the old pages' gallery links tell."""
    if url:
        return "canho" if "/mua-can-ho" in url else "nha"
    kind = re.search(r'data-kind="(canho|nha)"', card)
    return kind.group(1) if kind else ("canho" if "/mua-can-ho" in card else "nha")


def observe(homes, home, day):
    """Ghi thêm một lần thấy tin. Các lần phải theo thứ tự ngày."""
    known = homes.setdefault(home["id"], {"tu": day, "den": day, "gia": []})
    for key in ("id", "url", "ten", "muc", "quan", "dt", "pn", "wc", "dang"):
        if home.get(key) is not None:
            known[key] = home[key]
    known["den"] = max(known["den"], day)
    if not known["gia"] or known["gia"][-1][1] != home["gia"]:
        if known["gia"] and known["gia"][-1][0] == day:
            known["gia"].pop()
        if not known["gia"] or known["gia"][-1][1] != home["gia"]:
            known["gia"].append([day, home["gia"]])


def merge_old(homes, old):
    """Giữ lại những gì lần trước biết mà lịch sử git không còn."""
    for past in old.get("tin", []):
        now = homes.get(past["id"])
        if now is None:
            homes[past["id"]] = {k: past[k] for k in past if k not in ("loai", "co", "bo")}
            continue
        if past["tu"] < now["tu"]:
            earlier = [step for step in past["gia"] if step[0] < now["tu"]]
            if earlier and now["gia"] and earlier[-1][1] == now["gia"][0][1]:
                now["gia"].pop(0)
            now["gia"] = earlier + now["gia"]
            now["tu"] = past["tu"]
        now["den"] = max(now["den"], past["den"])


def add_last_seen(homes, state):
    """Lần cuối bot còn thấy tin, theo sổ giá của bot. Trả về ngày bot đọc gần nhất."""
    latest = None
    for lid, entry in state.items():
        day, price = entry.get("last_seen"), entry.get("price_trieu")
        if not day:
            continue
        latest = max(latest or day, day)
        home = homes.get(lid)
        if home and day >= home["den"]:
            home["den"] = day
            if isinstance(price, (int, float)) and home["gia"][-1][1] != price:
                home["gia"].append([day, float(price)])
    return latest


def classify(homes):
    """Loại nhà, ghi chú, và lý do không tính vào giá giữa."""
    listed = sorted(homes.values(), key=lambda h: (h["tu"], h["id"]))
    seen = []
    for home in listed:
        home.pop("bo", None)
        if PHONE.search(home.get("url", "")):  # mogi.vn chép cả số điện thoại trong tiêu đề vào đường dẫn
            del home["url"]
        home["loai"], home["co"] = home["muc"], []
        if home["muc"] == "nha" and APARTMENT.search(home["ten"]):
            home["loai"] = "canho"
            home["co"].append("muc-nha")
        price, area = home["gia"][-1][1], home.get("dt")
        if not area:
            home["bo"] = "Tin không ghi diện tích"
        elif not MIN_PER_M2 <= price / area <= MAX_PER_M2:
            home["bo"] = "Giá hoặc diện tích có vẻ gõ nhầm"
        else:
            same = ("quan", "loai", "dt", "pn", "wc", "dang")
            for other in seen:
                if all(home.get(k) == other.get(k) for k in same) and home.get("dang") \
                        and abs(price / other["gia"][-1][1] - 1) <= SAME_HOME_GAP:
                    home["bo"] = "Có vẻ là tin đăng lại của một căn đã tính"
                    break
            else:
                seen.append(home)
        if not home["co"]:
            del home["co"]
    return listed


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout


def pages_in_history():
    """(ngày giờ Việt Nam, trang tin) của mọi bản từng lưu, cũ trước."""
    rows = []
    for line in git("log", "--format=%H %ct", "--", PAGE).splitlines():
        commit, stamp = line.split()
        rows.append((int(stamp), commit))
    for stamp, commit in sorted(rows):
        try:
            page = git("show", f"{commit}:{PAGE}")
        except subprocess.CalledProcessError:
            continue  # lần đó tệp bị xóa
        yield datetime.fromtimestamp(stamp, VN).date().isoformat(), page


def build(pages, state, old):
    homes, first, last = {}, None, None
    for day, page in pages:
        found = read_page(page, day)
        if not found:
            continue
        first, last = first or day, max(last or day, day)
        for home in found.values():
            observe(homes, home, day)
    merge_old(homes, old)
    if old.get("tu"):
        first = min(first or old["tu"], old["tu"])
    latest = add_last_seen(homes, state)
    days = [d for d in (last, latest, old.get("den")) if d]
    if not homes or not days:
        raise SystemExit("Không đọc được tin nào, giữ nguyên tin.json cũ.")
    listed = classify(homes)
    keys = ("id", "url", "ten", "muc", "loai", "quan", "dt", "pn", "wc", "dang", "tu", "den", "gia", "co", "bo")
    return {"tu": first, "den": max(days), "moc": MILESTONES,
            "tin": [{k: h[k] for k in keys if h.get(k) is not None} for h in listed]}


def dump(data):
    """JSON mỗi tin một dòng, để git diff đọc được."""
    head = {k: v for k, v in data.items() if k != "tin"}
    rows = ",\n".join(json.dumps(t, ensure_ascii=False) for t in data["tin"])
    return json.dumps(head, ensure_ascii=False)[:-1] + ', "tin": [\n' + rows + "\n]}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", default=OUT)
    parser.add_argument("--state-ref", default=STATE_REF)
    args = parser.parse_args()
    try:
        state = json.loads(git("show", f"{args.state_ref}:{STATE_PATH}"))
    except (subprocess.CalledProcessError, ValueError) as e:
        print(f"Không đọc được sổ giá của bot ({e}), chỉ dùng các trang tin.", file=sys.stderr)
        state = {}
    try:
        with open(args.out, encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    data = build(pages_in_history(), state, old)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(dump(data))
    print(f"{len(data['tin'])} tin, {data['tu']} đến {data['den']}, viết vào {args.out}")


if __name__ == "__main__":
    main()
