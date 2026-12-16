import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from chefbot import api, cuisines, prompts
from chefbot.history import Conversation, History
from chefbot.recipe import extract_title

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- prompts

def test_every_cuisine_builds_a_prompt():
    assert "from any cuisine or culture" in prompts.system_prompt(prompts.DEFAULT_AUDIENCE, prompts.NO_CUISINE)
    leaves = cuisines.leaves()
    assert len(leaves) >= 73
    for node in leaves:
        p = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, node["id"])
        assert node["prompt_name"] in p
        assert node["flavors"][0] in p


def test_allergen_rule_names_nine_including_sesame():
    rule = prompts.RESTRICTIONS["Free of major food allergens"]
    assert "FALCPA" in rule and "FALCA " not in rule
    assert "nine" in rule and "sesame" in rule.lower()


def test_restrictions_override_classic_flavors():
    p = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, "Korean", restrictions=["Gluten-free"])
    assert "gluten-free" in p.lower()
    assert "override the classic flavors" in p


def test_dessert_and_main_dish_wording():
    assert "DESSERT" in prompts.system_prompt(prompts.DEFAULT_AUDIENCE, "French", dessert=True)
    assert "not a dessert" in prompts.system_prompt(prompts.DEFAULT_AUDIENCE, "French", dessert=False)


def test_prompt_explains_follow_up_edits():
    assert "write out the complete revised recipe" in prompts.system_prompt(prompts.DEFAULT_AUDIENCE, "Thai")


def test_first_message_includes_must_not():
    m = prompts.first_message("eggs, rice", must_not="peanuts")
    assert '"""eggs, rice"""' in m and "peanuts" in m and '"Recipe Title: "' in m
    assert "VERY IMPORTANT" not in prompts.first_message("eggs")


# ---------------------------------------------------------------- titles

@pytest.mark.parametrize("text,title", [
    ("intro\nRecipe Title: Lemon Chicken\nsteps", "Lemon Chicken"),
    ("**Recipe Title: Lemon Chicken**", "Lemon Chicken"),
    ("## Recipe Title: Lemon Chicken", "Lemon Chicken"),
    ("Recipe Title: Old\n...\nRecipe Title: New One", "New One"),
    ("no title here", None),
])
def test_extract_title(text, title):
    assert extract_title(text) == title


# ---------------------------------------------------------------- history

def test_history_round_trip(tmp_path):
    h = History(tmp_path)
    c = Conversation(title="Soup", messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
    h.save(c)
    h.save_photo(c, 2, b"png-bytes")
    h.save(c)
    loaded = h.load()
    assert len(loaded) == 1 and loaded[0].title == "Soup" and loaded[0].photos == {"2": f"{c.id}-2.png"}
    assert loaded[0].chat_messages() == c.messages
    h.delete(c.id)
    assert h.load() == [] and not list((tmp_path / "photos").iterdir())


# ---------------------------------------------------------------- streaming (fake server)

def _sse(*objs):
    lines = [": OPENROUTER PROCESSING", ""]
    for o in objs:
        lines += [f"data: {o if isinstance(o, str) else json.dumps(o)}", ""]
    return "\n".join(lines).encode()


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _collect(chef, msgs):
    return [c async for c in chef.stream_chat(msgs)]


def test_stream_parses_text_thinking_and_usage():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        body = _sse({"choices": [{"delta": {"reasoning": "hmm"}}]},
                    {"choices": [{"delta": {"content": "Hello "}}]},
                    {"choices": [{"delta": {"content": "chef"}}]},
                    {"choices": [], "usage": {"cost": 0.001}},
                    "[DONE]")
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    chef = api.ChefBotAPI("k", _client(handler))
    chunks = asyncio.run(_collect(chef, [{"role": "user", "content": "hi"}]))
    assert "".join(c.text for c in chunks if c.kind == "text") == "Hello chef"
    assert any(c.kind == "thinking" for c in chunks)
    assert any(c.kind == "usage" and c.usage["cost"] == 0.001 for c in chunks)
    b = seen["body"]
    assert b["model"] == "z-ai/glm-5.3" and b["reasoning"]["effort"] == "high"
    assert b["provider"]["order"] == ["z-ai"] and b["max_tokens"] >= 16000 and b["stream"] is True


def test_stream_error_chunk_raises():
    def handler(request):
        return httpx.Response(200, content=_sse({"error": {"message": "boom"}}))

    with pytest.raises(api.ApiError, match="boom"):
        asyncio.run(_collect(api.ChefBotAPI("k", _client(handler)), []))


def test_bad_key_gives_friendly_message():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "No auth credentials found"}})

    with pytest.raises(api.ApiError, match="API key"):
        asyncio.run(_collect(api.ChefBotAPI("k", _client(handler)), []))


