"""«Сделки»: paid ads worth buying to resell — a separate hunt next to the free/cheap finds.

Three groups of searches on OLX.bg, Bazar.bg and Alo.bg (settings → deals):
- optics — Soviet / GDR lenses and film cameras (Гелиос, Юпитер, Зенит, Praktica…);
- repair — electronics «за ремонт / не работи / за части» (the owner can fix and solder);
- typo   — brand names spelled wrong: few buyers find them, so the price can be below the market.

Runs at most once per `every_min` minutes, uses only the Gemini requests left after the free/cheap finds,
saves to its own Firestore collection «deals» (dashboard tab «Сделки») and never writes to Telegram itself
(reminders about auctions marked «интересно» — finder/alerts.py).
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from .common import Ad, get, log
from . import comps
from .sources import alo, balkan, bazar, olx

GROUPS = {"optics": "оптика", "repair": "ремонт", "typo": "опечатка", "soc": "соц-ретро", "auction": "аукцион"}
SEEN_PREFIX = "deal:"      # deals keep their own «seen» marks, independent of the free/cheap finds
LAST_RUN_KEY = "_deals_last_run"

DEALS_CRITERIA = """ВНИМАНИЕ: это НЕ бесплатные вещи, а ПЛАТНЫЕ объявления — поиск выгодных покупок для перепродажи.
score = насколько выгодно КУПИТЬ по цене из объявления и перепродать на eBay/Etsy:
- считай чистую выгоду: реальная цена продажи (проданные лоты) минус цена покупки, минус ~15% комиссий и доставка до покупателя;
- 8–10 — выгода явно больше 30 € и не меньше 2× цены покупки; 6–7 — выгода 15–30 €; ниже — не стоит;
- если цена в объявлении уже рыночная или выше — score 0–3, так и напиши в why;
- в why коротко: за сколько купить, за сколько продать, сколько останется.
Группа объявления указана в начале его описания:
- «оптика»: советские/ГДР объективы и плёночные камеры (Гелиос, Юпитер, Индустар, Мир, Зенит, Киев, Praktica, Carl Zeiss Jena,
  Pentacon, Meyer-Optik). Цена сильно зависит от модели и стекла: по фото смотри грибок, царапины, люфт, полноту комплекта.
- «ремонт»: техника «за ремонт / не работи / за части». Владелец умеет паять и чинить электронику. Оцени цену вещи рабочей,
  вероятность несложного ремонта и цену запчастей по отдельности. Интересны: винтажное аудио (усилители, ресиверы, деки,
  проигрыватели, катушечные магнитофоны), измерительные приборы, фототехника, синтезаторы, ретро-приставки. Современные
  массовые телефоны, ноутбуки, телевизоры и бытовая техника — низкая оценка, если это не дорогая модель.
- «опечатка»: бренд в объявлении написан с ошибкой — его мало кто находит, поэтому цена может быть ниже рынка. Опознай настоящий
  бренд и модель и сравни цену с рынком.
- «аукцион»: лот на BalkanAuction. Цена — текущая ставка (может ещё вырасти) или цена «купить сейчас»
  (тип лота указан в описании). Оцени, за сколько лот реально уйдёт к концу торгов, и выгоду при такой цене; высокая оценка —
  только если даже с ростом ставок вещь заметно дешевле рынка (в 3 раза и больше). Монеты, марки и массовые банкноты — низкая оценка,
  если это не явная редкость.
- «соц-ретро»: вещи времён социализма (Болгария, СССР, ГДР). Интересны те, что продаются за границей: значки, знаки
  отличия, техника и посуда соцдизайна, игрушки, фото и бумажная старина, вещи с родными бирками. Массовый бытовой
  хлам, книги на болгарском и мебель — низкая оценка.
