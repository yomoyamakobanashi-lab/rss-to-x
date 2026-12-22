"""Append-only PR creation and exact-head CI gating; no publication APIs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
from scripts import mako_film_stories as bank
from scripts.mako_stock_auditor import fingerprint, validate
from scripts.mako_image_enricher import enrich, materialize

PREFIX = "mako-stock-auto/"
BANK = "data/mako_film_stories.json"
CI = "mako-visual-audit.yml"

def cmd(*args):
    return subprocess.check_output(args, text=True).strip()

def gh(*args):
    return json.loads(cmd("gh", *args))

def append_rows(raw, rows):
    current = json.loads(raw)
    if not isinstance(current, list) or not rows:
        raise ValueError("Expected nonempty append")
    ids = {x["id"] for x in current}
    topics = {x["topic_key"] for x in current}
    for row in rows:
        if row["id"] in ids or row["topic_key"] in topics:
            raise ValueError("Duplicate append")
        ids.add(row["id"])
        topics.add(row["topic_key"])
    end = raw.rfind("]")
    new = raw[:end].rstrip() + (",\n" if current else "\n")
    new += ",\n".join("  "+json.dumps(row, ensure_ascii=False, indent=2).replace("\n", "\n  ") for row in rows)
    new += "\n"+raw[end:]
    assert json.loads(new) == current + rows
    return new

def ci_runs(ref, sha):
    repo = os.environ["GITHUB_REPOSITORY"]
    data = gh("api", f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100")
    if data.get("total_count",0) > 100:
        raise RuntimeError("Too many exact-head runs; refusing incomplete CI evaluation")
    return [r for r in data["workflow_runs"] if r["head_sha"] == sha]

def legacy_active():
    repo = os.environ["GITHUB_REPOSITORY"]
    legacy = {"mako-film-stories","audiogram_posts","daily_content_posts","discussion_posts","funny_clip_posts","post-note","post-podcast","quick_reply_posts","random_episode_share","receive-dispatch","rotate_survey","social_pack_posts","trend-episode-tiein","weekly_digest_thread"}
    for status in ("queued","in_progress","waiting","pending","requested"):
        data = gh("api", f"repos/{repo}/actions/runs?branch=main&status={status}&per_page=100")
        if data.get("total_count", 0) > 100:
            return True
        if any(Path(r["path"].split("@")[0]).stem in legacy for r in data["workflow_runs"]):
            return True
    return False

def ci_success(runs):
    """Never hide a failed PR check behind a successful workflow_dispatch."""
    latest = {}
    for run in runs:
        key = (run.get("workflow_id", run.get("path")), run["event"])
        if key not in latest or run["id"] > latest[key]["id"]:
            latest[key] = run
    return bool(latest) and any(
        r.get("path","").split("@")[0].endswith("/"+CI) and r["conclusion"] == "success"
        for r in latest.values()
    ) and all(r["status"] == "completed" and r["conclusion"] == "success" for r in latest.values())

def write_handoff(path, ids, **details):
    if path:
        path.write_text(json.dumps(dict(details,ids=ids),ensure_ascii=False)+"\n")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("queue", type=Path)
    p.add_argument("report", type=Path)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--handoff",type=Path)
    p.add_argument("--ledger",type=Path)
    args = p.parse_args()
    if not args.apply:
        print("Dry run; no PR or merge")
        return
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Only main workflow may promote")
    repo = os.environ["GITHUB_REPOSITORY"]
    prs = gh("pr","list","--base","main","--state","open","--limit","100",
             "--json","number,headRefName,headRefOid")
    managed = [x for x in prs if x["headRefName"].startswith(PREFIX)]
    if len(managed) > 1:
        raise RuntimeError("More than one managed PR; refusing concurrent merges")
    cmd("git","fetch","origin","main")
    current = json.loads(cmd("git","show","origin/main:"+BANK))
    queue = {}
    for item in json.loads(args.queue.read_text())["items"]:
        if not item.get("draft"):
            continue
        try:
            row = materialize(item)
            queue[row["id"]] = row
        except (ValueError, KeyError, TypeError):
            continue
    report = json.loads(args.report.read_text())
    progress = json.loads(args.ledger.read_text()) if args.ledger and args.ledger.exists() else {}
    if managed:
        pr = managed[0]
        head, sha, number = pr["headRefName"], pr["headRefOid"], pr["number"]
        details = gh("api",f"repos/{repo}/pulls/{number}")
        if details["head"]["repo"]["full_name"] != repo:
            raise RuntimeError("Foreign head repository")
        files = gh("api",f"repos/{repo}/pulls/{number}/files?per_page=100")
        if [x["filename"] for x in files] != [BANK]:
            raise RuntimeError("Unexpected PR files")
        cmd("git","fetch","origin",head)
        candidate = json.loads(cmd("git","show",sha+":"+BANK))
        if candidate[:len(current)] != current or len(candidate) <= len(current):
            cmd("gh","pr","close",str(number),"--comment","Main bank changed; automation will recreate an append-only PR from current main.")
            print("Closed stale managed PR; next run rebases from current main")
            return
        for row in candidate[len(current):]:
            if row != queue.get(row["id"]):
                cmd("gh","pr","close",str(number),"--comment","Writer updated the draft; rebuild from current queue.")
                print("Closed outdated candidate; new version will be processed next run")
                return
            if report.get(row["id"],{}).get("status") != "ready":
                print("Hold: current technical image check not ready", row["id"])
                write_handoff(args.handoff,[r["id"] for r in candidate[len(current):]],
                              pr=number,head=sha,error="Candidate technical image check not ready",
                              repair="connector_handoff_or_isolate")
                return
        runs = ci_runs(head,sha)
        if not runs:
            cmd("gh","workflow","run",CI,"--ref",head)
            print("Dispatched existing CI; merge only after success")
            return
        latest = max(runs,key=lambda r:r["id"])
        if not ci_success(runs):
            statuses = sorted({(r.get("event"),r.get("status"),r.get("conclusion")) for r in runs},key=str)
            print("Hold: exact-head CI", number, sha, statuses)
            if all(r["status"] == "completed" for r in runs):
                write_handoff(args.handoff,[r["id"] for r in candidate[len(current):]],
                              pr=number,head=sha,error="CI blocked: "+str(statuses),
                              repair="connector_handoff_or_isolate")
            return
        if legacy_active():
            print("Hold: active legacy publication workflow")
            return
        # Recheck main bank and active publication immediately before merge.
        cmd("git","fetch","origin","main")
        if json.loads(cmd("git","show","origin/main:"+BANK)) != current or legacy_active():
            return
        cmd("gh","pr","merge",str(number),"--merge","--match-head-commit",sha)
        write_handoff(args.handoff,[r["id"] for r in candidate[len(current):]],pr=number,head=sha,merged=True)
        cmd("gh","workflow","run",CI,"--ref","main")
        print("Merged PR",number,"CI run",latest["id"],"; dispatched main CI")
        return
    rows = []
    # Oldest verified unmerged entries first; one failed image/CI cannot poison a batch.
    for identity, result in sorted(report.items(), key=lambda pair: (
        progress.get("items",{}).get(pair[0],{}).get("ready_since") or "9999",pair[0])):
        row = queue.get(identity)
        if result.get("status") != "ready" or row is None or fingerprint(row) != result.get("digest"):
            continue
        try:
            if validate(row,current+rows,enrich(row)) == "ready":
                rows.append(row)
        except Exception as exc:
            print("Hold individual candidate",identity,str(exc)[:300])
            continue
        if len(rows) >= 1:
            break
    if not rows:
        print("No source-confirmed image-backed new stories")
        return
    raw = cmd("git","show","origin/main:"+BANK)+"\n"
    name = PREFIX+hashlib.sha256((cmd("git","rev-parse","origin/main")+json.dumps(rows,sort_keys=True)).encode()).hexdigest()[:16]
    cmd("git","switch","-c",name,"origin/main")
    Path(BANK).write_text(append_rows(raw,rows),encoding="utf-8")
    bank.load_bank(require_full=True)
    cmd("git","add",BANK)
    cmd("git","commit","-m","Append source-confirmed film stories")
    # If PR creation previously failed after pushing, reuse only the identical remote bank.
    remote = cmd("git","ls-remote","--heads","origin",name)
    if remote:
        cmd("git","fetch","origin",name)
        if json.loads(cmd("git","show","FETCH_HEAD:"+BANK)) != current+rows:
            raise RuntimeError("Existing candidate branch has unexpected bank")
    else:
        cmd("git","push","origin",name)
    print(cmd("gh","pr","create","--base","main","--head",name,"--title","Append source-confirmed film stories","--body","Append-only automated stock promotion. Existing visual audit required before merge."))
    cmd("gh","workflow","run",CI,"--ref",name)

if __name__ == "__main__":
    main()

