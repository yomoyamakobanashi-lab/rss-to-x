"""Free Commons discovery; never promote an unreviewed image."""
import re
import requests
from urllib.parse import urlsplit
from scripts import mako_film_stories as bank

API = "https://commons.wikimedia.org/w/api.php"

def approved_asset(row):
    assets = bank.visual_assets(row)
    for field, url in assets:
        asset = row[field]
        qa = asset.get("qa_review") or {}
        if qa.get("status") == "rechecked" and qa.get("note") and qa.get("checked_on"):
            continue
        return None
    return assets[0] if assets else None

def discover(row):
    """Metadata only; Commons license labels are not independent legal clearance."""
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
                      "relation": "Requires individual relevance and rights review"})
    return found[:3]

def enrich(row):
    asset = approved_asset(row)
    if asset:
        field, url = asset
        if bank._reachable_image(row, url):
            return {"status": "verified_existing_asset", "field": field, "url": url}
        return {"status": "hold", "reason": "Approved image currently unavailable"}
    return {"status": "review_required", "candidates": discover(row)}
