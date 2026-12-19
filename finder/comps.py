"""Real sold prices on eBay — a check on Gemini's resale guess before a deal reaches the dashboard.

Gemini's "price_ebay" is a guess and tends to be optimistic (a 1900 German letter scale it priced at €45–60
sells for ~€21). For every deal that passed the score threshold we search eBay.com's *sold* listings for the
verdict's `query_en`, take the middle half of the prices and recompute the expected profit:

    net = median × (1 − fees) − buy price − shipping to us

A deal whose net is below `min_profit_eur` is dropped (score capped below the threshold); otherwise the verdict
gets the real price range and the number of sales. If eBay can't be reached or there are too few sales,
the verdict is kept as is and marked «не проверено» — the owner sees it wasn't checked.
"""
from __future__ import annotations

import re
import statistics
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from .common import get, log

SOLD_URL = "https://www.ebay.com/sch/i.html?_nkw={q}&LH_Sold=1&LH_Complete=1&_ipg=120&rt=nc"
USD_EUR = 0.86  # rough, good enough for a resale estimate
_STOP = {"the", "and", "with", "for", "vintage", "antique", "old", "set", "of", "a", "in"}
_PRICE = re.compile(r"(EUR|US \$|\$|£|GBP)\s*([\d.,]+)|([\d.,]+)\s*(EUR|€)")


def _to_float(num: str) -> float | None:
    num = num.strip()
    if re.search(r",\d{2}$", num):          # 1.234,56 (eBay.de style)
        num = num.replace(".", "").replace(",", ".")
    else:                                   # 1,234.56
        num = num.replace(",", "")
    try:
        return float(num)
    except ValueError:
        return None


def parse_price(text: str) -> float | None:
    """'$28.00' / 'US $1,234.50' / 'EUR 28,00' / '$10.00 to $20.00' (first) → EUR."""
    m = _PRICE.search(text or "")
    if not m:
        return None
    cur = m.group(1) or m.group(4)
    val = _to_float(m.group(2) or m.group(3))
    if val is None:
        return None
    if "$" in cur:
        val *= USD_EUR
    elif cur in ("£", "GBP"):
        val *= 1.17
    return round(val, 2)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


