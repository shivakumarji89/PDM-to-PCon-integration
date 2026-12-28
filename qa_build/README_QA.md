# CET SIF Validation — QA build

This folder contains the dedicated launcher and Windows packaging script for the
standalone CET SIF Validation application.

## What the standalone app contains

- The existing `CetSifValidationPage` and its current validation behaviour.
- A minimal Qt main window that opens directly into CET SIF Validation.
- No Workbench menu bar, workflow sidebar, module navigation, footer navigation,
  repository/MDB header, or unrelated Workbench screens.

The SIF page and its service implementation are reused; validation logic is not
copied or forked.

## Build on Windows

From the repository root in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\qa_build\build_cet_sif.ps1
```

The executable is written to:

```
dist\CET_SIF_Validation.exe
```

## Runtime configuration and prerequisites

- The target PC needs network access and permission to reach the configured PDM
  SQL Server.
- Install the Microsoft SQL Server ODBC driver required by the project's
  `AppConfig` (default: SQL Server driver).
- If the QA environment needs a non-default PDM server/database or other
  supported machine-specific paths, place a valid `workbench_config.json`
  beside the executable. The application uses the existing `AppConfig.load()`
  rules; do not put credentials or secrets in source control.
- Python is not required on the QA PC after a successful PyInstaller build.
- Build and smoke-test on Windows matching the QA target architecture.

## QA smoke test

1. Launch the executable; confirm it opens directly to CET SIF Validation.
2. Confirm no Workbench sidebar, menus, module buttons, or footer navigation appear.
3. Load a representative SIF file and run validation against the intended PDM
   environment.
4. Exercise Pause, Resume, Cancel, duplicate/unique filters, and each export
   action.
5. Close and reopen the app, then repeat with the QA team's normal configuration.

This initial packaging setup must be smoke-tested on the build machine and on a
clean QA machine before distribution. The repository change does not itself
prove that a Windows executable has been built or tested.
