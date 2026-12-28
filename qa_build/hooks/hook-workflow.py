"""Override an unrelated contrib hook named workflow.

The application uses the repository's own workflow modules and does not depend
on a separately installed distribution named 'workflow'. The contrib hook
tries to copy metadata for that unrelated distribution and aborts PyInstaller.
"""
hiddenimports = []
datas = []
