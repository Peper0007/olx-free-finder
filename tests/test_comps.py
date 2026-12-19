"""Real eBay sold prices: parser, summary and the profit check that drops over-optimistic deals."""
import json
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from finder import comps
from finder.common import Ad


def card(title, price):
    return (f'<li class="s-card s-card--horizontal"><div class="s-card__title"><span>{title}</span>'
            f'<span class="clipped">Opens in a new window or tab</span></div>'
            f'<span class="s-card__price">{price}</span></li>')


def item(title, price):
    return f'<li class="s-item"><div class="s-item__title">{title}</div><span class="s-item__price">{price}</span></li>'


def test_parse_price():
    assert comps.parse_price("EUR 28,00") == 28.0
    assert comps.parse_price("EUR 1.234,50") == 1234.5
    assert comps.parse_price("$100.00") == round(100 * comps.USD_EUR, 2)
    assert comps.parse_price("$10.00 to $20.00") == round(10 * comps.USD_EUR, 2)
    assert comps.parse_price("Sold") is None


def test_parse_sold_relevance_and_fewer_words_block():
    html = "<ul>" + item("Shop on eBay", "$20.00") + card("Antique German brass letter scale 1900", "$30.00") \
        + card("Vintage letter scale Porto", "EUR 21,00") + card("Kitchen scale digital", "$9.00") \
        + '<li class="srp-river-answer">Results matching fewer words</li>' + card("Brass letter scale rare", "$500.00") + "</ul>"
    got = comps.parse_sold(html, "antique German letter scale")
    assert got == [round(30 * comps.USD_EUR, 2), 21.0], got  # unrelated title and the «fewer words» block dropped


def test_summarize_needs_enough_sales():
    assert comps.summarize([10, 20, 30]) is None
    s = comps.summarize([5, 15, 20, 21, 25, 35, 120])
    assert s["n"] == 7 and s["median"] == 21 and s["p25"] < 21 < s["p75"]


def test_check_drops_unprofitable_and_keeps_good():
    stats = {"n": 28, "median": 21.0, "p25": 15.5, "p75": 35.0}
    v = comps.check({"score": 6, "query_en": "antique letter scale", "price_ebay": "€45–60", "price_etsy": "$50–70"},
                    20.0, ship_eur=5, fees=0.15, min_profit=10, min_score=6, lookup=lambda q: stats)
    assert v["score"] == 5 and v["price_ebay"] == "€16–35" and v["sold_net"] < 0  # the €20 scale: not worth it
    assert "продано 28" in v["sold_note"]
    v = comps.check({"score": 7, "query_en": "x"}, 5.0, ship_eur=5, fees=0.15, min_profit=10, min_score=6,
                    lookup=lambda q: {"n": 10, "median": 40.0, "p25": 30.0, "p75": 50.0})
    assert v["score"] == 7 and v["sold_net"] == 24.0
    v = comps.check({"score": 7, "query_en": "x"}, 5.0, ship_eur=5, fees=0.15, min_profit=10, min_score=6, lookup=lambda q: None)
    assert v["score"] == 7 and "не проверена" in v["sold_note"]  # eBay unreachable / too few sales: kept, marked


def test_deals_run_uses_sold_prices():
    from finder import deals, remote
    settings = json.loads(json.dumps(remote.DEFAULTS))
    settings["deals"]["groups"] = {"optics": {"enabled": True, "max_eur": 150, "queries": ["гелиос"]}}
    settings["deals"]["sites"] = ["olx"]
    ads = [Ad("olx", "1", "Гелиос 44-2", "u1", price=20, posted_at=2), Ad("olx", "2", "Юпитер-9", "u2", price=20, posted_at=1)]
    prices = {"helios 44-2": {"n": 30, "median": 25.0, "p25": 20.0, "p75": 30.0},
              "jupiter 9": {"n": 12, "median": 90.0, "p25": 80.0, "p75": 110.0}}
    saved = []
    with mock.patch.dict(deals.SITES, {"olx": lambda q, c, m: ads}), mock.patch.object(comps, "sold", lambda q: prices[q]):
        deals.run(settings, {}, 1000.0,
                  analyze=lambda g: [{"score": 8, "query_en": "helios 44-2" if a.ad_id == "1" else "jupiter 9"} for a in g],
                  save=lambda ad, v: saved.append((ad.ad_id, v["sold_n"])), requests_left=5, batch=2, time_left=60)
    assert saved == [("2", 12)]  # Helios: 25 × 0.85 − 20 = 1 € → dropped; Jupiter-9 kept with its sales count


