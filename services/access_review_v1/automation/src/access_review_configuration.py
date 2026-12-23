"""Shared CLI adapter; a generated config file is not an SQL fallback."""

from pathlib import Path
import sys


def load_configuration(path):
    root = Path(__file__).resolve().parents[4]
    if str(root) not in sys.path:
        sys.path.insert(0,str(root))
    from services.access_review_configuration_storage import read_file
    return read_file(path)
