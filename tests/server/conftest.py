"""The daily limits are switched off in production for now (LIMITS["enforce_daily"]).
The existing limit tests still run with them on, so turning them back on stays a one-line change."""
import pytest

from server.limits import LIMITS


@pytest.fixture(autouse=True)
def daily_limits_on(monkeypatch):
    monkeypatch.setitem(LIMITS, "enforce_daily", True)
