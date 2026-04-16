# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Home Assistant custom integration (`ha_tecnout`, HACS-installable) for TecnoAlarm control panels via the proprietary TecnoOut TCP/AES protocol. Single integration domain; no multi-device or cloud component.

## Common Commands

Run from repo root. Python 3.11+ is required (Home Assistant's supported floor).

```bash
pip install -r requirements.txt              # dev deps, includes HA core + lint tools
ruff check custom_components/ha_tecnout      # lint (enforced in CI)
black --check custom_components/ha_tecnout   # format check (enforced in CI)
isort --check-only custom_components/ha_tecnout
black custom_components/ha_tecnout           # apply formatting
isort custom_components/ha_tecnout
mypy custom_components/ha_tecnout/           # type check (not in CI, but config exists)
pylint custom_components/ha_tecnout/
```

CI (`.github/workflows/validate.yaml`) runs HACS validation, `hassfest`, ruff, black, and isort. There is **no test suite yet** — `tests/` does not exist despite being referenced in `DEVELOPMENT.md` and `.cursorrules`. Do not invent pytest commands; if adding tests, use `pytest-homeassistant-custom-component` (already listed in requirements).

To test changes in a real HA instance, copy `custom_components/ha_tecnout/` into the target HA config's `custom_components/` and restart HA.

## Architecture

### Vendored library (important)

The `tecnout` protocol client lives at [custom_components/ha_tecnout/tecnout/](custom_components/ha_tecnout/tecnout/) and is **vendored**, not installed from PyPI. All imports use relative form: `from .tecnout.tecnout_client import TecnoOutClient`. The `manifest.json` `requirements` only lists the client's transitive deps (`pycryptodome`, `pydantic`), not `tecnout` itself. `DEVELOPMENT.md` notes publishing to PyPI as a future step — until then, do not change these imports to absolute `from tecnout...`.

`TecnoOutClient` is **synchronous** (blocking socket + AES, internal `threading.Lock`, optional watchdog thread). Every call from the coordinator must be wrapped with `self.hass.async_add_executor_job(...)`. Never call client methods directly from an async context.

### Coordinator ([coordinator.py](custom_components/ha_tecnout/coordinator.py))

`TecnoOutCoordinator` (a `DataUpdateCoordinator`) is the only component that talks to the client. Two-tier fetching:

- **Fast loop** (`UPDATE_INTERVAL = 1s`, see [const.py](custom_components/ha_tecnout/const.py)): `get_general_status`, `get_zones_detail`, `get_programs_status`. Keep these lightweight — a slow call here will queue up behind itself.
- **Descriptions cache** (`DESCRIPTIONS_UPDATE_INTERVAL = 300s`): zone and program names, refreshed in-line from `_async_update_data` when the timer elapses. Descriptions are merged onto the status objects after fetch (`zone.description`, `program.name`) so entities see a single unified object.

`coordinator.data` is `{"general_status": GeneralStatus, "zones": list[ZoneDetailedStatus], "programs": list[ProgramStatus]}` — entities read from here and never poll the client.

Write operations live on the coordinator (`async_set_program`, `async_set_zone_isolation`) and must call `async_request_refresh()` after success.

### Platforms

Three platforms are registered in [\_\_init\_\_.py](custom_components/ha_tecnout/__init__.py):

- [binary_sensor.py](custom_components/ha_tecnout/binary_sensor.py) — one entity per **enabled** zone; `is_on` combines `zone_status | zone_tamper_status | zone_tamper_alarm`.
- [switch.py](custom_components/ha_tecnout/switch.py) — one entity per enabled zone for **isolation control only** (inverted: switch ON = zone active/not isolated). As of 1.4.0, switches for programs were removed — programs are now alarm_control_panel entities.
- [alarm_control_panel.py](custom_components/ha_tecnout/alarm_control_panel.py) — one entity per configured program. **Programs whose name starts with `"Program"` are filtered out** (those are unconfigured slots on the panel).

All three platforms share the same `device_info` pattern: identifiers `{(DOMAIN, entry.entry_id)}`, metadata pulled from `general_status` (panel type, firmware). Every entity belongs to the same single device (the control panel).

### PIN protection ([PIN_PROTECTION.md](PIN_PROTECTION.md))

`CONF_CONTROL_PIN` is optional. As of 1.4.0, **PIN is required only for disarm**, not for arm (`_attr_code_arm_required = False` in alarm_control_panel). The same rule applies to the `ha_tecnout.arm_program` / `ha_tecnout.disarm_program` services registered in `__init__.py`. Do not re-enable PIN-on-arm without an explicit request — it was intentionally removed for usability.

### Config flow

Single-step user flow in [config_flow.py](custom_components/ha_tecnout/config_flow.py). Unique ID is `"{host}:{port}"`. The flow performs a real `connect()` + `get_info()` during validation and always closes the client in `finally` (see 1.1.1 — prior bug left sockets open on error). No options flow or reauth flow exists yet.

## Conventions

The repository targets **Silver** on Home Assistant's integration quality scale. Follow the patterns already in place: coordinator for all I/O, `CoordinatorEntity` base class, `_attr_has_entity_name = True` with `_attr_translation_key`, `from __future__ import annotations` at top of every module, strict type hints.

`.cursorrules` contains exhaustive HA integration best-practice templates (in Italian). Treat it as reference material — not every rule there is enforced in this repo (e.g. the entity.py common module isn't used; device_info is duplicated across platform files instead).

User-facing docs (`README.md`, `CHANGELOG.md`, `PIN_PROTECTION.md`, `strings.json`) are primarily in Italian; `translations/en.json` is the English copy. Keep both in sync when changing user-visible strings.
