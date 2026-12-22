"""In-process Home Assistant tests for the ceiling_scene_generator integration.

Run them with the Home Assistant test harness installed::

    python -m pytest tests_ha -q

They boot a real Home Assistant core in-process (``pytest-homeassistant-custom-component``) and drive
the integration through its public surface: the config entry, the switch entity and the six services.
They are deliberately *not* part of ``python tests/run_tests.py`` (the bare-Python engine suite): that
runner discovers only ``tests/``, so the stdlib suite stays runnable with no Home Assistant installed.

Every test below exists because the corresponding behaviour was wrong in a shipped release and was
found by running the integration for real - the bare suite was green throughout.
"""

from __future__ import annotations

import asyncio

import pytest

from conftest import SCENE, SWITCH_ENTITY_ID, bundle, scene_entity_ids
from homeassistant.exceptions import HomeAssistantError

from custom_components.ceiling_scene_generator.const import (
    CONF_STOP_WHEN_UNAVAILABLE,
    CONF_SWITCH_STARTS,
    CONF_TRANSITION,
    CONF_UPDATE_INTERVAL,
    DOMAIN,
    SERVICE_DELETE_SCENE,
    SERVICE_LIST_SCENES,
    SERVICE_SAVE_SCENE,
    SERVICE_SAVE_WORKSPACE,
    SERVICE_START,
    SERVICE_STOP,
)

ALL_SERVICES = (
    SERVICE_START,
    SERVICE_STOP,
    "save_as_script",
    SERVICE_SAVE_SCENE,
    SERVICE_DELETE_SCENE,
    SERVICE_LIST_SCENES,
    SERVICE_SAVE_WORKSPACE,
)


async def wait_for(predicate, timeout: float = 3.0, interval: float = 0.02) -> bool:
    """Poll ``predicate`` until it is true or the timeout expires."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


async def start_scene(hass, **extra):
    """Start the generator for the fixture scene and return the service response."""
    payload = {"scene": SCENE, "effect": "linear_wave", "update_interval": 0.2, "transition": 0.2}
    payload.update(extra)
    return await hass.services.async_call(
        DOMAIN, SERVICE_START, payload, blocking=True, return_response=True
    )


# --------------------------------------------------------------------------- #
# 1. The entry loads and everything it promises is registered
# --------------------------------------------------------------------------- #

async def test_entry_loads_and_registers_the_seven_services(hass, csg_entry):
    services = hass.services.async_services().get(DOMAIN, {})
    assert set(ALL_SERVICES) <= set(services), f"missing services: {sorted(set(ALL_SERVICES) - set(services))}"

    stop = services[SERVICE_STOP]
    supports = getattr(stop, "supports_response", None)  # newer cores return a Service object
    if supports is None and isinstance(stop, dict):
        supports = stop.get("supports_response")
    assert supports is not None, "stop must advertise a response: it used to reject return_response"
    assert "OPTIONAL" in str(supports).upper(), f"stop response should be optional, got {supports!r}"


async def test_switch_entity_id_comes_from_the_device_name(hass, csg_entry):
    state = hass.states.get(SWITCH_ENTITY_ID)
    assert state is not None, f"{SWITCH_ENTITY_ID} was not created"
    assert state.attributes.get("ceiling_scene_generator") is True
    assert state.attributes.get("starts_generator") is False, "starting must be an explicit act"
    assert state.attributes.get("rooms") == sorted(state.attributes.get("rooms") or [])
    assert hass.states.get("switch.ceiling_scene_generator_ceiling_scene") is None, (
        "the pre-1.2.0 entity id (device name + entity name) must no longer be produced"
    )


async def test_nothing_runs_until_it_is_asked_to(hass, csg_entry):
    """The user's requirement: no run unless Start Generator / start is called."""
    runner = bundle(hass, csg_entry)["runner"]
    await hass.async_block_till_done()
    assert runner.active is False
    assert hass.states.get(SWITCH_ENTITY_ID).state == "off"


