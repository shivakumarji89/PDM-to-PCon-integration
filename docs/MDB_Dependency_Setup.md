# MDB dependency setup for Windows deployments

MK Product Workbench reads and writes MDB files through its PowerShell ADODB
bridge. The application automatically checks both **32-bit and 64-bit Microsoft
ACE OLEDB 16.0** and launches the bridge in the PowerShell architecture where
the provider initializes successfully.

## Check a target PC

From the folder containing the Workbench package, open PowerShell and run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup_mdb_dependency.ps1
```

The script probes both PowerShell architectures without changing the machine.
Exit code 0 means ACE is ready. A missing provider is reported without
attempting an installation.

## One-time installation if ACE is missing

Install the Microsoft Access Database Engine redistributable that matches the
Office/ACE architecture supported by the target PC. If Office is 64-bit, do
not try to force the 32-bit redistributable; the Microsoft installer can block
that combination. Ask IT to approve the matching installer and deployment
method.

After the one-time installation, rerun the check above. Administrative
permission may be required by the Microsoft installer.

If IT supplies an approved installer and explicitly wants to use the helper's
optional install mode, run PowerShell as Administrator:

```powershell
.\setup_mdb_dependency.ps1 -Install -InstallerPath .\AccessDatabaseEngine.exe
```

The helper verifies ACE in both architectures after installation. The installer
binary is not included in this repository.

## Runtime behaviour

- The application probes 32-bit PowerShell first, then 64-bit PowerShell.
- The MDB bridge runs in the same architecture in which ACE successfully
  initialized; the provider and bridge are never mixed across bitness.
- Existing MDB operations, SQL, transactions, and JSON bridge protocol remain
  unchanged.
- If neither provider can initialize, Workbench displays a dependency message
  asking the user/IT to install a compatible ACE provider.
- No Office installation is removed or modified by the Workbench provider
  preflight.

## Build output

The Phase 7 build script copies `setup_mdb_dependency.ps1` and this document
into `dist` beside `MK_Workbench_Phase7.exe`. If an IT-approved installer is
present at `installers/AccessDatabaseEngine.exe` before building, it is also
copied into `dist` as `AccessDatabaseEngine.exe`. The binary installer is
intentionally not stored in Git.
