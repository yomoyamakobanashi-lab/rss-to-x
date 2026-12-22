"""Mechanical stock handoff ledger. No publication API or editorial re-review."""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess

JST = timezone(timedelta(hours=9))
START = "2026-12-23"
BANK = "data/mako_film_stories.json"

def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()

def additions():
    """Count first appearance on main, not author dates, drafts or PRs."""
    commits = git("log", "--first-parent", "--reverse", "--format=%H %cI",
                  "--since=2026-12-22T15:00:00Z", "origin/main", "--", BANK)
    daily = Counter()
    for line in commits.splitlines():
        sha, stamp = line.split()
        day = datetime.fromisoformat(stamp).astimezone(JST).date().isoformat()
        if day < START:
            continue
        previous = json.loads(git("show", sha+"^1:"+BANK))
        current = json.loads(git("show", sha+":"+BANK))
        ids, topics = {r["id"] for r in previous}, {r["topic_key"] for r in previous}
        daily[day] += sum(r["id"] not in ids and r["topic_key"] not in topics for r in current)
    return dict(daily)

def quota(daily, now):
    day = now.astimezone(JST).date()
    start = datetime.fromisoformat(START).date()
    week = day - timedelta(days=day.weekday())
    total = sum(n for d,n in daily.items() if START <= d <= day.isoformat())
    target = max(0, (day-start).days+1)*2
    return {"day_jst": day.isoformat(), "daily_added": daily.get(day.isoformat(),0),
            "weekly_added": sum(n for d,n in daily.items() if max(week,start).isoformat() <= d <= day.isoformat()),
            "daily_target": 2, "weekly_target": 14, "cumulative_target": target,
            "cumulative_added": total, "shortfall": max(0,target-total),
            "daily_additions": daily}

def update(previous, queue, report, bank, daily, now, run_id, handoff=None):
    """Preserve per-item incident records across retries. Count each run once."""
    stamp = now.isoformat()
    by_id, by_topic = {r["id"] for r in bank}, {r["topic_key"] for r in bank}
    entries = dict(previous.get("items", {}))
    for item in queue["items"]:
        row = item.get("draft") or {}
        identity = row.get("id")
        if not identity:
            continue
        result = report.get(identity, {})
        old = entries.get(identity, {})
        status = "merged" if identity in by_id or row.get("topic_key") in by_topic else result.get("status","queued")
        digest = result.get("digest") or hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
        ready_since = old.get("ready_since") if old.get("digest") == digest else None
        if status == "ready" and not ready_since:
            try:
                recorded = datetime.fromisoformat(item.get("updated_at",""))
                ready_since = min(recorded,now).isoformat() if recorded.tzinfo else stamp
            except (ValueError,TypeError):
                ready_since = stamp
        if status == "merged":
            ready_since = None
        error = (result.get("reason") or result.get("image",{}).get("reason") or "") if status not in ("ready","merged","duplicate_or_published") else ""
        if handoff and identity in handoff.get("ids",[]) and status != "merged":
            error = handoff.get("error") or error
        incident = old.get("incident", {})
        if error:
            signature = hashlib.sha256(error.encode()).hexdigest()[:16]
            if signature != incident.get("fingerprint") or digest != old.get("digest"):
                incident = {"fingerprint":signature,"count":0,"first_seen":stamp}
            attempt = (handoff or {}).get("failure_token") if identity in (handoff or {}).get("ids",[]) else None
            attempt = attempt or run_id
            if incident.get("last_run") != attempt:
                incident = dict(incident,count=incident["count"]+1,last_run=attempt,last_seen=stamp,reason=error)
            count = incident["count"]
            incident["repair_level"] = "local_fix" if count == 1 else "review_logic" if count == 2 else "redesign"
        elif old.get("digest") != digest or status == "merged":
            incident = {}
        isolated = old.get("isolated_digest") if old.get("digest") == digest and status != "merged" else None
        if (handoff or {}).get("isolated") and identity in handoff.get("ids",[]):
            isolated = digest
        stalled = bool(ready_since and status != "merged" and now-datetime.fromisoformat(ready_since) >= timedelta(hours=3))
        entries[identity] = dict(old,topic_key=row.get("topic_key"),weekday=row.get("weekday"),digest=digest,status=status,
                                 ready_since=ready_since,stalled=stalled,incident=incident,isolated_digest=isolated,last_observed=stamp)
    return {"schema_version":1,"updated_at":stamp,"quota":quota(daily,now),"items":entries,"handoff":handoff or {}}

def main():
    p=argparse.ArgumentParser()
    for key in ("queue","report","ledger","handoff"):
        p.add_argument(key,type=Path)
    args=p.parse_args()
    old=json.loads(args.ledger.read_text()) if args.ledger.exists() else {}
    handoff=json.loads(args.handoff.read_text()) if args.handoff.exists() else {}
    import os
    git("fetch","origin","main")
    result=update(old,json.loads(args.queue.read_text()),json.loads(args.report.read_text()),
                  json.loads(git("show","origin/main:"+BANK)),additions(),datetime.now(JST),
                  os.environ.get("GITHUB_RUN_ID","local")+":"+os.environ.get("GITHUB_RUN_ATTEMPT","1"),handoff)
    args.ledger.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print("Stock quota:",result["quota"])
    print("Stalled:",[i for i,x in result["items"].items() if x.get("stalled")])
if __name__=="__main__":
    main()