# --------------------------------------------------------------------------- #
# 2. The switch never starts a run on its own
# --------------------------------------------------------------------------- #

async def test_switch_turn_on_does_not_start_by_default(hass, csg_entry):
    runner = bundle(hass, csg_entry)["runner"]
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH_ENTITY_ID}, blocking=True
        )
    assert "does not start the generator" in str(err.value)
    assert runner.active is False, "a toggle must not start the generator"


async def test_switch_starts_only_when_the_option_is_enabled(
    hass, csg_entry_switching, light_entities, light_turn_on
):
    """Enabling the option is what lets the toggle replay the last run."""
    entry = csg_entry_switching
    runner = bundle(hass, entry)["runner"]
    assert entry.options.get(CONF_SWITCH_STARTS) is True

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH_ENTITY_ID}, blocking=True
        )
    assert "No ceiling scene to start yet" in str(err.value)  # nothing has run yet

    await start_scene(hass)  # writes last_run
    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)
    assert runner.active is False

    await hass.services.async_call("switch", "turn_on", {"entity_id": SWITCH_ENTITY_ID}, blocking=True)
    assert runner.active is True, "with the option enabled the switch replays the last run"
    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)


async def test_switch_turn_off_stops_the_run(hass, csg_entry, light_entities, light_turn_on):
    runner = bundle(hass, csg_entry)["runner"]
    await start_scene(hass)
    await hass.services.async_call("switch", "turn_off", {"entity_id": SWITCH_ENTITY_ID}, blocking=True)
    assert runner.active is False


# --------------------------------------------------------------------------- #
# 3. Starting really drives the lights, and remembers the run
# --------------------------------------------------------------------------- #

async def test_start_pushes_frames_and_persists_last_run(hass, csg_entry, light_entities, light_turn_on):
    data = bundle(hass, csg_entry)
    runner = data["runner"]
    await start_scene(hass)

    assert await wait_for(lambda: runner.frames >= 3), f"only {runner.frames} frames were produced"
    assert await wait_for(lambda: len(light_turn_on) >= 1), "no light.turn_on call was made"

    call = light_turn_on[0]
    rgb = call.data["rgb_color"]
    assert len(rgb) == 3 and all(isinstance(channel, int) and 0 <= channel <= 255 for channel in rgb)
    assert 1 <= call.data["brightness_pct"] <= 100
    assert call.data["transition"] == 0.2
    assert set(scene_entity_ids(call)) <= {light["entity_id"] for light in SCENE["lights"]}

    assert data["store"].last_run is not None, (
        "start must persist last_run: the switch and auto_resume replay it"
    )

    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)
    assert runner.active is False


async def test_stop_returns_the_runner_snapshot(hass, csg_entry, light_entities, light_turn_on):
    await start_scene(hass)
    result = await hass.services.async_call(
        DOMAIN, SERVICE_STOP, {}, blocking=True, return_response=True
    )
    assert isinstance(result, dict) and result.get("active") is False


# --------------------------------------------------------------------------- #
# 4. A run ends when the wall switch cuts power
# --------------------------------------------------------------------------- #

async def test_run_stops_when_every_light_is_unavailable(hass, csg_entry, light_entities, light_turn_on):
    runner = bundle(hass, csg_entry)["runner"]
    await start_scene(hass)
    assert await wait_for(lambda: runner.frames >= 1)

    for entity_id in light_entities:  # mains switched off: bulbs go unavailable
        hass.states.async_set(entity_id, "unavailable", {})
    await hass.async_block_till_done()

    assert await wait_for(lambda: not runner.active, timeout=4.0), (
        "the run must end when every light is unavailable, otherwise the effect springs back "
        "to life the moment the wall switch is turned on again"
    )
    assert runner.stop_reason == "lights_unavailable"


