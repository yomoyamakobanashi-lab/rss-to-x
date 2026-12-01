"""Single automatic X publishing entry point. JST root-post cap: one story + one companion."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
from urllib.parse import urlsplit
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import feedparser
import requests
import podcast_poster_buffer as podcast
import note_poster_buffer as note
from scripts import random_episode_buffer as archive, survey_buffer as survey, trend_episode_tiein_buffer as trend
from scripts.episode_links import render_episode_reply, x_length
from buffer_client import post_thread, _ensure_reelpal_tag
from scripts.verify_funny_publication import verify
from scripts import mako_film_stories as stories
from scripts import funny_clip_spotify as funny

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "state_mako_publish.json"
JST = ZoneInfo("Asia/Tokyo")
RSS = "https://anchor.fm/s/10422ca68/podcast/rss"

def load_ledger():
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    if not isinstance(data.get("days"), dict) or not isinstance(data.get("used_story_ids"), list):
        raise RuntimeError("Invalid publishing ledger; refusing to publish")
    return data

def write_ledger(state):
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(LEDGER)

def run_git(*args):
    subprocess.run(["git", *args], cwd=ROOT, check=True)

def persist_reservation(state):
    write_ledger(state)
    run_git("add", str(LEDGER.relative_to(ROOT)))
    run_git("commit", "-m", "Reserve X publishing slot [skip ci]")
    # No force or rebase here. If the branch moved, stop before external writes.
    run_git("push", "origin", "HEAD:main")

def day_slots(state, date):
    return state["days"].setdefault(date, {})

def reserve_and_send(state, date, slot, kind, key, texts, *, image_url=None):
    if slot not in ("story", "companion"):
        raise ValueError("Invalid slot")
    current = datetime.now(JST)
    if current.date().isoformat() != date:
        raise RuntimeError("JST day changed; retry with current date")
    prelaunch = (slot == "story" and os.getenv("REELPAL_PRELAUNCH_TEST") == "1"
                 and date < state.get("start_jst", ""))
    expected_hour = STORY_HOUR if slot == "story" else COMPANION_HOUR
    if not prelaunch and current.hour < expected_hour:
        raise RuntimeError("Publishing window not yet open before reservation")
    day = day_slots(state,date)
    if slot in day:
        raise RuntimeError("Slot already reserved: " + slot)
    if any(r.get("key") == key for d in state["days"].values() for r in d.values() if isinstance(r,dict)):
        raise RuntimeError("Content already reserved: " + key)
    if not valid_texts(texts):
        raise ValueError("Post exceeds raw or weighted X limit")
    texts = [_ensure_reelpal_tag(t) for t in texts]
    rec = {"kind":kind,"key":key,"status":"reserved","reserved_at":datetime.now(JST).isoformat()}
    day[slot] = rec
    if kind == "story":
        state["used_story_ids"].append(key)
    # Commit reservation before calling Buffer. A timeout or runner crash never
    # triggers a blind automatic retry of a potentially published thread.
    persist_reservation(state)
    post_id = post_thread(texts, image_url=image_url) if image_url else post_thread(texts)
    rec.update(status="accepted", buffer_id=post_id)
    write_ledger(state)
    print(f"[OK] Buffer accepted {slot}: {kind} {post_id}",flush=True)
    return post_id

def due_story(now, state, rows):
    if now.hour < STORY_HOUR or "story" in day_slots(state,now.date().isoformat()):
        return None
    return stories.select(rows,now.weekday(),set(state["used_story_ids"]))

def due_visual_story(now, state, rows):
    """Skip unlicensed or unavailable images before any durable reservation."""
    if now.hour < STORY_HOUR or "story" in day_slots(state,now.date().isoformat()):
        return None
    used = set(state["used_story_ids"])
    for item in rows:
        if item["weekday"] != now.weekday() or item["id"] in used:
            continue
        visual = stories.reachable_visual(item)
        if visual:
            field, url = visual
            return item, field, url
    return None

def newest_feed():
    response=requests.get(RSS,timeout=30,headers={"User-Agent":"ReelPalDaily/1.0"})
    response.raise_for_status()
    parsed=feedparser.parse(response.content)
    entries=podcast.entries_newest_first(parsed)
    if not entries:
        raise RuntimeError("RSS empty; cannot safely choose companion")
    entry=entries[0]
    uid_src=entry.get("id") or entry.get("guid") or entry.get("link") or entry.get("title")
    if not uid_src or not podcast.entry_timestamp(entry):
        raise RuntimeError("Invalid latest episode identity or date")
    uid=hashlib.sha256((RSS+"|"+str(uid_src)).encode("utf-8")).hexdigest()
    return parsed,entry,uid

# All candidates share one durable companion reservation; legacy jobs stay retired.
COMPANION_HOUR = 12
STORY_HOUR = 21
WEEKDAY_COMPANION = ("funny", "archive", "funny", "survey", "news", "funny", "archive")
NEW_AGE_HOURS = 48

def reserved_keys(state):
    return {r.get("key") for d in state["days"].values() for r in d.values() if isinstance(r, dict)}

def companion(now, state):
    date = now.date().isoformat()
    if now.hour < COMPANION_HOUR or "companion" in day_slots(state, date):
        return
    parsed, entry, uid = newest_feed()
    age = (now.timestamp() - podcast.entry_timestamp(entry)) / 60
    posted = podcast.load_state()
    if uid in posted and datetime.fromtimestamp(int(posted[uid]), JST).date() == now.date():
        day_slots(state,date)["companion"] = {"kind":"podcast","key":"podcast:"+uid,"status":"previously_recorded"}
        write_ledger(state)
        return
    key = "podcast:" + uid
    if uid not in posted and key not in reserved_keys(state) and 0 <= age <= NEW_AGE_HOURS*60:
        if age < podcast.MIN_AGE_MINUTES:
            return
        with patch.object(podcast.feedparser,"parse",return_value=parsed), patch.object(podcast,"MAX_CONTENT_AGE_HOURS",NEW_AGE_HOURS), patch.object(podcast,"post_thread",side_effect=lambda texts:reserve_and_send(state,date,"companion","podcast",key,texts)):
            podcast.main()
        if "companion" not in day_slots(state,date):
            raise RuntimeError("Eligible podcast announcement not submitted")
        return
    if age < 0:
        return
    result = note_candidate(now, state)
    if result == "wait":
        return
    if result:
        uid, texts = result
        reserve_and_send(state,date,"companion","note","note:"+uid,texts)
        old = note.load_state()
        old[uid] = int(now.timestamp())
        note.save_state(old)
        return
    preferred = WEEKDAY_COMPANION[now.weekday()]
    for kind in dict.fromkeys((preferred, "funny", "archive", "survey")):
        if kind == "funny":
            if funny_companion(now,state):
                return
        elif kind == "archive":
            if archive_companion(now,state,parsed):
                return
        elif kind == "survey":
            if survey_companion(now,state):
                return
        elif kind == "news":
            if news_companion(now,state):
                return
    raise RuntimeError("No eligible companion; no extra slot created")

def note_candidate(now,state):
    config = json.loads((ROOT/"feeds.json").read_text(encoding="utf-8"))
    feed = next((f for f in config["feeds"] if f.get("type")=="note"),None)
    if not feed:
        raise RuntimeError("Missing note feed")
    response = requests.get(feed["url"],timeout=30,headers={"User-Agent":"ReelPalDaily/1.0"})
    response.raise_for_status()
    parsed = feedparser.parse(response.content)
    entries = list(parsed.entries or [])
    if not entries:
        raise RuntimeError("Note RSS empty; cannot safely choose companion")
    entry = max(entries,key=lambda e:note.entry_timestamp_utc(e) or 0)
    ts = note.entry_timestamp_utc(entry)
    identity = entry.get("id") or entry.get("guid") or entry.get("link")
    if not ts or not identity:
        raise RuntimeError("Missing note identity or timestamp")
    uid = hashlib.sha256((feed["url"]+"|"+str(identity)).encode("utf-8")).hexdigest()
    posted = note.load_state()
    if uid in posted and datetime.fromtimestamp(int(posted[uid]), JST).date() == now.date():
        date = now.date().isoformat()
        day_slots(state,date)["companion"] = {"kind":"note","key":"note:"+uid,"status":"previously_recorded"}
        write_ledger(state)
        return "wait"
    if uid in posted or "note:"+uid in reserved_keys(state):
        return None
    age = (now.timestamp()-ts)/60
    if age < note.MIN_AGE_MINUTES:
        return "wait"
    if age > NEW_AGE_HOURS*60:
        return None
    link = str(entry.get("link") or "").strip()
    u = urlsplit(link)
    if u.scheme != "https" or u.hostname != "note.com" or not u.path.startswith("/mako_reel_pal/"):
        raise RuntimeError("Unverified note article link")
    # Own article announcement, no automatic third-party OG image reupload.
    root = note.compose_note_announcement(feed["template"],str(entry.get("title") or ""),note.clean_excerpt(entry),feed.get("program_name",""),"")
    return uid, [root, "📝 noteの新着記事はこちら👇\n"+link]

def archive_companion(now,state,parsed):
    previous = archive.load_state()
    recent = set(previous["recent_urls"])
    used = reserved_keys(state)
    for item in reversed(list(podcast.entries_newest_first(parsed))):
        age = archive.age_days(item)
        guid = item.get("id") or item.get("guid")
        url = str(item.get("link") or "").strip()
        if age is None or age < archive.ARCHIVE_MIN_AGE_DAYS or not guid or not url or url in recent or "archive:"+str(guid) in used:
            continue
        try:
            reply = render_episode_reply(title=item.get("title"),guid=guid,intro="🎧 リルパルの過去回を聴く")
        except RuntimeError:
            continue
        variant = previous["spotlight_variant"] % len(archive.ROOT_TEMPLATES)
        root = archive.ROOT_TEMPLATES[variant].format(title=archive.clip_title(item.get("title",""),limit=48))
        if not valid_texts([root,reply]):
            continue
        reserve_and_send(state,now.date().isoformat(),"companion","archive","archive:"+str(guid),[root,reply])
        previous["recent_urls"] = previous["recent_urls"]+[url]
        previous["spotlight_variant"] += 1
        archive.save_state(previous)
        return True
    return False

def survey_companion(now,state):
    lines = [s.strip() for s in (ROOT/"tweets.txt").read_text(encoding="utf-8").splitlines() if s.strip()]
    if not lines:
        return False
    try:
        index = int((ROOT/"index.txt").read_text(encoding="utf-8").strip())
    except (FileNotFoundError,ValueError):
        index = 0
    for offset in range(len(lines)):
        i = (index+offset)%len(lines)
        root,url = survey.split_prompt_and_url(lines[i])
        if url != "https://forms.gle/4PT2GBA7TY8vAoCx7" or not root:
            continue
        texts=[root,"リクエスト・感想はこちら👇\n"+url]
        if not valid_texts(texts):
            continue
        reserve_and_send(state,now.date().isoformat(),"companion","survey",f"survey:{now.date().isoformat()}:{i}",texts)
        (ROOT/"index.txt").write_text(str((i+1)%len(lines))+"\n",encoding="utf-8")
        return True
    return False

def verified_news_url(candidate):
    # A Google News headline alone is insufficient. Require the original
    # publisher's article, a successful GET and a matching page title.
    url = candidate.get("news_url","")
    if not str(url).startswith("https://"):
        return None
    try:
        response = requests.get(url,timeout=15,headers={"User-Agent":"ReelPalDaily/1.0"})
        response.raise_for_status()
        if not trend.allowed_source(candidate["source"],response.url):
            return None
        match = re.search(r"<title[^>]*>(.*?)</title>",response.text,re.I|re.S)
        if not match:
            return None
        headline = trend.norm(candidate["headline"])
        if not headline or headline not in trend.norm(re.sub(r"<[^>]+>","",match.group(1))):
            return None
        return response.url
    except (requests.RequestException,ValueError):
        return None

def news_companion(now,state):
    previous = trend.load_state()
    used = reserved_keys(state)
    # Discovery may yield no legally/ethically suitable news; fall back without posting.
    try:
        candidates = trend.collect_candidates(trend.load_topics(),previous)
    except (RuntimeError,requests.RequestException,ValueError) as exc:
        print(f"[WARN] news discovery unavailable: {exc}")
        return False
    for candidate in candidates[:8]:
        key = "news:"+candidate["key"]
        if key in used:
            continue
        url = verified_news_url(candidate)
        if not url:
            continue
        headline = trend.clip(candidate["headline"],64)
        source = trend.clip(candidate["source"],24)
        root = f"映画ニュース｜{source}が報じた「{headline}」。\n\n映画好きの皆さんは、どう受け止めましたか？"
        try:
            reply = render_episode_reply(title=candidate["topic"].get("episode_title"),listen_url=candidate["topic"].get("listen_url"),intro="🎧 リルパルの関連回を聴く")
        except RuntimeError:
            continue
        texts = [root,"報道元👇\n"+url,reply]
        if not valid_texts(texts):
            continue
        reserve_and_send(state,now.date().isoformat(),"companion","news",key,texts)
        previous["seen_news"] = (previous.get("seen_news",[])+[candidate["key"]])[-trend.MAX_SEEN_NEWS:]
        previous.setdefault("episode_last_posted",{})[candidate["topic"]["listen_url"]] = now.isoformat()
        previous["last_post_date"] = now.date().isoformat()
        previous["last_posted_at"] = now.isoformat()
        trend.save_state(previous)
        return True
    return False

def valid_texts(texts):
    return bool(texts) and all(t.strip() and len(_ensure_reelpal_tag(t))<=280 and x_length(_ensure_reelpal_tag(t))<=280 for t in texts)

def funny_companion(now,state):
    date = now.date().isoformat()
    if os.getenv("FUNNY_CLIP_DRY_RUN"):
        raise RuntimeError("Unexpected dry-run flag on publishing runner")
    # Use canonical bank selection and exact episode-link logic, without a
    # second independent workflow. Reserve by actual clip ID/cycle.
    bank=funny.base.load_bank()
    rotation,_=funny.base.rollover_state(bank,funny.base.load_state())
    # A reserved clip may have reached Buffer even if its rotation state was lost.
    # Exclude all reserved IDs in the current cycle, without resending them.
    prefix=f"funny:{rotation.get('cycle',1)}:"
    reserved_ids={r.get("key","")[len(prefix):] for d in state["days"].values() for r in d.values() if isinstance(r,dict) and r.get("key","").startswith(prefix)}
    rotation["used_ids"]=list(dict.fromkeys(rotation["used_ids"]+sorted(reserved_ids)))
    item=funny.base.pick_clip(bank,rotation)
    if item is None:
        print("[SKIP] no funny clip ready")
        return False
    key=f"funny:{rotation.get('cycle',1)}:{item['id']}"
    texts=[*funny.base.render_posts(item),funny.base.render_reply(item)]
    if not valid_texts(texts):
        return False
    post_id=reserve_and_send(state,date,"companion","funny",key,texts)
    funny.base.save_state(rotation,item,post_id)

    return True

def prelaunch_story(now,state,rows):
    """One explicitly requested preview, using the ordinary production ledger."""
    request=json.loads((ROOT/"state_mako_test_request.json").read_text(encoding="utf-8"))
    date=now.date().isoformat()
    if date!=request["date"] or date>=state["start_jst"]:
        print("[SKIP] prelaunch request expired")
        return
    day=day_slots(state,date)
    if "story" in day:
        print("[SKIP] test story already reserved")
        return
    if any(r.get("status") in ("reserved","accepted") for d in state["days"].values() for r in d.values()):
        raise RuntimeError("Prior submission unresolved")
    legacy=json.loads((ROOT/"state_daily_content.json").read_text(encoding="utf-8"))
    slots=legacy["days"].get(date,{}).get("posted_slots",[])
    if slots!=request["legacy_slots"] or len(slots)!=1:
        raise RuntimeError("Unexpected legacy slots; refusing preview")
    for old_state in (podcast.load_state(),note.load_state()):
        if any(datetime.fromtimestamp(int(ts),JST).date()==now.date() for ts in old_state.values()):
            raise RuntimeError("Additional legacy announcement today; refusing preview")
    old=verify(request["legacy_buffer_id"],attempts=2,delay=5)
    if "companion" not in day:
        day["companion"]={"kind":"legacy","key":"legacy:"+request["legacy_buffer_id"],"status":"root_confirmed","buffer_id":request["legacy_buffer_id"],"external_link":old["externalLink"]}
    item=next((r for r in rows if r["id"]==request["story_id"] and r["weekday"]==now.weekday() and r["id"] not in state["used_story_ids"]),None)
    if item is None:
        raise RuntimeError("Requested preview is not an unused weekday story")
    visual=stories.reachable_visual(item)
    if not visual:
        raise RuntimeError("Preview image unavailable; no submission")
    field,url=visual
    reserve_and_send(state,date,"story","story",item["id"],stories.render(item,visual_field=field),image_url=url)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    state=load_ledger()
    rows=stories.load_bank()
    now=datetime.now(JST)
    if args.dry_run:
        print("Current JST:",now.isoformat())
        print("Existing slots:",day_slots(state,now.date().isoformat()))
        item=due_story(now,state,rows)
        if item:
            print("\n---\n".join(stories.render(item)))
        return
    if os.getenv("GITHUB_REF")!="refs/heads/main" or os.getenv("REELPAL_UNIFIED_PUBLISH")!="1":
        raise RuntimeError("Live posting allowed only in the unified main workflow")
    start = state.get("start_jst")
    if not start:
        raise RuntimeError("Missing coordinated start date")
    prelaunch=now.date().isoformat()<start
    preview=os.getenv("REELPAL_PRELAUNCH_TEST")=="1"
    if prelaunch and not preview and not any(r.get("status") in ("reserved","accepted") for d in state["days"].values() for r in d.values()):
        print("[SKIP] waiting for coordinated JST cutover")
        return
    if preview and not prelaunch:
        print("[SKIP] prelaunch request expired")
        return
    stories.load_bank(require_full=True)
    # A free Buffer queue may support only one pending thread at a time.
    # Confirm the previous accepted root before sending another thread.
    errors=[]
    date=now.date().isoformat()
    def pending():
        return any(r.get("status") in ("reserved", "accepted")
                   for day in state["days"].values() for r in day.values())
    def reconcile():
        # A queue entry can remain unresolved across midnight. Never ignore it
        # just because the current JST date is different.
        for original_date, day in list(state["days"].items()):
            for slot, rec in list(day.items()):
                if rec.get("status")=="reserved":
                    errors.append(f"Ambiguous reservation {original_date}/{slot}; reconcile manually before further posting")
                elif rec.get("status")=="accepted":
                    if not rec.get("buffer_id"):
                        errors.append(f"Missing Buffer ID {original_date}/{slot}; reconcile manually")
                        continue
                    try:
                        post=verify(rec["buffer_id"],attempts=2,delay=5)
                        rec.update(status="root_confirmed",external_link=post["externalLink"],
                                   confirmed_at=datetime.now(JST).isoformat())
                        # If confirmation crosses midnight, conservatively spend
                        # the matching slot today too. The actual sent date is
                        # not returned by the verification query.
                        if original_date != date:
                            day_slots(state,date).setdefault(slot, {
                                "kind":rec["kind"], "key":"carryover:"+rec["key"],
                                "status":"carryover_confirmed", "original_date":original_date,
                                "buffer_id":rec["buffer_id"]})
                        write_ledger(state)
                    except Exception as exc:
                        errors.append(f"publication unconfirmed {rec['buffer_id']}: {exc}")
    reconcile()
    if prelaunch:
        if preview and not pending():
            prelaunch_story(now,state,rows)
            reconcile()
        if errors:
            raise RuntimeError("; ".join(errors))
        return
    if not pending():
        try:
            companion(now,state)
        except Exception as exc:
            errors.append(f"companion: {exc}")
        reconcile()
    if not pending():
        try:
            ready=due_visual_story(now,state,rows)
            if ready:
                item, field, image_url=ready
                reserve_and_send(state,date,"story","story",item["id"],stories.render(item,visual_field=field),image_url=image_url)
            elif now.hour>=STORY_HOUR and "story" not in day_slots(state,date):
                raise RuntimeError("No unused story with a reachable rights-cleared visual; story slot held without reservation")
        except Exception as exc:
            errors.append(f"story: {exc}")
        reconcile()
    if errors:
        raise RuntimeError("; ".join(errors))

if __name__=="__main__":
    main()
