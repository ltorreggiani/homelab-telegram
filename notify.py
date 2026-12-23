"""Avvisi sull'iPhone con Bark (https://api.day.app) e, se l'SMTP è configurato, anche via email.

Non solleva mai: i job non devono fallire per colpa di un avviso. Senza BARK_KEY (o con CHANGEME)
Bark è spento. Stile e campi predefiniti vengono dal catalogo accanto a questo file
(automations/jobs/notify_bark.json, oppure NOTIFY_CATALOG); un catalogo assente o malformato non
solleva e si mandano solo i campi espliciti.
Se il chiamante è un job (JOB_NAME e INVOCATION_ID, impostati dal service) lascia un segno in
NOTIFY_STATE_DIR: il gestore dei fallimenti (job_failure.py) non manda un secondo avviso per la
stessa esecuzione.

Uso: notify.py --titolo T [--livello active|timeSensitive|critical|passive] [--gruppo G]
     [--sorgente S] [--url U] [testo…]  (senza testo: stdin)
     notify.py --anteprima [--sorgente S] [--titolo T] [--livello L] [--gruppo G] [--url U]
     [--id ID] [testo…]  (stampa il payload JSON su stdout, non invia nulla)
"""

import argparse
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
from collections.abc import Mapping
from pathlib import Path

BARK_URL = "https://api.day.app/push"
ATTEMPTS = 3
LIMITE_PAYLOAD = 4096
CAMPI_OPZIONALI = ("call", "volume", "id", "ttl", "isArchive", "subtitle", "icon", "sound", "url")
RE_ID_SICURO = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _post(url: str, payload: dict, timeout: float) -> None:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read()


def _marker(state_dir: Path, job: str) -> Path:
    return state_dir / f"{job}.notified"


def notified_in(state_dir: Path, job: str, invocation_id: str) -> bool:
    """Vero se `job` ha già mandato un avviso durante l'esecuzione `invocation_id`."""
    try:
        return _marker(Path(state_dir), job).read_text().strip() == invocation_id
    except OSError:
        return False


def _carica_catalogo(env: Mapping[str, str] | None) -> dict:
    """Carica l'oggetto notify_bark del catalogo; assente o malformato → {} e avviso su stderr."""
    env = env or {}
    percorso = Path(env.get("NOTIFY_CATALOG") or Path(__file__).with_name("notify_bark.json"))
    try:
        dati = json.loads(percorso.read_text(encoding="utf-8"))
    except Exception as e:  # file assente, non leggibile, JSON malformato: mai sollevare
        print(f"Catalogo notifiche non caricato ({percorso}): {e}", file=sys.stderr)
        return {}
    catalogo = dati.get("notify_bark") if isinstance(dati, dict) else None
    if not isinstance(catalogo, dict):
        print(f"Catalogo notifiche non valido ({percorso}): manca l'oggetto notify_bark", file=sys.stderr)
        return {}
    return catalogo


