"""Compatibility import for inspection_bringup.device_description."""
from pathlib import Path
import sys

# Direct source entry points also work without a sourced ROS overlay.
_source_root = Path(__file__).resolve().parents[1]
if (_source_root / "inspection_bringup" / "__init__.py").is_file():
    sys.path.insert(0, str(_source_root))

from inspection_bringup.device_description import *  # noqa: F403
