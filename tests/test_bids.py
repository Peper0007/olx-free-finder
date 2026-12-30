"""Auction bids in the dashboard are re-read while the lot is running."""
from finder import bids

NOW = 1_000_000.0


def lot(mins, **kw):
    return {"kind": "auction", "lot_type": "auction", "url": f"u{mins}", "status": "new", "price_eur": 0.01, "ends_at": NOW + mins * 60, **kw}


def go(lots, pages, everything=False):
    saved = {}
    load = lambda lo, hi: {k: f for k, f in lots.items() if lo < f["ends_at"] < hi}
    n = bids.refresh(load, saved.__setitem__, NOW, everything=everything, lookup=lambda u: pages.get(u, {"ends_at": None, "price": None}), clock=lambda: NOW)
    return n, saved


def test_new_bid_is_saved_with_time_and_first_price():
    n, s = go({"a": lot(60, sold_median=40.0)}, {"u60": {"price": 9.5, "ends_at": NOW + 60 * 60 + 200}})
    assert n == 1
    assert s["a"] == {"bid_at": NOW, "price_eur": 9.5, "price_found": 0.01, "sold_net": 19.5, "ends_at": NOW + 3800}


def test_same_bid_only_updates_time_and_first_price_is_kept():
    _, s = go({"a": lot(60), "b": lot(61, price_eur=5, price_found=0.01)}, {"u60": {"price": 0.01, "ends_at": None}, "u61": {"price": 7.0, "ends_at": None}})
    assert s == {"a": {"bid_at": NOW}, "b": {"bid_at": NOW, "price_eur": 7.0}}


def test_skipped_fixed_ended_and_unreadable_are_left_alone():
    lots = {"a": lot(10, status="skip"), "b": lot(11, status="bought"), "c": lot(12, lot_type="fixed"), "d": lot(-5), "e": lot(13), "f": lot(14, kind="soc")}
    pages = {f["url"]: {"price": 3.0, "ends_at": None} for k, f in lots.items() if k != "e"}
    assert go(lots, pages) == (0, {})


def test_far_lots_only_on_the_hourly_pass():
    lots, pages = {"a": lot(600)}, {"u600": {"price": 2.0, "ends_at": None}}
    assert go(lots, pages)[0] == 0 and go(lots, pages, everything=True)[0] == 1
