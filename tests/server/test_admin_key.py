"""The admin key (CHEFBOT_ADMIN_KEY) skips the website's daily limits for its holder only."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from server.limits import LIMITS, AdminKey, LimitReached, UsageLimits
from test_review import ReviewerFixture, run_recipe
from test_web_api import HISTORY, OTHER_VISITOR, VISITOR, openrouter, png, sse, stream_url  # noqa: F401 (fixtures)

KEY = "test-admin-key-long-enough-0123456789"
ADMIN = {**VISITOR, "X-ChefBot-Admin": KEY}


def create_recipe(client, headers=None, **body):
    return client.post("/api/jobs", json={"ingredients": "carrots", **body}, headers=headers)


@pytest.fixture
def tight_limits(monkeypatch):
    # One of everything, so the second call of each kind would normally be refused.
    for name in ("new_recipes", "replies", "ingredient_photos", "pictures", "follow_ups", "global_calls"):
        monkeypatch.setitem(LIMITS, name, 1)


@pytest.fixture
def admin_client(openrouter, monkeypatch, tight_limits):
    monkeypatch.setenv("CHEFBOT_ADMIN_KEY", KEY)
    model, _ = openrouter
    with TestClient(create_app(model, review=False), headers=VISITOR) as browser:
        yield browser


def test_admin_key_skips_every_daily_limit(admin_client, openrouter, png):
    for _ in range(3):
        url = stream_url(create_recipe(admin_client, headers=ADMIN))
        assert sse(admin_client.get(url).text)[-1][0] == "result"
        # Follow-ups straight after each other: no cooldown, no reply count.
        follow_up = create_recipe(admin_client, ingredients="spicier", history=HISTORY, headers=ADMIN)
        assert sse(admin_client.get(stream_url(follow_up)).text)[-1][0] == "result"
        assert admin_client.post("/api/photo/ingredients", content=png, headers=ADMIN).status_code == 200
        assert admin_client.post(url.removesuffix("/events") + "/picture", headers=ADMIN).status_code == 200
        assert admin_client.post("/api/picture", json={"title": "Carrots"}, headers=ADMIN).status_code == 200
    usage = admin_client.app.state.limits.usage
    assert usage.admin_calls == 15
    # Admin calls leave the public daily total and the visitor's own counts alone.
    assert usage.calls == 0 and usage.visitors == {}
    assert len(openrouter[1]) == 15


def test_admin_key_lifts_the_follow_up_count_but_not_the_length_limits(admin_client):
    long_thread = HISTORY * (LIMITS["follow_ups"] + 3)
    assert create_recipe(admin_client, history=long_thread).status_code == 429
    assert create_recipe(admin_client, history=long_thread, headers=ADMIN).status_code == 202
    too_long = [HISTORY[0], {"role": "assistant", "content": "x" * 30_000}] * 4
    assert create_recipe(admin_client, history=too_long, headers=ADMIN).status_code == 422


def test_everyone_else_keeps_the_limits(admin_client, png):
    create_recipe(admin_client, headers=ADMIN)
    assert admin_client.post("/api/photo/ingredients", content=png).status_code == 200
    assert "resting for the day" in admin_client.post("/api/photo/ingredients", content=png, headers=OTHER_VISITOR).text
    assert admin_client.post("/api/photo/ingredients", content=png, headers=ADMIN).status_code == 200


def test_a_wrong_key_is_refused_not_ignored(admin_client, png, openrouter):
    wrong = {**VISITOR, "X-ChefBot-Admin": KEY + "x"}
    for response in (
        create_recipe(admin_client, headers=wrong),
        admin_client.post("/api/photo/ingredients", content=png, headers=wrong),
        admin_client.post("/api/picture", json={"title": "Carrots"}, headers=wrong),
        admin_client.post("/api/admin", headers=wrong),
    ):
        assert response.status_code == 403
        assert "admin key" in response.json()["detail"]
    assert not openrouter[1]


def test_settings_check(admin_client):
    assert admin_client.post("/api/admin", headers={"X-ChefBot-Admin": KEY}).json() == {"admin": True}
    assert admin_client.post("/api/admin").status_code == 403
    preflight = admin_client.options("/api/admin", headers={
        "Origin": "https://bpmdata.github.io", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-visitor-id,x-chefbot-admin",
    })
    assert preflight.status_code == 200


@pytest.mark.parametrize("configured", ["", "too-short-key"])
def test_no_bypass_without_a_strong_configured_key(openrouter, monkeypatch, tight_limits, configured, png):
    monkeypatch.setenv("CHEFBOT_ADMIN_KEY", configured)
    model, _ = openrouter
    with TestClient(create_app(model, review=False), headers=VISITOR) as client:
        for guess in ("", configured, KEY):
            headers = {**VISITOR, "X-ChefBot-Admin": guess} if guess else VISITOR
            assert client.post("/api/admin", headers=headers).status_code == 403
        assert client.post("/api/photo/ingredients", content=png).status_code == 200
        assert client.post("/api/photo/ingredients", content=png).status_code == 429


def test_recipe_check_calls_skip_the_limits_for_admin(monkeypatch):
    monkeypatch.setenv("CHEFBOT_ADMIN_KEY", KEY)
    monkeypatch.setitem(LIMITS, "global_calls", 1)
    model = ReviewerFixture()
    with TestClient(create_app(model), headers=ADMIN) as client:
        events = run_recipe(client)
        assert events[-1][0] == "result"
        assert client.app.state.limits.usage.calls == 0
        assert client.app.state.limits.usage.admin_calls == len(model.calls) == 3


def test_admin_key_compare():
    key = AdminKey("  " + KEY + "\n")
    assert key.configured and key.matches(KEY)
    assert not key.matches("") and not key.matches(KEY[:-1]) and not key.matches(KEY + " ")
    assert not AdminKey("").configured and not AdminKey("").matches("")
    assert not AdminKey("short").configured


def test_usage_tracker_counts_admin_calls_separately(monkeypatch):
    monkeypatch.setitem(LIMITS, "global_calls", 1)

    async def run():
        tracker = UsageLimits(clock=lambda: 1_800_000_000)
        await tracker.charge("someone", "picture", admin=True)
        await tracker.charge("someone", "picture")
        with pytest.raises(LimitReached):
            await tracker.charge("someone-else", "picture")
        await tracker.charge("someone", "picture", admin=True)
        with pytest.raises(ValueError):
            await tracker.charge("someone", "anything", admin=True)
        assert (tracker.usage.calls, tracker.usage.admin_calls) == (1, 2)

    asyncio.run(run())
