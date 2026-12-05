"""Independent mechanical checks. Semantic approvals must be real, never generated."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
from datetime import date, datetime, timezone
from urllib.parse import urlsplit
from scripts import mako_film_stories as bank
from scripts.mako_image_enricher import enrich, approved_asset, materialize

def fingerprint(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def review_ok(record):
    try:
        return (record.get("status") == "rechecked" and
                bool(record.get("note")) and bool(date.fromisoformat(record["checked_on"])))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False

def check_structure(row):
    day = row["weekday"]
    if type(day) is not int or not 0 <= day <= 6 or row["category"] != bank.CATEGORIES[day]:
        raise ValueError("Invalid category")
    posts = row["posts"]
    if not 3 <= len(posts) <= 6 or not all(isinstance(p, str) and p.strip() for p in posts):
        raise ValueError("Invalid body")
    if "#まこの映画小話" not in posts[0] or "http" in posts[0]:
        raise ValueError("Invalid root")
    if not row.get("sources"):
        raise ValueError("Missing sources")
    for s in row["sources"]:
        u = urlsplit(s["url"])
        if u.scheme != "https" or not u.hostname or u.username or u.password or not s.get("name") or not s.get("supports"):
            raise ValueError("Invalid reference")
    bank.render(row)

def validate(row, existing, image):
    if any(x["id"] == row["id"] or x["topic_key"] == row["topic_key"] for x in existing):
        return "duplicate_or_published"
    check_structure(row)
    if not review_ok(row.get("qa_review") or {}) or row.get("review_status") != "source_checked":
        return "editorial_review_required"
    if not approved_asset(row) or image.get("status") != "verified_existing_asset":
        return "image_review_or_download_required"
    if any(not review_ok(row[field].get("qa_review") or {}) for field, _ in bank.visual_assets(row)):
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

def run(queue, previous, existing, limit=6, image_results=None):
    results = {}
    attempted = 0
    def priority(item):
        row = item.get("draft") or {}
        old = previous.get(row.get("id"), {})
        return old.get("last_attempt", "") if old.get("digest") == fingerprint(row) else ""
    for item in sorted(queue["items"], key=priority):
        row = item.get("draft")
        if not isinstance(row, dict) or not row.get("id"):
            continue
        identity = row["id"]
        try:
            row = materialize(item)
        except (ValueError, KeyError, TypeError) as exc:
            results[identity] = {"status": "hold", "reason": str(exc)[:300]}
            continue
        if any(x["id"] == identity or x["topic_key"] == row.get("topic_key") for x in existing):
            results[identity] = {"status": "duplicate_or_published"}
            continue
        digest = fingerprint(row)
        old = previous.get(identity, {})
        # Keep unreviewed search results until the draft changes. Retry transient errors,
        # and verify already-cleared media again immediately before promotion.
        if image_results is None and old.get("digest") == digest and old.get("image", {}).get("status") == "review_required":
            results[identity] = old
            continue
        if (item.get("validation") or {}).get("pr"):
            results[identity] = {"digest": digest, "status": "existing_pr", "pr": item["validation"]["pr"]}
            continue
        if image_results is None and attempted >= limit:
            results[identity] = old if old.get("digest") == digest else {"digest": digest, "status": "queued"}
            continue
        attempted += 1
        now = datetime.now(timezone.utc).isoformat()
        try:
            check_structure(row)
            image = enrich(row) if image_results is None else image_results.get(identity, {})
            if image_results is not None and image.get("digest") != digest:
                image = {"status": "queued"}
            status = validate(row, existing, image)
            results[identity] = {"digest": digest, "status": status, "image": image, "last_attempt": now}
            if status == "ready":
                results[identity]["draft"] = copy.deepcopy(row)
        except Exception as exc:
            results[identity] = {"digest": digest, "status": "hold", "reason": str(exc)[:300], "last_attempt": now}
    return results

def main():
    p = argparse.ArgumentParser()
    p.add_argument("queue", type=Path)
    p.add_argument("report", type=Path)
    p.add_argument("--images", type=Path)
    args = p.parse_args()
    old = json.loads(args.report.read_text()) if args.report.exists() else {}
    queue = json.loads(args.queue.read_text())
    images = json.loads(args.images.read_text()) if args.images else None
    result = run(queue, old, bank.load_bank(), 6, images)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    from collections import Counter
    print(dict(Counter(x["status"] for x in result.values())))

if __name__ == "__main__":
    main()