def test_prune_photos_keeps_only_used(tmp_path):
    h = History(tmp_path)
    c = Conversation(messages=[{"role": "system", "content": "s"}])
    h.save_photo(c, 2, b"keep")
    h.save(c)
    (tmp_path / "photos" / "orphan-9.png").write_bytes(b"x")
    assert h.prune_photos() == 1 and [f.name for f in (tmp_path / "photos").iterdir()] == [f"{c.id}-2.png"]


def test_history_keeps_everything(tmp_path):
    """No cap: the oldest recipe (and its photo) is never dropped to make room."""
    h = History(tmp_path)
    first = Conversation(title="First")
    h.save_photo(first, 2, b"png")
    h.save(first)
    for i in range(80):
        h.save(Conversation(title=f"Recipe {i}"))
    titles = [c.title for c in h.load()]
    assert len(titles) == 81 and "First" in titles
    assert (tmp_path / "photos" / f"{first.id}-2.png").exists()


def test_prune_photos_spares_kept_files(tmp_path):
    """Photos an in-flight edit or reply may still need survive a cleanup."""
    h = History(tmp_path)
    (tmp_path / "photos" / "pending-4.png").write_bytes(b"x")
    (tmp_path / "photos" / "orphan-9.png").write_bytes(b"x")
    assert h.prune_photos(keep={"pending-4.png"}) == 1
    assert [f.name for f in (tmp_path / "photos").iterdir()] == ["pending-4.png"]


def test_dessert_only_flavors_stay_out_of_savory_recipes():
    checked = 0
    for node in cuisines.leaves():
        if not node["sweet_only"]:
            continue
        savory = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, node["id"], dessert=False)
        sweet_prompt = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, node["id"], dessert=True)
        for sw in node["sweet_only"]:
            # Some flavors (like cinnamon or cardamom) can also appear in savory flavors/tips/pitfalls,
            # so check the 'and for desserts, ...' clause specifically, plus any sweet-only item not in savory.
            assert f"and for desserts, {', '.join(node['sweet_only'])}" not in savory
            assert f"and for desserts, {', '.join(node['sweet_only'])}" in sweet_prompt
            if sw not in ", ".join(node["flavors"]) and sw not in " ".join(node["tips"] + node["pitfalls"]):
                assert sw not in savory
            assert sw in sweet_prompt
            checked += 1
    assert checked > 0


def test_signature_ingredients_only_if_the_user_has_them():
    checked = 0
    for node in cuisines.leaves():
        if not node["signature_ingredients"]:
            continue
        p = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, node["id"])
        first_sig = node["signature_ingredients"][0]
        assert first_sig[1:] in p
        assert "use them only if they're in the user's ingredients" in p
        assert "Tips" in p
        checked += 1
    assert checked > 0


def test_cuisine_lists_have_no_shortcuts_or_duplicates():
    cajun = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, "us_cajun")
    assert "never a store-bought blend" in cajun
    for node in cuisines.leaves():
        flavors_str = ", ".join(node["flavors"])
        assert prompts.system_prompt(prompts.DEFAULT_AUDIENCE, node["id"]).count(flavors_str) == 1


def test_every_cuisine_has_an_explainer():
    for node in cuisines.leaves():
        assert node["about"].strip() and node["subtitle"].strip()


def test_every_cuisine_has_a_distinct_three_word_taste():
    tastes = []
    for node in cuisines.leaves():
        words = node["taste"].split(", ")
        assert len(words) == 3 and all(w and " " not in w for w in words), node["id"]
        assert node["taste"][0].isupper() and node["taste"][1:] == node["taste"][1:].lower(), node["id"]
        tastes.append(node["taste"])
    assert len(tastes) == len(set(tastes))


def test_louisiana_recipes_never_suggest_file_and_offer_thickeners():
    for nid in ("us_cajun", "us_creole"):
        p = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, nid)
        assert "Never use or suggest filé powder" in p
        assert "xanthan gum weighed in grams" in p
        assert "Never use: filé powder." in p
    for node in cuisines.leaves():
        for fl in node["flavors"]:
            assert "filé" not in fl.lower() and "sassafras" not in fl.lower()


def test_cuisine_validator_catches_dangling_child_and_long_label():
    valid_continent = {
        "id": "americas", "kind": "continent", "label": "The Americas", "subtitle": "s", "about": "a",
        "prompt_name": "", "flavors": [], "sweet_only": [], "signature_ingredients": [],
        "tips": [], "pitfalls": [], "avoid": [], "children": ["cuban"],
    }
    valid_leaf = {
        "id": "cuban", "kind": "cuisine", "label": "Cuban", "subtitle": "s", "about": "a",
        "prompt_name": "Cuban", "flavors": ["garlic"], "sweet_only": [], "signature_ingredients": [],
        "tips": [], "pitfalls": [], "avoid": [], "children": [],
    }
    cuisines.validate([valid_continent, valid_leaf])

    dangling = dict(valid_continent, children=["cuban", "missing_node"])
    with pytest.raises(ValueError, match="dangling child"):
        cuisines.validate([dangling, valid_leaf])

    overlong = dict(valid_leaf, label="A Label Over Twenty Characters")
    with pytest.raises(ValueError, match="exceeds 20 characters"):
        cuisines.validate([valid_continent, overlong])


