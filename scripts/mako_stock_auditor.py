"""Independent mechanical checks. Semantic approvals must be real, never generated."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
from datetime import date
from scripts import mako_film_stories as bank
from scripts.mako_image_enricher import enrich, approved_asset

def fingerprint(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def review_ok(record):
    try:
        return (record.get("status") == "rechecked" and
                bool(record.get("note")) and bool(date.fromisoformat(record["checked_on"])))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False

def validate(row, existing, image):
    if any(x["id"] == row["id"] or x["topic_key"] == row["topic_key"] for x in existing):
        return "duplicate_or_published"
    if not review_ok(row.get("qa_review") or {}) or row.get("review_status") != "source_checked":
        return "editorial_review_required"
    if not approved_asset(row) or image.get("status") != "verified_existing_asset":
        return "image_review_or_download_required"
    if not review_ok(row[image["field"]].get("qa_review") or {}):
        return "image_review_required"
    # Validate against the production loader and renderer without writing to the bank.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        original = bank.BANK
        try:
            bank.BANK = Path(tmp) / "bank.json"
            bank.BANK.write_text(json.dumps(existing + [row], ensure_ascii=False), encoding="utf-8")
            bank.load_bank(require_full=True)
            bank.render(row, visual_field=image["field"])
        finally:
            bank.BANK = original
    return "ready"

def run(queue, previous, existing, limit=6):
    results = {}
    attempted = 0
    for item in queue["items"]:
        row = item.get("draft")
        if not isinstance(row, dict) or not row.get("id"):
            continue
        identity = row["id"]
        if any(x["id"] == identity or x["topic_key"] == row.get("topic_key") for x in existing):
            results[identity] = {"status": "duplicate_or_published"}
            continue
        digest = fingerprint(row)
        old = previous.get(identity, {})
        # Keep unreviewed search results until the draft changes. Retry transient errors,
        # and verify already-cleared media again immediately before promotion.
        if old.get("digest") == digest and old.get("image", {}).get("status") == "review_required" and old["image"].get("candidates"):
            results[identity] = old
            continue
        if attempted >= limit:
            results[identity] = old if old.get("digest") == digest else {"digest": digest, "status": "queued"}
            continue
        # No duplicate PRs for entries that already have an independently tracked PR.
        if (item.get("validation") or {}).get("pr"):
            results[identity] = {"digest": digest, "status": "existing_pr", "pr": item["validation"]["pr"]}
            continue
        attempted += 1
        try:
            image = enrich(row)
            status = validate(row, existing, image)
            results[identity] = {"digest": digest, "status": status, "image": image}
            if status == "ready":
                results[identity]["draft"] = copy.deepcopy(row)
        except Exception as exc:
            results[identity] = {"digest": digest, "status": "hold", "reason": str(exc)[:300]}
    return results

def main():
    p = argparse.ArgumentParser()
    p.add_argument("queue", type=Path)
    p.add_argument("report", type=Path)
    args = p.parse_args()
    old = json.loads(args.report.read_text()) if args.report.exists() else {}
    queue = json.loads(args.queue.read_text())
    result = run(queue, old, bank.load_bank(), 6)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    from collections import Counter
    print(dict(Counter(x["status"] for x in result.values())))

if __name__ == "__main__":
    main()
