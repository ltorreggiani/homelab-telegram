"""Configurazione del servizio telegram: valori fissi con default e override da variabili d'ambiente (solo stdlib).

`CHANGEME` (il segnaposto che Ansible scrive finché il segreto non c'è) o un valore vuoto contano come assenti.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

_VERO = {"1", "true", "yes", "si", "sì", "on"}
RECONCILE_MIN_MINUTI = 5  # controllo attivo non più spesso di così
LIMITE_PROVA = 500  # `tgctl prova --limit`: post letti al massimo per canale (GetHistory sull'account principale)


def _opt(env: Mapping[str, str], key: str) -> str | None:
    """Valore della variabile, `None` se manca, è vuota o è il segnaposto CHANGEME."""
    value = env.get(key, "").strip()
    return None if not value or value == "CHANGEME" else value


def _num(env: Mapping[str, str], key: str, default, conv):
    value = _opt(env, key)
    if value is None:
        return default
    try:
        return conv(value.replace(",", "."))
    except (ValueError, InvalidOperation):
        raise ValueError(f"{key}: «{value}» non è un numero valido") from None


def _entro(key: str, value, minimo, massimo=None, *, minimo_incluso: bool = False, unita: str = ""):
    """Controlla che il valore sia finito e nei limiti; altrimenti `ValueError` con il nome della variabile."""
    finito = value.is_finite() if isinstance(value, Decimal) else math.isfinite(value)
    sotto = not finito or (value < minimo if minimo_incluso else value <= minimo)
    if sotto or (massimo is not None and value >= massimo):
        limiti = (f"tra {minimo} e {massimo} esclusi" if massimo is not None
                  else f"almeno {minimo}{unita}" if minimo_incluso else f"maggiore di {minimo}{unita}")
        raise ValueError(f"{key}: «{value}» fuori dai limiti (deve essere {limiti})")
    return value


@dataclass(frozen=True)
class Config:
    max_age: timedelta = timedelta(hours=6)  # un post più vecchio (data originale) non si avvisa mai
    ribasso_min: Decimal = Decimal("0.10")  # frazione: 0.10 = ribasso minimo del 10% per riavvisare
    riepilogo_oltre: int = 5  # oltre tanti post avvisabili nello stesso giro, un solo riepilogo
    reconcile_every: timedelta = timedelta(minutes=15)  # controllo attivo dei canali
    reconcile_limit: int = 5  # ultimi post letti per canale a ogni controllo
    silenzio: timedelta = timedelta(hours=24)  # nessun canale pubblica da tanto: avviso
    flood_alert_s: int = 300  # FloodWait sopra questa soglia: avviso timeSensitive
    body_chars: int = 400  # lunghezza approssimativa del corpo dell'avviso
    modalita_prova: bool = False
    gatus_url: str | None = None
    gatus_token: str | None = None
    data_dir: Path = Path("/data")
    api_id: int | None = None
    api_hash: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Config":
        """Legge l'ambiente; `ValueError` (con il nome della variabile) se un valore non è valido o fuori dai limiti.

        `TG_RIBASSO_MIN` è una frazione (0.10 = 10%, non 10); `TG_RECONCILE_MIN` almeno 5 minuti, perché ogni
        controllo attivo legge la cronologia dei canali con l'account principale.
        """
        base = cls()
        data_dir = _opt(env, "TG_DATA")
        max_age = _entro("TG_MAX_AGE_HOURS",
                         _num(env, "TG_MAX_AGE_HOURS", base.max_age.total_seconds() / 3600, float), 0, unita=" ore")
        ribasso = _entro("TG_RIBASSO_MIN", _num(env, "TG_RIBASSO_MIN", base.ribasso_min, Decimal), 0, 1)
        reconcile = _entro("TG_RECONCILE_MIN",
                           _num(env, "TG_RECONCILE_MIN", base.reconcile_every.total_seconds() / 60, float),
                           RECONCILE_MIN_MINUTI, minimo_incluso=True, unita=" minuti")
        silenzio = _entro("TG_SILENZIO_ORE",
                          _num(env, "TG_SILENZIO_ORE", base.silenzio.total_seconds() / 3600, float), 0, unita=" ore")
        return cls(
            max_age=timedelta(hours=max_age),
            ribasso_min=ribasso,
            reconcile_every=timedelta(minutes=reconcile),
            silenzio=timedelta(hours=silenzio),
            modalita_prova=(_opt(env, "MODALITA_PROVA") or "").lower() in _VERO,
            gatus_url=_opt(env, "GATUS_URL"),
            gatus_token=_opt(env, "GATUS_PUSH_TOKEN"),
            data_dir=Path(data_dir) if data_dir else base.data_dir,
            api_id=_num(env, "TG_API_ID", None, int),
            api_hash=_opt(env, "TG_API_HASH"),
        )
