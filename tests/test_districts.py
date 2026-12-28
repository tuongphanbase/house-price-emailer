"""Run: python -m unittest discover tests

Districts mogi.vn has no page for: the nationwide page it opens instead is
never read, their listings are looked for from the Hanoi page, and the
dashboard is told. "Nationwide" is the real page mogi.vn sent for Huyện
Thanh Trì on 22 December 2026.
"""
import contextlib
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_settings import load  # noqa: E402

emailer = load()
NHA = "Nhà"
HANOI = "https://mogi.vn/ha-noi/mua-nha"


def sample(name):
    with gzip.open(os.path.join(HERE, "fixtures", "pages", name), "rt", encoding="utf-8") as f:
        return f.read()


NATIONWIDE = sample("mogi-vn-mua-nha-2026-12-22.html.gz")
CAU_GIAY = sample("mogi-vn-quan-cau-giay-mua-nha-2026-12-22.html.gz")


def card(lid, address, area="quan-ha-dong"):
    return (f'<li><a href="https://mogi.vn/{area}/mua-nha-hem-ngo/nha-dep-id{lid}">Nhà đẹp số {lid}</a>'
            f'<span>{address}</span><span>40 m2</span><span>3 PN</span><span>4 tỷ 200 triệu</span>'
            f'<span>Hôm nay</span></li>')


def page(*cards, links=(), city=24, extra=""):
    return ("".join(cards) + "".join(f'<a href="{u}">x</a>' for u in links) + extra
            + f'<script>var filterData = {{"Rent":false,"cid":{city},"did":0}}; var x;</script>')


class Site:
    """Answers like mogi.vn: a known address gives its page, anything else
    under /ha-noi/ opens the nationwide page."""

    def __init__(self, pages, missing=()):
        self.pages, self.missing, self.asked = pages, missing, []

    def __call__(self, url, attempts=2):
        self.asked.append(url)
        resp = requests.Response()
        resp.status_code = 200
        resp.encoding = "utf-8"
        if url in self.missing:
            resp.status_code = 404
            raise requests.HTTPError("404", response=resp)
        html = self.pages.get(url)
        if html is None and "?cp=" in url:
            html = page()
        resp.url = url if html is not None else "https://mogi.vn/mua-nha"
        resp._content = (NATIONWIDE if html is None else html).encode()
        return resp


