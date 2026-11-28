"""Windowless launcher used by "Start with Windows" and safe to double-click."""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

from voiceflow.__main__ import main  # noqa: E402

sys.exit(main())
