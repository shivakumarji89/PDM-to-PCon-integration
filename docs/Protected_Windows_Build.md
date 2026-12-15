# Protected Windows Build

The protected release uses the established **PyInstaller single-file EXE** process. The previous Nuitka standalone/onefile path is no longer used for this release workflow.

## Build machine

- Windows 10/11 x64
- Python 3.12.x x64
- Microsoft ODBC Driver for SQL Server (required at runtime for live PDM access)

Install dependencies:

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-build.txt -r requirements-protected-build.txt
```

## One-time signing-key setup

Generate an Ed25519 key pair once. Keep the private key outside the repository and preferably offline:

```powershell
python scripts/package_expiry.py generate-key --private-key "$env:USERPROFILE\MKReleaseKeys\mk_workbench_ed25519_private.pem" --public-key "release_keys/release_public_key.pem"
```

The public key is bundled with the application. The private key is only used to sign the package expiry metadata and must never be committed, emailed with the package, or embedded in the EXE. Back it up securely; losing it means future packages cannot be signed with the existing public key.

## Build a customer package

The default validity period is one year from the build date:

```powershell
./build_protected.ps1
```

To set a specific expiry date:

```powershell
./build_protected.ps1 -ExpiryDate 2027-12-31
```

If the private key is stored elsewhere:

```powershell
./build_protected.ps1 -SigningKey "D:\SecureKeys\mk_workbench_ed25519_private.pem"
```

Output: `dist/MK_Product_Workbench_Phase6.exe`. Each release receives a signed expiry date inside the package. Customers do not enter a licence key or see a licence screen. After expiry, the application refuses to start; provide a newly built package to renew access.

## Expiry enforcement and limitations

- The runtime verifies the expiry metadata using an embedded Ed25519 public key. Invalid or missing metadata causes startup to fail.
- A local last-seen date is stored in the current Windows user's registry to detect basic system-clock rollback.
- This is a deterrent, not an unbreakable DRM system. A user with local administrator access can potentially alter the clock, registry, or executable. Fully offline software cannot guarantee tamper-proof expiry.
- Expiry does not delete files, modify customer data, or damage the computer.
- Do not place the private signing key, passwords, API secrets, or other credentials in the executable or repository.
- The original Python source remains the authoritative development source.

## Runtime requirements and verification

- Microsoft ODBC Driver for SQL Server remains a machine-level dependency.
- Live PDM access requires network access and valid Windows authentication.
- Offline workflows must be tested with a real completed local PDM snapshot.
- Verify launch before expiry, rejection after expiry, rejection of a modified manifest, project open/save, background project-reader process, MDB/OBX workflows, and Qt platform plugin loading.
- The GitHub Actions artifact is **CI validation only**. CI creates a temporary signing key; use your own offline signing key for customer releases.