class Districts(unittest.TestCase):
    def fetch(self, site, districts):
        no_page = {}
        self.log = io.StringIO()
        with mock.patch.object(emailer, "HANOI_DISTRICT_SLUGS", districts), \
                mock.patch.object(emailer, "fetch_page_response", site), \
                mock.patch.object(emailer.time, "sleep"), \
                contextlib.redirect_stdout(self.log), contextlib.redirect_stderr(self.log):
            listings = emailer.fetch_category_listings(NHA, no_page=no_page)
        return listings, no_page

    THANH_TRI = [("Huyện Thanh Trì", None)]

    def test_thanh_tri_is_still_looked_for(self):
        self.assertIn(("Huyện Thanh Trì", None), emailer.HANOI_DISTRICT_SLUGS)

    def test_page_the_site_links_to_is_used(self):
        new = "https://mogi.vn/ha-noi/xa-ngoc-hoi/mua-nha"
        site = Site({HANOI: page(links=["/ha-noi/xa-ngoc-hoi/mua-nha", "/ha-noi/quan-ha-dong/mua-nha"]),
                     new: page(card(1, "Xã Ngọc Hồi, Hà Nội"), card(2, "Huyện Thanh Trì, Hà Nội"))})
        listings, no_page = self.fetch(site, self.THANH_TRI)
        self.assertEqual([l["id"] for l in listings], ["1", "2"])
        self.assertEqual({l["district"] for l in listings}, {"Huyện Thanh Trì"})
        self.assertEqual(no_page, {"Huyện Thanh Trì": {"found": 2, "new": False}})

    def test_links_in_the_side_column_count(self):
        side = "/template/property_sidebar?rent=false&cid=24&did=0&pid=1&psid=0&sid=0"
        site = Site({HANOI: page(extra=f"<script>w.TemplateSideBarUrl = '{side}';</script>"),
                     "https://mogi.vn" + side: '<a href="/ha-noi/thanh-tri/mua-nha">Thanh Trì</a>',
                     "https://mogi.vn/ha-noi/thanh-tri/mua-nha": page(card(5, "Huyện Thanh Trì, Hà Nội"))})
        listings, _ = self.fetch(site, self.THANH_TRI)
        self.assertEqual([l["id"] for l in listings], ["5"])

    def test_without_a_link_the_hanoi_page_is_searched(self):
        site = Site({HANOI: page(card(1, "Quận Hà Đông, Hà Nội"), card(2, "Xã Đại Thanh, Hà Nội"),
                                 card(3, "Xã Phù Đổng, Hà Nội")),
                     HANOI + "?cp=2": page(card(4, "Huyện Thanh Trì, Hà Nội"),
                                           card(6, "Xã Tân Triều, Hà Nội", area="huyen-thanh-tri"))})
        listings, no_page = self.fetch(site, self.THANH_TRI)
        self.assertEqual([l["id"] for l in listings], ["2", "4", "6"])
        self.assertEqual(no_page["Huyện Thanh Trì"]["found"], 3)

    def test_homes_seen_there_are_left_for_their_own_district(self):
        dong_anh = "https://mogi.vn/ha-noi/huyen-dong-anh/mua-nha"
        home = card(9, "Huyện Đông Anh, Hà Nội")
        site = Site({HANOI: page(home), dong_anh: page(home)})
        listings, _ = self.fetch(site, self.THANH_TRI + [("Huyện Đông Anh", "huyen-dong-anh")])
        self.assertEqual([(l["id"], l["district"]) for l in listings], [("9", "Huyện Đông Anh")])

    def test_ward_of_the_same_name_in_hoang_mai_is_not_thanh_tri(self):
        html = page(links=["/ha-noi/quan-hoang-mai/mua-nha/phuong-thanh-tri-wid3999",
                           "/ha-noi/phuong-thanh-tri/mua-nha",
                           "https://example.com/ha-noi/thanh-tri/mua-nha",
                           "/ho-chi-minh/thanh-tri/mua-nha", "/ha-noi/thanh-tri/thue-nha"])
        self.assertEqual(emailer.area_links(html, "Huyện Thanh Trì", "mua-nha"), [])
        html = page(links=["/ha-noi/huyen-thuong-tin/mua-nha/xa-ngoc-hoi-wid41",
                           "https://mogi.vn/ha-noi/huyen-thanh-tri/mua-nha/xa-tan-trieu-wid42"])
        self.assertEqual(len(emailer.area_links(html, "Huyện Thanh Trì", "mua-nha")), 2)

    def test_nationwide_page_is_never_read(self):
        # Every district page opens the nationwide page: nothing gets into the
        # email or the price history, and each district is reported.
        districts = [("Quận Ba Đình", "quan-ba-dinh"), ("Huyện Mê Linh", "huyen-me-linh")]
        site = Site({})
        listings, no_page = self.fetch(site, districts)
        self.assertEqual(listings, [])
        self.assertEqual({d: n["new"] for d, n in no_page.items()},
                         {"Quận Ba Đình": True, "Huyện Mê Linh": True})
        self.assertIn("opens another place", self.log.getvalue())
        self.assertLessEqual(len(site.asked), 4)

    def test_nationwide_page_under_the_same_address(self):
        url = "https://mogi.vn/ha-noi/huyen-me-linh/mua-nha"
        resp = Site({url: NATIONWIDE})(url)
        self.assertEqual(resp.url, url)
        self.assertTrue(emailer.landed_elsewhere(resp, url))

    def test_real_district_page_is_read(self):
        url = "https://mogi.vn/ha-noi/quan-cau-giay/mua-nha"
        listings, no_page = self.fetch(Site({url: CAU_GIAY}), [("Quận Cầu Giấy", "quan-cau-giay")])
        self.assertGreaterEqual(len(listings), 10)
        self.assertEqual(no_page, {})

    def test_missing_page_is_reported_but_a_failed_fetch_is_not(self):
        url = "https://mogi.vn/ha-noi/huyen-me-linh/mua-nha"
        me_linh = [("Huyện Mê Linh", "huyen-me-linh")]
        _, no_page = self.fetch(Site({HANOI: page()}, missing=[url]), me_linh)
        self.assertTrue(no_page["Huyện Mê Linh"]["new"])
        with mock.patch.object(Site, "__call__", side_effect=requests.Timeout("slow")):
            _, no_page = self.fetch(Site({}), me_linh)
        self.assertEqual(no_page, {})