def test_legacy_ids_map_to_existing_leaves():
    expected_old = {
        "American", "American (Cajun)", "American (Creole)",
        "Chinese (Cantonese - Most common style in US)", "Chinese (Hong Kong)",
        "Chinese (Sichuan)", "Chinese (Shandong)", "Chinese (Jiangsu)",
        "French", "Greek", "North Indian", "South Indian", "Italian",
        "Japanese (Kansai)", "Japanese (Kanto)", "Korean", "Mexican",
        "Peruvian", "Spanish", "Thai", "Turkish", "Vietnamese",
    }
    assert expected_old <= set(cuisines.LEGACY_IDS)
    assert cuisines.LEGACY_IDS["Chinese (Hong Kong)"] == "cantonese"
    assert cuisines.LEGACY_IDS["central_european"] == "german"
    assert cuisines.LEGACY_IDS["Central European"] == "german"
    assert cuisines.get("central_european") is None
    assert cuisines.resolve("Central European")["id"] == "german"
    assert cuisines.resolve("central_european")["id"] == "german"
    leaf_ids = {n["id"] for n in cuisines.leaves()}
    for old_label, new_id in cuisines.LEGACY_IDS.items():
        assert new_id in leaf_ids, f"{old_label!r} mapped to non-leaf {new_id!r}"


def test_new_england_seafood_resolves_to_new_england():
    # Third batch (2026-11-15): New England replaced New England Seafood; saved chats keep resolving.
    assert cuisines.get("us_new_england_seafood") is None
    assert cuisines.resolve("us_new_england_seafood")["id"] == "us_new_england"
    assert cuisines.resolve("New England Seafood")["id"] == "us_new_england"
    assert cuisines.chip_label("us_new_england_seafood") == "New England"


def test_third_batch_nodes_in_tree_order():
    us = [n["id"] for n in cuisines.children("united_states")]
    assert us[-2:] == ["us_new_england", "us_italian_american"]
    italy = [n["id"] for n in cuisines.children("italy")]
    assert italy == ["italy_any", "northern_italy", "roman_central_italy", "southern_sicilian_italy"]
    italy_any = cuisines.get("italy_any")
    assert not any("balsamic" in f for f in italy_any["flavors"])
    assert "Italian-American" in italy_any["about"]
    assert "meatballs" not in italy_any["about"]


def test_no_raw_research_jargon_in_cuisines():
    for node in cuisines.leaves():
        raw = json.dumps(node, ensure_ascii=False)
        for bad in ("salt_g", "sodium_mg", "LOW CONFIDENCE"):
            assert bad not in raw, (node["id"], bad)


def test_build_cuisine_data_reproduces_committed_json():
    spec = importlib.util.spec_from_file_location("build_cuisine_data", ROOT / "tools" / "build_cuisine_data.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    built = builder.build_all()
    for cont_id in cuisines.CONTINENT_FILES:
        committed = json.loads((ROOT / "src" / "chefbot" / "cuisines" / f"{cont_id}.json").read_text(encoding="utf-8"))
        assert built[cont_id] == committed



def test_no_item_is_both_a_flavor_and_a_conditional_signature_ingredient():
    for node in cuisines.leaves():
        def base(x):
            b = x.split(" (")[0].strip().lower()
            return b[:-3] + "f" if b.endswith("ves") else b.rstrip("s")
        flavors = {base(f) for f in node["flavors"]}
        for s in node["signature_ingredients"]:
            assert base(s) not in flavors, (node["id"], s)
    thai = cuisines.get("thai")
    assert any(s.startswith("galangal: ") for s in thai["substitutes"])
    assert "light brown sugar" not in prompts.system_prompt(prompts.DEFAULT_AUDIENCE, "thai")


def test_pantry_defaults_data():
    import re
    brands = (
        "kikkoman", "lee kum kee", "heinz", "tabasco", "sriracha", "huy fong",
        "maggi", "knorr", "goya", "old bay", "tony chachere", "zatarain",
    )
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    for node in cuisines.leaves():
        pantry = node.get("pantry")
        assert isinstance(pantry, list), node["id"]
        assert 6 <= len(pantry) <= 10, (node["id"], len(pantry))
        avoid = [a.lower() for a in node.get("avoid", [])]
        for item in pantry:
            assert isinstance(item, str) and 2 <= len(item) <= 80, (node["id"], item)
            assert not emoji_re.search(item), (node["id"], item)
            low = item.lower()
            for brand in brands:
                assert brand not in low, (node["id"], item, brand)
            for forbidden in avoid:
                assert forbidden not in low, (node["id"], item, forbidden)


def test_pantry_defaults_prompt():
    no_cuisine_off = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, prompts.NO_CUISINE, pantry=False)
    no_cuisine_on = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, prompts.NO_CUISINE, pantry=True)
    assert no_cuisine_on == no_cuisine_off
    assert "from your pantry" not in no_cuisine_off
    assert "turned on pantry defaults" not in no_cuisine_off

    for node in cuisines.leaves():
        cid = node["id"]
        off = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, cid, pantry=False)
        assert off == prompts.system_prompt(prompts.DEFAULT_AUDIENCE, cid)
        assert "from your pantry" not in off
        assert "turned on pantry defaults" not in off

        on = prompts.system_prompt(prompts.DEFAULT_AUDIENCE, cid, pantry=True)
        assert on != off
        assert "turned on pantry defaults" in on
        assert "(from your pantry)" in on
        assert "Dietary requirements and anything the user must not have override everything, including these pantry items." in on
        for item in node["pantry"]:
            assert item in on, (cid, item)


