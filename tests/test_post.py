import hashlib
from datetime import datetime, timezone

from post import Post, dedup_key, offer_url, post_link

DATA = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)


def mk(text="", urls=(), channel_id=-1001234567890, username="offerte_it", msg_id=42, **kw):
    return Post(channel_id=channel_id, channel_name="Offerte", channel_username=username,
                msg_id=msg_id, date=DATA, text=text, urls=tuple(urls), **kw)


def test_stesso_asin_con_link_diversi():
    a = mk(urls=["https://www.amazon.it/dp/B0XYZ12345?tag=a"])
    b = mk(urls=["https://amazon.it/gp/product/B0XYZ12345/ref=x"])
    assert dedup_key(a) == dedup_key(b) == "asin:B0XYZ12345"


def test_asin_da_qualunque_url():
    p = mk(urls=["https://example.com/x", "https://www.amazon.it/dp/B0XYZ12345"])
    assert dedup_key(p) == "asin:B0XYZ12345"


def test_url_uguali_salvo_tracking():
    a = mk(urls=["https://Shop.Example.com/p/1?utm_source=tg&id=7"])
    b = mk(urls=["https://shop.example.com/p/1?id=7&fbclid=zz&gclid=1&ref=a&tag=b#frag"])
    assert dedup_key(a) == dedup_key(b) == "url:https://shop.example.com/p/1?id=7"


def test_url_senza_query_dopo_pulizia():
    p = mk(urls=["https://shop.example.com/p/1?utm_medium=x&utm_campaign=y"])
    assert dedup_key(p) == "url:https://shop.example.com/p/1"


def test_url_diversi_chiavi_diverse():
    a = mk(urls=["https://shop.example.com/p/1"])
    b = mk(urls=["https://shop.example.com/p/2"])
    assert dedup_key(a) != dedup_key(b)


def test_senza_url_prima_riga_normalizzata():
    a = mk(text="SSD Samsung 1TB — è in offerta!\nsecondo rigo")
    b = mk(text="ssd samsung 1tb e in offerta\naltro testo")
    assert dedup_key(a) == dedup_key(b)
    assert dedup_key(a).startswith("txt:")
    assert dedup_key(a) != dedup_key(mk(text="altro prodotto"))


def test_testo_vuoto_e_nessun_url():
    atteso = "txt:" + hashlib.sha1(b"").hexdigest()
    assert dedup_key(mk(text="")) == atteso


def test_post_link_canale_pubblico():
    assert post_link(mk()) == "https://t.me/offerte_it/42"


def test_post_link_canale_privato():
    assert post_link(mk(username=None)) == "https://t.me/c/1234567890/42"


def test_offer_url_primo_url():
    assert offer_url(mk(urls=["https://a.example/x", "https://b.example/y"])) == "https://a.example/x"


def test_offer_url_senza_url_ricade_su_post_link():
    assert offer_url(mk()) == "https://t.me/offerte_it/42"


def test_modifica_flag_default():
    assert mk().edited is False
    assert mk(edited=True).edited is True


def test_prima_riga_solo_emoji_usa_la_riga_significativa():
    a = mk(text="🔥🔥🔥\nSSD Samsung")
    b = mk(text="🔥\nCuffie Sony")
    assert dedup_key(a) != dedup_key(b)
    assert dedup_key(a) == dedup_key(mk(text="SSD Samsung"))


def test_testo_che_inizia_con_righe_vuote():
    a = mk(text="\nSSD Samsung")
    b = mk(text="\n\nCuffie")
    assert dedup_key(a) != dedup_key(b)
    assert dedup_key(a) == dedup_key(mk(text="SSD Samsung"))


def test_stessa_offerta_con_riga_emoji_diversa():
    a = mk(text="🔥🔥\nSSD Samsung 1TB\nprezzo 59")
    b = mk(text="⚡\nSSD Samsung 1TB\nprezzo 60")
    assert dedup_key(a) == dedup_key(b)


def test_testo_senza_alfanumerici_non_solleva():
    atteso = "txt:" + hashlib.sha1(b"").hexdigest()
    assert dedup_key(mk(text="🔥🔥🔥\n---")) == atteso
    assert dedup_key(mk(text="  \n \n")) == atteso


def test_parametri_query_in_ordine_diverso():
    a = mk(urls=["https://shop.example.com/p?b=1&a=2"])
    b = mk(urls=["https://shop.example.com/p?a=2&b=1"])
    assert dedup_key(a) == dedup_key(b)


def test_post_link_toglie_la_chiocciola_dallo_username():
    assert post_link(mk(username="@offerte_it")) == "https://t.me/offerte_it/42"
