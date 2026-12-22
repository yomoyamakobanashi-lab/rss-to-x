import json
import unittest
from scripts.mako_stock_promoter import append_rows
from scripts.mako_stock_auditor import review_ok, fingerprint, run, validate
from scripts.mako_image_enricher import approved_asset
from scripts.mako_image_enricher import materialize, collect
from unittest.mock import patch

class StockPipelineTest(unittest.TestCase):
    def test_large_paris_plate_uses_same_commons_rendition(self):
        asset = {
            "status": "rights_checked",
            "asset_kind": "historical_illustration",
            "asset_title": "Le trottoir roulant (1900)",
            "relation": "映画の撮影対象となったパリ万博の動く歩道を示す同年刊行の写真図版。映画の場面写真ではない。",
            "source_url": "https://commons.wikimedia.org/wiki/File:Le_trottoir_roulant,_Exposition_Universelle_1900.jpg",
            "image_url": "https://upload.wikimedia.org/wikipedia/commons/f/f3/Le_trottoir_roulant%2C_Exposition_Universelle_1900.jpg",
            "license": "public_domain",
            "rights_evidence_url": "https://commons.wikimedia.org/wiki/File:Le_trottoir_roulant,_Exposition_Universelle_1900.jpg",
            "rights_basis": "1900年刊行の写真図版。CommonsにPD-oldおよびPublic Domain Mark表示。日本でも旧著作権法の写真の保護期間は戦時加算を考慮しても満了。原画像JPEG直接表示確認済み。",
            "credit": "Le panorama, Exposition universelle (1900) / Brown University Library / Wikimedia Commons (Public Domain)",
            "checked_on": "2026-12-17"
        }
        original = asset["image_url"]
        thumb = "https://thumb.wikimedia.org/wikipedia/commons/thumb/f/f3/Le_trottoir_roulant%2C_Exposition_Universelle_1900.jpg/1280px-Le_trottoir_roulant%2C_Exposition_Universelle_1900.jpg"
        for entry in ({"draft": {"id": "paris"}, "image": asset},
                      {"draft": {"id": "paris", "related_image": asset}}):
            row = materialize(entry)
            self.assertEqual(row["related_image"], dict(asset, image_url=thumb, asset_kind="historical_art"))
            self.assertEqual(approved_asset(row), ("related_image", thumb))
            self.assertEqual(asset["image_url"], original)
        other = dict(asset, image_url=original.replace("1900", "1901"))
        self.assertEqual(materialize({"draft": {"id": "other"}, "image": other})["related_image"]["image_url"], other["image_url"])
        for invalid in (dict(asset, status="candidate_only"), dict(asset, rights_basis="")):
            with self.assertRaises(ValueError):
                materialize({"draft": {"id": "paris", "related_image": invalid}})

    def test_historical_advertisement_is_a_related_object(self):
        asset = {
            "status": "rights_checked",
            "asset_kind": "historical_advertisement",
            "asset_title": "Ad for Thomas Edison's Kinetophone, 1913",
            "relation": "1913年のキネトフォンの販売広告そのもの。",
            "source_url": "https://commons.wikimedia.org/wiki/File:Ad_for_Thomas_Edison%27s_Kinetophone,_1913.jpeg",
            "image_url": "https://upload.wikimedia.org/wikipedia/commons/4/47/Ad_for_Thomas_Edison%27s_Kinetophone%2C_1913.jpeg",
            "license": "Public Domain",
            "rights_evidence_url": "https://commons.wikimedia.org/wiki/File:Ad_for_Thomas_Edison%27s_Kinetophone,_1913.jpeg",
            "rights_basis": "1913年1月25日米国公表の団体名義広告。米国PD表示、原画像表示確認。日本でも団体名義の公表後70年に米国戦時加算約10年を加える保守的計算でも満了。文化庁 https://www.bunka.go.jp/seisaku/chosakuken/hokaisei/kantaiheiyo_chosakuken/1411890.html を参照。忠実な複製・切り抜き。",
            "credit": "American Talking Picture Company / The Moving Picture World / Wikimedia Commons (Public Domain)",
            "checked_on": "2026-12-17"
        }
        for entry in ({"draft": {"id": "ad", "related_image": asset}},
                      {"draft": {"id": "ad"}, "image": asset}):
            row = materialize(entry)
            self.assertEqual(row["related_image"], dict(asset, asset_kind="related_object"))
            self.assertEqual(approved_asset(row), ("related_image", asset["image_url"]))
            self.assertEqual(asset["asset_kind"], "historical_advertisement")
        for invalid in (dict(asset, asset_kind="unknown"), dict(asset, rights_basis=""),
                        dict(asset, status="candidate_only"), dict(asset, license="unknown")):
            with self.assertRaises(ValueError):
                materialize({"draft": {"id": "ad", "related_image": invalid}})

    def test_historical_illustration_is_historical_art(self):
        asset = {
            "status": "rights_checked",
            "asset_kind": "historical_illustration",
            "asset_title": "Fantasmagorie de Robertson, 1831 frontispiece",
            "relation": "ロベールソンの回想録に掲載された幽霊投影興行の版画。",
            "source_url": "https://commons.wikimedia.org/wiki/File:M%C3%A9moires_r%C3%A9cr%C3%A9atifs,_scientifiques_et_anecdotiques_du_physicien-a%C3%A9ronaute_E.G._Robertson_(vol._1_frontispiece).jpg",
            "image_url": "https://upload.wikimedia.org/wikipedia/commons/4/4c/M%C3%A9moires_r%C3%A9cr%C3%A9atifs%2C_scientifiques_et_anecdotiques_du_physicien-a%C3%A9ronaute_E.G._Robertson_%28vol._1_frontispiece%29.jpg",
            "license": "Public Domain",
            "rights_evidence_url": "https://commons.wikimedia.org/wiki/File:M%C3%A9moires_r%C3%A9cr%C3%A9atifs,_scientifiques_et_anecdotiques_du_physicien-a%C3%A9ronaute_E.G._Robertson_(vol._1_frontispiece).jpg",
            "rights_basis": "1831年刊行、CommonsのPD-old-70-expiredおよびPublic Domain Markを確認。日本でも19世紀前半の著作物で保護期間満了。画像検索で同一URLの版画を目視確認。原寸直接取得は未確認のため既存pipelineで実取得検証する。",
            "credit": "Étienne-Gaspard Robert / Lejeune / Wikimedia Commons (Public Domain)",
            "checked_on": "2026-12-17"
        }
        for entry in ({"draft": {"id": "print", "related_image": asset}},
                      {"draft": {"id": "print"}, "image": asset}):
            row = materialize(entry)
            self.assertEqual(row["related_image"], dict(asset, asset_kind="historical_art"))
            self.assertEqual(approved_asset(row), ("related_image", asset["image_url"]))
            self.assertEqual(asset["asset_kind"], "historical_illustration")
        for invalid in (dict(asset, asset_kind="unknown"), dict(asset, rights_basis=""),
                        dict(asset, status="candidate_only"), dict(asset, license="unknown")):
            with self.assertRaises(ValueError):
                materialize({"draft": {"id": "print", "related_image": invalid}})

    def test_historical_device_is_a_related_object(self):
        asset = {
            "status": "rights_checked",
            "asset_kind": "historical_device",
            "asset_title": "Holmes stereoscope (reproduction), photograph 2006",
            "relation": "1859年に考案された形式の復刻立体鏡と写真カード。",
            "source_url": "https://commons.wikimedia.org/wiki/File:Holmes_stereoscope.jpg",
            "image_url": "https://upload.wikimedia.org/wikipedia/commons/f/f6/Holmes_stereoscope.jpg",
            "license": "CC0",
            "rights_evidence_url": "https://commons.wikimedia.org/wiki/File:Holmes_stereoscope.jpg",
            "rights_basis": "作者による世界的PD宣言とCC0、商用利用可の明記を確認。日本を含む。原画像リンクを開き表示確認。",
            "credit": "Davepape / Wikimedia Commons (CC0)",
            "checked_on": "2026-12-16"
        }
        for entry in ({"draft": {"id": "x", "related_image": asset}},
                      {"draft": {"id": "x"}, "image": asset}):
            row = materialize(entry)
            self.assertEqual(row["related_image"], dict(asset, asset_kind="related_object"))
            self.assertEqual(approved_asset(row), ("related_image", asset["image_url"]))
            self.assertEqual(asset["asset_kind"], "historical_device")
        for invalid in (dict(asset, asset_kind="unknown"), dict(asset, rights_basis=""),
                        dict(asset, status="candidate_only"), dict(asset, license="unknown")):
            with self.assertRaises(ValueError):
                materialize({"draft": {"id": "x", "related_image": invalid}})

    def test_loc_cdn_uses_same_approved_storage_resource(self):
        asset = {
            "status": "rights_checked",
            "asset_kind": "historical_art",
            "asset_title": "The zoopraxiscope - a couple waltzing (c.1893)",
            "relation": "回転によって踊る二人の動きを表現する彩色石版画の円盤。",
            "source_url": "https://commons.wikimedia.org/wiki/File:The_zoopraxiscope_-_a_couple_waltzing_LCCN00650865.jpg",
            "image_url": "https://cdn.loc.gov/service/pnp/ppmsca/05900/05949v.jpg",
            "license": "public_domain",
            "rights_evidence_url": "https://commons.wikimedia.org/wiki/File:The_zoopraxiscope_-_a_couple_waltzing_LCCN00650865.jpg",
            "rights_basis": "1893年頃制作・米国登録、作者1904年没。CommonsのPD表示およびLOCの公開制限なしを確認。日本の旧保護期間と戦時加算を含め満了。原資料の忠実なデジタル複製。配布JPEG URLは資料本文で確認済み、実取得は既存pipelineで検証する。",
            "credit": "Eadweard Muybridge / Library of Congress, LC-DIG-ppmsca-05949 (Public Domain)",
            "checked_on": "2026-12-16"
        }
        original = asset["image_url"]
        expected = "https://tile.loc.gov/storage-services/service/pnp/ppmsca/05900/05949v.jpg"
        for entry in ({"draft": {"id": "x", "related_image": asset}},
                      {"draft": {"id": "x"}, "image": asset}):
            row = materialize(entry)
            self.assertEqual(approved_asset(row), ("related_image", expected))
            self.assertEqual(row["related_image"], dict(asset, image_url=expected))
            self.assertEqual(asset["image_url"], original)
        for invalid in (original + "?v=1", original.replace("gov/", "gov.example/"),
                        original.replace("05900", ".."), original.replace("https:", "http:")):
            with self.assertRaises(ValueError):
                materialize({"draft": {"id": "x", "related_image": dict(asset, image_url=invalid)}})
        with self.assertRaises(ValueError):
            materialize({"draft": {"id": "x", "related_image": dict(asset, rights_basis="")}})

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


