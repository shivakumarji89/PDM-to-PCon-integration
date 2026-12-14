# Protected Windows Build

This build path compiles the Workbench with Nuitka. It is separate from the existing
PyInstaller Phase 4 workflow and does not change application runtime behaviour.

## Build machine

- Windows 10/11 x64
- Python 3.12.x x64
- Microsoft Visual Studio 2022 C++ Build Tools (Desktop development with C++)
- Microsoft ODBC Driver for SQL Server (required at runtime for live PDM access)

Install dependencies from the repository root:

~~~powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-protected-build.txt
~~~

## Build standalone

~~~powershell
./build_protected.ps1 -Mode standalone
~~~

Output: build/nuitka/standalone/MK_Product_Workbench.exe plus its companion
.dist directory. Keep the directory together when testing and distributing.

## Build onefile

~~~powershell
./build_protected.ps1 -Mode onefile
~~~

Output: build/nuitka/onefile/MK_Product_Workbench.exe. Onefile extracts its
packaged runtime files to a temporary directory when launched; it is not a
self-contained native monolith.

## GitHub Actions

Run **Protected Windows Build** manually from the
feature/protected-release-build branch and select standalone first. Run
onefile only after standalone passes on a clean Windows test machine.

## Runtime requirements and limitations

- The Microsoft ODBC Driver for SQL Server is a machine-level dependency and is
  not bundled by Nuitka. Live PDM access also requires network access and valid
  Windows authentication.
- Offline workflows must be tested using a real, completed local PDM snapshot.
- The existing snapshot and project storage formats are not changed by this build.
- Native compilation raises the cost of casual source inspection; it does not
  prevent a determined analyst from reverse engineering a distributed binary.
- Do not place passwords, signing private keys, API secrets, or other credentials
  in the executable or repository.
- The original Python source remains the authoritative development source.

## Release verification checklist

- [ ] Standalone build completes on Windows x64.
- [ ] Application launches and displays its main window.
- [ ] PDM connection verification succeeds on an authorized network.
- [ ] A PDM snapshot can be created and saved.
- [ ] The saved snapshot can be reopened with network disconnected.
- [ ] Project open/save and background project-reader process work.
- [ ] MDB/OBX workflows and resource files load correctly.
- [ ] The packaged `qwindows.dll` platform plugin is present and the application launches without Qt plugin errors.
- [ ] No ODBC driver or missing-module errors occur.
- [ ] Onefile build passes the same checks before distribution.
