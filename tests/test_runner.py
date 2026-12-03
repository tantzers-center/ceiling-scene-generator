"""Runner behaviour that must not depend on Home Assistant being importable.

``runner.py`` only touches Home Assistant for two things: a type annotation and the
object it drives (``hass.states``, ``hass.services.async_call``,
``hass.async_create_background_task``). That is little enough to stand in for, so the
parts of the runner that are pure behaviour - and the parts that were wrong in
shipped releases - are tested here, on a bare Python install, with the same
``sys.modules`` stubbing trick ``tests/_harness.py`` uses for the engine.

Covered:

* a run ends when every light in the scene reports ``unavailable`` (the wall switch
  cutting the mains), and the reason is recorded;
* that stop can be turned off with ``stop_when_unavailable``;
* a partial outage does **not** stop the run;
* unknown (never-configured) entities do not stop it either - those are a config
  error that ``start`` already warns about;
* ``SceneConfig`` round-trips the new field.
"""

from __future__ import annotations

import asyncio
import importlib
import pathlib
import sys
import types
import unittest

from _harness import COMPONENTS, QUALIFIED

PACKAGE_DIR = COMPONENTS / "ceiling_scene_generator"


def _stub_home_assistant() -> None:
    """Provide the two Home Assistant modules ``runner.py`` imports."""
    if "homeassistant" in sys.modules:
        return
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []  # a namespace-ish package with no real modules
    core = types.ModuleType("homeassistant.core")

    class HomeAssistant:  # noqa: D401 - stands in for the real class
        """Minimal stand-in: the runner only uses it as a handle."""

    setattr(core, "HomeAssistant", HomeAssistant)
    setattr(homeassistant, "core", core)
    sys.modules["homeassistant"] = homeassistant
    sys.modules["homeassistant.core"] = core


_stub_home_assistant()
runner_module = importlib.import_module(f"{QUALIFIED}.runner")


class FakeStates:
    def __init__(self, states: dict[str, str]) -> None:
        self._states = states

    def get(self, entity_id: str):
        state = self._states.get(entity_id)
        if state is None:
            return None
        return types.SimpleNamespace(entity_id=entity_id, state=state, attributes={})


class FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, dict]] = []

    async def async_call(self, domain, service, data, target=None, blocking=True):
        self.calls.append((domain, service, data, target or {}))


class FakeHass:
    """Just enough Home Assistant for the runner's loop."""

    def __init__(self, states: dict[str, str]) -> None:
        self.states = FakeStates(states)
        self.services = FakeServices()
        self._tasks: list[asyncio.Task] = []

    def async_create_background_task(self, coro, name=None):
        task = asyncio.get_event_loop().create_task(coro)
        self._tasks.append(task)
        return task


def make_scene(*entity_ids: str) -> dict:
    return {
        "name": "Runner test",
        "room": {"width": 6.0, "height": 4.5, "padding": 0.5},
        "lights": [
            {"entity_id": entity_id, "x": float(index + 1), "y": 1.0, "row": 0, "col": index}
            for index, entity_id in enumerate(entity_ids)
        ],
    }


LIGHTS = ("light.runner_a", "light.runner_b", "light.runner_c")


