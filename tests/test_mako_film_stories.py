import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from scripts import mako_film_stories as bank
from scripts import mako_daily_publisher as pub
from scripts.episode_links import x_length

JST=ZoneInfo("Asia/Tokyo")

class MakoStoriesTests(unittest.TestCase):
    def test_bank_and_replies(self):
        rows=bank.load_bank()
        self.assertGreaterEqual(len(rows),7)
        for r in rows:
            with self.subTest(id=r["id"]):
                parts=bank.render(r)
                self.assertTrue(all(x_length(t)<=280 and len(t)<=280 for t in parts))
                self.assertNotIn("http",parts[0])
                self.assertIn("https://open.spotify.com/",parts[-1])
                self.assertIn("#まこの映画小話",parts[0])
                for ref in r["sources"]:
                    self.assertTrue(any(ref["url"] in t for t in parts[1:-1]))

    def test_initial_bank_has_image_record_for_every_story(self):
        rows=bank.load_bank(require_full=True)
        self.assertTrue(all(bank.visual_assets(r) for r in rows))

    def test_prior_day_ambiguous_reservation_blocks_publication(self):
        now=datetime(2026,11,28,7,tzinfo=JST)
        state={"start_jst":"2026-11-27","days":{"2026-11-27":{"story":{"kind":"story","key":"old","status":"reserved"}}},"used_story_ids":["old"]}
        with patch.object(pub,"load_ledger",return_value=state), patch.object(bank,"load_bank",return_value=[]), patch.object(pub,"datetime") as clock, patch.object(pub.argparse.ArgumentParser,"parse_args",return_value=pub.argparse.Namespace(dry_run=False)), patch.dict(pub.os.environ,{"GITHUB_REF":"refs/heads/main","REELPAL_UNIFIED_PUBLISH":"1"}), patch.object(pub,"companion") as companion, patch.object(pub,"due_visual_story") as due, patch.object(pub,"post_thread") as send:
            clock.now.return_value=now
            with self.assertRaisesRegex(RuntimeError,"Ambiguous reservation"):
                pub.main()
            companion.assert_not_called()
            due.assert_not_called()
            send.assert_not_called()

    def test_prior_day_accepted_root_consumes_matching_current_slot(self):
        now=datetime(2026,11,28,7,tzinfo=JST)
        state={"start_jst":"2026-11-27","days":{"2026-11-27":{"story":{"kind":"story","key":"old","status":"accepted","buffer_id":"old-id"}}},"used_story_ids":["old"]}
        with patch.object(pub,"load_ledger",return_value=state), patch.object(bank,"load_bank",return_value=[]), patch.object(pub,"datetime") as clock, patch.object(pub.argparse.ArgumentParser,"parse_args",return_value=pub.argparse.Namespace(dry_run=False)), patch.dict(pub.os.environ,{"GITHUB_REF":"refs/heads/main","REELPAL_UNIFIED_PUBLISH":"1"}), patch.object(pub,"companion"), patch.object(pub,"write_ledger"), patch.object(pub,"verify",return_value={"externalLink":"https://x.com/example/status/1"}) as verify, patch.object(pub,"post_thread") as send:
            clock.now.return_value=now
            pub.main()
            verify.assert_called_once()
            self.assertEqual(state["days"]["2026-11-27"]["story"]["status"],"root_confirmed")
            self.assertEqual(state["days"]["2026-11-28"]["story"]["status"],"carryover_confirmed")
            send.assert_not_called()

    def test_weekday_and_used_filter(self):
        rows=bank.load_bank()
        state={"days":{},"used_story_ids":[]}
        date=datetime(2026,11,27,21,tzinfo=JST)
        r=pub.due_story(date,state,rows)
        self.assertEqual(r["weekday"],4)
        state["days"][date.date().isoformat()]={"story":{"status":"reserved"}}
        self.assertIsNone(pub.due_story(date,state,rows))
        self.assertIsNone(pub.due_story(date.replace(hour=20),{"days":{},"used_story_ids":[]},rows))

    def test_reserve_before_write_and_no_duplicate(self):
        now=datetime(2026,12,1,21,tzinfo=JST); date=now.date().isoformat()
        state={"days":{},"used_story_ids":[]}
        events=[]
        with patch.object(pub,"datetime") as clock, patch.object(pub,"persist_reservation",side_effect=lambda _:events.append("durable")), patch.object(pub,"write_ledger"), patch.object(pub,"post_thread",side_effect=lambda _:events.append("send") or "buffer-id"):
            clock.now.return_value = now
            pub.reserve_and_send(state,date,"story","story","test-id",["test"])
            clock.now.return_value = now.replace(hour=12)
            pub.reserve_and_send(state,date,"companion","funny","funny:1:test",["test"])
            self.assertEqual(events,["durable","send","durable","send"])
            with self.assertRaises(RuntimeError):
                pub.reserve_and_send(state,date,"companion","podcast","test-other",["test"])
            self.assertEqual(len(events),4)

    def test_early_windows_never_reserve_or_send(self):
        state={"days": {}, "used_story_ids": []}
        with patch.object(pub, "datetime") as clock, patch.object(pub, "persist_reservation") as persist, patch.object(pub, "post_thread") as send:
            for slot, hour in (("companion", 11), ("story", 20)):
                clock.now.return_value=datetime(2026,12,1,hour,tzinfo=JST)
                with self.assertRaisesRegex(RuntimeError, "window not yet open"):
                    pub.reserve_and_send(state,"2026-12-01",slot,slot,"unused",["test"])
            persist.assert_not_called()
            send.assert_not_called()

    def test_delayed_run_can_reserve_due_slot_once(self):
        state={"days":{}, "used_story_ids":[]}
        with patch.object(pub,"datetime") as clock, patch.object(pub,"persist_reservation"), patch.object(pub,"write_ledger"), patch.object(pub,"post_thread",return_value="test-id") as send:
            for slot,hour in (("companion",13),("story",22)):
                clock.now.return_value=datetime(2026,12,1,hour,tzinfo=JST)
                pub.reserve_and_send(state,"2026-12-01",slot,slot,"late-"+slot,["test"])
                with self.assertRaisesRegex(RuntimeError,"Slot already reserved"):
                    pub.reserve_and_send(state,"2026-12-01",slot,slot,"duplicate-"+slot,["test"])
            self.assertEqual(send.call_count,2)

    def test_failed_reservation_prevents_send(self):
        state={"days":{},"used_story_ids":[]}
        now=datetime(2026,12,1,21,tzinfo=JST)
        date=now.date().isoformat()
        with patch.object(pub,"datetime") as clock, patch.object(pub,"persist_reservation",side_effect=RuntimeError("push rejected")), patch.object(pub,"post_thread") as send:
            clock.now.return_value = now
            with self.assertRaises(RuntimeError):
                pub.reserve_and_send(state,date,"story","story","test",["test"])
            send.assert_not_called()

    def test_ambiguous_submission_never_retried(self):
        state={"days":{},"used_story_ids":[]}
        now=datetime(2026,12,1,21,tzinfo=JST)
        date=now.date().isoformat()
        with patch.object(pub,"datetime") as clock, patch.object(pub,"persist_reservation"), patch.object(pub,"post_thread",side_effect=TimeoutError("unknown")) as send:
            clock.now.return_value = now
            with self.assertRaises(TimeoutError):
                pub.reserve_and_send(state,date,"story","story","test",["test"])
            with self.assertRaises(RuntimeError):
                pub.reserve_and_send(state,date,"story","story","test",["test"])
            self.assertEqual(send.call_count,1)
            self.assertEqual(state["days"][date]["story"]["status"],"reserved")

class CompanionTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,3,12,tzinfo=JST)
        self.state={"days":{},"used_story_ids":[]}

    def test_weekday_rotation(self):
        self.assertEqual(pub.WEEKDAY_COMPANION,("funny","archive","funny","survey","news","funny","archive"))

    def test_before_noon_no_feed_or_send(self):
        with patch.object(pub,"newest_feed") as feed, patch.object(pub,"reserve_and_send") as send:
            pub.companion(self.now.replace(hour=11),self.state)
            feed.assert_not_called()
            send.assert_not_called()

    def test_delayed_companion_is_still_due(self):
        now=self.now.replace(hour=13)
        with patch.object(pub,"newest_feed",return_value=(None,{},"pod")), patch.object(pub.podcast,"entry_timestamp",return_value=now.timestamp()-200000), patch.object(pub.podcast,"load_state",return_value={}), patch.object(pub,"note_candidate",return_value=None), patch.object(pub,"survey_companion",return_value=True) as survey:
            pub.companion(now,self.state)
            survey.assert_called_once()

    def test_note_before_weekday(self):
        with patch.object(pub,"newest_feed",return_value=(None,{},"pod")), patch.object(pub.podcast,"entry_timestamp",return_value=self.now.timestamp()-200000), patch.object(pub.podcast,"load_state",return_value={}), patch.object(pub,"note_candidate",return_value=("n",["note","link"])), patch.object(pub.note,"load_state",return_value={}), patch.object(pub.note,"save_state"), patch.object(pub,"reserve_and_send") as send, patch.object(pub,"survey_companion") as survey:
            pub.companion(self.now,self.state)
            send.assert_called_once_with(self.state,"2026-12-03","companion","note","note:n",["note","link"])
            survey.assert_not_called()

    def test_weekday_survey_and_fallback(self):
        with patch.object(pub,"newest_feed",return_value=(None,{},"pod")), patch.object(pub.podcast,"entry_timestamp",return_value=self.now.timestamp()-200000), patch.object(pub.podcast,"load_state",return_value={}), patch.object(pub,"note_candidate",return_value=None), patch.object(pub,"survey_companion",return_value=False) as survey, patch.object(pub,"funny_companion",return_value=True) as funny, patch.object(pub,"archive_companion") as archive:
            pub.companion(self.now,self.state)
            survey.assert_called_once()
            funny.assert_called_once()
            archive.assert_not_called()

    def test_already_reserved_companion_never_looks_up_feed(self):
        self.state["days"]["2026-12-03"]={"companion":{"status":"reserved"}}
        with patch.object(pub,"newest_feed") as feed:
            pub.companion(self.now,self.state)
            feed.assert_not_called()

    def test_news_url_rejects_aggregator(self):
        from unittest.mock import MagicMock
        response=MagicMock(url="https://news.google.com/rss/articles/test",text="<title>映画公開</title>")
        with patch.object(pub.requests,"get",return_value=response):
            self.assertIsNone(pub.verified_news_url({"source":"映画.com","headline":"映画公開","news_url":"https://news.google.com/test"}))

class PrelaunchTests(unittest.TestCase):
    def test_expired_request_cannot_send(self):
        now=datetime(2026,12,1,12,tzinfo=JST)
        state={"days":{},"used_story_ids":[],"start_jst":"2026-12-01"}
        with patch.object(pub,"reserve_and_send") as send:
            pub.prelaunch_story(now,state,[])
            send.assert_not_called()

    def test_reserved_preview_cannot_send_twice(self):
        now=datetime(2026,11,30,15,tzinfo=JST)
        state={"days":{"2026-11-30":{"story":{"status":"reserved"}}},"used_story_ids":[],"start_jst":"2026-12-01"}
        with patch.object(pub,"reserve_and_send") as send:
            pub.prelaunch_story(now,state,[])
            send.assert_not_called()

if __name__=="__main__":
    unittest.main()
