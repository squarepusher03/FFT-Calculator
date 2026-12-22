"""Loaded at the start of every Python process the suite runs (conftest puts this folder first on PYTHONPATH):
installs the guard (no writes in the fenced install, no network but loopback) before any app code runs."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import guard  # noqa: E402

guard.install()
