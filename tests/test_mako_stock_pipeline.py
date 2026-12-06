import json
import unittest
from scripts.mako_stock_promoter import append_rows
from scripts.mako_stock_auditor import review_ok, fingerprint, run, validate
from scripts.mako_image_enricher import approved_asset
from scripts.mako_image_enricher import materialize, collect
from unittest.mock import patch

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

    def test_fair_rotation_after_failure(self):
        rows = [{"id":str(i),"topic_key":str(i)} for i in range(8)]
        q = {"items":[{"draft":r} for r in rows]}
        with patch("scripts.mako_stock_auditor.check_structure"), patch("scripts.mako_stock_auditor.enrich",side_effect=ValueError("unavailable")):
            first = run(q,{},[],limit=6)
            second = run(q,first,[],limit=2)
        self.assertEqual(first["6"]["status"],"queued")
        self.assertEqual(second["6"]["status"],"hold")
        self.assertEqual(second["7"]["status"],"hold")

    def test_candidate_not_attached(self):
        self.assertEqual(materialize({"draft":{"id":"x"},"image":{"status":"candidate_only"}}),{"id":"x"})

    def test_image_stage_independent(self):
        q = {"items":[{"draft":{"id":str(i),"topic_key":str(i)}} for i in range(8)]}
        with patch("scripts.mako_image_enricher.enrich",return_value={"status":"review_required","candidates":[]}):
            first = collect(q,{},[],6)
            second = collect(q,first,[],6)
        self.assertEqual(len(first),6)
        self.assertEqual(len(second),8)

    def test_source_and_rights_check_do_not_require_second_review(self):
        from scripts import mako_film_stories as bank
        row = {"id":"new","topic_key":"new","review_status":"source_checked","checked_on":"2026-12-06"}
        with patch("scripts.mako_stock_auditor.check_structure"), patch("scripts.mako_stock_auditor.approved_asset",return_value=("poster","https://example.org/image.jpg")), patch.object(bank,"load_bank"), patch.object(bank,"render"):
            self.assertEqual(validate(row,[],{"status":"verified_existing_asset","field":"poster"}),"ready")
            self.assertEqual(validate(dict(row,review_status="pending"),[],{"status":"verified_existing_asset","field":"poster"}),"source_confirmation_required")
            self.assertEqual(validate(row,[],{"status":"candidate_only"}),"image_review_or_download_required")
        with patch("scripts.mako_image_enricher.bank.visual_assets",return_value=[("poster","https://example.org/image.jpg")]):
            self.assertEqual(approved_asset({"poster":{}}),("poster","https://example.org/image.jpg"))

    def test_ready_writer_asset_precedes_old_discovery(self):
        q={"items":[{"draft":{"id":"old","topic_key":"old","review_status":"pending"}},
                    {"draft":{"id":"ready","topic_key":"ready","review_status":"source_checked"}}]}
        with patch("scripts.mako_image_enricher.approved_asset",side_effect=lambda r: ("poster","https://example.org/a.jpg") if r["id"]=="ready" else None), patch("scripts.mako_image_enricher.enrich",return_value={"status":"verified_existing_asset"}):
            result=collect(q,{},[],1)
        self.assertIn("ready",result)
        self.assertNotIn("old",result)