class Warnings(unittest.TestCase):
    def notes(self, no_page):
        def fetch(category, age_cutoff=None, no_page=None):
            no_page.update(found)
            return [{"id": 1}]
        found, out = no_page, io.StringIO()
        with mock.patch.object(emailer, "fetch_category_listings", fetch), contextlib.redirect_stdout(out):
            emailer.fetch_all_listings()
        return [l for l in out.getvalue().splitlines() if l.startswith("::")]

    def test_one_warning_names_the_districts(self):
        notes = self.notes({"Huyện Thanh Trì": {"found": 0, "new": False},
                            "Huyện Mê Linh": {"found": 2, "new": True}})
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("::warning title=bot-status::"))
        self.assertIn("Huyện Mê Linh sang nơi khác", notes[0])
        self.assertIn("Không tìm được tin nào ở Huyện Thanh Trì", notes[0])

    def test_quiet_when_thanh_tri_was_found(self):
        self.assertEqual(self.notes({"Huyện Thanh Trì": {"found": 1, "new": False}}), [])


class CheckTool(unittest.TestCase):
    def test_report(self):
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
        import check_districts as tool
        site = Site({HANOI: page(card(1, "Xã Đại Thanh, Hà Nội"), links=["/ha-noi/thanh-tri/mua-nha"]),
                     "https://mogi.vn/ha-noi/thanh-tri/mua-nha": page(card(2, "Huyện Thanh Trì, Hà Nội")),
                     "https://mogi.vn/ha-noi/quan-cau-giay/mua-nha": CAU_GIAY})
        districts = [("Quận Cầu Giấy", "quan-cau-giay"), ("Huyện Mê Linh", "huyen-me-linh"),
                     ("Huyện Thanh Trì", None)]
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(tool.bot, "HANOI_DISTRICT_SLUGS", districts), \
                mock.patch.object(tool.bot, "fetch_page_response", site), \
                mock.patch.object(tool.bot, "geocode_address", return_value=(20.95, 105.85)), \
                mock.patch.object(tool.time, "sleep"), \
                mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}), \
                mock.patch.object(sys, "argv", ["x", "--out", os.path.join(tmp, "d.json")]), \
                contextlib.redirect_stdout(out):
            tool.main()
            with open(os.path.join(tmp, "d.json"), encoding="utf-8") as f:
                report = json.load(f)
        self.assertEqual(report["districts"]["Quận Cầu Giấy"]["result"], "ok")
        self.assertEqual(report["districts"]["Huyện Mê Linh"]["result"], "another place")
        thanh_tri = report["without_page"]["Huyện Thanh Trì"]
        self.assertEqual(thanh_tri["links"][0]["result"], "ok")
        self.assertEqual(thanh_tri["on_hanoi_page"], 1)
        self.assertAlmostEqual(thanh_tri["distance_km"]["Xã Ngọc Hồi"], 8.8, places=1)
        self.assertIn("::warning::mogi.vn sends the page of Huyện Mê Linh", out.getvalue())


class NewDistrictAddress(unittest.TestCase):
    def test_sidebar_link_with_city_suffix_is_followed(self):
        side = ('<a href="/ha-noi/huyen-thanh-tri-ha-noi/mua-nha">Thanh Trì</a>'
                '<a href="/ha-noi/huyen-thanh-oai/mua-nha">Thanh Oai</a>'
                '<a href="/ha-noi/quan-hoang-mai/mua-nha">Hoàng Mai</a>')
        self.assertEqual(emailer.area_links(side, "Huyện Thanh Trì", "mua-nha"),
                         ["https://mogi.vn/ha-noi/huyen-thanh-tri-ha-noi/mua-nha"])

    def test_saved_sidebars_link_thanh_tri(self):
        import gzip
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sources")
        for name, suffix in (("005-mogi-vn-template-property-sidebar.html.gz", "mua-can-ho-chung-cu"),
                             ("007-mogi-vn-template-property-sidebar.html.gz", "mua-nha")):
            path = os.path.join(base, name)
            if not os.path.exists(path):
                self.skipTest("no saved side column")
            with gzip.open(path, "rt", encoding="utf-8") as f:
                html = f.read()
            self.assertEqual(emailer.area_links(html, "Huyện Thanh Trì", suffix),
                             [f"https://mogi.vn/ha-noi/huyen-thanh-tri-ha-noi/{suffix}"])


if __name__ == "__main__":
    unittest.main()
