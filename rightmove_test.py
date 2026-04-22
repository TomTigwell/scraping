"""Rightmove search test.

Criteria:
  - Rent
  - TW10 (Richmond / Ham / Petersham — the TW outcode bordering Richmond Park)
    with a 0.5-mile radius to sweep the park's vicinity.
  - 2 bedrooms (min and max)
  - Max £3000 pcm
  - Flats only
  - Top 5 results

Run:
  python rightmove_test.py

Notes:
  - Uses StealthyFetcher (Camoufox) to bypass Rightmove's bot protection.
  - Rightmove's ToS restricts scraping; this is for a small personal test only.
  - If selectors miss (layout changes), set DEBUG=1 to dump raw HTML snippet.
"""

from __future__ import annotations

import json
import os
import re
import sys
from urllib.parse import quote, urlencode

from scrapling.fetchers import Fetcher, StealthyFetcher


TYPEAHEAD_URL = "https://los.rightmove.co.uk/typeahead"
SEARCH_BASE = "https://www.rightmove.co.uk/property-to-rent/find.html"


def resolve_location(query: str) -> str:
    """Resolve a free-text location to a Rightmove locationIdentifier."""
    # Typeahead wants the query as path segments split every 2 chars, joined by '/'.
    # But the simpler query param form also works:
    url = f"{TYPEAHEAD_URL}?{urlencode({'query': query, 'limit': 10})}"
    r = Fetcher.get(url, stealthy_headers=True)
    if r.status != 200:
        raise RuntimeError(f"Typeahead failed: HTTP {r.status}")
    data = json.loads(r.body)
    matches = data.get("matches") or data.get("typeAheadLocations") or []
    if not matches:
        raise RuntimeError(f"No location matches for {query!r}. Raw: {data}")
    # Prefer a match whose displayName contains the full query (case-insensitive)
    ql = query.lower()
    for m in matches:
        name = (m.get("displayName") or m.get("name") or "").lower()
        if ql in name:
            return m.get("locationIdentifier") or m.get("id")
    # Fallback: first result
    m = matches[0]
    return m.get("locationIdentifier") or m.get("id")


def build_search_url(location_identifier: str) -> str:
    params = {
        "searchType": "RENT",
        "locationIdentifier": location_identifier,
        "radius": "0.5",
        "minBedrooms": "2",
        "maxBedrooms": "2",
        "maxPrice": "3000",
        "propertyTypes": "flat",
        "includeLetAgreed": "false",
        "sortType": "6",  # 6 = newest listed
        "index": "0",
    }
    return f"{SEARCH_BASE}?{urlencode(params)}"


def extract_listings(page, limit: int = 5) -> list[dict]:
    """Extract listing cards from a Rightmove search results page.

    Rightmove ships a JSON blob in window.jsonModel — that's the most stable
    source. Fall back to DOM selectors if that isn't present.
    """
    listings: list[dict] = []

    # Primary: parse the embedded JSON model.
    html = page.body.decode("utf-8", errors="ignore") if isinstance(page.body, bytes) else str(page.body)
    m = re.search(r"window\.jsonModel\s*=\s*(\{.*?\});?\s*</script>", html, re.DOTALL)
    if m:
        try:
            model = json.loads(m.group(1))
            for p in (model.get("properties") or [])[:limit]:
                price = (p.get("price") or {}).get("amount")
                listings.append({
                    "id": p.get("id"),
                    "title": p.get("propertySubType") or p.get("summary"),
                    "bedrooms": p.get("bedrooms"),
                    "bathrooms": p.get("bathrooms"),
                    "price_pcm": f"£{price:,}" if isinstance(price, (int, float)) else (p.get("price") or {}).get("displayPrices", [{}])[0].get("displayPrice"),
                    "address": p.get("displayAddress"),
                    "summary": (p.get("summary") or "").strip(),
                    "url": f"https://www.rightmove.co.uk{p.get('propertyUrl', '')}",
                    "agent": (p.get("customer") or {}).get("brandTradingName"),
                    "added": (p.get("firstVisibleDate") or p.get("listingUpdate", {}).get("listingUpdateDate")),
                })
            if listings:
                return listings
        except (json.JSONDecodeError, KeyError) as e:
            print(f"[warn] jsonModel parse failed: {e}", file=sys.stderr)

    # Fallback: DOM selectors (brittle, may need updating).
    for card in page.css("div.propertyCard-wrapper")[:limit]:
        listings.append({
            "title": card.css_first(".propertyCard-title::text").clean() if card.css_first(".propertyCard-title::text") else None,
            "price_pcm": card.css_first(".propertyCard-priceValue::text").clean() if card.css_first(".propertyCard-priceValue::text") else None,
            "address": card.css_first(".propertyCard-address::text").clean() if card.css_first(".propertyCard-address::text") else None,
            "url": "https://www.rightmove.co.uk" + (card.css_first("a.propertyCard-link::attr(href)") or ""),
        })
    return listings


def main() -> int:
    # Resolve the TW10 outcode. Rightmove's typeahead returns an OUTCODE^NNNN
    # identifier for "TW10" which, combined with radius=0.5, searches within
    # 0.5 miles of the outcode — covering the west/north sides of Richmond Park.
    search_term = os.environ.get("RM_LOCATION", "TW10")
    print(f"Resolving {search_term!r}...")
    loc_id = resolve_location(search_term)
    print(f"  locationIdentifier = {loc_id}")

    url = build_search_url(loc_id)
    print(f"Search URL:\n  {url}\n")

    print("Fetching with StealthyFetcher (headless Camoufox)...")
    page = StealthyFetcher.fetch(
        url,
        headless=True,
        network_idle=True,
        humanize=True,
        wait=2000,
    )
    print(f"  HTTP {page.status}")

    if page.status != 200:
        print("Non-200 response; aborting.")
        if os.environ.get("DEBUG"):
            print(page.body[:2000])
        return 1

    listings = extract_listings(page, limit=5)
    if not listings:
        print("No listings extracted. The page HTML may have changed or returned a captcha.")
        if os.environ.get("DEBUG"):
            snippet = (page.body.decode("utf-8", "ignore") if isinstance(page.body, bytes) else str(page.body))[:3000]
            print("--- HTML snippet ---")
            print(snippet)
        return 2

    print(f"\nFound {len(listings)} listing(s):\n")
    for i, L in enumerate(listings, 1):
        print(f"[{i}] {L.get('price_pcm')} — {L.get('bedrooms')} bed {L.get('title') or 'flat'}")
        print(f"    {L.get('address')}")
        if L.get("summary"):
            s = L["summary"]
            print(f"    {s[:160]}{'...' if len(s) > 160 else ''}")
        print(f"    Agent: {L.get('agent')}  Added: {L.get('added')}")
        print(f"    {L.get('url')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