async def test_unavailable_lights_can_be_kept_running(hass, csg_entry, light_entities, light_turn_on):
    """The opt-out keeps the old behaviour for people who want it."""
    runner = bundle(hass, csg_entry)["runner"]
    hass.config_entries.async_update_entry(
        csg_entry, options={**csg_entry.options, CONF_STOP_WHEN_UNAVAILABLE: False}
    )
    await hass.async_block_till_done()

    await start_scene(hass)
    for entity_id in light_entities:
        hass.states.async_set(entity_id, "unavailable", {})
    await hass.async_block_till_done()
    await asyncio.sleep(1.0)

    assert runner.active is True, "stop_when_unavailable=False must keep the run alive"
    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)


# --------------------------------------------------------------------------- #
# 5. Scenes remember what was saved
# --------------------------------------------------------------------------- #

async def test_save_scene_keeps_effect_params_and_palette(hass, csg_entry, light_entities, light_turn_on):
    result = await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_SCENE,
        {
            "name": "Cloudy Evening",
            "scene": SCENE,
            "effect": "spiral_vortex",
            "palette": "ocean",
            "params": {"speed": 0.21, "wavelength": 0.42},
            "update_interval": 2.5,
            "transition": 2.4,
        },
        blocking=True,
        return_response=True,
    )
    stored = result["stored"]
    assert stored["effect"] == "spiral_vortex", "save_scene dropped the effect"
    assert stored["palette"] == "ocean", "save_scene dropped the palette"
    assert stored["params"]["speed"] == 0.21
    assert stored["update_interval"] == 2.5 and stored["transition"] == 2.4
    assert stored["lights"] == len(SCENE["lights"])

    listing = await hass.services.async_call(
        DOMAIN, SERVICE_LIST_SCENES, {}, blocking=True, return_response=True
    )
    saved = listing["scenes"]["Cloudy Evening"]
    assert saved["effect"] == "spiral_vortex" and saved["palette"] == "ocean"

    # ...and a scene can be started by name alone
    runner = bundle(hass, csg_entry)["runner"]
    await hass.services.async_call(DOMAIN, SERVICE_START, {"name": "Cloudy Evening"}, blocking=True)
    assert runner.active is True
    assert runner.config.effect == "spiral_vortex"
    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)


async def test_switch_scene_list_refreshes_after_save_and_delete(hass, csg_entry):
    await hass.services.async_call(
        DOMAIN, SERVICE_SAVE_SCENE, {"name": "Freshen Me", "scene": SCENE}, blocking=True
    )
    await hass.async_block_till_done()
    assert "Freshen Me" in hass.states.get(SWITCH_ENTITY_ID).attributes["scenes"], (
        "the switch's scene list went stale after saving"
    )

    await hass.services.async_call(
        DOMAIN, SERVICE_DELETE_SCENE, {"name": "Freshen Me"}, blocking=True
    )
    await hass.async_block_till_done()
    assert "Freshen Me" not in hass.states.get(SWITCH_ENTITY_ID).attributes["scenes"], (
        "the switch's scene list went stale after deleting"
    )


# --------------------------------------------------------------------------- #
# 6. The integration's own options actually apply
# --------------------------------------------------------------------------- #

async def test_options_supply_the_timing_defaults(hass, csg_entry, light_entities, light_turn_on):
    """The options step used to be ignored: a run always used the engine defaults."""
    options = dict(bundle(hass, csg_entry)["entry"].options)
    print("entry options:", options)
    assert options.get(CONF_UPDATE_INTERVAL) == 0.2, (
        "the fixture's options did not reach the entry, so nothing can be asserted about "
        f"how they are used: {options}"
    )

    result = await hass.services.async_call(
        DOMAIN, SERVICE_START, {"scene": SCENE}, blocking=True, return_response=True
    )
    print("start snapshot:", result)
    runner = bundle(hass, csg_entry)["runner"]
    assert runner.config.update_interval == 0.2, (
        f"the configured update interval was ignored, run used {runner.config.update_interval}"
    )
    assert runner.config.transition == 0.2, "the configured transition was ignored"
    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)


