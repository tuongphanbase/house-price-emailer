import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import ban_do  # noqa: E402

PATHS = {"canho": "mua-can-ho-chung-cu", "nha": "mua-nha-hem-ngo"}


def card(lid, price, area="60", title="Bán căn", kind="canho", district="Quận Hoàng Mai", posted="01/09/2026"):
    url = f"https://mogi.vn/quan-hoang-mai/{PATHS[kind]}/tin-id{lid}"
    return (f'<div class="card"><a class="card-body-link" href="{url}"><div class="card-title">'
            f'<span class="map-number-badge">#1</span> {title}</div>'
            f'<div class="card-meta">{district} · {area} m² · 2 PN · 1 WC</div>'
            f'<div class="card-meta faint">đăng {posted}</div><div class="price">{price}</div></a></div>')


def build(pages, state=None, old=None):
    return ban_do.build([(day, "".join(cards)) for day, cards in pages], state or {}, old or {})


class BanDo(unittest.TestCase):
    def test_reads_a_card(self):
        home = build([("2026-10-07", [card("1", "4 tỷ 180 triệu", "70.5")])])["tin"][0]
        self.assertEqual((home["quan"], home["dt"], home["pn"], home["wc"], home["dang"], home["gia"]),
                         ("Quận Hoàng Mai", 70.5, 2, 1, "2026-09-01", [["2026-10-07", 4180.0]]))

    def test_title_loses_phone_numbers_and_emoji_but_keeps_prices(self):
        self.assertEqual(ban_do.clean_title("#9 🌟Căn 60m, 4 tỷ, có sổ - 090 000  0000"), "Căn 60m, 4 tỷ, có sổ")
        self.assertEqual(ban_do.clean_title("Gọi 0912.345.678 nhà 40m2"), "Gọi nhà 40m2")
        self.assertEqual(ban_do.clean_title("Nhà +84 912 345 678"), "Nhà")
        self.assertEqual(ban_do.clean_title("CT1B, 54m2, giá 3750000000"), "CT1B, 54m2, giá 3750000000")

    def test_a_link_with_a_phone_number_is_left_out(self):
        page = card("1", "4 tỷ").replace("tin-id1", "can-60m-4-ty-co-so-090-000-0000-id1") + card("2", "3 tỷ")
        tin = {t["id"]: t for t in build([("2026-10-07", [page])])["tin"]}
        self.assertNotIn("url", tin["1"])
        self.assertTrue(tin["2"]["url"].endswith("tin-id2"))

    def test_a_card_without_a_link_is_still_read(self):
        bare = card("7", "4 tỷ").replace(
            '<a class="card-body-link" href="https://mogi.vn/quan-hoang-mai/mua-can-ho-chung-cu/tin-id7">',
            '<div class="card-body-link" data-id="7" data-kind="canho">').replace("</a></div>", "</div></div>")
        home = build([("2026-12-24", [bare])])["tin"][0]
        self.assertEqual((home["id"], home["muc"], home["gia"]), ("7", "canho", [["2026-12-24", 4000.0]]))
        self.assertNotIn("url", home)

    def test_price_steps_and_last_seen(self):
        data = build([("2026-10-07", [card("1", "4 tỷ 960 triệu")]), ("2026-10-08", []),
                      ("2026-10-09", [card("1", "4 tỷ 960 triệu")]), ("2026-10-20", [card("1", "4 tỷ 400 triệu")])],
                     {"1": {"price_trieu": 4300.0, "last_seen": "2026-10-25"}, "2": {"price_trieu": 1.0, "last_seen": "2026-10-26"}})
        home = data["tin"][0]
        self.assertEqual(home["gia"], [["2026-10-07", 4960.0], ["2026-10-20", 4400.0], ["2026-10-25", 4300.0]])
        self.assertEqual((home["tu"], home["den"], data["tu"], data["den"]),
                         ("2026-10-07", "2026-10-25", "2026-10-07", "2026-10-26"))

    def test_typos_and_repeats_are_left_out_of_the_median(self):
        tin = {t["id"]: t for t in build([("2026-10-07", [
            card("1", "1 tỷ 200 triệu", "2631"), card("2", "3 tỷ"), card("3", "3 tỷ 100 triệu"),
            card("4", "3 tỷ 500 triệu")])])["tin"]}
        self.assertIn("gõ nhầm", tin["1"]["bo"])
        self.assertIn("đăng lại", tin["3"]["bo"])
        self.assertNotIn("bo", tin["2"])
        self.assertNotIn("bo", tin["4"])

    def test_apartments_under_houses_move_to_apartments(self):
        tin = {t["id"]: t for t in build([("2026-10-07", [
            card("1", "4 tỷ", title="Bán căn hộ CC Đại Thanh", kind="nha"),
            card("2", "4 tỷ", "40", title="Bán nhà ngõ Tân Mai", kind="nha")])])["tin"]}
        self.assertEqual((tin["1"]["loai"], tin["1"]["co"], tin["2"]["loai"]), ("canho", ["muc-nha"], "nha"))

    def test_running_twice_changes_nothing_and_lost_history_is_kept(self):
        pages = [("2026-10-07", [card("1", "4 tỷ"), card("2", "3 tỷ", "50")]), ("2026-10-09", [card("1", "3 tỷ 900 triệu")])]
        first = build(pages)
        self.assertEqual(build(pages, old=first), first)
        self.assertEqual(build(pages[1:], old=first), first)

    def test_no_listing_stops_instead_of_emptying_the_map(self):
        with self.assertRaises(SystemExit):
            build([("2026-10-07", [])])


if __name__ == "__main__":
    unittest.main()
