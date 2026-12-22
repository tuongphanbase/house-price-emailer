"""One-off: why does the Huyện Thanh Trì page give other-city listings?"""
import re, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import requests
import hanoi_house_price_emailer as h

def show(url):
    try:
        r = requests.get(url, headers=h.HEADERS, timeout=30, allow_redirects=True)
    except Exception as e:
        print(f"{url}: ERROR {e}"); return ""
    t = r.text
    title = re.search(r"<title>(.*?)</title>", t, re.S)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", t, re.S)
    hist = " -> ".join(f"{x.status_code} {x.headers.get('location')}" for x in r.history)
    print(f"\n{url}\n  final {r.status_code} {r.url} [{hist}]\n  title {title.group(1).strip() if title else None}\n  h1 {re.sub('<[^>]+>','',h1.group(1)).strip() if h1 else None}")
    print(f"  'Thanh Trì' x{t.count('Thanh Trì')}  'Hồ Chí Minh' x{t.count('Hồ Chí Minh')}  'Hà Nội' x{t.count('Hà Nội')}")
    return t

for path in ["ha-noi/huyen-thanh-tri/mua-nha", "ha-noi/thanh-tri/mua-nha", "ha-noi/huyen-thanh-tri/mua-can-ho-chung-cu", "ha-noi/quan-hoang-mai/mua-nha"]:
    show("https://mogi.vn/" + path)

t = show("https://mogi.vn/ha-noi/mua-nha")
links = sorted(set(re.findall(r'href="(/[^"]*thanh-tri[^"]*)"', t)))
print("\nLinks with thanh-tri on the Hanoi page:", links[:40])
links = sorted(set(re.findall(r'href="(?:https://mogi\.vn)?(/ha-noi/[a-z0-9-]+/mua-nha)"', t)))
print("District links on the Hanoi page:", links[:80])
t = show("https://mogi.vn/ha-noi/huyen-thanh-tri/mua-nha")
addr = re.findall(r"[^<>]{0,60}(?:Hồ Chí Minh|TPHCM|Hà Nội)[^<>]{0,10}", t)
print("Address-like snippets on the Thanh Trì page:", addr[:15])
