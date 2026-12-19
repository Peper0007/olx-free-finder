"""BalkanAuction.com — new lots in chosen categories (dashboard tab «Аукционы»).

The category listing sorted newest first (?sort=startDesc, 60 lots a page, ?offset=60…) shows for every lot:
title, thumbnail, current price (bid or «buy now»), time left and the lot type (auction / fixed price).
Newest first, because the popular categories have hundreds of lots ending every hour: sorted by end time,
a few pages would only reach lots ending in minutes — too late to act. A new lot usually runs for days.
We keep lots that end between `min_left_min` minutes and `window_h` hours from now and cost up to `max_eur`;
Gemini then judges whether the price is far below what the thing sells for (finder/deals.py, group «auction»).
"""
from __future__ import annotations

import re
import time

from bs4 import BeautifulSoup

from ..common import Ad, abs_url, clean, get, log

BASE = "https://balkanauction.com"
LIST_URL = BASE + "/bg/category/{cat}/?sort=startDesc&offset={offset}"
PAGE_SIZE = 60

_UNITS = {"д": 86400, "ден": 86400, "дни": 86400, "ч": 3600, "час": 3600, "часа": 3600,
          "м": 60, "мин": 60, "минути": 60, "минута": 60, "с": 1, "сек": 1, "секунди": 1, "секунда": 1}
_PART = re.compile(r"(\d+)\s*([а-я]+)", re.I)


def seconds_left(text: str) -> int | None:
    """'6д 3ч 4м' → seconds; '3м 41с', '16 секунди'; 'завършил' / unknown → None."""
    text = (text or "").strip().lower()
    if not text or "завърш" in text:
        return None
    total, found = 0, False
    for num, unit in _PART.findall(text):
        mult = _UNITS.get(unit)
        if mult is None:
            continue
        total += int(num) * mult
        found = True
    return total if found else None


def _price(item) -> float | None:
    wrap = item.select_one(".price-wrapper")
    if wrap is None:
        return None
    whole = clean(wrap.select_one(".int-part").get_text() if wrap.select_one(".int-part") else "")
    frac = clean(wrap.select_one(".frac-part").get_text() if wrap.select_one(".frac-part") else "")
    digits = re.sub(r"\D", "", whole)
    if not digits:
        return None
    value = float(digits) + (float("0." + re.sub(r"\D", "", frac)) if re.sub(r"\D", "", frac) else 0.0)
    if "лв" in wrap.get_text() and "€" not in wrap.get_text():
        value = value / 1.95583
    return round(value, 2)


def parse_listing(html: str, now: float | None = None) -> list[Ad]:
    """All open lots of a listing page, in page order (finished ones are skipped)."""
    now = time.time() if now is None else now
    soup = BeautifulSoup(html, "lxml")
    out: list[Ad] = []
    for item in soup.select(".auction-list.search a.item"):
        href = item.get("href") or ""
        m = re.search(r"/auction/(\d+)", href)
        if not m:
            continue
        classes = item.get("class") or []
        if "finished" in classes:
            continue
        left = seconds_left(item.select_one(".time-remaining").get_text(" ") if item.select_one(".time-remaining") else "")
        if left is None:
            continue
        price = _price(item)
        if price is None:
            continue
        img = item.select_one("img.thumb")
        thumb = (img.get("data-src") or img.get("src") or "") if img else ""
        photo = abs_url(thumb.replace("/thumb/", "/"), BASE) if thumb else ""
        user = item.select_one(".username")
        fixed = any("fixedPrice" in c for c in classes)
        ad = Ad(
            source="balkan",
            ad_id=m.group(1),
            title=clean(item.select_one(".title").get_text() if item.select_one(".title") else ""),
            url=f"{BASE}/bg/auction/{m.group(1)}",
            photos=[photo] if photo else [],
            seller=clean(user.get_text()) if user else "",
            price=price,
            delivery="по пощата / куриер (BalkanAuction)",
        )
        ad.ends_at = now + left
        ad.lot_type = "fixed" if fixed else "auction"
        out.append(ad)
    return out


def fetch(categories: list, max_eur: float, window_h: float = 240, min_left_min: float = 20,
          max_pages: int = 2, now: float | None = None) -> list[Ad]:
    """The newest lots of each category that end within the window and cost up to max_eur
    (already evaluated ones are dropped by the caller via its «seen» marks)."""
    now = time.time() if now is None else now
    lo, hi = now + min_left_min * 60, now + window_h * 3600
    found: dict[str, Ad] = {}
    for cat in categories or []:
        cat = str(cat).strip().strip("/").split("/")[0]
        if not cat.isdigit():
            continue
        got = 0
        for page in range(max(1, int(max_pages))):
            try:
                html = get(LIST_URL.format(cat=cat, offset=page * PAGE_SIZE), pause=1.0, retries=1).text
            except Exception as exc:
                log.warning("balkan category %s page %s failed: %s", cat, page + 1, exc)
                break
            ads = parse_listing(html, now)
            if not ads:
                break
            for ad in ads:
                if lo <= ad.ends_at <= hi and 0 < ad.price <= max_eur:
                    found.setdefault(ad.key, ad)
                    got += 1
        log.info("balkan category %s: %s lots in the window", cat, got)
    return list(found.values())
