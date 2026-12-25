"""Use Qt's headless platform for OAP Studio UI tests."""

import os

# These tests verify widget layout and behavior; they do not require a native
# Windows window. Avoid COM failures from the Windows Qt platform plugin.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
