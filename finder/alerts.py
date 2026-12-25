"""Telegram reminder ~10 minutes before the end of an auction the owner marked «интересно».

Only lots marked in the dashboard tab «Аукционы» are announced — never other auctions.
Runs as its own short workflow (.github/workflows/auction-alerts.yml), started together with every finder run
(every 10 minutes). It looks a little ahead and waits inside the job, so the message leaves at the right minute.

The end time saved by the search is rounded from «6ч 3м», so the exact end and the current bid
are re-read from the lot page before the message.
"""
from __future__ import annotations

import html
import os
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import remote, telegram
from .common import get, log
from .sources import balkan

SOFIA = ZoneInfo("Europe/Sofia")
LEAD_MIN = 10          # how long before the end to write
WATCH_MIN = 14         # wait inside this job for alerts due within this time (the next job starts in 10 min)
SLACK_MIN = 40         # the saved end time may be off by this much — wide enough to be corrected from the page
MAX_RUN_MIN = 20
POLL_SEC = 45          # re-read the marks this often while waiting

_END = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s+(\d{1,2}):(\d{2}):(\d{2})")


def parse_lot(page: str) -> dict:
    """Exact end (unix time) and current price of a lot page; missing parts are None."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(page, "lxml")
    ends = None
    for row in soup.select(".additional-info .info-row"):
        label = row.select_one(".label")
        if label and "Край" in label.get_text():
            m = _END.search(row.get_text(" "))
            if m:
                d, mo, y, h, mi, s = map(int, m.groups())
                ends = datetime(y, mo, d, h, mi, s, tzinfo=SOFIA).timestamp()
    price = None
    box = soup.select_one(".current-price .price-container") or soup.select_one(".price-container")
    if box:
        whole = re.sub(r"\D", "", (box.select_one(".int-part") or box).get_text())
        frac = box.select_one(".frac-part")
        frac = re.sub(r"\D", "", frac.get_text()) if frac else ""
        if whole:
            price = round(float(f"{whole}.{frac or 0}"), 2)
    return {"ends_at": ends, "price": price}


def fetch_lot(url: str) -> dict:
    if not str(url).startswith(balkan.BASE + "/"):
        return {"ends_at": None, "price": None}
    try:
        return parse_lot(get(url, pause=0.5, retries=1, timeout=20).text)
    except Exception as exc:
        log.warning("auction alert: lot page failed (%s): %s", url, exc)
        return {"ends_at": None, "price": None}


def wanted(f: dict) -> bool:
    return f.get("kind") == "auction" and f.get("status") == "interesting" and not f.get("alert_sent_at")


def format_alert(f: dict, now: float) -> str:
    e = html.escape
    left = max(1, round((f["ends_at"] - now) / 60))
    at = datetime.fromtimestamp(f["ends_at"], SOFIA).strftime("%H:%M")
    fixed = f.get("lot_type") == "fixed"
    lines = [f"🔔 <b>{'Лот закроется' if fixed else 'Аукцион закончится'} через {left} мин</b> · в {at}",
             f"<b>{e(str(f.get('title', '')))}</b>",
             f"{'🛒 Купить сейчас' if fixed else '🔨 Ставка сейчас'}: <b>{float(f.get('price_eur') or 0):.2f} €</b>"]
    if not f.get("fresh"):
        lines[-1] += " <i>(цена могла измениться, страница лота не открылась)</i>"
    if f.get("price_etsy") or f.get("price_ebay"):
        lines.append(f"💰 Продать (оценка ИИ): Etsy {e(str(f.get('price_etsy') or '—'))} · eBay {e(str(f.get('price_ebay') or '—'))}")
    if f.get("sold_note"):
        lines.append(f"📊 {e(str(f['sold_note']))}")
    lines.append(f'<a href="{e(str(f.get("url", "")))}">Открыть лот на BalkanAuction</a>')
    return "\n".join(lines)


def send(f: dict, now: float) -> None:
    text, photos = format_alert(f, now), f.get("photos") or []
    if photos:
        try:
            telegram._call("sendPhoto", chat_id=os.environ["TELEGRAM_CHAT_ID"], photo=photos[0], caption=text, parse_mode="HTML")
            return
        except RuntimeError as exc:  # Telegram refused the photo; a network error is retried by the loop instead
            log.warning("auction alert: photo failed (%s), sending text", exc)
    telegram.send_text(text)


def run(load, update, *, lookup=fetch_lot, notify=send, clock=time.time, sleep=time.sleep) -> int:
    """`load(lo, hi)` → {doc id: lot} ending in that period, `update(id, fields)` saves. Returns alerts sent."""
    started, sent = clock(), 0
    exact: dict[str, float] = {}
    while True:
        now = clock()
        lots = {k: f for k, f in load(now - SLACK_MIN * 60, now + (LEAD_MIN + WATCH_MIN + SLACK_MIN) * 60).items() if wanted(f)}
        waits = []
        for key, f in lots.items():
            if key not in exact:
                info = lookup(f.get("url", ""))
                exact[key] = info["ends_at"] or float(f["ends_at"])
                if info["ends_at"] and abs(info["ends_at"] - float(f["ends_at"])) > 30:
                    update(key, {"ends_at": info["ends_at"]})  # the dashboard shows the exact time too
            if exact[key] - clock() > LEAD_MIN * 60:
                waits.append(exact[key] - LEAD_MIN * 60 - clock())
                continue
            info = lookup(f.get("url", ""))  # the freshest bid; bids in the last minutes may also move the end
            ends = info["ends_at"] or exact[key]
            exact[key] = ends
            now = clock()
            if ends <= now:
                continue
            if ends - now > LEAD_MIN * 60 + 60:
                waits.append(ends - LEAD_MIN * 60 - now)
                continue
            lot = {**f, "ends_at": ends, "fresh": info["price"] is not None}
            if info["price"] is not None:
                lot["price_eur"] = info["price"]
            try:
                notify(lot, now)
            except Exception as exc:
                log.error("auction alert failed for %s: %s", key, type(exc).__name__)
                waits.append(POLL_SEC)
                continue
            update(key, {"alert_sent_at": datetime.fromtimestamp(now, SOFIA), "ends_at": ends, "price_eur": lot["price_eur"]})
            sent += 1
            log.info("auction alert sent: %s", f.get("title"))
        waits = [w for w in waits if w <= WATCH_MIN * 60]
        if not waits or clock() - started > MAX_RUN_MIN * 60:
            return sent
        sleep(max(1.0, min(POLL_SEC, min(waits))))


def main() -> int:
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db = remote._client()
    if db is None:
        log.info("Firestore is not configured — no auction alerts")
        return 0
    col = db.collection("deals")

    def load(lo: float, hi: float) -> dict:
        return {d.id: d.to_dict() for d in col.where("ends_at", ">", lo).where("ends_at", "<", hi).stream()}

    try:
        first = load(time.time() - SLACK_MIN * 60, time.time() + (LEAD_MIN + WATCH_MIN + SLACK_MIN) * 60)
        if not any(wanted(f) for f in first.values()):
            log.info("No auctions marked «интересно» end soon")
            return 0
        if not remote.load_settings().get("telegram_enabled", True):
            log.info("Telegram is switched off in the dashboard")
            return 0
        log.info("Auction alerts sent: %s", run(load, lambda k, v: col.document(k).update(v)))
    except Exception as exc:
        if type(exc).__name__ not in ("ResourceExhausted", "RetryError", "ServiceUnavailable"):
            raise
        # daily Firestore quota (resets at 10:00 in Sofia) or a short outage: don't mail the owner every 10 minutes
        log.warning("Firestore is unavailable, alerts skipped this time: %s", exc)
        print(f"::warning::Firestore is unavailable, alerts skipped: {type(exc).__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
