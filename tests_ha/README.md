# tests_ha - in-process Home Assistant tests

These boot a real Home Assistant core in-process and drive the integration through its public
surface: the config entry, the `switch` entity and the six services. They are *not* part of
`python tests/run_tests.py` (that suite is stdlib-only and stays runnable with no Home Assistant
installed).

```bash
python -m pip install pytest pytest-homeassistant-custom-component home-assistant-frontend
python -m pytest tests_ha -q
```

`home-assistant-frontend` is needed because the integration's manifest declares
`dependencies: [frontend, http]`: setting up the config entry therefore sets up the `frontend`
component, which imports `hass_frontend`. In a real Home Assistant it is always present; in a
test-only Python environment you have to install it. Without it every test errors with
`Could not setup dependencies: frontend`.

CI runs exactly that on Ubuntu (`.github/workflows/tests.yml`, job **home-assistant**).

## What they cover

| Test | Behaviour it protects |
| --- | --- |
| `test_entry_loads_and_registers_the_six_services` | entry setup + all six services, `stop` advertising a response |
| `test_switch_entity_id_comes_from_the_device_name` | `switch.ceiling_scene_generator`, `starts_generator` attribute |
| `test_nothing_runs_until_it_is_asked_to` | a fresh entry runs nothing |
| `test_switch_turn_on_does_not_start_by_default` | the switch cannot set the ceiling moving |
| `test_switch_starts_only_when_the_option_is_enabled` | the opt-in path still works |
| `test_switch_turn_off_stops_the_run` | stop always works |
| `test_start_pushes_frames_and_persists_last_run` | real `light.turn_on` calls with rgb/brightness/transition, `last_run` written |
| `test_stop_returns_the_runner_snapshot` | response-capable stop |
| `test_run_stops_when_every_light_is_unavailable` | a mains switch cutting power ends the run (`stop_reason: lights_unavailable`) |
| `test_unavailable_lights_can_be_kept_running` | the `stop_when_unavailable: false` opt-out |
| `test_save_scene_keeps_effect_params_and_palette` | saved scenes keep what was saved, and can be started by name |
| `test_switch_scene_list_refreshes_after_save_and_delete` | the switch's scene list is never stale |
| `test_options_supply_the_timing_defaults` | the integration options are actually used |
| `test_a_call_overrides_the_configured_defaults` | per-call overrides win |
| `test_defaults_are_off_for_everything_that_starts_itself` | nothing self-starts out of the box |

## Why these exist

Every case above was wrong in a shipped release and was found by running the integration for real -
`switch.turn_on` was dead (nothing ever wrote `last_run`), `save_scene` stored defaults instead of the
scene you asked for, the integration options were ignored, and a wall switch cutting power left the
runner pushing frames into the void. The stdlib suite was green throughout, which is the whole
argument for having these.

## Platform notes

- **Linux / macOS**: install the two packages and run them; nothing else is needed.
- **Windows**: Home Assistant Core does not support Windows and its import graph does not survive
  there. Two blockers seen on a Windows 11 host with Smart App Control on:
  - `homeassistant.runner` does `import fcntl`, which does not exist on Windows (a no-op shim on
    `PYTHONPATH` gets past it);
  - the chain `homeassistant.bootstrap` -> `habluetooth` -> `bluetooth_data_tools.gap` loads a
    compiled `gap*.pyd` that Application Control refuses to load, and there is no pure-Python
    fallback. That is why the runner's own behaviour is also covered by `tests/test_runner.py` in
    the stdlib suite, which fakes the small slice of Home Assistant the runner touches.

  Use the Windows Subsystem for Linux, a container, or CI if you want to run `tests_ha` on a Windows
  host.
