"""CLI entrypoint (`python -m xiaomi_mesh`)."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import sys

from . import __version__
from .app import BridgeApp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="esphome-xiaomi-mesh",
        description="Bridge Xiaomi BLE Mesh 1.0/2.0 & MiBeacon via ESPHome Bluetooth Proxies",
    )
    p.add_argument(
        "-c",
        "--config",
        default=os.environ.get("EXM_CONFIG", "/data/config.json"),
        help="Path to 0600 JSON config file (default: $EXM_CONFIG or /data/config.json)",
    )
    p.add_argument("--web-host", default=os.environ.get("EXM_WEB_HOST", ""), help="Override Web UI host")
    p.add_argument("--web-port", type=int, default=int(os.environ.get("EXM_WEB_PORT") or "0"), help="Override Web UI port")
    p.add_argument("--no-web", action="store_true", help="Disable built-in Web UI")
    p.add_argument(
        "--local-ble",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable local host Bluetooth adapter via bleak (default: from config / $EXM_LOCAL_BLE)",
    )
    p.add_argument(
        "--ble-adapter",
        default=os.environ.get("EXM_BLE_ADAPTER", ""),
        help="Local Bluetooth adapter name, e.g. hci0 (default: $EXM_BLE_ADAPTER or auto)",
    )
    p.add_argument(
        "--log-level",
        default=(os.environ.get("EXM_LOG_LEVEL") or "info").lower(),
        choices=["debug", "info", "warning", "error"],
        help="Logging level (default: $EXM_LOG_LEVEL or info)",
    )
    p.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging (alias for --log-level debug)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


async def _run(args: argparse.Namespace) -> None:
    app = BridgeApp(args.config)
    if args.web_host:
        app.store.config["web"]["host"] = args.web_host
    if args.web_port > 0:
        app.store.config["web"]["port"] = args.web_port
    enable_local_ble = args.local_ble
    if enable_local_ble is None:
        env_lb = os.environ.get("EXM_LOCAL_BLE", "").strip().lower()
        if env_lb in ("1", "true", "yes", "on"):
            enable_local_ble = True
        elif env_lb in ("0", "false", "no", "off"):
            enable_local_ble = False
    if args.ble_adapter:
        app.store.config.setdefault("local_ble", {})["adapter"] = str(args.ble_adapter).strip()

    stop_evt = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_evt.set)

    await app.start(enable_web=not args.no_web, enable_local_ble=enable_local_ble)
    try:
        await stop_evt.wait()
    finally:
        await app.stop()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    lvl_name = "DEBUG" if args.verbose else str(args.log_level or "info").upper()
    level = getattr(logging, lvl_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
