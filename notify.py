"""Avvisi sull'iPhone con Bark (https://api.day.app) e, se l'SMTP è configurato, anche via email.

Non solleva mai: i job non devono fallire per colpa di un avviso. Senza BARK_KEY Bark è spento.
Se il chiamante è un job (JOB_NAME e INVOCATION_ID, impostati dal service) lascia un segno in NOTIFY_STATE_DIR:
il gestore dei fallimenti (job_failure.py) non manda un secondo avviso per la stessa esecuzione.

Uso: notify.py --titolo T [--livello active|timeSensitive|critical] [--gruppo G] [--url U] [testo…]  (senza testo: stdin)
"""

import argparse
import json
import os
import sys
import time
import urllib.request
from collections.abc import Mapping
from pathlib import Path

BARK_URL = "https://api.day.app/push"
ATTEMPTS = 3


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


def _bark(title: str, body: str, level: str, group: str | None, url: str | None, key: str, post, sleep) -> bool:
    payload = {"device_key": key, "title": f"[homelab] {title}", "body": body, "level": level}
    if group:
        payload["group"] = group
    if url:
        payload["url"] = url   # cosa si apre toccando la notifica
    for attempt in range(ATTEMPTS):
        try:
            post(BARK_URL, payload, 10)
            return True
        except Exception as e:  # rete, HTTP, qualsiasi cosa: si riprova e poi si rinuncia
            print(f"Invio a Bark fallito ({attempt + 1}/{ATTEMPTS}): {e}", file=sys.stderr)
            if attempt + 1 < ATTEMPTS:
                sleep(2)
    return False


def notify(title: str, body: str, *, level: str = "active", group: str | None = None, url: str | None = None,
           env: Mapping[str, str] = os.environ, post=_post, mail=None, sleep=time.sleep) -> bool:
    """Manda l'avviso. Vero se almeno un canale (Bark o email) l'ha consegnato."""
    delivered = False
    key = env.get("BARK_KEY", "")
    if key and _bark(title, body, level, group, url, key, post, sleep):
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


def main(argv: list[str] | None = None, stdin=sys.stdin, env: Mapping[str, str] = os.environ, **kw) -> int:
    p = argparse.ArgumentParser(prog="notify", description="Avviso su Bark (e email se configurata)")
    p.add_argument("--titolo", required=True)
    p.add_argument("--livello", default="active", choices=["active", "timeSensitive", "critical", "passive"])
    p.add_argument("--gruppo")
    p.add_argument("--url", help="link aperto toccando la notifica")
    p.add_argument("testo", nargs="*")
    a = p.parse_args(argv)
    body = " ".join(a.testo) if a.testo else stdin.read().strip()
    notify(a.titolo, body, level=a.livello, group=a.gruppo, url=a.url, env=env, **kw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