def _stile(catalogo: dict, source: str | None = None, *, level: str | None = None,
           group: str | None = None, url: str | None = None, subtitle: str | None = None,
           icon: str | None = None, sound: str | None = None, id: str | None = None,
           ttl: int | None = None, is_archive: str | None = None, call: str | None = None,
           volume: str | None = None, env: Mapping[str, str] | None = None) -> dict:
    """Risolve lo stile effettivo: esplicito, poi sorgente, poi gruppo, poi default."""
    env = env or {}
    sorgente = None
    if source is not None:
        sorgenti = catalogo.get("sources") if isinstance(catalogo, dict) else None
        voce = sorgenti.get(source) if isinstance(sorgenti, dict) else None
        if isinstance(voce, dict) and voce.get("channel") == "notify":
            sorgente = voce
        else:
            print(f"Sorgente notifiche sconosciuta o non notify: {source!r}", file=sys.stderr)

    gruppi = catalogo.get("groups") if isinstance(catalogo, dict) else None
    gruppo_nome = group if group is not None else (sorgente.get("group") if sorgente is not None else None)
    gruppo = gruppi.get(gruppo_nome) if isinstance(gruppi, dict) and isinstance(gruppo_nome, str) else None
    gruppo = gruppo if isinstance(gruppo, dict) else {}

    def eredita(esplicito, chiave_sorgente: str, chiave_gruppo: str):
        if esplicito is not None:
            return esplicito
        if sorgente is not None and sorgente.get(chiave_sorgente) is not None:
            return sorgente.get(chiave_sorgente)
        if gruppo and gruppo.get(chiave_gruppo) is not None:
            return gruppo.get(chiave_gruppo)
        return None

    livello = eredita(level, "level", "level") or "active"
    sottotitolo = eredita(subtitle, "subtitle", "subtitle")
    suono = eredita(sound, "sound", "sound")
    if icon not in (None, ""):
        icona = icon
    else:
        icona_raw = icon if icon is not None else (
            sorgente.get("icon") if sorgente is not None and sorgente.get("icon") is not None
            else gruppo.get("icon")
        )
        base = env.get("NOTIFY_ICONS_BASE") or ""
        icona = f"{base.rstrip('/')}/{icona_raw}" if icona_raw and base else None

    if url is not None:
        url_eff = url or None
    else:
        url_eff = None
        tocco_nome = sorgente.get("touch") if sorgente is not None else None
        tocchi = catalogo.get("touches") if isinstance(catalogo, dict) else None
        tocco = tocchi.get(tocco_nome) if isinstance(tocchi, dict) and isinstance(tocco_nome, str) else None
        if isinstance(tocco, dict) and not tocco.get("dynamic"):
            variabile = tocco.get("env")
            if isinstance(variabile, str) and variabile:
                valore = env.get(variabile)
                if valore:
                    url_eff = valore

    id_eff = id if id is not None else (sorgente.get("id") if sorgente is not None else None)
    ttl_eff = ttl if ttl is not None else (sorgente.get("ttl") if sorgente is not None else None)
    archivio_eff = is_archive if is_archive is not None else (
        sorgente.get("isArchive") if sorgente is not None else None
    )
    call_eff = call if call is not None else (sorgente.get("call") if sorgente is not None else None)
    volume_eff = volume if volume is not None else (sorgente.get("volume") if sorgente is not None else None)

    return {
        "group": gruppo_nome or None,
        "level": livello,
        "subtitle": sottotitolo,
        "icon": icona,
        "sound": suono,
        "url": url_eff,
        "id": id_eff,
        "ttl": ttl_eff,
        "isArchive": archivio_eff,
        "call": call_eff,
        "volume": volume_eff,
    }


def notify_slug(testo: str) -> str:
    """Slug ASCII per id dinamici: minuscolo, non alfanumerici → '-', massimo 64 byte."""
    testo = str(testo)
    ascii_testo = unicodedata.normalize("NFKD", testo).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_testo).strip("-").lower()
    return slug[:64].rstrip("-")


def notify_id(testo: str) -> str:
    """ID sicuro per APNs (max 64 byte, senza spazi); se già sicuro resta invariato."""
    testo = str(testo)
    if RE_ID_SICURO.fullmatch(testo):
        return testo
    id_sicuro = re.sub(r"[^A-Za-z0-9._-]+", "-", testo).strip("-")
    return id_sicuro[:64].rstrip("-")


def _tronca_testo(testo: str, misura, limite: int) -> str:
    """Testo più lungo possibile che, con '…' finale se troncato, rispetta il limite."""
    if misura(testo) <= limite:
        return testo
    if not testo or misura("…") > limite:
        return ""
    basso, alto = 0, len(testo) - 1
    while basso < alto:
        medio = (basso + alto + 1) // 2
        if misura(testo[:medio] + "…") <= limite:
            basso = medio
        else:
            alto = medio - 1
    return testo[:basso] + "…"


