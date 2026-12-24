#!/usr/bin/env python3
"""adbkit: reusable ADB session, verified transfer and install toolkit.

Usage: python adbkit.py --help
"""

from __future__ import annotations

import os
import sys

# Allow running from any working directory without installing the package.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from adbkit_lib.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
