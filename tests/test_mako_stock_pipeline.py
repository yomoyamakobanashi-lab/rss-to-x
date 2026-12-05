import json
import unittest
from scripts.mako_stock_promoter import append_rows
from scripts.mako_stock_auditor import review_ok, fingerprint

class StockPipelineTest(unittest.TestCase):
    def test_append_preserves_old_rows(self):
        old = [{"id":"a","topic_key":"x","posts":["日本語"]}]
        new = [{"id":"b","topic_key":"y"}]
        self.assertEqual(json.loads(append_rows(json.dumps(old),new)),old+new)
    def test_duplicate_topic_refused(self):
        with self.assertRaises(ValueError):
            append_rows('[{"id":"a","topic_key":"x"}]', [{"id":"b","topic_key":"x"}])
    def test_no_fake_approval(self):
        self.assertFalse(review_ok({"status":"rechecked"}))
        self.assertFalse(review_ok({"status":"pending","checked_on":"2026-12-06","note":"x"}))
        self.assertTrue(review_ok({"status":"rechecked","checked_on":"2026-12-06","note":"actual review"}))
    def test_changed_content_invalidates_cache(self):
        self.assertNotEqual(fingerprint({"posts":["a"]}),fingerprint({"posts":["b"]}))
