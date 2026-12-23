"""MIoT-Spec v2 catalog, dynamic resolver & BLE Mesh entity mapper.

Maps multi-brand MIoT & SIG BLE Mesh models to `MiotDeviceSpec` definitions across
primary entities, wireless events, settings, and diagnostic telemetry via:
  1. Compile-time Rust `.rodata` offline BLE Mesh catalog (`xiaomi_mesh_native`).
  2. Local persistent cache (disk JSON or Home Assistant `Store`).
  3. On-demand HTTPS fetch from `https://miot-spec.org/miot-spec-v2/`.
"""
from __future__ import annotations

from xiaomi_mesh._split_loader import load_split_part as _load_split_part


import collections
import contextlib
import json
import logging
import math
import os
import re
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

try:
    import orjson as _orjson

    _json_loads = _orjson.loads
except ImportError:  # pragma: no cover
    _json_loads = json.loads

try:
    from ._native_loader import load_native
except ImportError:
    from ..core._native_loader import load_native
_load_split_part('_miot_spec_part_1', globals())

try:
    from .remote_catalog import fetch_remote_model_entry
except ImportError:
    from ..core._remote_catalog import fetch_remote_model_entry
_load_split_part('_miot_spec_part_2', globals())
_load_split_part('_miot_spec_part_3', globals())
_load_split_part('_miot_spec_part_4', globals())
_load_split_part('_miot_spec_part_5', globals())
_load_split_part('_miot_spec_part_6', globals())
_load_split_part('_miot_spec_part_7', globals())
