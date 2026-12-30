"""Run: python -m unittest discover tests

A listing whose mogi.vn address carries the seller's phone number (mogi.vn
copies the title into the address) goes on the page and in the email without
that address, and its title without the number. Same rule as tools/ban_do.py.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_settings import load  # noqa: E402

emailer = load()
PHONE_URL = "/quan-cau-giay/mua-can-ho-chung-cu/chung-cu-can-2-ngu-60m-4-ty-co-so-090-000-0000-id22750863"
PLAIN_URL = "/quan-cau-giay/mua-can-ho-chung-cu/can-ho-dep-60m-id22750864"


def listing(href, title):
    html = (f'<div><a href="{href}">{title}</a><span>60 m2</span><span>2 PN</span>'
            f'<span>4 tỷ</span><span>Quận Cầu Giấy, Hà Nội</span><span>Hôm nay</span></div>')
    lid = href.rsplit("-id", 1)[1]
    parsed = emailer.parse_listing_chunk(lid, href, html, "Căn hộ / Chung cư")
    parsed.update(lat=21.03, lon=105.79)
    return parsed


class PhoneLinks(unittest.TestCase):
    def setUp(self):
        self.phone = listing(PHONE_URL, "Chung cư Căn 2 Ngủ, 60m, 4 tỷ, có sổ - 090 000  0000")
        self.plain = listing(PLAIN_URL, "Căn hộ đẹp 60m")

    def assertNoPhone(self, text):
        self.assertNotIn("090-000-0000", text)
        self.assertNotIn("090 000", text)
        self.assertNotIn("0900000000", text)

    def test_morning_summary_items_have_no_phone(self):
        items = emailer.digest_items([self.phone, self.plain])
        for item in items:
            self.assertNoPhone(item["title"] + item["url"] + item["meta"])
        self.assertEqual(items[0]["url"], emailer.GITHUB_PAGE_URL)  # its own address carries the number
        self.assertTrue(items[1]["url"].endswith(PLAIN_URL))
        self.assertIn("Cầu Giấy", items[1]["meta"])
        self.assertIn("4 tỷ", items[1]["meta"])

    def test_helpers(self):
        self.assertIsNone(emailer.public_link(self.phone))
        self.assertEqual(emailer.public_title(self.phone), "Chung cư Căn 2 Ngủ, 60m, 4 tỷ, có sổ")
        self.assertTrue(emailer.public_link(self.plain).endswith("-id22750864"))
        self.assertEqual(emailer.public_title(self.plain), "Căn hộ đẹp 60m")
        # Prices, areas and long numbers in titles are not phone numbers.
        self.assertEqual(emailer.public_title({"title": "CT1B, 54m2, giá 3750000000"}), "CT1B, 54m2, giá 3750000000")

    def test_email_card(self):
        html = emailer.build_listing_card_html(self.phone)
        self.assertNoPhone(html)
        self.assertIn("Chung cư Căn 2 Ngủ", html)
        self.assertIn("-id22750864", emailer.build_listing_card_html(self.plain))

    def test_page_card(self):
        html = emailer.build_listing_card_page_html(self.phone)
        self.assertNoPhone(html)
        self.assertIn('<div class="card-body-link" data-id="22750863" data-kind="canho">', html)
        self.assertIn('<a class="card-body-link" href="https://mogi.vn' + PLAIN_URL,
                      emailer.build_listing_card_page_html(self.plain))

    def test_whole_page_and_plain_text(self):
        stamp = "24/12/2026 15:00"
        page = emailer.build_github_page_html([self.phone, self.plain], stamp)
        self.assertNoPhone(page)
        self.assertIn("-id22750864", page)
        self.assertNoPhone(emailer.build_plain_text([self.phone, self.plain], stamp))
        self.assertNoPhone(emailer.build_html([self.phone, self.plain], stamp))


if __name__ == "__main__":
    unittest.main()
