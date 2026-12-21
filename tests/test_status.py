"""Run: python -m unittest discover tests

Notes for the emailer dashboard: no listing at all leaves an error and no
email goes out; an empty category leaves a warning.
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


class StatusNotes(unittest.TestCase):
    def fetch(self, per_category):
        out = io.StringIO()
        cats = [(name, "") for name in per_category]
        with mock.patch.object(emailer, "CATEGORIES", cats), \
                mock.patch.object(emailer, "fetch_category_listings",
                                  side_effect=lambda c, age_cutoff=None: per_category[c]), \
                contextlib.redirect_stdout(out):
            listings = emailer.fetch_all_listings()
        return out.getvalue(), listings

    def test_nothing_fetched_is_an_error(self):
        out, _ = self.fetch({"Nhà": [], "Chung cư": []})
        self.assertIn("::error title=bot-status::", out)

    def test_empty_category_is_a_warning(self):
        out, listings = self.fetch({"Nhà": [{"id": 1}], "Chung cư": []})
        self.assertEqual(len(listings), 1)
        self.assertIn("::warning title=bot-status::Không lấy được tin nào ở mục: Chung cư.", out)

    def test_build_sends_nothing_without_listings(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                os.makedirs(emailer.EMAIL_DIR, exist_ok=True)
                with open(emailer.LISTINGS_JSON_PATH, "w") as f:
                    json.dump([], f)
                with mock.patch.object(emailer, "save_price_history"), \
                        mock.patch.object(emailer, "load_price_history", return_value={}), \
                        mock.patch.object(emailer, "load_recently_sent", return_value={}), \
                        contextlib.redirect_stdout(io.StringIO()):
                    emailer.cmd_build()
                with open(os.path.join(emailer.EMAIL_DIR, "meta.json")) as f:
                    self.assertFalse(json.load(f)["send"])
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
