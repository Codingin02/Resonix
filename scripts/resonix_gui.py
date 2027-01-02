#!/usr/bin/env python3
"""Compatibility entry point forwarding to Resonix v7.1 Studio Desktop UI."""

from __future__ import annotations

import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import resonix_studio  # noqa: E402


def main() -> int:
    return resonix_studio.main()


if __name__ == "__main__":
    raise SystemExit(main())
