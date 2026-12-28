"""Run: python -m unittest discover tests

Listing cards that give only the new ward or commune (no Quận/Huyện) are
kept, other drops are counted by reason, and a transient fetch error is
retried once.
"""
import os
import sys
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_settings import load  # noqa: E402

emailer = load()


def card(address, title="Bán căn hộ 2PN đẹp"):
    return (f'<div><a href="/mua-can-ho/ban-can-ho-id123">{title}</a>'
            f'<span>65 m2</span><span>2 PN</span><span>3 tỷ 500 triệu</span>'
            f'<span>{address}</span><span>Hôm nay</span></div>')


class Parsing(unittest.TestCase):
    def parse(self, html, page_district="Huyện Thanh Trì"):
        reasons = {}
        out = emailer.parse_listing_chunk("123", "/x-id123", html, "Căn hộ / Chung cư",
                                          page_district=page_district, reasons=reasons)
        return out, reasons

    def test_old_district_address(self):
        out, _ = self.parse(card("Đường Ngọc Hồi, Xã Ngọc Hồi, Huyện Thanh Trì, Hà Nội"))
        self.assertEqual(out["district"], "Huyện Thanh Trì")
        self.assertIn("Xã Ngọc Hồi", out["address"])
        self.assertEqual(out["price_trieu"], 3500)

    def test_ward_only_address_uses_page_district(self):
        out, _ = self.parse(card("Xã Ngọc Hồi, Hà Nội"))
        self.assertIsNotNone(out)
        self.assertEqual(out["district"], "Huyện Thanh Trì")
        self.assertEqual(out["address"], "Xã Ngọc Hồi, Hà Nội")

    def test_ward_only_without_page_district_is_dropped(self):
        out, reasons = self.parse(card("Xã Phù Đổng, Hà Nội"), page_district=None)
        self.assertIsNone(out)
        self.assertEqual(reasons, {"no Hanoi address": 1})

    def test_new_commune_goes_to_its_old_district(self):
        # Hoàng Mai's page also shows homes across the border in Thanh Trì.
        out, _ = self.parse(card("Xã Ngọc Hồi, Hà Nội"), page_district="Quận Hoàng Mai")
        self.assertEqual(out["district"], "Huyện Thanh Trì")
        out, _ = self.parse(card("Phường Hoàng Liệt, Hà Nội"), page_district="Quận Hoàng Mai")
        self.assertEqual(out["district"], "Quận Hoàng Mai")

    def test_drop_reasons_are_counted(self):
        reasons = {}
        for html in (card("Quận 1, TPHCM"), card("Quận Ba Đình, Hà Nội", title="Chung cư mini giá rẻ"),
                     card("Đà Nẵng")):
            self.assertIsNone(emailer.parse_listing_chunk("1", "/x-id1", html, "Nhà", reasons=reasons))
        self.assertEqual(reasons, {"other city": 2, "mini apartment": 1})


class FetchRetry(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(emailer.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def response(self, status, text="ok"):
        resp = requests.Response()
        resp.status_code = status
        resp._content = text.encode()
        return resp

    def test_retries_once_after_timeout(self):
        with mock.patch.object(emailer.requests, "get",
                               side_effect=[requests.exceptions.Timeout("slow"), self.response(200, "page")]) as get:
            self.assertEqual(emailer.fetch_page("https://example.invalid/"), "page")
        self.assertEqual(get.call_count, 2)

    def test_retries_server_error_but_not_404(self):
        with mock.patch.object(emailer.requests, "get", side_effect=[self.response(503), self.response(200, "p")]):
            self.assertEqual(emailer.fetch_page("https://example.invalid/"), "p")
        with mock.patch.object(emailer.requests, "get", return_value=self.response(404)) as get:
            with self.assertRaises(requests.exceptions.HTTPError):
                emailer.fetch_page("https://example.invalid/")
        self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