class StockProgressTest(unittest.TestCase):
    def test_exact_head_dispatch_does_not_hide_failed_pr(self):
        from scripts.mako_stock_promoter import ci_success
        base = dict(path=".github/workflows/mako-visual-audit.yml",workflow_id=7,status="completed")
        pr = dict(base,id=2,event="pull_request",conclusion="action_required")
        dispatch = dict(base,id=3,event="workflow_dispatch",conclusion="success")
        self.assertFalse(ci_success([pr,dispatch]))
        self.assertFalse(ci_success([dispatch]))
        self.assertTrue(ci_success([dispatch,dict(pr,id=4,conclusion="success")]))
        self.assertFalse(ci_success([dispatch,dict(pr,status="queued",conclusion=None)]))
        self.assertFalse(ci_success([]))

    def test_quota_counts_only_main_and_carries(self):
        from scripts.mako_stock_progress import JST,quota
        from datetime import datetime
        q=quota({"2026-12-23":1,"2026-12-24":0},datetime(2026,12,25,tzinfo=JST))
        self.assertEqual(q["shortfall"],5)
        self.assertEqual(q["weekly_added"],1)

    def test_item_failure_escalation_and_handoff_stall(self):
        from scripts.mako_stock_progress import JST, update
        from datetime import datetime,timedelta
        now=datetime(2026,12,23,9,tzinfo=JST)
        queue={"items":[{"draft":{"id":"a","topic_key":"a"}},{"draft":{"id":"b","topic_key":"b"}}]}
        report={"a":{"status":"hold","reason":"Invalid category"},"b":{"status":"ready"}}
        prev={}
        for n,level in enumerate(("local_fix","review_logic","redesign"),1):
            prev=update(prev,queue,report,[],{},now+timedelta(hours=n),str(n))
            self.assertEqual(prev["items"]["a"]["incident"]["repair_level"],level)
        result=update(prev,queue,report,[],{},now+timedelta(hours=4),"4")
        self.assertTrue(result["items"]["b"]["stalled"])
        done=update(result,queue,report,[{"id":"b","topic_key":"b"}],{},now+timedelta(hours=5),"5")
        self.assertEqual(done["items"]["b"]["status"],"merged")
        self.assertFalse(done["items"]["b"]["stalled"])

    def test_isolation_persists_until_draft_changes(self):
        from scripts.mako_stock_progress import JST,update
        from datetime import datetime
        now=datetime(2026,12,23,9,tzinfo=JST)
        queue={"items":[{"draft":{"id":"a","topic_key":"a"},"updated_at":"2026-12-23T01:00:00+09:00"}]}
        report={"a":{"status":"ready","digest":"d1"}}
        handoff={"ids":["a"],"isolated":True,"error":"CI fails","failure_token":"head:run"}
        first=update({},queue,report,[],{},now,"1",handoff)
        second=update(first,queue,report,[],{},now,"2",handoff)
        self.assertEqual(second["items"]["a"]["incident"]["count"],1)
        self.assertTrue(second["items"]["a"]["stalled"])
        third=update(second,queue,report,[],{},now,"3")
        self.assertEqual(third["items"]["a"]["isolated_digest"],"d1")
        fourth=update(third,queue,{"a":{"status":"ready","digest":"d2"}},[],{},now,"4")
        self.assertIsNone(fourth["items"]["a"]["isolated_digest"])
