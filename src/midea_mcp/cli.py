"""Administrative CLI for Phase 0, imports, backups, and diagnostics."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from .errors import MideaMcpError
from .importers import import_ha_v3_path
from .runtime import build_runtime


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="midea-mcp",
        description="Midea AC MCP Phase 0 and credential administration",
    )
    parser.add_argument("--debug", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    phase0 = commands.add_parser("phase0", help="Scan LAN and run read-only diagnostics")
    phase0.add_argument(
        "--target",
        help="Optional device IP or broadcast address, e.g. 192.168.1.255",
    )
    phase0.add_argument(
        "--output",
        type=Path,
        help="Optional JSON report path",
    )

    import_ha = commands.add_parser(
        "import-ha",
        help="Import a V3 AC JSON, midea_ac_lan directory, or core.config_entries",
    )
    import_ha.add_argument("path", type=Path)

    backup = commands.add_parser(
        "backup-credentials",
        help="Export a passphrase-encrypted Token/Key backup",
    )
    backup.add_argument("path", type=Path)

    restore = commands.add_parser(
        "restore-credentials",
        help="Merge a passphrase-encrypted Token/Key backup",
    )
    restore.add_argument("path", type=Path)

    cloud = commands.add_parser(
        "sync-cloud",
        help="Sync cloud AC identities and try the retiring legacy Token API",
    )
    cloud.add_argument(
        "--no-fetch-credentials",
        action="store_true",
        help="Only sync inventory",
    )

    commands.add_parser("list", help="List registered logical devices")

    diagnose = commands.add_parser("diagnose", help="Run a read-only device diagnosis")
    diagnose.add_argument("device_id")
    return parser


async def _phase0(target: str | None) -> dict[str, Any]:
    runtime = build_runtime()
    discovery = await runtime.orchestrator.discover_lan_devices(target)
    diagnostics = []
    for device in runtime.registry.list():
        diagnostics.append(await runtime.orchestrator.diagnose_device(device.id))
    return {
        "phase": 0,
        "discovery": discovery,
        "registered_devices": len(runtime.registry.list()),
        "diagnostics": diagnostics,
        "write_test_performed": False,
        "next_step": (
            "Import the matching HA V3 JSON if credentials are missing, then explicitly "
            "call set_device_state for power/mode/temperature acceptance tests."
        ),
    }


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    runtime = build_runtime()
    if args.command == "phase0":
        report = await _phase0(args.target)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(report, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return report
    if args.command == "import-ha":
        imported = import_ha_v3_path(
            args.path.resolve(),
            runtime.registry,
            runtime.secrets,
        )
        return {
            "imported": len(imported),
            "device_ids": imported,
            "credentials": "encrypted",
        }
    if args.command == "backup-credentials":
        passphrase = getpass.getpass("Backup passphrase (minimum 12 characters): ")
        confirmation = getpass.getpass("Repeat backup passphrase: ")
        if passphrase != confirmation:
            raise MideaMcpError("Passphrases do not match")
        count = runtime.secrets.export_backup(args.path.resolve(), passphrase)
        return {"exported": count, "path": str(args.path.resolve())}
    if args.command == "restore-credentials":
        passphrase = getpass.getpass("Backup passphrase: ")
        count = runtime.secrets.import_backup(args.path.resolve(), passphrase)
        return {"restored": count}
    if args.command == "sync-cloud":
        account = os.environ.get("MIDEA_ACCOUNT", "")
        password = os.environ.get("MIDEA_PASSWORD", "")
        cloud_name = os.environ.get("MIDEA_CLOUD_NAME", "美的美居")
        return await runtime.orchestrator.sync_cloud_inventory(
            account,
            password,
            cloud_name,
            fetch_credentials=not args.no_fetch_credentials,
        )
    if args.command == "list":
        devices = runtime.orchestrator.list_devices()
        return {"count": len(devices), "devices": devices}
    if args.command == "diagnose":
        return await runtime.orchestrator.diagnose_device(args.device_id)
    raise MideaMcpError(f"Unknown command: {args.command}")


def main() -> None:
    """CLI entry point."""
    parser = _parser()
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    try:
        result = asyncio.run(_run(args))
    except (MideaMcpError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        sys.exit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

