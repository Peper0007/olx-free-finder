"""Bazar.bg — all ads with the "Подарявам" (free) filter, newest first."""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from ..common import Ad, abs_url, clean, get, log, stop_when_seen

BASE = "https://bazar.bg"
LIST_URL = BASE + "/obiavi?free=1&sort=date&page={page}"


_NUM = re.compile(r"(\d[\d\s]*(?:[.,]\d+)?)")


def price_eur(text: str) -> float | None:
    """'15,34 €' → 15.34; '30 лв' → in EUR; 'Подарявам' → 0; no number → None."""
    if not text:
        return None
    if "Подарявам" in text:
        return 0.0
    m = _NUM.search(text)
    if not m:
        return None
    try:
        value = float(m.group(1).replace(" ", "").replace("\u00a0", "").replace(",", "."))
    except ValueError:
        return None
    return round(value / 1.95583, 2) if "лв" in text and "€" not in text else value


def parse_listing(html: str, max_price: float | None = None) -> list[Ad]:
    """Free ads only; with max_price also paid ads costing up to max_price EUR."""
    soup = BeautifulSoup(html, "lxml")
    ads: list[Ad] = []
    seen: set[str] = set()
    for a in soup.select("div.listItemContainer a.listItemLink[data-id]"):
        ad_id = a.get("data-id", "").strip()
        if not ad_id or ad_id in seen:
            continue
        seen.add(ad_id)
        price = clean(a.select_one(".price").get_text(" ") if a.select_one(".price") else "")
        value = 0.0
        if max_price is None:
            if price and "Подарявам" not in price:
                continue
        else:
            value = price_eur(price)
            if value is None or value > max_price:
                continue  # «Договаряне», no price, or too expensive
        img = a.select_one("img")
        photo = abs_url((img.get("data-src") or img.get("src") or "") if img else "", BASE)
        title_el = a.select_one("span.title")
        ads.append(
            Ad(
                source="bazar",
                ad_id=ad_id,
                title=clean(title_el.get_text() if title_el else a.get("title")),
                url=abs_url(a.get("href", ""), BASE),
                location=clean(a.select_one(".location").get_text() if a.select_one(".location") else ""),
                posted=clean(a.select_one(".date").get_text() if a.select_one(".date") else ""),
                photos=[photo] if photo else [],
                needs_details=True,
                price=value,
            )
        )
    return ads


def parse_details(html: str, ad: Ad) -> None:
    """Fill description and extra photos from the ad page."""
    soup = BeautifulSoup(html, "lxml")
    desc = soup.select_one('[itemprop="description"]')
    if desc:
        ad.description = clean(desc.get_text(" "))[:1500]
    else:
        for s in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(s.string or "{}")
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Product":
                ad.description = clean(re.sub(r"<[^>]+>", " ", data.get("description", "")))[:1500]
                break
    photos: list[str] = []
    for img in soup.select("img"):
        src = img.get("data-src") or img.get("src") or ""
        if "/bazar/" in src and "/pics/" in src:
            u = abs_url(src, BASE)
            if u not in photos:
                photos.append(u)
    if photos:
        ad.photos = photos[:4]


def _pages(pages: int):
    for page in range(1, pages + 1):
        try:
            ads = parse_listing(get(LIST_URL.format(page=page), pause=1.5).text)
        except Exception as exc:
            log.warning("bazar page %s failed: %s", page, exc)
            return
        log.info("bazar page %s: %s free ads", page, len(ads))
        if not ads:
            return
        yield ads


def fetch(pages: int = 10, seen=None) -> list[Ad]:
    return stop_when_seen(_pages(pages), seen, "Bazar")


def enrich(ad: Ad) -> None:
    try:
        parse_details(get(ad.url, pause=2).text, ad)
    except Exception as exc:
        log.warning("bazar details failed for %s: %s", ad.url, exc)