def test_mixed_lot_rechecked_by_strong_model():
    """A mixed lot the light model scored 4 is looked at again by the strong model; plain ads and high scores aren't."""
    from finder import ai
    ads = [Ad("olx", "1", "Старини", "u1", price=1), Ad("olx", "2", "Ваза", "u2"), Ad("olx", "3", "Стари неща", "u3")]
    calls = []

    def fake_once(group, **kw):
        calls.append((kw.get("model"), kw.get("photos_per_ad"), [a.ad_id for a in group]))
        if kw.get("model") == "strong":
            return [{"score": 7, "mixed": True}]
        return [{"score": 4, "mixed": True}, {"score": 4, "mixed": False}, {"score": 8, "mixed": True}]
    with mock.patch.object(ai, "_analyze_once", fake_once):
        out = ai.analyze_batch(ads, model="lite", recheck={"model": "strong", "photos": 6, "min_score": 3, "below": 6})
    assert [v["score"] for v in out] == [7, 4, 8]
    assert out[0]["rechecked"] == "strong: было 4/10"
    assert calls == [("lite", None, ["1", "2", "3"]), ("strong", 6, ["1"])]
    with mock.patch.object(ai, "_analyze_once", fake_once):
        assert [v["score"] for v in ai.analyze_batch(ads, model="lite")] == [4, 4, 8]  # no recheck configured


def test_paid_margin_three_times():
    assert comps.buy_price(0, "20 лв") == round(20 / 1.95583, 2) and comps.buy_price(4.5, "") == 4.5
    sold = lambda q: {"n": 12, "median": 40.0, "p25": 30.0, "p75": 50.0}   # net sale 34 €
    assert comps.paid_ok({"score": 7, "query_en": "x"}, 10, ratio=3, min_profit=15, fees=0.15, min_score=6, lookup=sold)
    v = {"score": 7, "query_en": "x"}
    assert not comps.paid_ok(v, 12, ratio=3, min_profit=15, fees=0.15, min_score=6, lookup=sold)  # 34 < 36
    assert "в Telegram не отправлено" in v["sold_note"]
    v = {"score": 7, "query_en": "x"}
    assert not comps.paid_ok(v, 5, ratio=3, min_profit=15, fees=0.15, min_score=6, lookup=lambda q: None)  # unchecked
    assert v["score"] == 7  # unchecked: score kept, just not sent


def test_google_fallback_when_ebay_blocks(monkeypatch):
    import importlib
    import finder.comps as c
    real_sold = importlib.reload(c).sold  # conftest patched the module attribute; reload gives the real one
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        raise RuntimeError("403 Client Error: Forbidden")

    class Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": 'ok {"prices_eur": [20, 25, 30, 35], "note": "4 продажи"}'}]}}]}
    monkeypatch.setattr(c, "get", fake_get)
    monkeypatch.setattr("requests.post", lambda *a, **kw: Resp())
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    c.GOOGLE_MODEL = "m"
    from finder import ai
    monkeypatch.setattr(ai, "_wait_turn", lambda *a: None)
    s = real_sold("brass letter scale")
    assert s["src"] == "Google" and s["n"] == 4 and s["median"] == 27.5
    real_sold("another")
    assert len(calls) == 1  # after the first 403 eBay is skipped for the rest of the run
    v = c.check({"score": 7, "query_en": "x"}, 5, ship_eur=0, fees=0.15, min_profit=10, min_score=6, lookup=lambda q: s)
    assert "Google" in v["sold_note"] and v["sold_src"] == "Google"
    v = {"score": 7, "query_en": "x"}
    assert c.paid_ok(v, 5, ratio=3, min_profit=15, fees=0.15, min_score=6, lookup=lambda q: None, unchecked_ok=True)
    assert "по оценке ИИ" in v["sold_note"]


def test_firestore_read_cache(tmp_path, monkeypatch):
    import time as _t
    from finder import remote, state
    remote.CACHE = {}
    assert remote._cached("feedback", 3600) is None
    remote._store("feedback", "x")
    assert remote._cached("feedback", 3600) == "x"
    remote.CACHE["feedback"]["ts"] = _t.time() - 4000
    assert remote._cached("feedback", 3600) is None  # expired → read Firestore again
    monkeypatch.setattr(state, "PATH", tmp_path / "seen.json")
    state.save({"olx:1": _t.time(), "olx:old": 1.0, "_cache": {"blocked": {"ts": 1, "v": [[], [], []]}}})
    got = state.load()
    assert "_cache" in got and "olx:1" in got and "olx:old" not in got
