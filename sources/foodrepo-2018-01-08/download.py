#!/usr/bin/env python3
"""Run this source’s download command."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_source import main

if __name__ == "__main__":
    raise SystemExit(main(__file__, sys.argv[1:]))
