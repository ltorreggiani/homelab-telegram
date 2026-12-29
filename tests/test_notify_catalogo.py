"""Catalogo Bark e copia di notify.py nel servizio telegram: caricamento, sorgenti e payload."""

import json
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parent.parent
if str(RADICE) not in sys.path:
    sys.path.insert(0, str(RADICE))

import notify

CATALOGO = RADICE / "notify_bark.json"


class PostFinto:
    """Registra le chiamate a `post(url, payload, timeout)` senza rete."""

    def __init__(self):
        self.chiamate: list[tuple[str, dict, float]] = []

    def __call__(self, url, payload, timeout):
        self.chiamate.append((url, payload, timeout))


def test_catalogo_valido():
    dati = json.loads(CATALOGO.read_text(encoding="utf-8"))
    assert isinstance(dati, dict)
    catalogo = dati["notify_bark"]
    assert isinstance(catalogo, dict)
    assert catalogo["version"] == 1
    assert {"sounds", "levels", "touches", "groups", "sources"} <= set(catalogo)
    assert notify._carica_catalogo({}) == catalogo
    assert "active" in catalogo["levels"]
    assert (RADICE / "VERSIONE").read_text(encoding="utf-8").strip() == "0.1.7"
    assert "ci-esito" in catalogo["sources"]

    for nome, gruppo in catalogo["groups"].items():
        assert isinstance(gruppo, dict), nome
        assert gruppo["icon"] and gruppo["subtitle"], nome
        assert gruppo["sound"] in catalogo["sounds"], nome
        assert gruppo["level"] in catalogo["levels"], nome

    for nome, sorgente in catalogo["sources"].items():
        assert isinstance(sorgente, dict), nome
        assert sorgente["channel"] in {"notify", "gatus", "beszel", "deploy"}, nome
        assert sorgente["group"] in catalogo["groups"], nome
        if "touch" in sorgente:
            assert sorgente["touch"] in catalogo["touches"], nome
        if "level" in sorgente:
            assert sorgente["level"] in catalogo["levels"], nome
        if "sound" in sorgente:
            assert sorgente["sound"] in catalogo["sounds"], nome

    for nome, tocco in catalogo["touches"].items():
        assert set(tocco) == {"env", "dynamic"}, nome
        assert tocco["env"] is None or isinstance(tocco["env"], str), nome
        assert isinstance(tocco["dynamic"], bool), nome


def test_sorgenti_offerte_e_telegram_salute():
    catalogo = notify._carica_catalogo({})
    sorgenti = catalogo["sources"]
    for nome, gruppo in (("offerte", "offerte"), ("telegram-salute", "servizi")):
        voce = sorgenti[nome]
        assert voce["channel"] == "notify", nome
        assert voce["group"] == gruppo, nome
        assert voce["touch"] in catalogo["touches"], nome
    assert sorgenti["offerte"]["touch"] == "post"
    assert sorgenti["offerte"]["level"] == "critical"  # suona anche in silenzioso (homelab-infra:ADR-0059)
    assert "call" not in sorgenti["offerte"]  # un suono solo, non prolungato
    assert sorgenti["offerte"]["ttl"] == 1209600
    assert "id" not in sorgenti["offerte"]
    assert "isArchive" not in sorgenti["offerte"]
    assert sorgenti["ci-esito"]["channel"] == "notify"
    assert sorgenti["telegram-salute"]["touch"] == "orizzonte"
    assert sorgenti["telegram-salute"]["subtitle"] == "Telegram"
    assert sorgenti["telegram-salute"]["level"] == "active"


@pytest.mark.parametrize(
    ("source", "extra", "atteso"),
    [
        (
            "offerte",
            {"url": "https://t.me/canale/123"},
            {
                "level": "critical",
                "group": "offerte",
                "subtitle": "Telegram",
                "icon": "https://esempio.invalid/icone/offerte.png",
                "sound": "newmail",
                "url": "https://t.me/canale/123",
                "ttl": 1209600,
            },
        ),
        (
            "telegram-salute",
            {"id": "salute-1"},
            {
                "level": "active",
                "group": "servizi",
                "subtitle": "Telegram",
                "icon": "https://esempio.invalid/icone/servizi.png",
                "sound": "chime",
                "url": "https://orizzonte.esempio.invalid/",
                "id": "salute-1",
            },
        ),
    ],
)
def test_payload_completo_con_post_finto(source, extra, atteso):
    post = PostFinto()
    env = {
        "BARK_KEY": "chiave-di-prova",
        "NOTIFY_ICONS_BASE": "https://esempio.invalid/icone",
        "ORIZZONTE_PUBLIC_URL": "https://orizzonte.esempio.invalid/",
    }
    esito = notify.notify("Titolo", "Corpo", source=source, env=env, post=post,
                          sleep=lambda _: None, **extra)
    assert esito is True
    assert len(post.chiamate) == 1
    url, payload, timeout = post.chiamate[0]
    assert url == notify.BARK_URL
    assert timeout == 10
    assert payload == {"device_key": "chiave-di-prova", "title": "Titolo", "body": "Corpo", **atteso}
    if source == "offerte":
        assert payload["ttl"] == 1209600
        assert "id" not in payload
        assert "isArchive" not in payload
    else:
        assert "ttl" not in payload
    assert len(json.dumps(payload).encode("utf-8")) <= 4096


@pytest.mark.parametrize(
    "contenuto",
    [
        None,
        "{ non-json",
        "[]",
        '{"altro": 1}',
        '{"notify_bark": "non un oggetto"}',
    ],
)
def test_notify_non_solleva_con_catalogo_malformato(tmp_path, capsys, contenuto):
    catalogo = tmp_path / "notify_bark.json"
    if contenuto is not None:
        catalogo.write_text(contenuto, encoding="utf-8")
    post = PostFinto()
    env = {"BARK_KEY": "chiave-di-prova", "NOTIFY_CATALOG": str(catalogo)}

    esito = notify.notify("Titolo", "Corpo", source="offerte", env=env, post=post,
                          sleep=lambda _: None)

    assert esito is True
    assert len(post.chiamate) == 1
    payload = post.chiamate[0][1]
    assert payload == {
        "device_key": "chiave-di-prova",
        "title": "Titolo",
        "body": "Corpo",
        "level": "active",
    }
    assert "Catalogo notifiche" in capsys.readouterr().err
