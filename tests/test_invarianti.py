"""Invarianti del servizio: legge soltanto da Telegram e Telethon resta chiuso in `tg_client.py` (nessuna dipendenza)."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"

VIETATE = ("send_message", "send_read_acknowledge", "send_file", "ImportChatInvite", "JoinChannel", "LeaveChannel",
           "delete_messages", "edit_message", "StringSession")


def _sorgenti():
    files = sorted(APP.glob("*.py"))
    assert files, "nessun sorgente in app/"
    return files


def _importa_telethon(path) -> bool:
    for nodo in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(nodo, ast.Import) and any(a.name.split(".")[0] == "telethon" for a in nodo.names):
            return True
        if isinstance(nodo, ast.ImportFrom) and (nodo.module or "").split(".")[0] == "telethon":
            return True
    return False


def test_nessuna_scrittura_su_telegram():
    for path in _sorgenti():
        testo = path.read_text(encoding="utf-8")
        for parola in VIETATE:
            assert parola not in testo, f"{path.name} contiene «{parola}»"


def test_solo_tg_client_importa_telethon():
    assert [p.name for p in _sorgenti() if _importa_telethon(p)] == ["tg_client.py"]


def test_tgctl_non_tocca_telethon():
    tgctl = APP / "tgctl.py"
    if tgctl.exists():
        assert "telethon" not in tgctl.read_text(encoding="utf-8").lower()
