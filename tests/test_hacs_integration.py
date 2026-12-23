"""Import and runtime smoke tests for the native HACS Home Assistant integration.

Uses lightweight stdlib stubs for `homeassistant` and `voluptuous` so CI catches
broken imports (e.g. `Invalid handler specified`), ConfigFlow/OptionsFlow errors,
`Store` serialization/restoration bugs, and entity platform regressions even
without installing full Home Assistant Core.
"""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = _base / f"{_part}.py"
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


import asyncio
import importlib
import json
import struct
import sys
import time
import types
import unittest
from dataclasses import dataclass
from enum import IntFlag, StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any
_load_split_part('_test_hacs_integration_part_8', globals())
_load_split_part('_test_hacs_integration_part_9', globals())


class _FakeServices:
    def __init__(self) -> None:
        self.registered: dict[str, dict[str, Any]] = {}
        self._schemas: dict[tuple[str, str], Any] = {}
        self.calls: list[tuple[str, str, dict[str, Any], bool]] = []

    def async_services(self) -> dict[str, dict[str, Any]]:
        return self.registered

    def async_services_for_domain(self, domain: str) -> dict[str, Any]:
        return dict(self.registered.get(domain, {}))

    def has_service(self, domain: str, service: str) -> bool:
        return service in self.registered.get(domain, {})

    def async_register(
        self,
        domain: str,
        service: str,
        service_func: Any,
        schema: Any = None,
    ) -> None:
        self.registered.setdefault(domain, {})[service] = service_func
        if schema is not None:
            self._schemas[(domain, service)] = schema

    def async_remove(self, domain: str, service: str) -> None:
        dom = self.registered.get(domain)
        if dom is not None:
            dom.pop(service, None)
            if not dom:
                self.registered.pop(domain, None)
        self._schemas.pop((domain, service), None)

    async def async_call(
        self,
        domain: str,
        service: str,
        service_data: dict[str, Any] | None = None,
        blocking: bool = False,
        **_kwargs: Any,
    ) -> None:
        payload = dict(service_data or {})
        self.calls.append((domain, service, payload, bool(blocking)))
        handler = self.registered.get(domain, {}).get(service)
        if callable(handler):
            schema = self._schemas.get((domain, service))
            if callable(schema):
                payload = schema(payload)
            ha_core = sys.modules.get("homeassistant.core")
            sc_cls = getattr(ha_core, "ServiceCall", None)
            call_obj = sc_cls(domain, service, payload) if sc_cls is not None else SimpleNamespace(
                domain=domain, service=service, data=payload
            )
            res = handler(call_obj)
            if asyncio.iscoroutine(res):
                await res


class _FakeHass:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.data: dict[str, Any] = {}
        self.config = SimpleNamespace(components={"bluetooth"})
        self.fired_events: list[tuple[str, dict[str, Any]]] = []
        self.bus = SimpleNamespace(
            async_listen_once=lambda _ev, _cb: (lambda: None),
            async_fire=lambda ev_type, ev_data=None: self.fired_events.append((str(ev_type), dict(ev_data or {}))),
        )
        self.services = _FakeServices()
        self._entries: dict[str, Any] = {}
        self._loaded_entry_ids: set[str] = set()
        self.config_entries = SimpleNamespace(
            async_forward_entry_setups=self._forward_setups,
            async_unload_platforms=self._unload_platforms,
            async_reload=self._reload,
            async_update_entry=self._update_entry,
            async_get_known_entry=self._get_known_entry,
            async_entries=lambda _domain=None: list(self._entries.values()),
            async_loaded_entries=lambda _domain=None: [
                e for eid, e in self._entries.items() if eid in self._loaded_entry_ids
            ],
        )
        self.forwarded: list[str] = []
        self.reloaded: list[str] = []
        self.executor_jobs: list[Any] = []
        self._states: dict[str, Any] = {}
        self.states = SimpleNamespace(
            get=lambda eid: self._states.get(eid),
            set=lambda eid, st: self._states.__setitem__(eid, st),
        )

    def register_entry(self, entry: Any) -> None:
        self._entries[entry.entry_id] = entry

    def _get_known_entry(self, entry_id: str) -> Any:
        return self._entries[entry_id]

    async def _forward_setups(self, entry: Any, platforms: list[str]) -> None:
        self._entries[entry.entry_id] = entry
        self._loaded_entry_ids.add(entry.entry_id)
        self.forwarded = [str(p) for p in platforms]

    async def _unload_platforms(self, entry: Any, _platforms: list[str]) -> bool:
        self._loaded_entry_ids.discard(entry.entry_id)
        return True

    async def _reload(self, entry_id: str) -> None:
        self.reloaded.append(entry_id)

    def _update_entry(
        self,
        entry: Any,
        *,
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        unique_id: Any = ...,
    ) -> bool:
        changed = False
        if data is not None and entry.data != data:
            entry.data = dict(data)
            changed = True
        if options is not None and entry.options != options:
            entry.options = dict(options)
            changed = True
        if unique_id is not ... and getattr(entry, "unique_id", None) != unique_id:
            entry.unique_id = unique_id
            changed = True
        if changed:
            for fn in list(getattr(entry, "_update_listeners", ())):
                self.loop.create_task(fn(self, entry))
        return changed

    async def async_add_executor_job(self, func: Any, *args: Any) -> Any:
        self.executor_jobs.append(func)
        return func(*args)

    def async_create_background_task(self, coro: Any, name: str = "") -> asyncio.Task:
        return self.loop.create_task(coro, name=name)

    def async_create_task(self, coro: Any) -> asyncio.Task:
        return self.loop.create_task(coro)

    def async_run_hass_job(self, job: Any, *args: Any) -> Any:
        res = job.target(*args)
        if asyncio.iscoroutine(res):
            return self.loop.create_task(res)
        return res


_load_split_part('_test_hacs_integration_testhacsintegrationimpor_1_1', globals())
_load_split_part('_test_hacs_integration_testhacsintegrationimpor_2_2', globals())
_load_split_part('_test_hacs_integration_testhacsintegrationimpor_3_3', globals())
_load_split_part('_test_hacs_integration_testhacsintegrationimpor_4_4', globals())
_load_split_part('_test_hacs_integration_testhacsintegrationimpor_5_5', globals())
_load_split_part('_test_hacs_integration_testhacsintegrationimpor_6_6', globals())
_load_split_part('_test_hacs_integration_testhacsintegrationimpor_7_7', globals())
class TestHacsIntegrationImportAndFlow(_TestHacsIntegrationImportAndFlowSplitMixin1, _TestHacsIntegrationImportAndFlowSplitMixin2, _TestHacsIntegrationImportAndFlowSplitMixin3, _TestHacsIntegrationImportAndFlowSplitMixin4, _TestHacsIntegrationImportAndFlowSplitMixin5, _TestHacsIntegrationImportAndFlowSplitMixin6, _TestHacsIntegrationImportAndFlowSplitMixin7, unittest.IsolatedAsyncioTestCase):
    pass


if __name__ == "__main__":
    unittest.main()
