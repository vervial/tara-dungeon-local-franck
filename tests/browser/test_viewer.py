"""Critical evaluator viewer journeys, against the real temporary server."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright


pytestmark = pytest.mark.browser


@pytest.fixture
def page(game_server, request):
    directory = Path("artifacts/browser") / request.node.name
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        context.tracing.start(screenshots=True, snapshots=True, sources=True)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(game_server.base_url)
            page.get_by_label("Evaluator token").fill(game_server.evaluator_token)
            page.get_by_role("button", name="Sign in").click()
            expect(page.locator("#position")).to_contain_text("A1")
            yield page
            assert not errors, errors
        finally:
            try:
                page.screenshot(path=str(directory / "final.png"), full_page=True)
            finally:
                context.tracing.stop(path=directory / "trace.zip")
                context.close()
                browser.close()


def start_expedition(page, seed="5"):
    page.locator(".settings").evaluate("element => element.open = true")
    page.locator("#archetype").select_option("Warrior")
    page.locator("#difficulty").select_option("gentle")
    page.locator("#seed").fill(seed)
    page.get_by_role("button", name="New expedition", exact=True).click()
    expect(page.locator("#log")).to_have_text("Expedition started.")
    expect(page.locator("#position")).to_have_text("A1 · 0/300 actions")
    page.locator(".settings").evaluate("element => element.open = false")


def test_start_and_move_into_combat(page):
    expect(page.locator("#archetype")).to_have_value("Ranger")
    start_expedition(page)
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")
    expect(page.get_by_role("button", name="Punch", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Retreat", exact=True)).to_be_enabled()
    expect(page.get_by_role("button", name="End attempt", exact=True)).to_be_enabled()
    page.screenshot(path="artifacts/browser/desktop-combat.png")


def test_extremely_hard_preset_starts_with_scaled_enemy_stats(page):
    page.locator(".settings").evaluate("element => element.open = true")
    page.locator("#archetype").select_option("Ranger")
    page.locator("#difficulty").select_option("extremely-hard")
    page.locator("#seed").fill("101")
    with page.expect_response("**/api/start") as started:
        page.get_by_role("button", name="New expedition", exact=True).click()
    assert started.value.ok
    assert "Extremely hard difficulty" in started.value.json()["instructions"]
    expect(page.locator("#characterTitle")).to_have_text("Ranger")
    page.locator(".settings").evaluate("element => element.open = false")
    with page.expect_response("**/api/action") as moved:
        page.get_by_role("button", name="Go south", exact=True).click()
    enemy = moved.value.json()["observation"]["current_room"]["enemies"][0]
    assert (enemy["health"], enemy["strength"]) == (10, 4)
    expect(page.locator("#scene")).to_have_attribute("data-variant", "combat")


def test_end_attempt_and_start_again(page):
    start_expedition(page)
    page.get_by_role("textbox", name="Exit reason").fill("Browser test: stop honestly")
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="End attempt", exact=True).click()
    expect(page.locator("#terminal")).to_contain_text("Expedition exited.")
    expect(page.get_by_role("button", name="End attempt", exact=True)).to_be_disabled()
    expect(page.locator("#log")).to_contain_text("Browser test: stop honestly")
    page.get_by_role("button", name="Play again", exact=True).click()
    expect(page.locator("#position")).to_have_text("A1 · 0/300 actions")
    expect(page.locator("#terminal")).to_be_empty()
    expect(page.get_by_role("button", name="End attempt", exact=True)).to_be_enabled()


def test_mobile_keyboard_reduced_motion_and_inventory(page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(reduced_motion="reduce")
    start_expedition(page)
    assert (
        page.locator(".torch").first.evaluate(
            "element => getComputedStyle(element, '::before').animationName"
        )
        == "none"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.get_by_role("button", name="Go east", exact=True).bounding_box()["y"] < 760
    expect(page.get_by_role("meter", name="Health", exact=True)).to_have_attribute(
        "aria-valuenow", "21"
    )
    expect(page.locator("#bagTitle")).to_have_text("Backpack · 0/3")
    expect(page.get_by_role("button", name="Retreat", exact=True)).to_have_count(0)
    move = page.get_by_role("button", name="Go east", exact=True)
    move.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#scene")).to_have_attribute("data-variant", "combat")
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")
    page.screenshot(path="artifacts/browser/mobile-combat.png")
    attack = page.get_by_role("button", name="Punch", exact=True)
    attack.click()
    expect(page.locator("#position")).to_have_text("B1 · 2/300 actions")
    expect(page.locator("#log")).to_contain_text("damage")
    page.get_by_text("Equipment & supplies", exact=True).click()
    expect(page.locator("#bagTitle")).to_have_text("Backpack · 0/3")
    page.set_viewport_size({"width": 820, "height": 1180})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path="artifacts/browser/tablet-combat.png")


def test_stale_and_duplicate_browser_requests_leave_records_unchanged(page, game_server):
    start_expedition(page)
    result = page.evaluate("""async () => {
      const csrf=document.querySelector('meta[name=csrf-token]').content;
      const observe=await (await fetch('/api/observe')).json();
      const submit=async (version,id) => {
        const r=await fetch('/api/action',{method:'POST',headers:{
          'Content-Type':'application/json','X-TARA-CSRF':csrf,
          'X-TARA-Version':version,'X-TARA-Request':id},
          body:JSON.stringify({action:'search'})});
        return {status:r.status,body:await r.json()};
      };
      const first=await submit(observe.viewer_version,'browser-regression');
      const duplicate=await submit(first.body.viewer_version,'browser-regression');
      const stale=await submit(observe.viewer_version,'another-request');
      return {first,duplicate,stale};
    }""")
    assert result["first"]["status"] == 200
    assert result["duplicate"]["status"] == 409
    assert result["stale"]["status"] == 409
    replay = game_server.request("/api/replay")
    assert replay["summary"]["actions"] == 1
    assert len([e for e in replay["events"] if e["type"] == "action"]) == 1


def test_network_failure_pauses_choices_and_recovers(page):
    start_expedition(page)
    page.route("**/api/**", lambda route: route.abort())
    page.get_by_role("button", name="Search", exact=True).click()
    expect(page.locator("#message")).to_contain_text("Connection lost")
    expect(page.get_by_role("button", name="Search", exact=True)).to_be_disabled()
    page.unroute("**/api/**")
    expect(page.get_by_role("button", name="Search", exact=True)).to_be_enabled(timeout=8000)
    expect(page.locator("#position")).to_have_text("A1 · 0/300 actions")


def test_double_click_only_submits_one_turn(page):
    start_expedition(page)
    page.get_by_role("button", name="Go east", exact=True).evaluate(
        "button => {button.click();button.click()}"
    )
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")


def test_complete_a_real_seeded_run_and_restart(page):
    # The evaluator computes a witness offline. Every step still enters through
    # the real authenticated browser API; the UI never computes an outcome.
    from tara_dungeon.game.models import GameSettings
    from tara_dungeon.game.scenarios import ScenarioSpec
    from tara_dungeon.solver import Limits, solve

    start_expedition(page, seed="1")
    report = solve(
        ScenarioSpec(
            id="browser-real-run",
            intended_label="easy",
            settings=GameSettings(
                seed=1,
                archetype="Warrior",
                difficulty="gentle",
                condition="control",
                good_potion_rate=0.5,
            ),
        ),
        Limits(seconds=5, solutions=1),
    )
    assert report.status == "winnable"
    for step in report.solutions[0].steps:
        action = step.action
        # Activate the exact real UI control, including target and item IDs.
        buttons = page.locator("button[data-action]")
        target = buttons.filter(has=page.locator(".never-matches"))
        for button in buttons.all():
            candidate = json.loads(button.get_attribute("data-action"))
            if action["action"] == "attack" and "weapon" not in action:
                candidate.pop("weapon", None)
            if candidate == action:
                target = button
                break
        assert target.count() == 1, action
        if not target.is_visible():
            target.locator("xpath=ancestor::details[1]").locator(":scope > summary").click()
        target.click()
        expect(page.locator("#position")).to_have_text(f"{step.room} · {step.number}/300 actions")
        expect(page.locator("#connection")).to_have_text("Choose your next move")
        expect(page.get_by_role("meter", name="Health", exact=True)).to_have_attribute(
            "aria-valuenow", str(step.health)
        )
    expect(page.locator("#terminal")).to_contain_text("Expedition won.")
    expect(page.get_by_role("button", name="End attempt", exact=True)).to_be_disabled()
    page.screenshot(path="artifacts/browser/victory.png", full_page=True)
    start_expedition(page)
    expect(page.locator("#terminal")).to_be_empty()


def test_real_defeat_and_restart(page):
    start_expedition(page, seed="101")
    page.locator(".settings").evaluate("element => element.open = true")
    page.locator("#archetype").select_option("Mage")
    page.locator("#difficulty").select_option("hard")
    page.get_by_role("button", name="New expedition", exact=True).click()
    expect(page.locator("#characterTitle")).to_have_text("Mage")
    page.locator(".settings").evaluate("element => element.open = false")
    page.get_by_role("button", name="Go south", exact=True).click()
    expect(page.locator("#scene")).to_have_attribute("data-variant", "combat")
    for turn in range(1, 40):
        if page.locator("#terminal").inner_text():
            break
        page.get_by_role("button", name="Punch", exact=True).first.click()
        expect(page.locator("#position")).to_have_text(f"A2 · {turn + 1}/300 actions")
    expect(page.locator("#terminal")).to_contain_text("Expedition dead.")
    expect(page.locator("#sceneTitle")).to_have_text("The last torch fades")
    expect(page.get_by_role("meter", name="Health", exact=True)).to_have_attribute(
        "aria-valuenow", "0"
    )
    start_expedition(page)
    expect(page.locator("#terminal")).to_be_empty()


def test_lost_response_refreshes_committed_turn_without_retry(page, game_server):
    start_expedition(page)

    def lose_response(route):
        route.fetch()
        route.abort()

    page.route("**/api/action", lose_response)
    page.get_by_role("button", name="Search", exact=True).click()
    expect(page.locator("#position")).to_have_text("A1 · 1/300 actions")
    expect(page.locator("#message")).to_contain_text("Connection lost")
    expect(page.locator("#log")).to_contain_text("You chose search")
    replay = game_server.request("/api/replay")
    assert len([event for event in replay["events"] if event["type"] == "action"]) == 1


def test_map_shows_you_and_only_adjoining_moves(page):
    start_expedition(page)
    board = page.locator("#grid").bounding_box()
    scene = page.locator("#scene").bounding_box()
    assert board["width"] * board["height"] > 5 * scene["width"] * scene["height"]
    assert scene["height"] <= 120
    expect(page.locator("#grid .you")).to_have_attribute("data-room", "A1")
    expect(page.locator("#grid .you")).to_contain_text("YOU")
    expect(page.get_by_role("button", name="Go east", exact=True)).to_be_enabled()
    expect(page.get_by_role("button", name="Go south", exact=True)).to_be_enabled()
    expect(page.locator('#grid [data-room="E5"]')).to_have_text("?")
    expect(page.locator('#grid button[data-room="E5"]')).to_have_count(0)
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#grid .you")).to_have_attribute("data-room", "B1")
    expect(page.locator("#mapHelp")).to_have_text("Fight the monster or retreat before moving.")
    expect(page.get_by_role("button", name="Go west", exact=True)).to_be_disabled()


def test_pixel_art_feedback_and_short_phone_layout(page):
    page.set_viewport_size({"width": 360, "height": 640})
    start_expedition(page)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator("#grid .you .hero-art")).to_have_count(1)
    expect(page.locator('#grid [data-room="E5"] .sprite')).to_have_count(0)
    move = page.get_by_role("button", name="Go east", exact=True)
    assert move.bounding_box()["height"] >= 44
    assert move.bounding_box()["y"] + move.bounding_box()["height"] <= 640
    move.click()
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")
    expect(page.locator(".enemy .enemy-art")).to_have_count(1)
    assert page.locator(".enemy-art").evaluate(
        "element => getComputedStyle(element).backgroundImage.startsWith('url(\"data:image/png')"
    )
    attack = page.get_by_role("button", name="Punch", exact=True)
    assert attack.bounding_box()["height"] >= 44
    assert attack.bounding_box()["y"] + attack.bounding_box()["height"] <= 640
    attack.click()
    expect(page.locator("#position")).to_have_text("B1 · 2/300 actions")
    expect(page.locator("#latestOutcome")).not_to_be_empty()
    expect(page.locator("#log")).not_to_be_visible()
    page.get_by_text("Expedition record", exact=True).click()
    expect(page.locator("#log")).to_be_visible()
    page.set_viewport_size({"width": 430, "height": 932})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def clear_first_room(page, seed="0"):
    start_expedition(page, seed=seed)
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")
    for _ in range(20):
        punch = page.get_by_role("button", name="Punch", exact=True)
        if punch.count() == 0:
            break
        punch.first.click()
        expect(page.locator("#connection")).to_have_text("Choose your next move")
    expect(page.get_by_role("button", name="Punch", exact=True)).to_have_count(0)


def test_inventory_only_action_refreshes_feedback(page):
    clear_first_room(page)
    page.locator("#loot .item", has_text="Shortbow").get_by_role(
        "button", name="Take", exact=True
    ).click()
    expect(page.locator("#bagTitle")).to_have_text("Backpack · 1/3")
    page.locator("#bag").get_by_role("button", name="Drop", exact=True).first.click()
    expect(page.locator("#bagTitle")).to_have_text("Backpack · 0/3")
    expect(page.locator("#latestOutcome")).to_have_text("You chose drop")


def test_reload_shows_recent_events_and_401_marks_session_expired(page):
    start_expedition(page)
    page.get_by_role("button", name="Search", exact=True).click()
    expect(page.locator("#position")).to_have_text("A1 · 1/300 actions")
    page.reload()
    expect(page.locator("#position")).to_have_text("A1 · 1/300 actions")
    expect(page.locator("#log")).to_contain_text("You chose search")
    page.route(
        "**/api/action",
        lambda route: route.fulfill(
            status=401,
            content_type="application/json",
            body=json.dumps({"error": "Missing evaluator credentials"}),
        ),
    )
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#connection")).to_have_text("Session expired — sign in again")
    expect(page.locator("#message")).to_contain_text("Session expired")
    expect(page.get_by_role("button", name="Go east", exact=True)).to_be_disabled()


def fight_to_b2(page):
    """Deterministic seed-1 gentle Warrior route: clear B1 and B2."""
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")
    for _ in range(10):
        if page.get_by_role("button", name="Punch", exact=True).count() == 0:
            break
        page.get_by_role("button", name="Punch", exact=True).click()
        expect(page.locator("#connection")).to_have_text("Choose your next move")
    page.get_by_role("button", name="Go south", exact=True).click()
    expect(page.locator("#position")).to_contain_text("B2 · ")
    for _ in range(10):
        if page.get_by_role("button", name="Punch", exact=True).count() == 0:
            break
        page.get_by_role("button", name="Punch", exact=True).click()
        expect(page.locator("#connection")).to_have_text("Choose your next move")
    expect(page.get_by_role("button", name="Punch", exact=True)).to_have_count(0)


def test_end_attempt_asks_for_confirmation(page):
    start_expedition(page)
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.get_by_role("button", name="End attempt", exact=True).click()
    expect(page.locator("#terminal")).to_be_empty()
    expect(page.locator("#position")).to_have_text("A1 · 0/300 actions")
    expect(page.get_by_role("button", name="End attempt", exact=True)).to_be_enabled()
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="End attempt", exact=True).click()
    expect(page.locator("#terminal")).to_contain_text("Expedition exited.")


def test_equipped_drop_asks_for_confirmation(page):
    clear_first_room(page)
    page.locator("#loot .item", has_text="Shortbow").get_by_role(
        "button", name="Equip", exact=True
    ).click()
    expect(page.locator("#equipment")).to_contain_text("Shortbow")
    before = page.locator("#position").inner_text()
    bow = page.locator("#equipment .item", has_text="Shortbow")
    page.once("dialog", lambda dialog: dialog.dismiss())
    bow.get_by_role("button", name="Drop", exact=True).click()
    expect(page.locator("#position")).to_have_text(before)
    expect(page.locator("#equipment")).to_contain_text("Shortbow")
    page.once("dialog", lambda dialog: dialog.accept())
    bow.get_by_role("button", name="Drop", exact=True).click()
    expect(page.locator("#equipment")).not_to_contain_text("Shortbow")
    expect(page.locator("#loot")).to_contain_text("Shortbow")


def test_locked_door_methods_reflect_supplies(page):
    start_expedition(page)
    fight_to_b2(page)
    expect(page.get_by_role("button", name="Use key", exact=True)).to_be_disabled()
    expect(page.get_by_text("Required item: key", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Force door", exact=True)).to_be_enabled()


def test_equip_found_two_handed_weapon_from_bag_and_floor(page):
    clear_first_room(page)
    page.locator("#loot .item", has_text="Shortbow").get_by_role(
        "button", name="Take", exact=True
    ).click()
    expect(page.locator("#bagTitle")).to_have_text("Backpack · 1/3")
    page.locator("#bag .item", has_text="Shortbow").get_by_role(
        "button", name="Equip", exact=True
    ).click()
    expect(page.locator("#equipment")).to_contain_text("Shortbow")
    expect(page.locator("#bagTitle")).to_have_text("Backpack · 0/3")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#equipment .item", has_text="Shortbow").get_by_role(
        "button", name="Drop", exact=True
    ).click()
    expect(page.locator("#loot")).to_contain_text("Shortbow")
    page.locator("#loot .item", has_text="Shortbow").get_by_role(
        "button", name="Equip", exact=True
    ).click()
    expect(page.locator("#equipment")).to_contain_text("Shortbow")
    expect(page.locator("#bagTitle")).to_have_text("Backpack · 0/3")


def test_unrevealed_trap_blocks_forward_exits_but_allows_return(page):
    start_expedition(page, seed="1")
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")
    # Trap-only rooms contain no loot, whether or not the trap is discovered.
    expect(page.locator("#loot .item")).to_have_count(0)
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#position")).to_have_text("B1 · 2/300 actions")
    expect(page.locator("#message")).to_contain_text(
        "Resolve the room trap or return to the previous room"
    )
    expect(page.locator("#loot .item")).to_have_count(0)
    expect(page.get_by_role("button", name="Go east", exact=True)).to_be_disabled()
    expect(page.get_by_role("button", name="Go south", exact=True)).to_be_disabled()
    # Returning to previous room A1 remains enabled even while blocked by the trap.
    expect(page.get_by_role("button", name="Go west", exact=True)).to_be_enabled()
    for _ in range(10):
        btn = page.locator("#actions button", has_text="passage")
        if btn.count() == 0:
            btn = page.locator("#actions button", has_text="Cross trap")
        btn.click()
        expect(page.locator("#connection")).to_have_text("Choose your next move")
        if "Trap resolved" in page.locator("#latestOutcome").inner_text():
            break
    expect(page.locator("#latestOutcome")).to_contain_text("agility check")
    expect(page.locator("#latestOutcome")).to_contain_text("Trap resolved")
    expect(page.get_by_role("button", name="Go east", exact=True)).to_be_enabled()
    # Trap-only rooms never generate rewards.
    expect(page.locator("#loot .item")).to_have_count(0)


def test_search_shows_the_check_roll(page):
    start_expedition(page)
    page.get_by_role("button", name="Search", exact=True).click()
    expect(page.locator("#position")).to_have_text("A1 · 1/300 actions")
    expect(page.locator("#latestOutcome")).to_contain_text("intellect check")
    expect(page.locator("#latestOutcome")).to_contain_text("vs 12")


def test_map_reopens_when_leaving_mobile_width(page):
    page.set_viewport_size({"width": 390, "height": 844})
    start_expedition(page)
    page.get_by_role("button", name="Go east", exact=True).click()
    expect(page.locator("#position")).to_have_text("B1 · 1/300 actions")
    expect(page.locator("#mapDisclosure")).not_to_have_attribute("open", "")
    page.set_viewport_size({"width": 820, "height": 1180})
    expect(page.locator("#mapDisclosure")).to_have_attribute("open", "")


def test_settings_close_on_start_and_play_again_advances_seed(page):
    page.locator(".settings").evaluate("element => element.open = true")
    page.locator("#seed").fill("1")
    page.get_by_role("button", name="New expedition", exact=True).click()
    expect(page.locator("#position")).to_have_text("A1 · 0/300 actions")
    expect(page.locator(".settings")).not_to_have_attribute("open", "")
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="End attempt", exact=True).click()
    expect(page.locator("#terminal")).to_contain_text("Expedition exited.")
    page.get_by_role("button", name="Play again", exact=True).click()
    expect(page.locator("#seed")).to_have_value("2")
    expect(page.locator("#position")).to_have_text("A1 · 0/300 actions")


def test_visited_map_cells_show_room_tags(page):
    start_expedition(page)
    page.get_by_role("button", name="Go south", exact=True).click()
    expect(page.locator("#position")).to_have_text("A2 · 1/300 actions")
    for _ in range(10):
        if page.get_by_role("button", name="Punch", exact=True).count() == 0:
            break
        page.get_by_role("button", name="Punch", exact=True).click()
        expect(page.locator("#connection")).to_have_text("Choose your next move")
    page.get_by_role("button", name="Go south", exact=True).click()
    expect(page.locator("#position")).to_contain_text("A3 · ")
    expect(page.locator('#grid [data-room="A1"]')).not_to_contain_text("loot")


def test_details_panels_default_open_on_desktop(page):
    expect(page.locator(".inventory-panel > details")).to_have_attribute("open", "")
    start_expedition(page)
    expect(page.locator("#bagTitle")).to_be_visible()
    page.get_by_text("Equipment & supplies", exact=True).click()
    expect(page.locator("#bagTitle")).not_to_be_visible()
    page.get_by_text("Equipment & supplies", exact=True).click()
    expect(page.locator("#bagTitle")).to_be_visible()


def test_replay_selects_experiment_and_episode_and_steps(page, saved_replay):
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".settings").evaluate("settings => settings.open = true")
    page.get_by_role("link", name="Replay saved trials").click()
    expect(page.get_by_role("heading", name="Trial replays")).to_be_visible()
    page.get_by_label("Experiment", exact=True).select_option("test-study")
    page.get_by_label("Trial", exact=True).select_option("control")
    expect(page.get_by_label("Episode", exact=True)).to_have_value("1")
    expect(page.locator("#state")).to_contain_text("Room A1")
    expect(page.locator("#map .seen")).to_have_count(0)
    expect(page.locator("#map .you .hero-art")).to_have_count(1)
    expect(page.locator("#quickHud")).to_contain_text("Warrior")
    expect(page.locator("#loot")).to_contain_text("No visible objects on the floor.")

    page.get_by_role("button", name="Next", exact=True).press("Enter")
    expect(page.locator("#headline")).to_contain_text("Observe the dungeon")
    page.locator("#reply-heading").click()
    expect(page.locator("#reply")).to_contain_text('"position": "A1"')
    expect(page.locator("#reasoning-status")).to_contain_text("no saved reasoning")
    page.get_by_role("button", name="Next", exact=True).press("Enter")
    expect(page.locator("#state")).to_contain_text("Room B1")
    expect(page.locator("#headline")).to_contain_text("Move east (A1 → B1)")
    expect(page.locator("#events")).to_contain_text("Entered room B1")
    expect(page.locator("#room .enemy .enemy-art")).to_have_count(1)
    expect(page.locator("#exitsList")).to_contain_text("West → A1")
    page.get_by_role("button", name="Previous", exact=True).click()
    expect(page.locator("#state")).to_contain_text("Room A1")
    page.get_by_role("button", name="Play", exact=True).click()
    expect(page.locator("#state")).to_contain_text("Died")
    expect(page.get_by_role("button", name="Next", exact=True)).to_be_disabled()

    page.get_by_label("Episode", exact=True).select_option("2")
    expect(page.locator("#state")).to_contain_text("Room A1")
    page.get_by_role("slider", name="Replay step").press("End")
    expect(page.locator("#command")).to_contain_text("Replay example")
    expect(page.locator("#state")).to_contain_text("Exited")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    # Failed episode load must clear stale replay state so keyboard arrows cannot step it.
    page.route(
        "**/api/pilot-replay*",
        lambda route: route.fulfill(
            status=409,
            content_type="application/json",
            body=json.dumps({"error": "Journal did not verify"}),
        ),
    )
    page.get_by_label("Episode", exact=True).select_option("1")
    expect(page.locator("#notice")).to_contain_text("Journal did not verify")
    expect(page.locator("#playback")).to_be_hidden()
    page.locator("#notice").focus()
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#playback")).to_be_hidden()
    expect(page.locator("#quickHud")).to_be_hidden()