def _entro_payload(payload: dict, limite: int = LIMITE_PAYLOAD) -> dict:
    """Riduce il payload perché il JSON serializzato non superi `limite` byte."""
    def misura(p: dict) -> int:
        return len(json.dumps(p).encode("utf-8"))

    def log_taglio(tagli: list[str]) -> None:
        print(f"Payload Bark oltre {limite} byte: accorciato {', '.join(tagli)}", file=sys.stderr)

    payload = dict(payload)
    if misura(payload) <= limite:
        return payload

    tagli: list[str] = []
    corpo_originale = payload.get("body", "")
    if isinstance(corpo_originale, str) and corpo_originale:
        def con_corpo(valore: str) -> dict:
            p = dict(payload)
            p["body"] = valore
            return p
        corpo = _tronca_testo(corpo_originale, lambda t: misura(con_corpo(t)), limite)
        if corpo != corpo_originale:
            payload = con_corpo(corpo)
            tagli.append("corpo")
    if misura(payload) <= limite:
        log_taglio(tagli)
        return payload

    # A corpo vuoto resta oltre: si omettono i campi opzionali non essenziali.
    for campo in CAMPI_OPZIONALI:
        if campo in payload:
            del payload[campo]
            tagli.append(campo)

    def con_corpo_finale(valore: str) -> dict:
        p = dict(payload)
        p["body"] = valore
        return p

    if isinstance(corpo_originale, str) and corpo_originale:
        corpo = _tronca_testo(corpo_originale, lambda t: misura(con_corpo_finale(t)), limite)
        payload = con_corpo_finale(corpo)
        if corpo == corpo_originale:
            tagli = [taglio for taglio in tagli if taglio != "corpo"]
        elif "corpo" not in tagli:
            tagli.append("corpo")
    if misura(payload) <= limite:
        log_taglio(tagli)
        return payload

    # Resta oltre per un titolo enorme: lo si accorcia (a corpo vuoto, poi si ripristina il corpo).
    payload = con_corpo_finale("")
    titolo_originale = payload.get("title", "")
    if isinstance(titolo_originale, str) and titolo_originale:
        def con_titolo(valore: str) -> dict:
            p = dict(payload)
            p["title"] = valore
            return p
        titolo = _tronca_testo(titolo_originale, lambda t: misura(con_titolo(t)), limite)
        if titolo != titolo_originale:
            payload = con_titolo(titolo)
            if "titolo" not in tagli:
                tagli.append("titolo")

    if isinstance(corpo_originale, str) and corpo_originale:
        corpo = _tronca_testo(corpo_originale, lambda t: misura(con_corpo_finale(t)), limite)
        payload = con_corpo_finale(corpo)
        if corpo == corpo_originale:
            tagli = [taglio for taglio in tagli if taglio != "corpo"]
        elif "corpo" not in tagli:
            tagli.append("corpo")
    if misura(payload) <= limite:
        log_taglio(tagli)
        return payload

    if "group" in payload:
        del payload["group"]
        tagli.append("group")
    if misura(payload) <= limite:
        log_taglio(tagli)
        return payload

    # Estremo: anche con titolo e corpo vuoti i campi essenziali superano il limite.
    for campo in ("title", "body"):
        if payload.get(campo):
            payload[campo] = ""
            if campo not in tagli:
                tagli.append(campo)
    log_taglio(tagli)
    return payload


def _payload(title: str, body: str, *, device_key: str, source: str | None = None,
             level: str | None = None, group: str | None = None, url: str | None = None,
             subtitle: str | None = None, icon: str | None = None, sound: str | None = None,
             id: str | None = None, ttl: int | None = None, is_archive: str | None = None,
             call: str | None = None, volume: str | None = None,
             env: Mapping[str, str] | None = None) -> dict:
    """Costruisce il payload Bark applicando catalogo, override e guardia dei 4096 byte."""
    env = env or {}
    catalogo = _carica_catalogo(env)
    stile = _stile(catalogo, source, level=level, group=group, url=url, subtitle=subtitle,
                   icon=icon, sound=sound, id=id, ttl=ttl, is_archive=is_archive,
                   call=call, volume=volume, env=env)
    payload: dict = {"device_key": device_key, "title": title, "body": body, "level": stile["level"]}
    id_eff = stile["id"]
    if id_eff is not None:
        id_eff = notify_id(str(id_eff))
    for chiave, valore in (
        ("group", stile["group"]),
        ("subtitle", stile["subtitle"]),
        ("icon", stile["icon"]),
        ("sound", stile["sound"]),
        ("url", stile["url"]),
        ("id", id_eff),
        ("ttl", stile["ttl"]),
        ("isArchive", stile["isArchive"]),
        ("call", stile["call"]),
        ("volume", stile["volume"]),
    ):
        if valore is not None and valore != "":
            payload[chiave] = valore
    return _entro_payload(payload, LIMITE_PAYLOAD)


