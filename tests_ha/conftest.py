"""Shared fixtures for the in-process Home Assistant tests.

These tests boot a real Home Assistant core in-process (via
``pytest-homeassistant-custom-component``) and drive the
``ceiling_scene_generator`` custom integration through its public surface:
the config entry, the ``switch.ceiling_scene_generator`` entity and the six
services. Nothing here touches the network, binds a port or runs a real HTTP
server, and time is advanced deterministically.
"""

from __future__ import annotations

import pathlib
import socket
import sys

# The integration lives in <repo>/custom_components/ceiling_scene_generator, and
# Home Assistant discovers custom integrations by importing the top-level
# ``custom_components`` package (homeassistant.loader._get_custom_components).
# Putting the repository root on sys.path makes that import resolve to the
# checkout under test instead of site-packages.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from homeassistant.setup import async_setup_component  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
    async_mock_service,
)

from custom_components.ceiling_scene_generator.const import (  # noqa: E402
    CONF_AUTO_RESUME,
    CONF_SWITCH_STARTS,
    CONF_TRANSITION,
    CONF_UPDATE_INTERVAL,
    DOMAIN,
    NAME,
)

#: Entity id derived from ``has_entity_name`` + device name (fix 4).
SWITCH_ENTITY_ID = "switch.ceiling_scene_generator"
#: The id the pre-fix, hardcoded-name switch produced.
LEGACY_SWITCH_ENTITY_ID = "switch.ceiling_scene_generator_ceiling_scene"

#: Four lights laid out in a 2x2 grid inside a 6 x 4.5 m room.
SCENE = {
    "name": "Test Ceiling",
    "room": {"width": 6.0, "height": 4.5, "padding": 0.5},
    "grid": {"mode": "grid", "rows": 2, "cols": 2},
    "lights": [
        {"entity_id": "light.ceiling_can_1", "x": 1.5, "y": 1.125, "row": 0, "col": 0},
        {"entity_id": "light.ceiling_can_2", "x": 4.5, "y": 1.125, "row": 0, "col": 1},
        {"entity_id": "light.ceiling_can_3", "x": 1.5, "y": 3.375, "row": 1, "col": 0},
        {"entity_id": "light.ceiling_can_4", "x": 4.5, "y": 3.375, "row": 1, "col": 1},
    ],
}
SCENE_LIGHTS = [light["entity_id"] for light in SCENE["lights"]]


# --------------------------------------------------------------------------- #
# Windows accommodation: keep asyncio's self-pipe working under pytest-socket.
#
# CPython's socket.socketpair() on Windows has no _socket.socketpair to call, so
# its pure-Python fallback builds the pair from AF_INET loopback sockets.
# pytest-socket (which PHACC arms for every test) replaces socket.socket with a
# class that refuses to be instantiated for anything but AF_UNIX, so pytest-
# asyncio's function-scoped event loop cannot even be created here. Rebinding
# socket.socketpair to the *real* socket class (captured before any patching)
# fixes exactly that, while leaving the socket guard in force for the tests
# themselves: nothing in these tests opens a socket, binds a fixed port or
# starts a server.
# --------------------------------------------------------------------------- #

_TRUE_SOCKET = socket.socket


def _windows_socketpair(family=None, sock_type=socket.SOCK_STREAM, proto=0):
    """socket.socketpair() for Windows hosts (mirrors CPython's own fallback)."""
    guarded = socket.socket
    socket.socket = _TRUE_SOCKET  # accept() instantiates the module-global class
    try:
        listener = _TRUE_SOCKET(socket.AF_INET, sock_type, proto)
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            client = _TRUE_SOCKET(socket.AF_INET, sock_type, proto)
            client.connect(listener.getsockname())
            server, _ = listener.accept()
        finally:
            listener.close()
    finally:
        socket.socket = guarded
    return server, client


if not hasattr(socket, "AF_UNIX") or not hasattr(__import__("_socket"), "socketpair"):
    socket.socketpair = _windows_socketpair


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load ``custom_components`` from the repo checkout."""
    yield


@pytest.fixture
async def enable_http(hass):
    """Set up the ``http`` component.

    ``async_setup_entry`` registers the Lovelace card through ``hass.http``;
    without the http component that attribute is ``None`` and setup raises.
    """
    assert await async_setup_component(hass, "http", {})
    await hass.async_block_till_done()


async def _setup_entry(hass, options: dict):
    """Add and set up one config entry with `options`, and return it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={},
        options=options,
        unique_id=DOMAIN,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _teardown_entry(hass, entry):
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def csg_entry(hass, enable_http):
    """Add and set up the (single) ceiling_scene_generator config entry.

    Notable in these options: a 0.2 s interval so a run produces frames within a test,
    and everything that could start a run by itself left at its default (off).
    """
    entry = await _setup_entry(
        hass,
        {
            CONF_UPDATE_INTERVAL: 0.2,
            CONF_TRANSITION: 0.2,
            CONF_AUTO_RESUME: False,
        },
    )
    yield entry
    await _teardown_entry(hass, entry)


@pytest.fixture
async def csg_entry_switching(hass, enable_http):
    """Same entry, but with 'let the switch start the generator' enabled.

    Its own fixture (rather than flipping the option on ``csg_entry``) because changing
    options reloads the entry, and the reload replaces the runner the entity holds -
    which makes assertions about "the runner" ambiguous.
    """
    entry = await _setup_entry(
        hass,
        {
            CONF_UPDATE_INTERVAL: 0.2,
            CONF_TRANSITION: 0.2,
            CONF_AUTO_RESUME: False,
            CONF_SWITCH_STARTS: True,
        },
    )
    yield entry
    await _teardown_entry(hass, entry)


@pytest.fixture
def light_entities(hass):
    """Create the four light entities the runner drives."""
    for entity_id in SCENE_LIGHTS:
        hass.states.async_set(
            entity_id, "on", {"brightness": 128, "rgb_color": [255, 255, 255]}
        )
    return SCENE_LIGHTS


@pytest.fixture
def light_turn_on(hass):
    """Capture every ``light.turn_on`` service call made by the runner."""
    return async_mock_service(hass, "light", "turn_on")


def bundle(hass, entry):
    """Return the ``{"store", "runner"}`` bundle for the entry."""
    return hass.data[DOMAIN][entry.entry_id]


def scene_entity_ids(call):
    """Entity ids targeted by a captured ``light.turn_on`` ServiceCall."""
    data = call.data or {}
    ids = data.get("entity_id") or getattr(call, "entity_id", None)
    if ids is None:
        return []
    if isinstance(ids, str):
        return [ids]
    return list(ids)
