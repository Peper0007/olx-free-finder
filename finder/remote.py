"""Firestore link for the dashboard.

- config/settings : settings edited in the dashboard (fallback: built-in defaults)
- finds/{key}     : every ad the AI scored (+ the user's status from the dashboard)
- runs/{id}       : statistics of each bot run

Works only when FIREBASE_SERVICE_ACCOUNT (service-account JSON) is set;
otherwise every function is a harmless no-op and the bot uses defaults.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone

from .common import Ad, log

DEFAULT_CRITERIA = """Найди вещи, которые реально можно перепродать на Etsy/eBay за деньги, оправдывающие доставку:
винтаж и антиквариат (20+ лет), соц/советские предметы, фарфор, хрусталь, керамика, бижутерия, часы,
янтарь/бакелит, значки, монеты, марки, открытки, старые фото, книги/журналы/мануалы, плакаты, эмалированные
таблички, ретро-техника (фотоаппараты, радио, ресиверы, винил, кассеты, CD/DVD коллекционные), игрушки,
предметы декора, брендовые или коллекционные вещи, необычные инструменты, иконы, текстиль ручной работы и т.п.

НЕ интересно: животные, обычная мебель и техника, обычная одежда и обувь, детские вещи, стройматериалы,
еда, растения, массовые дешёвые вещи, громоздкие предметы без коллекционной ценности."""

DEFAULTS: dict = {
    "paused": False,
    "telegram_enabled": True,
    "min_score": 6,
    "paid_telegram": False,     # paid ads go to the dashboard only (owner: Telegram = free ads only)
    "paid_min_score": 6,        # Telegram threshold for cheap paid ads (they score high often; avoid flooding the channel)
    # cheap paid ads reach Telegram only with a real margin on eBay sold prices (finder/comps.py paid_ok):
    # median × (1 − fees) ≥ ratio × price and ≥ price + min_profit; no sales found → dashboard only
    "paid_check": {"enabled": True, "ratio": 3, "min_profit_eur": 15, "fees": 0.15,
                   # no sold prices found (eBay blocks GitHub, Google search out of quota) → send only from this AI score
                   "unchecked_min_score": 8},
    "max_ai_per_run": 100,
    "learn_from_marks": True,   # feed the owner's dashboard marks to the AI as examples
    "loud_score": 8,            # Telegram: score >= this arrives with sound, lower ones silently
    "model": "gemini-3.5-flash-lite",
    "fallback_models": ["gemini-3.1-flash-lite", "gemini-flash-latest"],  # tried when the main one is overloaded
    "criteria": DEFAULT_CRITERIA,
    # mixed lots («старини», many different things) that the light model scored 3–5 get a second look
    # by a stronger model with 6 photos (finder/ai.py analyze_batch)
    "lot_recheck": {"enabled": True, "model": "gemini-flash-latest", "photos": 6, "min_score": 3},
    "ai_batch": 4,              # ads per Gemini request (the daily quota counts requests, not ads)
    "gemini_rpd": 500,          # Gemini daily request limit; the bot spreads it over the day's runs
    "check_alive": True,        # re-check open finds and move removed ads to «Забранные другими»
    "home": {                   # pickup area: these ads (or ones the seller will ship) are analyzed first
        "city": "София",
        "nearby": ["Перник", "Божурище", "Костинброд", "Банкя", "Нови Искър", "Своге", "Елин Пелин",
                   "Ихтиман", "Самоков", "Сливница", "Драгоман", "Годеч", "Горна Малина", "Вакарел"],
        "only_near": False,     # True = skip far-away ads that are «только лично»
    },
    "night": {"enabled": True, "from": 1, "to": 6},  # no scheduled runs between these local hours
    "digest": {"enabled": True, "hour": 21},  # evening summary in Telegram (Sofia time)
    "sources": {
        "olx": {"enabled": True, "pages": 25},
        "olx_cheap": {"enabled": True, "max_eur": 15, "pages": 3,
                      "categories": ["antiki-i-kolektsii", "sport-knigi-hobi/knigi-kantselarski-materiali"]},
        "bazar": {"enabled": True, "pages": 10},
        "alo": {"enabled": True, "queries": ["подарявам", "подаряваме"]},
    },
    "hunt_words": [],      # «охота»: always to Telegram with sound (dashboard → «Фильтры слов»)
    "skip_words": None,  # None → built-in list from prefilter.py
    "keep_words": None,
    "skip_url_parts": None,  # None → built-in list (OLX animals/kids categories)
    # «Сделки»: paid ads worth buying to resell — dashboard tab only, never Telegram (finder/deals.py)
    "deals": {
        "enabled": True,
        "every_min": 60,          # search at most once per this many minutes
        "max_ai_per_run": 24,     # ads per deals run; Gemini gets only the requests the free/cheap finds left
        "min_score": 6,           # dashboard: show from this score by default
        # real eBay sold prices (finder/comps.py): a deal shows only if median × (1 − fees) − price − ship ≥ min_profit
        "comps": {"enabled": True, "fees": 0.15, "min_profit_eur": 10, "ship_eur": 5},
        "sites": ["olx", "bazar", "alo"],
        "groups": {
            "optics": {"enabled": True, "max_eur": 150, "olx_category": "",
                       "queries": ["гелиос", "helios", "юпитер", "jupiter", "индустар", "зенит", "zenit", "praktica",
                                   "carl zeiss jena", "pentacon", "meyer optik", "киев 88", "обектив м42"]},
            "repair": {"enabled": True, "max_eur": 100, "olx_category": "elektronika", "sites": ["olx"],
                       # Bazar / Alo can't limit the search to electronics: there it's cars and building services
                       "queries": ["за ремонт", "не работи", "за части"]},
            "typo": {"enabled": True, "max_eur": 300, "olx_category": "",
                     "queries": ["tecnics", "tehnics", "pioner", "grundik", "grundic", "marants", "maranz", "nikkon",
                                 "olimpus", "kenwod", "yamah", "sansuy", "telefunkun", "polaroyd", "hasselbad", "leika",
                                 "rotrink", "zeis"]},
            "soc": {"enabled": True, "max_eur": 30, "olx_category": "",
                    "queries": ["социализъм"]},
            # BalkanAuction lots that end soon — dashboard tab «Аукционы» (finder/sources/balkan.py)
            "auction": {"enabled": True, "max_eur": 20, "window_h": 240, "pages": 2, "max_ai": 6,
                        # category ids from balkanauction.com/bg/category/<id>: paper, old devices (cameras, phones,
                        # radios, typewriters), military, badges, toys & models, metal items
                        "categories": ["409", "414", "404", "826", "949", "407"]},
        },
    },
}

_db = None


def _client():
    global _db
    if _db is not None:
        return _db or None
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT")
    if not raw:
        _db = False
        return None
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore

        cred = credentials.Certificate(json.loads(raw))
        app = firebase_admin.initialize_app(cred)
        _db = firestore.client(app)
        return _db
    except Exception as exc:
        log.error("Firestore init failed: %s", exc)
        _db = False
        return None


def enabled() -> bool:
    return _client() is not None


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        elif v is not None:
            out[k] = v
    return out


def load_settings() -> dict:
    """Defaults ← env vars ← Firestore config/settings (dashboard wins)."""
    s = json.loads(json.dumps(DEFAULTS))
    env_map = {"MIN_SCORE": "min_score", "MAX_AI_PER_RUN": "max_ai_per_run", "GEMINI_MODEL": "model"}
    for env, key in env_map.items():
        val = os.environ.get(env)
        if val:
            s[key] = int(val) if key != "model" else val
    for env, src in (("OLX_PAGES", "olx"), ("BAZAR_PAGES", "bazar")):
        if os.environ.get(env, "").isdigit():
            s["sources"][src]["pages"] = int(os.environ[env])

    db = _client()
    if db is not None:
        try:
            ref = db.collection("config").document("settings")
            snap = ref.get()
            if snap.exists:
                s = _merge(s, snap.to_dict())
            else:
                # First run with Firestore: publish defaults so the dashboard shows them.
                from .prefilter import KEEP_WORDS, SKIP_URL_PARTS, SKIP_WORDS

                seed = json.loads(json.dumps(s))
                seed["skip_words"] = SKIP_WORDS
                seed["keep_words"] = KEEP_WORDS
                seed["skip_url_parts"] = SKIP_URL_PARTS
                ref.set(seed)
                s = seed
        except Exception as exc:
            log.error("Could not load settings from Firestore: %s", exc)
    if s.get("skip_url_parts") is None:
        from .prefilter import SKIP_URL_PARTS
        s["skip_url_parts"] = SKIP_URL_PARTS
    return s


def _now():
    return datetime.now(timezone.utc)


def start_run(trigger: str) -> str | None:
    db = _client()
    if db is None:
        return None
    # A run killed by GitHub's timeout never reports back: close such leftovers so the dashboard
    # doesn't show "идёт проверка" forever.
    try:
        cutoff = datetime.now(timezone.utc).timestamp() - 40 * 60
        for d in db.collection("runs").where("status", "==", "running").stream():
            started = d.to_dict().get("started_at")
            if started is not None and started.timestamp() < cutoff:
                d.reference.set({"status": "failed", "finished_at": _now(),
                                 "errors": ["Прервана: GitHub остановил запуск по таймауту (30 мин)"]}, merge=True)
    except Exception as exc:
        log.warning("Firestore stale-run cleanup failed: %s", exc)
    try:
        ref = db.collection("runs").document()
        ref.set({"started_at": _now(), "trigger": trigger, "status": "running"})
        return ref.id
    except Exception as exc:
        log.error("Firestore start_run failed: %s", exc)
        return None


def finish_run(run_id: str | None, stats: dict) -> None:
    db = _client()
    if db is None or not run_id:
        return
    try:
        db.collection("runs").document(run_id).set({**stats, "finished_at": _now()}, merge=True)
    except Exception as exc:
        log.error("Firestore finish_run failed: %s", exc)


# Firestore free plan: 50 000 reads a day. The bot runs every 10 minutes, so lists that change rarely
# (owner's marks, blocked items, today's Gemini usage) are cached in state/seen.json under "_cache"
# (main.py points CACHE at it) and re-read only every `ttl` seconds.
CACHE: dict = {}


def _cached(name: str, ttl: float):
    e = CACHE.get(name)
    if isinstance(e, dict) and time.time() - float(e.get("ts", 0)) < ttl:
        return e.get("v")
    return None


def _store(name: str, value) -> None:
    CACHE[name] = {"ts": time.time(), "v": value}


def load_feedback_examples(max_each: int = 12) -> str:
    """Builds a prompt block from the owner's own marks in the dashboard (taken / interesting vs skip),
    so the AI calibrates to what this particular reseller actually wants. Cached for an hour."""
    hit = _cached("feedback", 3600)
    if hit is not None:
        return hit
    db = _client()
    if db is None:
        return ""
    try:
        docs = [d.to_dict() for d in db.collection("finds")
                .where("status", "in", ["taken", "interesting", "gone", "skip"]).limit(300).stream()]
    except Exception as exc:
        log.warning("Firestore feedback load failed: %s", exc)
        return ""

    def when(d):
        t = d.get("status_at") or d.get("analyzed_at")
        try:
            return t.timestamp()
        except Exception:
            return 0

    docs.sort(key=when, reverse=True)
    good = [d for d in docs if d.get("status") in ("taken", "interesting", "gone") and not d.get("auto_gone")][:max_each]
    bad = [d for d in docs if d.get("status") == "skip"][:max_each]
    if not good and not bad:
        return ""

    def line(d):
        what = (d.get("items") or "").strip()
        return f"- {d.get('title', '')[:90]}" + (f" ({what[:90]})" if what else "") + f" — ИИ дал {d.get('score', '?')}/10"

    out = ["\n\nОПЫТ ВЛАДЕЛЬЦА — его собственные отметки в дашборде. Подстрой оценки под его вкус:"]
    if good:
        out.append("Это он ЗАБРАЛ, отметил «интересно» или не успел забрать (похожему ставь оценку выше):")
        out += [line(d) for d in good]
    if bad:
        out.append("Это он отметил «мимо» (похожему ставь оценку ниже, даже если вещь в целом продаётся):")
        out += [line(d) for d in bad]
    text = "\n".join(out) + "\n"
    _store("feedback", text)
    return text


# Statuses set in the dashboard after which the item must never be sent again (even if reposted).
BLOCK_STATUSES = ["spam", "gone", "taken"]


def load_blocked() -> tuple[set[str], set[str], set[str]]:
    """Keys, fingerprints and (for spam) title-only fingerprints of finds the owner marked
    «спам», «уже забрали» or «забрал» in the dashboard."""
    hit = _cached("blocked", 1800)
    if hit is not None:
        return set(hit[0]), set(hit[1]), set(hit[2])
    keys: set[str] = set(); fps: set[str] = set(); spam_titles: set[str] = set()
    db = _client()
    if db is None:
        return keys, fps, spam_titles
    from finder.dedup import title_fingerprint
    try:
        for d in db.collection("finds").where("status", "in", BLOCK_STATUSES).stream():
            f = d.to_dict()
            if f.get("key"):
                keys.add(f["key"])
            fake = Ad(f.get("source", ""), "", f.get("title", ""), "", location=f.get("location", ""))
            fps.add(f.get("fingerprint") or fingerprint(fake))
            fps.add(fingerprint(fake))
            if f.get("status") == "spam":
                tfp = title_fingerprint(f.get("title", ""))
                if tfp:
                    spam_titles.add(tfp)
    except Exception as exc:
        log.warning("Firestore blocked-list load failed: %s", exc)
        return keys, fps, spam_titles
    _store("blocked", [sorted(keys), sorted(fps), sorted(spam_titles)])
    return keys, fps, spam_titles


_last_progress = 0.0


def progress(run_id: str | None, force: bool = False, **fields) -> None:
    """Live status for the dashboard. Throttled to one write per ~4 s to stay well inside free Firestore quotas."""
    global _last_progress
    db = _client()
    if db is None or not run_id:
        return
    import time as _t
    if not force and _t.time() - _last_progress < 4:
        return
    _last_progress = _t.time()
    try:
        db.collection("runs").document(run_id).set({"progress": {**fields, "at": _now()}}, merge=True)
    except Exception as exc:
        log.warning("Firestore progress failed: %s", exc)


def fingerprint(ad: Ad) -> str:
    from .dedup import fingerprint as fp
    return fp(ad)


def _tg_ref(doc_id: str) -> str:
    from .tgbuttons import ref
    return ref(doc_id)


def already_sent(ad: Ad) -> bool:
    """True if this ad already went to Telegram (e.g. from an overlapping run)."""
    db = _client()
    if db is None:
        return False
    try:
        snap = db.collection("finds").document(ad.key.replace(":", "_")).get()
        return bool(snap.exists and (snap.to_dict() or {}).get("sent"))
    except Exception:
        return False


def save_find(ad: Ad, verdict: dict, sent: bool, run_id: str | None) -> None:
    db = _client()
    if db is None:
        return
    doc_id = ad.key.replace(":", "_")
    try:
        db.collection("finds").document(doc_id).set(
            {
                "key": ad.key,
                "source": ad.source,
                "title": ad.title,
                "url": ad.url,
                "location": ad.location,
                "posted": ad.posted,
                "delivery": ad.delivery,
                "photos": ad.photos[:4],
                "description": (ad.description or "")[:600],
                "score": int(verdict.get("score", 0)),
                "items": str(verdict.get("items", ""))[:500],
                "why": str(verdict.get("why", ""))[:500],
                "price": str(verdict.get("price", ""))[:100],
                "price_etsy": str(verdict.get("price_etsy", ""))[:60],
                "price_ebay": str(verdict.get("price_ebay", ""))[:60],
                "price_conf": str(verdict.get("price_conf", ""))[:20],
                "query_en": str(verdict.get("query_en", ""))[:100],
                "etsy_ok": bool(verdict.get("etsy_ok", False)),
                "era": str(verdict.get("era", ""))[:60],
                "rechecked": str(verdict.get("rechecked", ""))[:80],
                "sold_note": str(verdict.get("sold_note", ""))[:240],
                "sold_n": int(verdict.get("sold_n", 0) or 0),
                "posted_at": ad.posted_at or None,
                "price_eur": float(ad.price or 0),
                "fingerprint": fingerprint(ad),
                "pickup": str(verdict.get("pickup", ""))[:100],
                "hidden_price": str(verdict.get("hidden_price") or "")[:40],
                "hunt": str(verdict.get("hunt", ""))[:60],
                "tg_ref": _tg_ref(doc_id),
                "lot": [{"title": m.title[:120], "url": m.url, "price": float(m.price or 0)} for m in ad.members[:30]],
                "sent": sent,
                "analyzed_at": _now(),
                "run_id": run_id,
            },
            merge=True,  # keeps the user's "status" field if the ad is re-analyzed
        )
        if int(verdict.get("score", 0)) >= OPEN_MIN_SCORE:
            _open_list()["v"][doc_id] = [ad.url, ad.source, int(time.time()), 0, int(verdict.get("score", 0))]
    except Exception as exc:
        log.error("Firestore save_find failed: %s", exc)


def save_deal(ad: Ad, verdict: dict, run_id: str | None) -> None:
    """«Сделки» — their own collection, so they never mix with the free/cheap finds."""
    db = _client()
    if db is None:
        return
    doc_id = ad.key.replace(":", "_")
    desc = re.sub(r"^\[группа: [^\]]*\] ?", "", ad.description or "")
    try:
        db.collection("deals").document(doc_id).set(
            {
                "key": ad.key,
                "kind": ad.deal,
                "source": ad.source,
                "title": ad.title,
                "url": ad.url,
                "location": ad.location,
                "posted": ad.posted,
                "posted_at": ad.posted_at or None,
                "delivery": ad.delivery,
                "photos": ad.photos[:4],
                "description": desc[:600],
                "price_eur": float(ad.price or 0),
                "score": int(verdict.get("score", 0)),
                "items": str(verdict.get("items", ""))[:500],
                "why": str(verdict.get("why", ""))[:500],
                "price_etsy": str(verdict.get("price_etsy", ""))[:60],
                "price_ebay": str(verdict.get("price_ebay", ""))[:60],
                "price_conf": str(verdict.get("price_conf", ""))[:20],
                "query_en": str(verdict.get("query_en", ""))[:100],
                "etsy_ok": bool(verdict.get("etsy_ok", False)),
                "era": str(verdict.get("era", ""))[:60],
                "rechecked": str(verdict.get("rechecked", ""))[:80],
                "pickup": str(verdict.get("pickup", ""))[:100],
                "ends_at": float(ad.ends_at) if ad.ends_at else None,
                "lot_type": ad.lot_type,
                "sold_note": str(verdict.get("sold_note", ""))[:200],
                "sold_n": int(verdict.get("sold_n", 0) or 0),
                "sold_median": float(verdict.get("sold_median", 0) or 0),
                "sold_net": float(verdict.get("sold_net", 0) or 0) if "sold_net" in verdict else None,
                "analyzed_at": _now(),
                "run_id": run_id,
            },
            merge=True,  # keeps the owner's "status"
        )
    except Exception as exc:
        log.error("Firestore save_deal failed: %s", exc)


# ---------- quota, liveness, digest ----------
def _pacific_midnight_utc() -> datetime:
    """Gemini daily quotas reset at midnight Pacific time."""
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    return now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def gemini_used_today(exclude_run: str | None = None) -> int | None:
    """Gemini requests spent since the last quota reset, from the runs log (None = unknown).
    Read from Firestore every 2 hours; in between the cached number plus what later runs added (add_gemini_used)."""
    day = _pacific_midnight_utc().timestamp()
    e = CACHE.get("gemini")
    if isinstance(e, dict) and e.get("day") == day and time.time() - float(e.get("ts", 0)) < 7200:
        return int(e.get("used", 0))
    db = _client()
    if db is None:
        return None
    try:
        used = 0
        for d in db.collection("runs").where("started_at", ">=", _pacific_midnight_utc()).stream():
            if d.id == exclude_run:
                continue
            r = d.to_dict()
            if r.get("status") == "running":
                used += int((r.get("progress") or {}).get("calls") or 0)
            else:
                used += int(r.get("ai_calls") or r.get("analyzed") or 0)
        CACHE["gemini"] = {"day": day, "ts": time.time(), "used": used}
        return used
    except Exception as exc:
        log.warning("Firestore quota read failed: %s", exc)
        return None


def add_gemini_used(n: int) -> None:
    """Keeps the cached daily Gemini count current after a run (see gemini_used_today)."""
    e = CACHE.get("gemini")
    if isinstance(e, dict) and e.get("day") == _pacific_midnight_utc().timestamp():
        e["used"] = int(e.get("used", 0)) + int(n or 0)


OPEN_DAYS = 14
OPEN_MIN_SCORE = 6  # main.py sets it from the settings


def _open_list() -> dict:
    """Open finds to re-check, kept in state/seen.json: {doc id: [url, source, analyzed, last checked, score]}.
    Reading them from Firestore meant every find of 14 days each hour — tens of thousands of reads, more than
    the free daily quota. Firestore is asked for the list only once, later save_find() adds to it."""
    e = CACHE.get("open")
    if not isinstance(e, dict) or not isinstance(e.get("v"), dict):
        e = CACHE["open"] = {"v": {}, "seeded": False}
    return e


def _seed_open(db, e: dict, min_score: int) -> None:
    for d in db.collection("finds").where("score", ">=", min_score).stream():
        f = d.to_dict()
        t, c = f.get("analyzed_at"), f.get("checked_at")
        if t is None or (f.get("status") or "new") not in ("new", "interesting"):
            continue
        e["v"].setdefault(d.id, [f.get("url", ""), f.get("source", ""), int(t.timestamp()),
                                 int(c.timestamp()) if c else 0, int(f.get("score") or 0)])
    e["seeded"] = True


def load_open_finds(min_score: int, max_n: int = 60, recheck_hours: float = 2.0) -> list[dict]:
    """Open finds (new / interesting, at/above the threshold, last 14 days) due for an «is it still online?» check.
    Costs at most max_n reads (the owner may have changed the status since)."""
    db = _client()
    if db is None:
        return []
    now = _now().timestamp()
    e = _open_list()
    try:
        if not e.get("seeded"):
            _seed_open(db, e, min_score)
        e["v"] = {k: v for k, v in e["v"].items() if now - v[2] <= OPEN_DAYS * 86400}
        due = sorted((k for k, v in e["v"].items() if v[4] >= min_score and now - v[3] >= recheck_hours * 3600),
                     key=lambda k: e["v"][k][3])[:max_n]  # never-checked first
        if not due:
            return []
        col, out = db.collection("finds"), []
        for snap in db.get_all([col.document(k) for k in due]):
            if not snap.exists or ((snap.to_dict() or {}).get("status") or "new") not in ("new", "interesting"):
                e["v"].pop(snap.id, None)
                continue
            url, source, _, checked, _ = e["v"][snap.id]
            out.append({"id": snap.id, "url": url, "source": source, "checked": checked})
    except Exception as exc:
        log.warning("Firestore open-finds load failed: %s", exc)
        return []
    out.sort(key=lambda x: x["checked"])
    return out


def mark_checked(doc_id: str, alive: bool) -> None:
    db = _client()
    if db is None:
        return
    patch = {"checked_at": _now()}
    if not alive:
        patch.update(status="gone", status_at=_now(), auto_gone=True)
    try:
        db.collection("finds").document(doc_id).set(patch, merge=True)
    except Exception as exc:
        log.warning("Firestore mark_checked failed: %s", exc)
        return
    items = _open_list()["v"]
    if not alive:
        items.pop(doc_id, None)
    elif doc_id in items:
        items[doc_id][3] = int(_now().timestamp())


def finds_since(ts: datetime) -> list[dict]:
    db = _client()
    if db is None:
        return []
    try:
        return [d.to_dict() for d in db.collection("finds").where("analyzed_at", ">=", ts).stream()]
    except Exception as exc:
        log.warning("Firestore finds_since failed: %s", exc)
        return []


def runs_since(ts: datetime) -> list[dict]:
    db = _client()
    if db is None:
        return []
    try:
        return [d.to_dict() for d in db.collection("runs").where("started_at", ">=", ts).stream()]
    except Exception as exc:
        log.warning("Firestore runs_since failed: %s", exc)
        return []


def claim_digest(day: str) -> bool:
    """True once per Sofia day: records that the evening digest for `day` was sent."""
    db = _client()
    if db is None:
        return False
    ref = db.collection("config").document("state")
    try:
        snap = ref.get()
        if snap.exists and snap.to_dict().get("digest_day") == day:
            return False
        ref.set({"digest_day": day, "digest_at": _now()}, merge=True)
        return True
    except Exception as exc:
        log.warning("Firestore digest claim failed: %s", exc)
        return False
