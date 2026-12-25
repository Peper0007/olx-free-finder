"""Auction reminders: only lots marked «интересно», once, ~10 minutes before the exact end."""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from finder import alerts

PAGE = '''<div class="mobile-view-price"><div class="price-container"><span class="int-part">9</span></div></div>
<div class="row current-price"><div class="price-container"><span class="int-part">1 005</span><span class="sr-only">,</span>
<div class="frac-and-currency-container"><span class="frac-part">50</span><span class="currency">€</span></div></div></div>
<div class="additional-info"><div class="info-row"><span class="label">Начало:</span><span class="value">21.12.2026 19:34:30</span></div>
<div class="info-row"><span class="label">Край:</span><span class="value"><span>28.12.2026 19:34:30</span><span>28 Дек 2026 19:34:30</span></span></div></div>'''


class World:
    def __init__(self, lots, pages):
        self.t, self.lots, self.pages, self.out, self.on_sleep = 1_000_000.0, lots, pages, [], None

    def load(self, lo, hi):
        return {k: dict(v) for k, v in self.lots.items() if lo < v["ends_at"] < hi}

    def sleep(self, s):
        self.t += s
        if self.on_sleep:
            self.on_sleep(self)

    def run(self):
        return alerts.run(self.load, lambda k, v: self.lots[k].update(v), clock=lambda: self.t, sleep=self.sleep,
                          lookup=lambda u: self.pages.get(u, {"ends_at": None, "price": None}),
                          notify=lambda f, now: self.out.append((f["title"], (f["ends_at"] - now) / 60, f["price_eur"])))


def lot(name, mins, status="interesting", **kw):
    return {"kind": "auction", "title": name, "url": name, "status": status, "price_eur": 1.0, "ends_at": 1_000_000 + mins * 60, **kw}


def test_parse_lot():
    info = alerts.parse_lot(PAGE)
    assert info["price"] == 1005.5
    assert info["ends_at"] == datetime(2026, 12, 28, 19, 34, 30, tzinfo=alerts.SOFIA).timestamp()
    assert alerts.parse_lot("<p>x</p>") == {"ends_at": None, "price": None}


def test_only_interesting_once_at_ten_minutes_with_fresh_bid():
    w = World({"a": lot("a", 15), "b": lot("b", 15, "new"), "c": lot("c", 15, "skip"), "d": lot("d", 200)},
              {"a": {"ends_at": 1_000_000 + 21 * 60, "price": 7.5}})  # saved end is 6 minutes too early
    assert w.run() == 1
    title, left, price = w.out[0]
    assert (title, price) == ("a", 7.5) and 9.9 <= left <= 10.1
    assert w.run() == 0 and len(w.out) == 1


def test_unmarked_while_waiting_is_not_sent():
    w = World({"a": lot("a", 20)}, {})
    w.on_sleep = lambda s: s.lots["a"].update(status="skip")
    assert w.run() == 0 and not w.out


def test_marked_late_is_sent_at_once_and_ended_is_not():
    w = World({"a": lot("a", 4), "b": lot("b", -3)}, {})
    assert w.run() == 1 and w.out[0][0] == "a"


def test_far_alert_is_left_to_the_next_job():
    w = World({"a": lot("a", 40)}, {})
    assert w.run() == 0 and w.t == 1_000_000


def test_message():
    f = lot("Лъжица <GRC>", 10, price_ebay="€15–25", fresh=True)
    text = alerts.format_alert(f, 1_000_000)
    assert "через 10 мин" in text and "&lt;GRC&gt;" in text and "1.00 €" in text
