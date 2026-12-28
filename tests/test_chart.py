"""Run: python -m unittest discover tests

The asking-price history and the chart in the email.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_settings import load  # noqa: E402

emailer = load()
import market_history as mh  # noqa: E402  (test_settings puts the repo on sys.path)

FLAT, HOUSE = "Căn hộ / Chung cư", "Nhà"


def homes(prices, category=FLAT):
    return [{"id": str(i), "category": category, "price_trieu": p, "title": f"Tin {i}"} for i, p in enumerate(prices)]


def before(prices, day="2026-12-20"):
    return {str(i): {"price_trieu": p, "last_seen": day} for i, p in enumerate(prices)}


class IndexTest(unittest.TestCase):
    def setUp(self):
        self.h = {"days": {}, "homes": {}}

    def index(self, day):
        return self.h["days"][day][FLAT]["index"]

    def test_only_the_same_homes_are_compared(self):
        mh.record_prices(self.h, homes([1000] * 5), {}, "2026-12-20")
        # Two dear homes appear: the average price jumps, the index does not move.
        mh.record_prices(self.h, homes([1000] * 5 + [5000, 5000]), before([1000] * 5), "2026-12-21")
        self.assertEqual((self.index("2026-12-20"), self.index("2026-12-21")), (100.0, 100.0))

    def test_a_price_cut_moves_the_index_and_is_kept_for_the_home(self):
        mh.record_prices(self.h, homes([1000] * 5), {}, "2026-12-20")
        mh.record_prices(self.h, homes([900] + [1000] * 4), before([1000] * 5), "2026-12-21")
        self.assertAlmostEqual(self.index("2026-12-21"), 100 * 0.9 ** 0.2, places=3)
        self.assertEqual(self.h["homes"], {"0": [["2026-12-20", 1000], ["2026-12-21", 900]]})
        # The next run that day has nothing new to add.
        mh.record_prices(self.h, homes([900] + [1000] * 4), before([900] + [1000] * 4, "2026-12-21"), "2026-12-21")
        self.assertAlmostEqual(self.index("2026-12-21"), 100 * 0.9 ** 0.2, places=3)

    def test_typos_and_tiny_samples_do_not_count(self):
        mh.record_prices(self.h, homes([1000] * 6), {}, "2026-12-20")
        mh.record_prices(self.h, homes([4000] + [1000] * 5), before([400] + [1000] * 5), "2026-12-21")
        self.assertEqual(self.index("2026-12-21"), 100.0)
        self.assertEqual(self.h["homes"], {})
        mh.record_prices(self.h, homes([900] * 3), before([1000] * 3), "2026-12-22")
        self.assertNotIn("2026-12-22", self.h["days"])

    def test_most_homes_of_the_day_are_counted(self):
        for n in (17, 3, 0):
            mh.record_counts(self.h, {FLAT: n}, "2026-12-21")
        self.assertEqual(self.h["days"]["2026-12-21"][FLAT]["count"], 17)


class FileTest(unittest.TestCase):
    def test_seed_is_used_until_there_is_a_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state", "market_history.json")
            seed = mh.load(path)
            self.assertGreaterEqual(len(seed["days"]), 40)
            self.assertEqual(seed["days"]["2026-10-07"][HOUSE], {"count": 21, "index": 100.0})
            mh.save({"days": {"2026-12-22": {}}, "homes": {}}, path)
            self.assertEqual(list(mh.load(path)["days"]), ["2026-12-22"])
            with open(path, "w") as f:
                f.write("{broken")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(mh.load(path), seed)

    def test_prune(self):
        h = {"days": {"2025-01-01": {}, "2026-12-01": {}}, "homes": {"1": [], "2": []}}
        mh.prune(h, {"2": {}}, "2026-12-22")
        self.assertEqual((list(h["days"]), list(h["homes"])), (["2026-12-01"], ["2"]))


class EmailTest(unittest.TestCase):
    """build and send, with the network replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        os.makedirs("email")
        listings = []
        for category, start in ((FLAT, 0), (HOUSE, 100)):
            for i in range(6):
                listings.append({
                    "id": str(22757568 if (category, i) == (FLAT, 0) else start + i), "url": f"https://mogi.vn/x-id{start + i}",
                    "title": f"Căn góc số {start + i} đường Lĩnh Nam", "category": category, "price_trieu": 4400.0,
                    "district": "Quận Hoàng Mai", "address": "Quận Hoàng Mai, Hà Nội", "area": "60", "bedrooms": "2",
                    "bathrooms": "1", "posted_label": "Hôm nay", "posted_date": emailer._today_str(), "image_url": None})
        with open("email/listings.json", "w", encoding="utf-8") as f:
            json.dump(listings, f)
        self.price_history = {l["id"]: {"price_trieu": 4400.0, "last_seen": emailer._today_str()} for l in listings}
        emailer.save_price_history(self.price_history)

    def build(self):
        with mock.patch.object(emailer, "geocode_address", return_value=(21.0, 105.85)), \
                mock.patch.object(emailer, "fetch_listing_images", return_value=[]), \
                mock.patch.object(emailer, "build_map_image", return_value=None), \
                mock.patch.object(emailer.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            emailer.cmd_build()

    def test_chart_in_the_email(self):
        with mock.patch.object(mh, "CHART_DAYS", 36500):
            self.build()
        with open("email/body.txt", encoding="utf-8") as f:
            text = f.read()
        self.assertIn("- Giá rao nhà: 100,0, không đổi so với 07/10", text)
        self.assertIn("- Số tin căn hộ dưới 5 tỷ: 6 tin", text)
        self.assertIn("- Căn góc số 0 đường Lĩnh Nam: 4.400 triệu, ▼ -11,3%", text)
        self.assertEqual(mh.load()["days"][emailer._today_str()][HOUSE]["count"], 6)
        if not os.path.exists("email/chart.png"):
            self.skipTest("matplotlib is not installed")
        env = {"GMAIL_ADDRESS": "a@example.com", "GMAIL_APP_PASSWORD": "x", "HOUSE_RECIPIENT": "b@example.com"}
        with mock.patch.dict(os.environ, env), mock.patch.object(emailer.botkit, "send_email") as send, \
                contextlib.redirect_stdout(io.StringIO()):
            emailer.cmd_send()
        msg = send.call_args[0][0]
        self.assertEqual([p["Content-ID"] for p in msg.walk() if p.get_content_type() == "image/png"], ["<housechart>"])

    def test_page_chart_on_every_run(self):
        with mock.patch.object(mh, "CHART_DAYS", 36500):
            self.build()
            with open("docs/chart.json", encoding="utf-8") as f:
                titles = [p["title"] for p in json.load(f)["panels"]]
            self.assertIn("Giá rao nhà", titles)
            self.assertIn("Căn góc số 0 đường Lĩnh Nam", titles)
            os.remove("docs/chart.json")
            self.build()  # nothing new to send: the page chart is still written
        with open("email/meta.json") as f:
            self.assertFalse(json.load(f)["send"])
        self.assertTrue(os.path.exists("docs/chart.json"))
        with open("docs/index.html", encoding="utf-8") as f:
            page = f.read()
        self.assertIn('<section id="history" hidden></section>', page)
        self.assertIn("{repo: 'house-price-emailer'}", page)

    def test_second_run_of_the_day_keeps_the_count_and_sends_nothing(self):
        self.build()
        self.build()
        with open("email/meta.json") as f:
            self.assertFalse(json.load(f)["send"])
        self.assertEqual(mh.load()["days"][emailer._today_str()][FLAT]["count"], 6)


if __name__ == "__main__":
    unittest.main()
