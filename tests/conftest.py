import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _no_ebay(monkeypatch):
    """Offline tests: the eBay sold-price check (finder/comps.py) finds nothing unless a test says otherwise."""
    from finder import comps
    monkeypatch.setattr(comps, "sold", lambda query: None)