def parse_sold(html: str, query: str) -> list[float]:
    """Prices (EUR) of sold listings that match at least half of the query's words.
    Stops at eBay's «results matching fewer words» block — those are other things."""
    soup = BeautifulSoup(html, "lxml")
    want = _words(query)
    need = max(1, (len(want) + 1) // 2)
    prices = []
    river = soup.select("li.s-card, li.s-item, li.srp-river-answer")
    for li in river:
        cls = " ".join(li.get("class") or [])
        if "srp-river-answer" in cls:
            if prices:
                break
            continue
        title_el = li.select_one(".s-card__title, .s-item__title")
        price_el = li.select_one(".s-card__price, .s-item__price")
        if not title_el or not price_el:
            continue
        title = title_el.get_text(" ", strip=True)
        if not title or title.lower().startswith("shop on ebay"):
            continue
        if want and len(want & _words(title)) < need:
            continue
        p = parse_price(price_el.get_text(" ", strip=True))
        if p and p > 0:
            prices.append(p)
    return prices


def summarize(prices: list[float]) -> dict | None:
    """Middle half of the sales (outliers — lots, broken, rare variants — cut off)."""
    if len(prices) < 4:
        return None
    s = sorted(prices)
    q = statistics.quantiles(s, n=4)
    return {"n": len(s), "median": round(statistics.median(s), 2), "p25": round(q[0], 2), "p75": round(q[2], 2)}


_ebay_blocked = False  # eBay answers 403 to GitHub's servers: after the first refusal skip it for the rest of the run
GOOGLE_MODEL = ""     # set by main.py from settings «model»; "" = no Google fallback
GOOGLE_PROMPT = """Find what this item really SELLS for second-hand: "{q}".
Search the web for SOLD / completed listings (eBay sold listings, Catawiki results, auction results, Etsy sold),
not asking prices of shops. Use only prices you actually found for the same kind of item.
Answer with ONLY a JSON object, no other text:
{{"prices_eur": [list of sold prices you found, converted to EUR, numbers only], "note": "one short line in Russian: what you found"}}
If you found fewer than 3 real sold prices, return {{"prices_eur": [], "note": "мало данных"}}."""


def _ebay(query: str) -> dict | None:
    global _ebay_blocked
    if _ebay_blocked:
        return None
    try:
        resp = get(SOLD_URL.format(q=quote_plus(query)), pause=1.5, retries=1, timeout=25)
        html = resp.text
    except Exception as exc:
        if "403" in str(exc):
            _ebay_blocked = True
        log.warning("eBay sold search failed for %r: %s", query, exc)
        return None
    if "Pardon Our Interruption" in html or "splashui/challenge" in html:
        _ebay_blocked = True
        log.warning("eBay sold search: bot check for %r", query)
        return None
    stats = summarize(parse_sold(html, query))
    if stats:
        stats["src"] = "eBay"
    return stats


def _google(query: str) -> dict | None:
    """Sold prices found by Gemini with Google Search grounding — rougher than eBay's sold list, better than a guess."""
    import json
    import os

    import requests

    from . import ai
    key = os.environ.get("GEMINI_API_KEY")
    if not GOOGLE_MODEL or not key:
        return None
    body = {"contents": [{"role": "user", "parts": [{"text": GOOGLE_PROMPT.format(q=query)}]}],
            "tools": [{"google_search": {}}]}
    try:
        ai._wait_turn(4.5)
        resp = requests.post(ai.API_URL.format(model=GOOGLE_MODEL), params={"key": key}, json=body, timeout=90)
        ai._count(resp.status_code < 500 and resp.status_code != 429)
        if resp.status_code != 200:
            log.warning("Google price search %s for %r: %s", resp.status_code, query, resp.text[:200])
            return None
        parts = resp.json()["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        text = text[text.find("{"):text.rfind("}") + 1]
        data = json.loads(text)
        prices = [float(x) for x in data.get("prices_eur") or [] if isinstance(x, (int, float, str)) and float(x) > 0]
    except Exception as exc:
        log.warning("Google price search failed for %r: %s", query, exc)
        return None
    stats = summarize(prices) if len(prices) >= 3 else None
    if not stats:
        return None
    stats["src"] = "Google"
    stats["note"] = str(data.get("note") or "")[:120]
    return stats


def sold(query: str) -> dict | None:
    """Sold-price summary for an English query: eBay sold listings, else sold prices found via Google; None = unknown."""
    query = (query or "").strip()
    if not query:
        return None
    return _ebay(query) or _google(query)


def check(verdict: dict, buy_eur: float, *, ship_eur: float, fees: float, min_profit: float,
          min_score: int, lookup=sold) -> dict:
    """Adds real eBay sold prices to the verdict; caps the score below `min_score` when the profit isn't there."""
    stats = lookup(verdict.get("query_en", ""))
    if not stats:
        verdict["sold_note"] = "eBay: проданных аналогов не нашлось — цена не проверена"
        return verdict
    net = stats["median"] * (1 - fees) - buy_eur - ship_eur
    verdict.update(sold_n=stats["n"], sold_median=stats["median"], sold_p25=stats["p25"],
                   sold_p75=stats["p75"], sold_net=round(net, 1))
    verdict["price_ebay"] = f"€{stats['p25']:.0f}–{stats['p75']:.0f}"
    where = "eBay продано" if stats.get("src", "eBay") == "eBay" else "по поиску Google (не точные продажи eBay) продано"
    verdict["sold_note"] = (f"{where} {stats['n']} шт: обычно €{stats['p25']:.0f}–{stats['p75']:.0f}, "
                            f"медиана €{stats['median']:.0f} → чистыми ≈ €{net:.0f}")
    verdict["sold_src"] = stats.get("src", "eBay")
    verdict["price"] = f"Etsy {verdict.get('price_etsy', '—')} · eBay {verdict['price_ebay']} ({'продажи' if stats.get('src', 'eBay') == 'eBay' else 'Google'})"
    if net < min_profit:
        verdict["score"] = min(int(verdict.get("score", 0) or 0), min_score - 1)
    return verdict


def buy_price(ad_price: float, hidden_price: str = "") -> float:
    """Buy price in EUR: the ad's price, or the sum named in the text of a «free» ad ('20 лв' → €10.2)."""
    if ad_price:
        return float(ad_price)
    m = re.search(r"(\d+(?:[.,]\d+)?)", hidden_price or "")
    if not m:
        return 0.0
    val = float(m.group(1).replace(",", "."))
    return round(val / 1.95583, 2) if "лв" in hidden_price.lower() or "bgn" in hidden_price.lower() else val


def paid_ok(verdict: dict, buy_eur: float, *, ratio: float, min_profit: float, fees: float, min_score: int,
            lookup=None, unchecked_ok: bool = False) -> bool:
    """Cheap paid find → Telegram only with a real margin on eBay sold prices:
    median × (1 − fees) ≥ ratio × buy price AND − buy price ≥ min_profit. Unchecked (no sales found) → False."""
    check(verdict, buy_eur, ship_eur=0.0, fees=fees, min_profit=min_profit, min_score=min_score, lookup=lookup or sold)
    if not verdict.get("sold_n"):
        # no sold prices anywhere: fall back to the AI score alone (owner's choice while eBay blocks the bot)
        if unchecked_ok:
            verdict["sold_note"] += " — отправлено по оценке ИИ"
        return unchecked_ok
    net_sale = verdict["sold_median"] * (1 - fees)
    ok = net_sale >= ratio * buy_eur and net_sale - buy_eur >= min_profit
    if not ok:
        verdict["sold_note"] += f" — маржа меньше {ratio:g}× / €{min_profit:g}, в Telegram не отправлено"
    return ok