class TestRunnerAvailability(unittest.IsolatedAsyncioTestCase):
    def build(self, states: dict[str, str], **config_kwargs):
        hass = FakeHass(states)
        runner = runner_module.SceneRunner(hass)
        config = runner_module.SceneConfig.from_dict(
            {
                "name": "Runner test",
                "scene": make_scene(*LIGHTS),
                "update_interval": 0.2,
                "transition": 0.2,
                **config_kwargs,
            }
        )
        return hass, runner, config

    async def run_briefly(self, runner, config, ticks: int = 6) -> None:
        await runner.async_start(config)
        for _ in range(ticks):
            await asyncio.sleep(0.22)
        if runner.active:
            await runner.async_stop()

    async def test_scene_config_round_trips_the_new_flag(self) -> None:
        config = runner_module.SceneConfig.from_dict({"stop_when_unavailable": False})
        self.assertFalse(config.stop_when_unavailable)
        self.assertFalse(config.as_dict()["stop_when_unavailable"])
        self.assertTrue(runner_module.SceneConfig.from_dict({}).stop_when_unavailable)
        self.assertTrue(runner_module.SceneConfig.from_dict(None).stop_when_unavailable)

    async def test_all_lights_unavailable_detection(self) -> None:
        _, runner, config = self.build({entity: "unavailable" for entity in LIGHTS})
        runner._config = config
        self.assertTrue(runner._all_lights_unavailable())

        _, runner, config = self.build({LIGHTS[0]: "on", LIGHTS[1]: "unavailable", LIGHTS[2]: "unavailable"})
        runner._config = config
        self.assertFalse(runner._all_lights_unavailable(), "one live light must keep the run alive")

        _, runner, config = self.build({entity: "off" for entity in LIGHTS})
        runner._config = config
        self.assertFalse(
            runner._all_lights_unavailable(),
            "'off' is not 'unavailable' - a dark ceiling must not be mistaken for a power cut",
        )

    async def test_unknown_entities_do_not_stop_the_run(self) -> None:
        _, runner, config = self.build({})
        runner._config = config
        self.assertFalse(
            runner._all_lights_unavailable(),
            "entities that do not exist are a config error, not a power cut",
        )

    async def test_runner_stops_when_every_light_is_unavailable(self) -> None:
        states = {entity: "on" for entity in LIGHTS}
        hass, runner, config = self.build(states)
        await runner.async_start(config)
        await asyncio.sleep(0.25)
        self.assertTrue(runner.active)

        for entity in LIGHTS:  # the wall switch cuts the mains
            states[entity] = "unavailable"
        for _ in range(12):
            await asyncio.sleep(0.2)
            if not runner.active:
                break

        self.assertFalse(runner.active, "the run must end when every light is unavailable")
        self.assertEqual(runner.stop_reason, "lights_unavailable")
        self.assertIsNone(runner.last_error)
        self.assertGreater(len(hass.services.calls), 0, "frames should have been pushed before the outage")

    async def test_runner_keeps_running_when_the_option_is_off(self) -> None:
        states = {entity: "on" for entity in LIGHTS}
        hass, runner, config = self.build(states, stop_when_unavailable=False)
        await runner.async_start(config)
        await asyncio.sleep(0.25)
        for entity in LIGHTS:
            states[entity] = "unavailable"
        await asyncio.sleep(0.6)
        try:
            self.assertTrue(runner.active, "stop_when_unavailable=False must keep the run alive")
            self.assertIsNone(runner.stop_reason)
        finally:
            await runner.async_stop()

    async def test_partial_outage_does_not_stop_the_run(self) -> None:
        states = {entity: "on" for entity in LIGHTS}
        _, runner, config = self.build(states)
        await runner.async_start(config)
        await asyncio.sleep(0.25)
        states[LIGHTS[0]] = "unavailable"
        await asyncio.sleep(0.6)
        try:
            self.assertTrue(runner.active, "one unavailable bulb must not end the run")
        finally:
            await runner.async_stop()

    async def test_frames_are_pushed_as_grouped_service_calls(self) -> None:
        states = {entity: "on" for entity in LIGHTS}
        hass, runner, config = self.build(states)
        await runner.async_start(config)
        for _ in range(20):
            await asyncio.sleep(0.2)
            if runner.calls:
                break
        await runner.async_stop()

        self.assertTrue(hass.services.calls, "the runner pushed nothing")
        for domain, service, data, target in hass.services.calls:
            self.assertEqual((domain, service), ("light", "turn_on"))
            self.assertEqual(data["transition"], 0.2)
            self.assertIn("rgb_color", data)
            self.assertIn("brightness_pct", data)
            self.assertTrue(target.get("entity_id"))


if __name__ == "__main__":
    unittest.main()