async def test_a_call_overrides_the_configured_defaults(hass, csg_entry, light_entities, light_turn_on):
    runner = bundle(hass, csg_entry)["runner"]
    await hass.services.async_call(
        DOMAIN,
        SERVICE_START,
        {"scene": SCENE, "update_interval": 1.1, "transition": 0.9},
        blocking=True,
        return_response=True,
    )
    assert runner.config.update_interval == 1.1 and runner.config.transition == 0.9
    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)


async def test_defaults_are_off_for_everything_that_starts_itself(hass):
    """A fresh entry must not auto-resume and must not let the switch start anything."""
    from custom_components.ceiling_scene_generator import _default_options
    from custom_components.ceiling_scene_generator.const import CONF_AUTO_RESUME

    options = _default_options()
    assert CONF_AUTO_RESUME not in options, "auto-resume on startup was removed on purpose"
    assert options[CONF_SWITCH_STARTS] is False
    assert options[CONF_STOP_WHEN_UNAVAILABLE] is True
    assert options[CONF_UPDATE_INTERVAL] > 0 and options[CONF_TRANSITION] > 0


# --------------------------------------------------------------------------- #
# 7. A room sticks: the card reopens on the user's own room, not the default
# --------------------------------------------------------------------------- #

async def test_workspace_persists_the_active_room_and_room_edits_stick(hass, csg_entry):
    """What the card shows must survive a restart without loading anything by hand."""
    await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_SCENE,
        {"name": "Kitchen", "scene": SCENE, "effect": "spiral_vortex"},
        blocking=True,
    )
    result = await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_WORKSPACE,
        {
            "name": "Kitchen",
            "effect": "radial_pulse",
            "palette": "ocean",
            "params": {"speed": 0.2},
            "update_interval": 2.0,
            "transition": 1.9,
        },
        blocking=True,
        return_response=True,
    )
    assert result["updated_room"] is True
    assert result["active_room"] == "Kitchen"

    listing = await hass.services.async_call(
        DOMAIN, SERVICE_LIST_SCENES, {}, blocking=True, return_response=True
    )
    room = listing["rooms"]["Kitchen"]
    assert room["effect"] == "radial_pulse", "editing a room must update the stored room"
    assert room["palette"] == "ocean" and room["update_interval"] == 2.0
    assert listing["active_room"] == "Kitchen"
    assert listing["workspace"]["scene"]["lights"], "the workspace carries the layout"
    assert listing["scenes"] == listing["rooms"], "legacy key kept as an alias"

    # A workspace whose name is not a saved room is remembered without creating a room.
    await hass.services.async_call(
        DOMAIN, SERVICE_SAVE_WORKSPACE, {"name": "Loose layout", "scene": SCENE}, blocking=True
    )
    listing = await hass.services.async_call(
        DOMAIN, SERVICE_LIST_SCENES, {}, blocking=True, return_response=True
    )
    assert listing["active_room"] == "Loose layout"
    assert "Loose layout" not in listing["rooms"]


async def test_reload_does_not_resume_the_last_run(hass, csg_entry, light_entities, light_turn_on):
    """The generator must stay idle across a restart even when a last run is stored."""
    runner = bundle(hass, csg_entry)["runner"]
    await start_scene(hass)
    assert runner.active is True
    await hass.services.async_call(DOMAIN, SERVICE_STOP, {}, blocking=True)
    assert bundle(hass, csg_entry)["store"].last_run is not None

    await hass.config_entries.async_reload(csg_entry.entry_id)
    await hass.async_block_till_done()
    new_runner = bundle(hass, csg_entry)["runner"]
    await asyncio.sleep(0.3)
    assert new_runner.active is False, "reloading the entry must not start a run by itself"
    assert new_runner.frames == 0
