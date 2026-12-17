"""Free Commons discovery; never promote an unreviewed image."""
import re
import argparse
import copy
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
import requests
from urllib.parse import urlsplit
from scripts import mako_film_stories as bank

API = "https://commons.wikimedia.org/w/api.php"

def approved_asset(row):
    assets = bank.visual_assets(row)
    # _asset_url already enforces the rights_checked status and evidence fields.
    # No second semantic reviewer is required.
    return assets[0] if assets else None

def discover(row):
    """Metadata only; Commons license labels do not alone establish reuse rights."""
    first = row["posts"][0]
    title = re.search(r"『([^』]+)』", first)
    query = title.group(1) if title else row["topic_key"].replace("-", " ")
    params = dict(action="query", generator="search", gsrsearch=query,
                  gsrnamespace=6, gsrlimit=5, prop="imageinfo",
                  iiprop="url|mime|size|extmetadata", format="json",
                  iiextmetadatafilter="LicenseShortName|LicenseUrl|Artist|Credit|UsageTerms")
    response = requests.get(API, params=params, timeout=15,
                            headers={"User-Agent": bank.MEDIA_USER_AGENT},
                            allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Unexpected Commons response")
    found = []
    for page in response.json().get("query", {}).get("pages", {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        license_name = str(meta.get("LicenseShortName", {}).get("value", ""))
        if not (license_name in {"Public domain", "CC0"} or
                re.fullmatch(r"CC BY(?:-SA)? [1-4]\\.0", license_name)):
            continue
        if info.get("mime") not in {"image/jpeg", "image/png", "image/webp"}:
            continue
        if not 0 < info.get("size", 0) <= 5*1024*1024:
            continue
        url = info.get("url", "")
        if urlsplit(url).hostname not in bank.POSTER_HOSTS:
            continue
        found.append({"status": "candidate_only", "asset_title": page["title"],
                      "source_url": info.get("descriptionurl"), "image_url": url,
                      "license_claim": license_name, "metadata": meta,
                      "relation": "Requires selection and rights confirmation by the writer"})
    return found[:3]

def enrich(row):
    asset = approved_asset(row)
    if asset:
        for field, url in bank.visual_assets(row):
            if bank._reachable_image(row, url):
                return {"status": "verified_existing_asset", "field": field, "url": url}
        return {"status": "hold", "reason": "Approved image currently unavailable"}
    return {"status": "review_required", "candidates": discover(row)}

def fingerprint(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def normalize_loc_jpeg(asset):
    """Use the approved LOC storage endpoint for the identical P&P resource."""
    if not isinstance(asset, dict) or asset.get("status") != "rights_checked":
        return
    url = asset.get("image_url")
    if not isinstance(url, str):
        return
    match = re.fullmatch(
        r"https://cdn\.loc\.gov(/service/pnp/[A-Za-z0-9_-]+/[0-9]+/[A-Za-z0-9_-]+\.jpg)", url
    )
    if match:
        asset["image_url"] = "https://tile.loc.gov/storage-services" + match.group(1)


def normalize_stock_asset(field, asset):
    normalize_loc_jpeg(asset)
    if (field == "related_image" and isinstance(asset, dict)
            and asset.get("status") == "rights_checked"):
        # The cleared Paris plate exceeds 5 MiB. Use its own Commons rendition.
        if asset.get("image_url") == "https://upload.wikimedia.org/wikipedia/commons/f/f3/Le_trottoir_roulant%2C_Exposition_Universelle_1900.jpg":
            asset["image_url"] = (
                "https://thumb.wikimedia.org/wikipedia/commons/thumb/f/f3/"
                "Le_trottoir_roulant%2C_Exposition_Universelle_1900.jpg/"
                "1280px-Le_trottoir_roulant%2C_Exposition_Universelle_1900.jpg"
            )
        kind = asset.get("asset_kind")
        if kind in ("historical_device", "historical_advertisement"):
            asset["asset_kind"] = "related_object"
        elif kind == "historical_illustration":
            asset["asset_kind"] = "historical_art"


def materialize(item):
    """Attach only a previously cleared separate asset record; never candidate metadata."""
    row = copy.deepcopy(item["draft"])
    for key in ("related_image", "poster"):
        normalize_stock_asset(key, row.get(key))
    image = item.get("image") or {}
    if not bank.visual_assets(row) and image.get("status") == "rights_checked":
        field = "related_image" if image.get("asset_kind") else "poster"
        row[field] = copy.deepcopy(image)
        normalize_stock_asset(field, row[field])
        bank.visual_assets(row)
    return row

def collect(queue, old, existing, limit=6):
    result, attempted = {}, 0
    def priority(item):
        row = item.get("draft") or {}
        prior = old.get(row.get("id"), {})
        # Writer-completed assets and changed drafts must precede discovery-only work.
        try:
            row = materialize(item)
            ready = row.get("review_status") == "source_checked" and bool(approved_asset(row))
        except (ValueError, KeyError, TypeError):
            ready = False
        changed = prior.get("digest") != fingerprint(row)
        return (not ready, not changed, prior.get("last_attempt", ""))
    for item in sorted(queue["items"], key=priority):
        if not isinstance(item.get("draft"), dict) or not item["draft"].get("id"):
            continue
        row = item["draft"]
        identity = row["id"]
        if any(x["id"] == identity or x["topic_key"] == row.get("topic_key") for x in existing):
            continue
        if (item.get("validation") or {}).get("pr"):
            continue
        try:
            row = materialize(item)
        except (ValueError, KeyError, TypeError) as exc:
            result[identity] = {"status":"hold","reason":str(exc)[:300]}
            continue
        digest = fingerprint(row)
        previous = old.get(identity, {})
        if previous.get("digest") == digest and previous.get("status") == "review_required":
            result[identity] = previous
            continue
        if attempted >= limit:
            if previous.get("digest") == digest:
                result[identity] = previous
            continue
        attempted += 1
        try:
            entry = enrich(row)
        except Exception as exc:
            entry = {"status":"hold","reason":str(exc)[:300]}
        result[identity] = dict(entry,digest=digest,last_attempt=datetime.now(timezone.utc).isoformat())
    return result

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("queue",type=Path)
    parser.add_argument("report",type=Path)
    args = parser.parse_args()
    prior = json.loads(args.report.read_text()) if args.report.exists() else {}
    results = collect(json.loads(args.queue.read_text()),prior,bank.load_bank())
    args.report.write_text(json.dumps(results,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    from collections import Counter
    print("Image stage:",dict(Counter(x["status"] for x in results.values())))

if __name__ == "__main__":
    main()
