#!/usr/bin/env python3
"""Compatibility entry point for the configuration loader."""
from pathlib import Path
import sys

# Direct source entry points also work without a sourced ROS overlay.
_source_root = Path(__file__).resolve().parents[1]
if (_source_root / "inspection_bringup" / "__init__.py").is_file():
    sys.path.insert(0, str(_source_root))

from inspection_bringup.config_loader import *  # noqa: F403
from inspection_bringup.config_loader import main


if __name__ == "__main__":
    main()
