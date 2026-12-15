"""Create and sign time-limited release metadata for MK Product Workbench.

Keep the Ed25519 private key outside the repository and offline.
"""
from __future__ import annotations

import argparse
import base64
import json
from datetime import date
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def generate_key(private_path: Path, public_path: Path) -> None:
    private_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.parent.mkdir(parents=True, exist_ok=True)
    if private_path.exists() or public_path.exists():
        raise SystemExit("Refusing to overwrite an existing signing key.")
    key = Ed25519PrivateKey.generate()
    private_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    public_path.write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ))
    try:
        private_path.chmod(0o600)
    except OSError:
        pass
    print(f"Private signing key: {private_path} (KEEP OFFLINE; NEVER COMMIT)")
    print(f"Public verification key: {public_path} (safe to include in the app)")


def sign_expiry(private_path: Path, expiry: date, output_path: Path) -> None:
    key = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("The supplied key is not an Ed25519 private key.")
    payload = {"expires_on": expiry.isoformat(), "format": 1}
    signature = key.sign(canonical(payload))
    document = {
        "payload": payload,
        "signature": base64.b64encode(signature).decode("ascii"),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"Signed package expiry: {expiry.isoformat()} -> {output_path}")


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser("generate-key")
    keygen.add_argument("--private-key", type=Path, required=True)
    keygen.add_argument("--public-key", type=Path, default=Path("release_keys/release_public_key.pem"))
    sign = commands.add_parser("sign")
    sign.add_argument("--private-key", type=Path, required=True)
    sign.add_argument("--expiry-date", type=date.fromisoformat, required=True)
    sign.add_argument("--output", type=Path, default=Path("release/package_expiry.json"))
    args = parser.parse_args()
    if args.command == "generate-key":
        generate_key(args.private_key, args.public_key)
    else:
        sign_expiry(args.private_key, args.expiry_date, args.output)


if __name__ == "__main__":
    main()
