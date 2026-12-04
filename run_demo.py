#!/usr/bin/env python3
"""Convenience entry point for the built-in simulated scenario.

Usage:
    python run_demo.py
    python run_demo.py --no-recovery
"""
import sys

from srv6_mobility.cli import main


if __name__ == "__main__":
    raise SystemExit(main(["demo"] + sys.argv[1:]))
