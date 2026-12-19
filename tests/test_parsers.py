"""Offline tests for parsers, pre-filter and message formatting (no network)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from finder.prefilter import is_junk
from finder.sources import alo, bazar, olx
from finder.telegram import format_ad


def olx_html():
    ads = [
        {"id": 149884270, "title": "Nike Blazer 77 Vintage Low", "description": "Подарявам маратонки",
         "url": "https://www.olx.bg/d/ad/nike-blazer-77-vintage-low-CID655-IDa8TKe.html",
         "createdTime": "2026-11-22T13:47:14+02:00",
         "price": {"budget": False, "free": True, "exchange": False, "displayValue": "Безплатно", "regularPrice": None},
         "location": {"cityName": "гр. Банско", "regionName": "Област Благоевград", "districtName": None,
                      "pathName": "Област Благоевград, гр. Банско"},
         "params": [{"key": "delivery_paid_by", "name": "Доставката се поема от", "value": "купувача"},
                    {"key": "state", "value": "използвано"}],
         "photos": ["https://frankfurt.apollo.olxcdn.com:443/v1/files/abc/image;s=1118x1552"]},
        {"id": 2, "title": "Подарявам котенце", "price": {"free": True}, "location": {}, "photos": [],
         "url": "https://www.olx.bg/d/ad/x.html"},
        {"id": 3, "title": "Платена обява", "price": {"free": False}, "location": {}, "photos": [], "url": "u"},
    ]
    state = json.dumps({"listing": {"listing": {"pageNumber": 0, "ads": ads}}}, ensure_ascii=False)
    return ("<html><script>window.__INIT_CONFIG__ = {};\n        window.__PRERENDERED_STATE__= "
            + json.dumps(state, ensure_ascii=False) + ";\n</script></html>")


BAZAR = '''
<div class="listItemContainer listItemContainerV2 "> <a title="Стари порцеланови чаши" href="https://bazar.bg/obiava-56928821/stari-chashi" data-id="56928821" class="listItemLink "> <img class="cover " alt="x" src="//cdn9.focus.bg/bazar/f0/pics/aaa.webp" data-src="//cdn9.focus.bg/bazar/f0/pics/aaa.webp"> <div class="title"> <span class="title"> Стари порцеланови чаши </span> <span class="location">гр. София, Бояна</span> <span class="date">днес</span> <span class="price">Подарявам <span class="currency"></span> </span> </div> </a></div>
<div class="listItemContainer listItemContainerV2 "> <a title="Продавам" href="https://bazar.bg/obiava-1/p" data-id="1" class="listItemLink "> <div class="title"><span class="title">Продавам кола</span><span class="price">13 000 €</span></div></a></div>
'''

BAZAR_DETAIL = '''<html><div itemprop="description">Сервиз от 70-те<br>Чешки порцелан</div>
<img src="//cdn9.focus.bg/bazar/f0/pics/aaa.webp"><img data-src="//cdn9.focus.bg/bazar/e6/pics/bbb.webp">
<img src="//cdn9.focus.bg/bazar/f0/thumbs/aaa.webp"></html>'''

ALO = '''
<div class="listvip-item higher noselect mb20 hgha" id="adrows_8870249" title="Подарявам книги!!!">
  <a href="/podaryavam-knigi-8870249#highlight=x"><img src="user_files/p/prodajbi/8870249_124191998_medium.jpg"></a>
  <h3>Подарявам книги!!!</h3><span class="mobile_block">София</span>
  <div class="listvip-desc">Стари съветски книги</div></div>
<div class="listtop-item" id="adrows_111"><h3>Цистерни</h3>СУПЕР ТОП<span class="price_nowrap">957 €</span></div>
<div class="listvip-item" id="adrows_222"><a href="/x-222"></a><h3>Маса</h3><span class="price_nowrap">150 лв.</span></div>
'''


def test_olx():
    ads = olx.parse_listing(olx_html())
    assert [a.ad_id for a in ads] == ["149884270", "2"], ads
    a = ads[0]
    assert a.location == "Област Благоевград, гр. Банско"
    assert a.delivery == "купувача"
    assert a.photos[0].endswith(";s=1118x1552")
    assert a.posted == "2026-11-22 13:47"
    assert is_junk(ads[1]) and not is_junk(a)


def test_bazar():
    ads = bazar.parse_listing(BAZAR)
    assert len(ads) == 1 and ads[0].ad_id == "56928821"
    assert ads[0].photos == ["https://cdn9.focus.bg/bazar/f0/pics/aaa.webp"]
    assert ads[0].location == "гр. София, Бояна"
    bazar.parse_details(BAZAR_DETAIL, ads[0])
    assert "Чешки порцелан" in ads[0].description
    assert len(ads[0].photos) == 2


def test_alo():
    ads = alo.parse_listing(ALO)
    assert [a.ad_id for a in ads] == ["8870249"], ads
    a = ads[0]
    assert a.url == "https://www.alo.bg/podaryavam-knigi-8870249"
    assert a.photos == ["https://www.alo.bg/user_files/p/prodajbi/8870249_124191998_big.jpg"]
    assert a.location == "София" and "съветски" in a.description


def test_prefilter():
    from finder.common import Ad
    junk = ["Подарявам котенца", "Малко коте търси дом", "Подарявам разтегателен диван", "Керемиди 80 м2", "Лео и Боби си търсят дом!",
            "Дърва подарявам", "Бебешки дрешки", "Кученце търси спешно дом", "Матрак Нани"]
    good = ["Стари телевизори", "Ретро тапет", "Порцеланови чаши със златен кант", "Магнитофон Грундиг",
            "Монитор Samsung", "Книги за ремонт на соц.автомобили", "Разни стари предмети", "Емайлирана табела", "Зайчета от порцелан", "Ретро бюфет"]
    for t in junk:
        assert is_junk(Ad("x", "1", t, "u")), t
    for t in good:
        assert not is_junk(Ad("x", "1", t, "u")), t


def test_format():
    from finder.common import Ad
    ad = Ad("olx", "1", "Чаша <b>", "https://olx.bg/x", location="Видин", delivery="купувача")
    txt = format_ad(ad, {"score": 7, "price": "$20–25", "items": "чаша Włocławek", "why": "ПНР", "pickup": "курьер"})
    assert "&lt;b&gt;" in txt and "7/10" in txt and "Открыть на OLX" in txt


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_paid_parsing_for_deals():
    # bazar: free-only by default, paid up to max_price on request
    assert [a.ad_id for a in bazar.parse_listing(BAZAR)] == ["56928821"]
    paid = bazar.parse_listing(BAZAR, max_price=20000)
    assert {a.ad_id: a.price for a in paid} == {"56928821": 0.0, "1": 13000.0}
    assert [a.ad_id for a in bazar.parse_listing(BAZAR, max_price=100)] == ["56928821"]
    assert bazar.price_eur("15,34 €") == 15.34 and bazar.price_eur("Договаряне") is None
    assert bazar.price_eur("39,12 лв") == 20.0


def test_balkan_listing():
    from finder.sources import balkan
    assert balkan.seconds_left("6д 3ч 4м") == 6 * 86400 + 3 * 3600 + 4 * 60
    assert balkan.seconds_left("3м 41с") == 221 and balkan.seconds_left("16 секунди") == 16
    assert balkan.seconds_left("завършил") is None
    item = ('<a class="item lowq item_type-{t}" href="https://balkanauction.com/bg/auction/{id}">'
            '<img class="thumb" src="/uploaded/1/0/{id}/thumb/{id}_b_1.jpg"><div class="stuff">'
            '<div class="title">{title}</div><div class="price-wrapper"><span class="int-part">{i}</span>'
            '<sup class="frac-part">{f}</sup>&nbsp;€</div><div class="time-remaining {c}">{left}</div>'
            '<div class="seller"><span class="username">Ivan</span></div></div></a>')
    html = ('<div class="auction-list search grid">'
            + item.format(t="standart", id=11, title="Стара визитка", i="2", f="50", c="", left="2ч 5м")
            + item.format(t="fixedPrice", id=12, title="Значка", i="10", f="00", c="", left="1д 1ч")
            + item.format(t="standart finished", id=13, title="Готово", i="5", f="00", c="closed", left="завършил")
            + "</div>")
    ads = balkan.parse_listing(html, now=1000.0)
    assert [a.ad_id for a in ads] == ["11", "12"]
    a, b = ads
    assert a.price == 2.5 and a.ends_at == 1000.0 + 7500 and a.lot_type == "auction" and a.title == "Стара визитка"
    assert a.photos == ["https://balkanauction.com/uploaded/1/0/11/11_b_1.jpg"] and a.url.endswith("/auction/11")
    assert b.lot_type == "fixed" and b.price == 10.0 and a.source == "balkan"