def test_batch4_cuisines_and_oceania():
    cont_ids = [c["id"] for c in cuisines.continents()]
    assert cont_ids == ["americas", "asia", "europe", "near_east", "africa", "oceania"]

    expected_parent = {
        "australian": "oceania",
        "new_zealander": "oceania",
        "central_west_india": "india",
        "venezuelan": "americas",
        "chilean": "americas",
        "guianas": "americas",
        "yemeni": "near_east",
        "iraqi": "near_east",
        "south_african": "africa",
        "east_african": "africa",
        "ghanaian": "africa",
        "central_african": "africa",
        "us_native_american": "us_native",
        "us_pacific_northwest": "united_states",
        "us_great_lakes": "united_states",
        "us_appalachian": "united_states",
    }
    for cid, parent_id in expected_parent.items():
        node = cuisines.get(cid)
        assert node is not None, cid
        assert len(node["label"]) <= 20
        assert 6 <= len(node["pantry"]) <= 10
        assert cid in cuisines.get(parent_id)["children"]

    assert "Rajasthan" not in cuisines.get("north_india")["about"]
    native = cuisines.get("us_native_american")
    assert "frybread" in native["avoid"]
    assert "Three Sisters" in native["about"]


def test_native_american_regions_nest_under_their_own_branch():
    # Native American is its own branch (a separate map layer); the old id is its "Any" choice so saved
    # chats and favorites that point at it still resolve.
    branch = cuisines.get("us_native")
    assert branch["kind"] == "country"
    assert "us_native" in cuisines.get("united_states")["children"]
    assert "us_native_american" not in cuisines.get("united_states")["children"]
    regions = [
        "us_native_northeast", "us_native_southeast", "us_native_plains",
        "us_native_southwest", "us_native_great_basin", "us_native_pacific", "us_native_alaska",
    ]
    assert branch["children"] == ["us_native_american", *regions]
    assert cuisines.resolve("us_native_american")["kind"] == "any"
    assert cuisines.chip_label("us_native_american") == "Native American"
    assert cuisines.path("us_native_plains") == ["The Americas", "United States", "Native American", "Native Plains"]
    prompt_names = set()
    for rid in regions:
        node = cuisines.resolve(rid)
        assert node and node["kind"] == "cuisine"
        assert 6 <= len(node["pantry"]) <= 10
        assert node["flavors"] and node["signature_ingredients"] and node["pitfalls"]
        assert "frybread" in node["avoid"]
        assert "frybread" not in " ".join(node["flavors"] + node["signature_ingredients"]).lower()
        prompt_names.add(node["prompt_name"])
        assert cuisines.chip_label(rid) == node["label"]
    assert len(prompt_names) == len(regions)
    assert "botulism" in " ".join(cuisines.get("us_native_alaska")["pitfalls"])
    assert "filé" in cuisines.get("us_native_southeast")["avoid"]
    # Fact-checked against the nations' own sites (docs/research/results/raw/native_review/)
    assert "Mashantucket and Eastern Pequot, Mohegan" in cuisines.get("us_native_northeast")["about"]
    assert "Eskimo ice cream" not in cuisines.get("us_native_alaska")["about"]
    assert "acorn soup" in cuisines.get("us_native_pacific")["about"]
    # The Great Basin is its own region (Bryan's ask), so the Southwest card no longer claims Nevada
    assert "Shoshone" in cuisines.get("us_native_great_basin")["about"]
    assert "Nevada" not in cuisines.get("us_native_southwest")["about"]


