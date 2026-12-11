"""Operator and consumer commands for the local Asset Bank gateway."""
from __future__ import annotations

import argparse
import sqlite3
import sys

from .adapters.asset_bank_gateway import (
    MAX_REQUEST_BYTES, AssetAuthority, AssetGateway, AssetsError, ForgeConfig, compact, decode,
)
from .adapters.paths_resolver import resolve_locations
from .adapters.supervised_execution import ExecutionError


def _assets_parser(sub):
    command = sub.add_parser("assets", help="consulta e recuperação supervisionadas de assets")
    actions = command.add_subparsers(dest="assets_cmd", required=True)
    call = actions.add_parser("call", help="lê uma chamada do consumidor pelo stdin")
    call.add_argument("--compact", action="store_true", help="compatibilidade, a saída sempre é compacta")
    # Recognize the retired options in both positions to return a JSON error.
    for parser in (command, call):
        parser.add_argument("--config", "--forge-dir", dest="config_override", nargs="?",
                            const=True, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    grant = actions.add_parser("grant", help="operador: concede escopos ao consumidor")
    grant.add_argument("consumer")
    grant.add_argument("--scope", required=True)
    grant.add_argument("--ttl", required=True, type=int)
    grant.add_argument("--remote", choices=["free-game-assets"])
    actions.add_parser("revoke", help="operador: revoga uma concessão").add_argument("grant_id")
    actions.add_parser("status", help="operador: lista concessões ativas")
    command.set_defaults(func=cmd_assets)


def _read_request():
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise AssetsError("invalid-request")
    try:
        return decode(raw)
    except (ValueError, RecursionError):
        raise AssetsError("invalid-request") from None


def cmd_assets(args):
    if hasattr(args, "config_override"):
        print(compact({"ok": False, "error": {"code": "config_override_not_allowed"}}))
        return 1

    locations = resolve_locations(args.home)
    authority = AssetAuthority(locations.home / "SupervisedExecution")
    try:
        if args.assets_cmd == "call":
            def load_config():
                return ForgeConfig.load(locations.home / "config" / "asset-bank.json")

            reply = AssetGateway(authority, locations.logs, load_config).call(_read_request)
        else:
            request = _read_request()
            if not isinstance(request, dict) or set(request) != {"operatorToken"}:
                raise AssetsError("invalid-request")
            operator = request["operatorToken"]
            if args.assets_cmd == "grant":
                result = authority.grant_assets(operator, args.consumer, args.scope.split(","),
                                                args.ttl, args.remote)
            elif args.assets_cmd == "revoke":
                result = authority.revoke_assets(operator, args.grant_id)
            else:
                result = authority.status_assets(operator)
            reply = {"ok": True, "result": result}
    except AssetsError as exc:
        reply = {"ok": False, "error": exc.error}
    except ExecutionError as exc:
        reply = {"ok": False, "error": {"code": exc.code}}
    except (OSError, sqlite3.Error):
        reply = {"ok": False, "error": {"code": "unavailable"}}
    print(compact(reply))
    return 0 if reply["ok"] else 1
