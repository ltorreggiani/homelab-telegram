"""Aggiunge `../app` a sys.path: i moduli del servizio si importano come moduli di primo livello."""

import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))
