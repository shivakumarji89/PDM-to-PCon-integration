# MDB dependency setup for Windows deployments

MK Product Workbench reads and writes MDB files through the existing 32-bit
Windows PowerShell bridge. The target machine therefore needs a working
**32-bit Microsoft ACE OLEDB 16.0** provider. Bundling the Python application
does not bundle this machine-level COM database provider.

## Check a target PC

From the folder containing the Workbench package, open PowerShell and run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup_mdb_dependency.ps1
```

The script probes the provider using the same 32-bit PowerShell host used by
the application. Exit code 0 means the provider is ready. A missing provider
is reported without changing the machine.

## Install with an IT-approved redistributable

The Microsoft Access Database Engine installer is not checked into this
repository. Obtain the **32-bit** Access Database Engine 2016 redistributable
from Microsoft or the organization's approved software repository, and place
it beside the setup script as `AccessDatabaseEngine.exe` (or pass its path).

Run PowerShell as Administrator:

```powershell
.\setup_mdb_dependency.ps1 -Install -InstallerPath .\AccessDatabaseEngine.exe
```

The installer is launched quietly. The script then repeats the provider
initialization test and reports whether a restart is required.

## Office compatibility

Do not force-install 32-bit ACE on a machine where 64-bit Microsoft Office is
detected. The setup script stops in that case because Office/ACE bitness
conflicts require an IT-approved configuration. It also stops when Office
architecture is detected but cannot be identified safely. IT should resolve
the Office/ACE architecture before retrying.

## Build output

The Phase 4 build script copies `setup_mdb_dependency.ps1` and this document
into `dist` beside `MK_Workbench_Phase4.exe`. If an approved installer is
present at `installers/AccessDatabaseEngine.exe` before building, it is also
copied into `dist` as `AccessDatabaseEngine.exe`. The binary installer is
intentionally not stored in Git.

## Important

- This setup is for the existing 32-bit ACE bridge; it does not change MDB
  reader/writer behavior.
- The setup script never downloads or installs software unless explicitly
  invoked with `-Install`.
- The package's application startup provider check remains authoritative.
- If ACE is already installed but cannot initialize, contact IT rather than
  repeatedly reinstalling it.
