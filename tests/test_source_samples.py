"""Run: python -m unittest discover tests

The listing parser, run against saved copies of real mogi.vn district pages
(tests/fixtures/sources/). See tests/source_samples.py.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import source_samples  # noqa: E402
from test_settings import load  # noqa: E402

emailer = load()


def district_page(district, slug, category):
    def fetch(m):
        url = f"https://mogi.vn/ha-noi/{slug}/{m.CATEGORY_URL_SUFFIX[category]}"
        chunks = m.split_listing_chunks(m.fetch_page(url))
        reasons = {}
        parsed = [m.parse_listing_chunk(lid, href, html, category, page_district=district, reasons=reasons)
                  for lid, href, html in chunks]
        return chunks, [p for p in parsed if p], reasons
    return fetch


# Name -> what to fetch. tools/capture_sources.py runs these live.
CHECKS = {
    "mogi.vn Cầu Giấy apartments": district_page("Quận Cầu Giấy", "quan-cau-giay", "Căn hộ / Chung cư"),
    "mogi.vn Cầu Giấy houses": district_page("Quận Cầu Giấy", "quan-cau-giay", "Nhà"),
    "mogi.vn Thanh Trì houses": district_page("Huyện Thanh Trì", "huyen-thanh-tri", "Nhà"),
}


class SavedSources(source_samples.SampleTestCase):
    module = emailer
    checks = CHECKS

    def assert_page(self, name):
        chunks, listings, reasons = self.run_check(name)
        self.assertGreaterEqual(len(chunks), 5, "the page gave almost no listings")
        self.assertGreater(len(listings), len(chunks) * 0.3, f"most listings dropped: {reasons}")
        for listing in listings:
            self.assertTrue(listing["url"].startswith("https://mogi.vn/"), listing["url"])
            self.assertNotEqual(listing["title"], "(không có tiêu đề)", listing["url"])
            self.assertTrue(listing["district"], listing["url"])
        priced = [l for l in listings if isinstance(l["price_trieu"], (int, float))]
        self.assertGreater(len(priced), len(listings) * 0.6, "prices not read")
        for listing in priced:
            # price_trieu is millions of VND: 100 million to 500 billion.
            self.assertTrue(100 <= listing["price_trieu"] <= 500_000, listing["price_trieu"])
        with_area = [l for l in listings if l["area"]]
        self.assertGreater(len(with_area), len(listings) * 0.5, "areas not read")
        return listings

    def test_cau_giay_apartments(self):
        self.assert_page("mogi.vn Cầu Giấy apartments")

    def test_cau_giay_houses(self):
        self.assert_page("mogi.vn Cầu Giấy houses")

    def test_thanh_tri_houses(self):
        # Known problem (Dec 21, 2026): mogi.vn sends this district's address
        # to its nationwide page, so every listing is dropped as another
        # city. Warn until the district gets a working address; any other
        # failure here still fails.
        chunks, listings, reasons = self.run_check("mogi.vn Thanh Trì houses")
        if chunks and reasons.get("other city", 0) >= len(chunks) * 0.7:
            print("::warning::mogi.vn Thanh Trì: page shows listings from all over Vietnam, "
                  "not Thanh Trì (known problem)", file=sys.stderr)
            self.skipTest("Thanh Trì page is the nationwide page (known problem)")
        self.assert_page("mogi.vn Thanh Trì houses")


if __name__ == "__main__":
    unittest.main()
