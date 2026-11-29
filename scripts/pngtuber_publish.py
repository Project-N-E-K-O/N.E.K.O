"""Compatibility entry point; shared implementation ships in services."""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import pngtuber_publish as _implementation

sys.modules[__name__] = _implementation