def _bark(payload: dict, post, sleep) -> bool:
    for attempt in range(ATTEMPTS):
        try:
            post(BARK_URL, payload, 10)
            return True
        except Exception as e:  # rete, HTTP, qualsiasi cosa: si riprova e poi si rinuncia
            print(f"Invio a Bark fallito ({attempt + 1}/{ATTEMPTS}): {e}", file=sys.stderr)
            if attempt + 1 < ATTEMPTS:
                sleep(2)
    return False


def notify(title: str, body: str, *, source: str | None = None, level: str | None = None,
           group: str | None = None, url: str | None = None, subtitle: str | None = None,
           icon: str | None = None, sound: str | None = None, id: str | None = None,
           ttl: int | None = None, is_archive: str | None = None, call: str | None = None,
           volume: str | None = None, env: Mapping[str, str] | None = os.environ,
           post=_post, mail=None, sleep=time.sleep) -> bool:
    """Manda l'avviso. Vero se almeno un canale (Bark o email) l'ha consegnato."""
    env = env or {}
    delivered = False
    chiave = env.get("BARK_KEY") or ""
    if chiave not in ("", "CHANGEME"):
        try:
            payload = _payload(title, body, device_key=chiave, source=source, level=level, group=group,
                               url=url, subtitle=subtitle, icon=icon, sound=sound, id=id, ttl=ttl,
                               is_archive=is_archive, call=call, volume=volume, env=env)
        except Exception as e:  # difesa: nessuna eccezione deve uscire da notify
            print(f"Payload Bark non costruito: {e}", file=sys.stderr)
            payload = {"device_key": chiave, "title": str(title), "body": str(body), "level": "active"}
            try:
                payload = _entro_payload(payload, LIMITE_PAYLOAD)
            except Exception:
                pass
        try:
            inviato = _bark(payload, post, sleep)
        except Exception as e:  # difesa: nessuna eccezione deve uscire da notify
            print(f"Invio a Bark non riuscito: {e}", file=sys.stderr)
            inviato = False
        if inviato:
            delivered = True
            job, inv, state_dir = env.get("JOB_NAME"), env.get("INVOCATION_ID"), env.get("NOTIFY_STATE_DIR")
            if job and inv and state_dir:
                try:
                    _marker(Path(state_dir), job).write_text(inv)
                except OSError as e:
                    print(f"Segno dell'avviso non scritto: {e}", file=sys.stderr)
    if env.get("SMTP_HOST"):
        try:
            if mail is None:
                from mailer import send_mail as mail
            delivered = bool(mail(title, body)) or delivered
        except Exception as e:
            print(f"Email non inviata: {e}", file=sys.stderr)
    return delivered


def main(argv: list[str] | None = None, stdin=sys.stdin, env: Mapping[str, str] | None = os.environ, **kw) -> int:
    p = argparse.ArgumentParser(prog="notify", description="Avviso su Bark (e email se configurata)")
    p.add_argument("--titolo", help='titolo (obbligatorio per l\'invio; default "Anteprima" con --anteprima)')
    p.add_argument("--livello", default=None, choices=["active", "timeSensitive", "critical", "passive"])
    p.add_argument("--gruppo")
    p.add_argument("--sorgente", help="sorgente del catalogo (solo channel notify)")
    p.add_argument("--url", help="link aperto toccando la notifica")
    p.add_argument("--id", help="id APNs (max 64 byte, senza spazi)")
    p.add_argument("--anteprima", action="store_true",
                   help="stampa il payload JSON su stdout senza inviare (device_key = <BARK_KEY>)")
    p.add_argument("testo", nargs="*")
    a = p.parse_args(argv)
    if a.testo:
        body = " ".join(a.testo)
    else:
        try:
            body = stdin.read().strip()
        except Exception:
            body = ""
    if a.anteprima:
        titolo = a.titolo if a.titolo is not None else "Anteprima"
        payload = _payload(titolo, body, device_key="<BARK_KEY>", source=a.sorgente, level=a.livello,
                           group=a.gruppo, url=a.url, id=a.id, env=env)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    if a.titolo is None:
        p.error("--titolo è obbligatorio senza --anteprima")
    notify(a.titolo, body, source=a.sorgente, level=a.livello, group=a.gruppo, url=a.url, id=a.id,
           env=env, **kw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
