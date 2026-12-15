"""PyInstaller runtime guard for signed, time-limited releases."""
from __future__ import annotations

import base64
import json
import sys
from datetime import date
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

APP_ID = "MKProductWorkbench"
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
MANIFEST = ROOT / "package_expiry.json"
PUBLIC_KEY = ROOT / "release_public_key.pem"


def _canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _deny() -> None:
    # Do not reveal licensing/expiry implementation details in the user interface.
    raise SystemExit(1)


def _check() -> None:
    try:
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        payload = document["payload"]
        signature = base64.b64decode(document["signature"], validate=True)
        key = serialization.load_pem_public_key(PUBLIC_KEY.read_bytes())
        if not isinstance(key, Ed25519PublicKey):
            _deny()
        key.verify(signature, _canonical(payload))
        expiry = date.fromisoformat(payload["expires_on"])
        if payload.get("format") != 1 or date.today() > expiry:
            _deny()

        # Basic clock-rollback resistance. This is a deterrent, not tamper-proof
        # against a local administrator who can edit the registry or system clock.
        try:
            import winreg
            path = rf"Software\{APP_ID}"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as handle:
                try:
                    previous, _ = winreg.QueryValueEx(handle, "LastSeenDate")
                    if date.today().isoformat() < previous:
                        _deny()
                except FileNotFoundError:
                    pass
                winreg.SetValueEx(handle, "LastSeenDate", 0, winreg.REG_SZ, date.today().isoformat())
        except ImportError:
            pass
    except SystemExit:
        raise
    except Exception:
        _deny()


_check()