Услуги («ремонт на …», «сервиз», «изкупувам», «купувам») и магазины с десятками одинаковых товаров — score 0."""

# titles of service / buying ads that the repair and typo searches pull in
_SERVICE = re.compile(r"(?iu)\b(ремонт на|ремонти|ремонтирам|сервиз|услуг\w*|поправк\w*|изкупувам|изкупуване|купувам|търся)\b")


def _olx(query: str, category: str, max_eur: float) -> list[Ad]:
    path = f"/{category.strip('/')}" if category else "/ads"
    slug = quote(re.sub(r"\s+", "-", query.strip()))
    url = f"{olx.BASE}{path}/q-{slug}/?search%5Border%5D=created_at%3Adesc"
    return olx.parse_listing(get(url, pause=1.0, retries=1).text, max_price=max_eur)


def _bazar(query: str, category: str, max_eur: float) -> list[Ad]:
    url = f"{bazar.BASE}/obiavi?q={quote(query)}&sort=date"
    return bazar.parse_listing(get(url, pause=1.0, retries=1).text, max_price=max_eur)


def _alo(query: str, category: str, max_eur: float) -> list[Ad]:
    # alo.bg often doesn't answer GitHub's servers: fail fast
    return alo.parse_listing(get(alo.SEARCH_URL.format(q=quote(query)), pause=2, retries=0, timeout=(8, 15)).text,
                             max_price=max_eur)


SITES = {"olx": _olx, "bazar": _bazar, "alo": _alo}


def _contains_typo(ad: Ad, typo: str) -> bool:
    """OLX search is fuzzy and returns the correct spelling too — keep only ads that really have the typo."""
    text = f"{ad.title} {ad.description}".lower()
    return re.search(r"(?<!\w)" + re.escape(typo.lower()) + r"(?!\w)", text) is not None


def due(settings: dict, seen: dict, now: float) -> bool:
    cfg = settings.get("deals") or {}
    if not cfg.get("enabled"):
        return False
    every = max(20, int(cfg.get("every_min", 60))) * 60
    return now - float(seen.get(LAST_RUN_KEY, 0)) >= every - 120  # a run may start a couple of minutes early


def collect(settings: dict, seen: dict) -> list[Ad]:
    """New ads from every enabled group, query and site. Sites run in parallel, queries one after another."""
    cfg = settings.get("deals") or {}
    groups = cfg.get("groups") or {}
    sites = [s for s in (cfg.get("sites") or list(SITES)) if s in SITES]
    if (settings.get("sources", {}).get("alo") or {}).get("enabled") is False and "alo" in sites:
        sites.remove("alo")

    def per_site(site: str) -> list[Ad]:
        out: list[Ad] = []
        for group, gcfg in groups.items():
            if group not in GROUPS or group == "auction" or not gcfg.get("enabled", True):
                continue
            if gcfg.get("sites") and site not in gcfg["sites"]:
                continue  # e.g. «за ремонт» only on OLX, where the search can be limited to electronics
            max_eur = float(gcfg.get("max_eur", 150))
            category = (gcfg.get("olx_category") or "") if site == "olx" else ""
            for q in gcfg.get("queries") or []:
                q = str(q).strip()
                if not q:
                    continue
                try:
                    ads = SITES[site](q, category, max_eur)
                except Exception as exc:
                    log.warning("deals %s '%s' failed: %s", site, q, exc)
                    if site == "alo":
                        return out  # alo is down for this run — don't wait on every query
                    continue
                kept = 0
                for ad in ads:
                    if ad.price <= 0:
                        continue  # free ads belong to the normal finds
                    if _SERVICE.search(ad.title):
                        continue
                    if group == "typo" and not _contains_typo(ad, q):
                        continue
                    ad.deal = group
                    out.append(ad)
                    kept += 1
                log.info("deals %s %s '%s': %s ads, %s kept", site, group, q, len(ads), kept)
        return out

    found: list[Ad] = []
    with ThreadPoolExecutor(max_workers=max(1, len(sites))) as pool:
        for ads in pool.map(per_site, sites):
            found.extend(ads)
    found.extend(_auctions(groups.get("auction") or {}))
    unique: dict[str, Ad] = {}
    for ad in found:
        if SEEN_PREFIX + ad.key not in seen:
            unique.setdefault(ad.key, ad)
    return list(unique.values())


def _auctions(gcfg: dict) -> list[Ad]:
    """New BalkanAuction lots (dashboard tab «Аукционы») — one site, searched by category, not by query."""
    if not gcfg.get("enabled"):
        return []
    try:
        ads = balkan.fetch(gcfg.get("categories") or [], float(gcfg.get("max_eur", 20)),
                           window_h=float(gcfg.get("window_h", 240)), max_pages=int(gcfg.get("pages", 2)))
    except Exception as exc:
        log.warning("deals balkan failed: %s", exc)
        return []
    for ad in ads:
        ad.deal = "auction"
    log.info("deals balkan auction: %s lots", len(ads))
    return ads


def _left(ad: Ad, now: float) -> str:
    sec = max(0, int(ad.ends_at - now))
    return f"{sec // 3600} ч {sec % 3600 // 60} мин" if sec >= 3600 else f"{sec // 60} мин"


def run(settings: dict, seen: dict, now: float, *, analyze, save, requests_left: int, batch: int,
        time_left: float) -> dict:
    """Collect, evaluate and save deals. `analyze(group)` → verdicts (None = retry later), `save(ad, verdict)`.
    Returns stats for the run log."""
    cfg = settings.get("deals") or {}
    seen[LAST_RUN_KEY] = now
    ads = collect(settings, seen)
    # auctions that end soonest first (their own cap), then the freshest ads; Gemini gets only what the free/cheap finds left
    acfg = (cfg.get("groups") or {}).get("auction") or {}
    lots = sorted((a for a in ads if a.deal == "auction"), key=lambda a: a.ends_at)[:int(acfg.get("max_ai", 6))]
    rest = sorted((a for a in ads if a.deal != "auction"), key=lambda a: a.posted_at or 0, reverse=True)
    ads = lots + rest
    limit = min(int(cfg.get("max_ai_per_run", 24)), max(0, requests_left) * batch)
    min_score = int(cfg.get("min_score", 6))
    ccfg = cfg.get("comps") or {}  # real eBay sold prices check (finder/comps.py)  # below it the deal isn't worth buying: don't clutter the dashboard
    todo = ads[:limit]
    log.info("Deals: %s new ads, %s to Gemini (%s requests left this run)", len(ads), len(todo), requests_left)
    analyzed = saved = 0
    started = time.time()
    for i in range(0, len(todo), batch):
        if time.time() - started > time_left:
            log.warning("Deals: time budget reached, the rest waits for the next deals run")
            break
        group = todo[i:i + batch]
        for ad in group:
            if ad.source == "bazar" and ad.needs_details:
                bazar.enrich(ad)
            ad.description = f"[группа: {GROUPS.get(ad.deal, ad.deal)}] " + (ad.description or "")
            if ad.deal == "auction":
                kind = "купить сейчас по фиксированной цене" if ad.lot_type == "fixed" else "аукцион, текущая ставка"
                ad.description += f" Тип лота: {kind}. До конца торгов: {_left(ad, now)}."
        verdicts = analyze(group)
        if verdicts == "quota":
            break
        for ad, verdict in zip(group, verdicts or []):
            if verdict is None:
                continue  # retry next time
            analyzed += 1
            seen[SEEN_PREFIX + ad.key] = now
            log.info("[deal %s %s/10] %s — %s € — %s", ad.deal, verdict.get("score", 0), ad.title, ad.price, ad.url)
            if ccfg.get("enabled", True) and int(verdict.get("score", 0) or 0) >= min_score:
                ship = float(ccfg.get("ship_eur", 5)) if ad.deal == "auction" else 0.0
                verdict = comps.check(verdict, float(ad.price or 0), ship_eur=ship, fees=float(ccfg.get("fees", 0.15)),
                                      min_profit=float(ccfg.get("min_profit_eur", 10)), min_score=min_score,
                                      lookup=comps.sold)
                log.info("[deal sold] %s — %s", ad.title, verdict.get("sold_note"))
            if int(verdict.get("score", 0) or 0) < min_score:
                continue  # e.g. asking price at or above the market — evaluated, marked seen, not shown
            save(ad, verdict)
            saved += 1
    return {"deals_new": len(ads), "deals_analyzed": analyzed}
