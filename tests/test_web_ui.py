"""End-to-end HTTP tests for Web UI (:18090), API CRUD, and secret redaction."""
from __future__ import annotations

from xiaomi_mesh._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import gzip
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from xiaomi_mesh import __version__
from xiaomi_mesh import web_ui as web_ui_mod
from xiaomi_mesh.__main__ import parse_args
from xiaomi_mesh.app import BridgeApp
from xiaomi_mesh.mesh_crypto import MeshDevice
from xiaomi_mesh.web_ui import create_web_server, start_web_thread


_load_split_part('_test_web_ui_testwebui_1_1', globals())
_load_split_part('_test_web_ui_testwebui_2_2', globals())
class TestWebUi(_TestWebUiSplitMixin1, _TestWebUiSplitMixin2, unittest.IsolatedAsyncioTestCase):
    pass


if __name__ == "__main__":
    unittest.main()
