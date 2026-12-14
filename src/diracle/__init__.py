"""Legacy compatibility package for the old Diracle namespace.

New code should import from :mod:`olly`. This alias keeps existing scripts,
service checks, and local integrations working during the rename.
"""

from __future__ import annotations

import importlib
import sys


_olly = importlib.import_module("olly")
sys.modules[__name__] = _olly
