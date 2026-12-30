"""Keeps the bids of the dashboard tab «Аукционы» fresh.

The search saves a lot once, with the bid of that moment (often 0.01 €), and never looks at it again.
This re-reads the lot pages of the auctions still running: lots ending within SOON_H on every finder run,
all the others once an hour (Firestore has a daily quota). Lots marked «мимо» / «купил» and fixed-price lots are left alone.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from .alerts import fetch_lot
from .common import log

SOON_H = 3
ALL_EVERY = 3600
MAX_LOTS = 80        # per run, soonest-ending first
MAX_SEC = 120        # don't hold the run longer than this
LAST_KEY = "_bids_last"


def wanted(f: dict, now: float) -> bool:
    return (f.get("kind") == "auction" and f.get("lot_type") != "fixed" and bool(f.get("url"))
            and (f.get("status") or "new") not in ("skip", "bought") and float(f.get("ends_at") or 0) > now)


def changes(f: dict, info: dict, now: float, *, fees: float = 0.15, ship: float = 5.0) -> dict:
    """Fields to save for a lot after its page was read; {} when the page gave no price."""
    price = info.get("price")
    if price is None:
        return {}
    out: dict = {"bid_at": now}
    old = float(f.get("price_eur") or 0)
    if abs(price - old) >= 0.005:
        out["price_eur"] = price
        if f.get("price_found") is None:
            out["price_found"] = old  # the bid when the bot found the lot
    if float(f.get("sold_median") or 0) > 0:
        out["sold_net"] = round(float(f["sold_median"]) * (1 - fees) - price - ship, 1)
    ends = info.get("ends_at")
    if ends and abs(ends - float(f.get("ends_at") or 0)) > 30:
        out["ends_at"] = ends  # the search only knows «6ч 3м»; late bids may also move the end
    return out


def refresh(load, update, now: float, *, everything: bool, fees: float = 0.15, ship: float = 5.0,
            lookup=fetch_lot, clock=time.time) -> int:
    """`load(lo, hi)` → {doc id: lot} ending in that period, `update(id, fields)` saves. Returns lots refreshed."""
    hi = now + (60 * 86400 if everything else SOON_H * 3600)
    lots = sorted(((k, f) for k, f in load(now, hi).items() if wanted(f, now)), key=lambda x: float(x[1]["ends_at"]))[:MAX_LOTS]
    started = clock()

    def one(item):
        return item, (lookup(item[1]["url"]) if clock() - started < MAX_SEC else {})

    done = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for (key, f), info in pool.map(one, lots):
            fields = changes(f, info, now=clock(), fees=fees, ship=ship)
            if fields:
                update(key, fields)
                done += 1
    log.info("Auction bids refreshed: %s of %s (%s)", done, len(lots), "all" if everything else f"ending within {SOON_H} h")
    return done


def run(settings: dict, seen: dict, now: float) -> int:
    from . import remote
    db = remote._client()
    if db is None:
        return 0
    everything = now - float(seen.get(LAST_KEY, 0)) >= ALL_EVERY - 120
    col = db.collection("deals")
    cfg = (settings.get("deals") or {}).get("comps") or {}
    try:
        done = refresh(
            lambda lo, hi: {d.id: d.to_dict() for d in col.where("ends_at", ">", lo).where("ends_at", "<", hi).stream()},
            lambda key, fields: col.document(key).update(fields),
            now, everything=everything, fees=float(cfg.get("fees", 0.15)), ship=float(cfg.get("ship_eur", 5)))
    except Exception as exc:  # e.g. the daily Firestore quota: stale bids must not fail the search
        log.warning("Auction bids not refreshed: %s: %s", type(exc).__name__, exc)
        return 0
    if everything:
        seen[LAST_KEY] = now
    return done
