"""Local grants and bounded transport for the Forge Asset Bank CLI."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import time
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

from .platform_check import _kill_windows_descendants
from .supervised_execution import MAX_TTL, Broker, ExecutionError, _credential_hash, _id

SCOPES = {
    "providers": "query", "search": "query", "preview": "query", "get": "query",
    "acquire": "download", "validate": "download", "promote": "import",
    "receipt": "query", "recordConsumption": "import",
}
REMOTE = "free-game-assets"
FORGE_ERRORS = frozenset("""
    PERMISSION_DENIED INVALID_REQUEST PROVIDER_NOT_FOUND PROVIDER_UNAVAILABLE
    NOT_FOUND HASH_MISMATCH TOO_LARGE QUARANTINED NOT_VALIDATED LICENSE_MISSING
    UNSUPPORTED_FORMAT ACQUISITION_NOT_SUPPORTED CONSUMPTION_CONFLICT
""".split())
MAX_REQUEST_BYTES = 8192
DEFAULT_RESPONSE_BYTES = 16_384
INHERITED_ENV = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL"}
REF = re.compile(r"[a-z][a-z0-9-]{1,31}:[^\x00-\x1f\x7f]{1,200}")
SHA = re.compile(r"[0-9a-f]{64}")
LOCAL_PATH = re.compile(r"""(?i)file:|[a-z]:[\\/]|\\\\|(?:^|[\s:=("'`<>{}\[\]])/""")
HTTP_PREFIX = re.compile(r"(?i)https?://")
RECEIPT_SCHEMA = "lia.asset-bank.receipt/1"


class AssetsError(Exception):
    def __init__(self, code: str, **details):
        super().__init__(code)
        self.error = {"code": code, **details}


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def decode(raw: bytes):
    from ..cli import _unique_json_object

    def invalid_constant(_):
        raise ValueError("Non-finite JSON constant")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object,
                      parse_constant=invalid_constant)


class AssetAuthority(Broker):
    """Asset permissions share the operator and consumer credentials of the Broker."""

    @staticmethod
    def _initialize_storage(connection):
        Broker._initialize_storage(connection)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS asset_grants (
                id TEXT NOT NULL,
                consumer TEXT NOT NULL REFERENCES consumers(name),
                capability TEXT NOT NULL CHECK(capability IN ('assets.query','assets.download','assets.import')),
                remote TEXT CHECK(remote IS NULL OR
                    (remote='free-game-assets' AND capability='assets.download')),
                expires_at REAL NOT NULL,
                PRIMARY KEY (id, capability)
            )
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS asset_grants_consumer
            ON asset_grants(consumer, capability, expires_at)
        """)

    def grant_assets(self, operator_token, consumer, scopes, ttl, remote):
        self.authorize_operator(operator_token)
        consumer = _id(consumer, "consumer")
        if (not scopes or len(set(scopes)) != len(scopes)
                or not set(scopes) <= set(SCOPES.values())
                or type(ttl) is not int or not 1 <= ttl <= MAX_TTL
                or (remote is not None and (remote != REMOTE or "download" not in scopes))):
            raise AssetsError("invalid-request")
        grant_id = uuid.uuid4().hex
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM consumers WHERE name=?", (consumer,)).fetchone() is None:
                raise AssetsError("not-found")
            now = time.time()
            expires = now + ttl
            db.execute("DELETE FROM asset_grants WHERE expires_at <= ?", (now,))
            db.executemany("INSERT INTO asset_grants VALUES (?, ?, ?, ?, ?)", (
                (grant_id, consumer, "assets." + scope, remote if scope == "download" else None, expires)
                for scope in scopes
            ))
        return {"grantId": grant_id, "consumer": consumer,
                "scopes": ["assets." + scope for scope in scopes], "expiresAt": expires,
                **({"remote": remote} if remote else {})}

    def revoke_assets(self, operator_token, grant_id):
        self.authorize_operator(operator_token)
        grant_id = _id(grant_id, "grantId")
        with self._transaction() as db:
            if not db.execute("DELETE FROM asset_grants WHERE id=?", (grant_id,)).rowcount:
                raise AssetsError("not-found")
        return {"grantId": grant_id, "revoked": True}

    def status_assets(self, operator_token):
        self.authorize_operator(operator_token)
        with self._transaction() as db:
            rows = db.execute("""
                SELECT id AS grantId, consumer, capability AS scope, remote, expires_at AS expiresAt
                FROM asset_grants WHERE expires_at > ? ORDER BY expires_at, id, capability
            """, (time.time(),)).fetchall()
        return {"grants": [dict(row) for row in rows]}

    def consumer(self, token):
        with self._transaction() as db:
            row = db.execute("SELECT name FROM consumers WHERE token_hash=?",
                             (_credential_hash(token),)).fetchone()
        if row is None:
            raise AssetsError("unauthorized")
        return row["name"]

    def permits(self, consumer, op, remote):
        with self._transaction() as db:
            row = db.execute("""
                SELECT 1 FROM asset_grants WHERE consumer=? AND capability=? AND expires_at > ?
                    AND (? IS NULL OR remote=?) LIMIT 1
            """, (consumer, "assets." + SCOPES[op], time.time(), remote, remote)).fetchone()
        return row is not None

    def audit(self, logs, event):
        # Serialize rotation across CLI processes that share the ledger and log.
        with self._transaction():
            logs.mkdir(parents=True, exist_ok=True)
            handler = _AuditHandler(logs / "asset-bank.log", maxBytes=512 * 1024,
                                    backupCount=3, encoding="utf-8")
            try:
                handler.emit(logging.makeLogRecord({"msg": compact(event), "levelno": logging.INFO}))
            finally:
                handler.close()


class _AuditHandler(RotatingFileHandler):
    def handleError(self, record):
        raise


@dataclass(frozen=True)
class ForgeConfig:
    forge_dir: Path
    node: str
    catalog: Path
    project_root: Path
    forge_home: Path
    remotos_permitidos: frozenset[str] = frozenset()
    timeout_s: float = 30
    max_resposta_bytes: int = DEFAULT_RESPONSE_BYTES

    @classmethod
    def load(cls, path: Path):
        try:
            with path.open("rb") as file:
                raw = file.read(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES:
                raise ValueError
            data = decode(raw)
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError, RecursionError):
            raise AssetsError("config_invalid") from None

        if not isinstance(data, dict) or set(data) - cls.__dataclass_fields__.keys():
            raise AssetsError("config_invalid")
        timeout = data.get("timeout_s", 30)
        limit = data.get("max_resposta_bytes", DEFAULT_RESPONSE_BYTES)
        remotes = data.get("remotos_permitidos", [])
        if (type(timeout) not in (int, float) or not 0 < timeout <= 3600
                or type(limit) is not int or not 256 <= limit <= 1_048_576
                or not isinstance(remotes, list) or any(remote != REMOTE for remote in remotes)):
            raise AssetsError("config_invalid")

        def value(key, fallback=None):
            item = data.get(key, fallback)
            if not isinstance(item, str) or not item.strip() or "\0" in item:
                raise AssetsError("config_invalid")
            return item

        paths = {
            "forge_dir": Path(value("forge_dir", os.environ.get("LIA_FORGE_DIR"))),
            "catalog": Path(value("catalog", os.environ.get("LIA_RESOURCE_CATALOG"))),
            "project_root": Path(value("project_root")),
            "forge_home": Path(value("forge_home")),
        }
        if not all(item.is_absolute() for item in paths.values()):
            raise AssetsError("config_invalid")
        executable = value("node", os.environ.get("LIA_NODE", "node"))
        return cls(**paths, node=executable, remotos_permitidos=frozenset(remotes),
                   timeout_s=timeout, max_resposta_bytes=limit)


def _request(envelope):
    if (not isinstance(envelope, dict) or set(envelope) != {"schemaVersion", "op", "token", "req"}
            or type(envelope["schemaVersion"]) is not int or envelope["schemaVersion"] != 1):
        raise AssetsError("invalid-request")
    op = envelope["op"]
    req = envelope["req"]
    if not isinstance(op, str) or op not in SCOPES or not isinstance(req, dict):
        raise AssetsError("invalid-request")

    confirmation = {"sha256", "consumer", "engineVersion", "importConfig", "result", "counts"}
    fields = {
        "providers": set(), "search": {"text", "filters", "limit", "cursor"},
        "preview": {"ref"}, "get": {"ref", "sha256"},
        "acquire": {"ref", "expectedSha256"}, "validate": {"sha256", "verbosity"},
        "promote": {"sha256"}, "receipt": {"sha256", "importConfigHash"},
        "recordConsumption": confirmation | {"evidenceSha256"},
    }
    required = {
        "preview": {"ref"}, "acquire": {"ref"}, "validate": {"sha256"}, "promote": {"sha256"},
        "receipt": {"sha256"}, "recordConsumption": confirmation,
    }
    if (req.keys() - fields[op] or (op in required and required[op] - req.keys())
            or (op == "get" and len(req) != 1)):
        raise AssetsError("invalid-request")
    for field, pattern in (("ref", REF), ("sha256", SHA), ("expectedSha256", SHA),
                           ("importConfigHash", SHA), ("evidenceSha256", SHA)):
        if field in req and (not isinstance(req[field], str) or not pattern.fullmatch(req[field])):
            raise AssetsError("invalid-request")
    if "verbosity" in req and req["verbosity"] not in ("min", "full"):
        raise AssetsError("invalid-request")

    if op == "recordConsumption":
        # Forge owns validation and canonicalization of the Unreal configuration.
        pending = [req]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                if value.keys() & {"grant", "scopes", "authority"}:
                    raise AssetsError("invalid-request")
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)

    req = dict(req)
    provider = req.get("ref", "").partition(":")[0]
    if op == "search":
        limit = req.get("limit", 10)
        if (type(limit) is not int or limit < 1 or not isinstance(req.get("text", ""), str)
                or len(req.get("text", "")) > 200 or not isinstance(req.get("cursor", ""), str)):
            raise AssetsError("invalid-request")
        filters = req.get("filters", {})
        text_fields = {"kind", "format", "provider", "licenseStatus", "license"}
        if (not isinstance(filters, dict) or filters.keys() - (text_fields | {"cached", "tags"})
                or any(not isinstance(filters[key], str) for key in filters.keys() & text_fields)
                or type(filters.get("cached", False)) is not bool
                or not isinstance(filters.get("tags", []), list)
                or any(not isinstance(tag, str) for tag in filters.get("tags", []))):
            raise AssetsError("invalid-request")
        req["limit"] = min(limit, 25)
        provider = filters.get("provider")
    try:
        serialized = compact(req)
    except (ValueError, RecursionError):
        raise AssetsError("invalid-request") from None
    if len(serialized) > MAX_REQUEST_BYTES:
        raise AssetsError("invalid-request")
    return op, serialized, provider == REMOTE


def _local_path(value):
    # An HTTP scheme delimiter is public, but its URL can still contain a local path.
    return LOCAL_PATH.search(HTTP_PREFIX.sub("https@", value))


def _shape(scalars, **nested):
    return dict.fromkeys(scalars.split()) | nested


_ITEM = _shape("ref name kind licenseStatus provider format bytes license cached sha256")
_PROVIDER = _shape("id title kind available experimental reason")
_PREVIEW = _shape("ref name kind licenseStatus format bytes license attribution url", summary=_shape(
    "triangles meshes materials textures width height alpha colorSpaceHint", size_m=[None]))
_PROVENANCE = _shape("origin sourceId license licenseStatus acquiredAt sha256 bytes url attribution "
                     "termsUrl redistribute aiGenerated providerSha256 notes")
_REPORT = _shape("state passed", checks=[_shape("id status code detail")], reasons=[None],
                 importHints=_shape("", textures=[_shape("image role srgb compression")],
                                    model=_shape("unitScaleFactor upAxis importUniformScale"),
                                    texture=_shape("role usage srgb compression alpha")))
_PROMOTION = _shape("assetId version path deduplicated")
_AUTHORITY = _shape("source grantedBy", scopesUsed=[None])
_CONSUMPTION = _shape(
    "consumer engineVersion result confirmedBy at evidenceSha256",
    importConfig=_shape("sha256", summary=dict), counts=dict,
)
_OUTPUT = {
    "providers": _shape("", providers=[_PROVIDER]),
    "search": _shape("next", items=[_ITEM], unavailable=[_shape("provider code")]),
    "preview": _PREVIEW,
    "acquire": _shape("ref sha256 bytes state deduplicated",
                      revision=_shape("assetKey number previousSha256")),
    "validate": _REPORT | _shape("sha256"),
    "promote": _PROMOTION | _shape("sha256"),
    "get": _shape("sha256 state", provenance=[_PROVENANCE], validation=_REPORT, promoted=_PROMOTION,
                  revisions=[_shape("number sha256 at")]),
    "receipt": _shape(
        "v schema", origin=_shape("provider ref url"), license=_shape("id status redistribute attribution"),
        content=_shape("sha256 bytes format filename"),
        validation=_shape("state", checks=[_shape("id status code")], validatorVersions=dict),
        compat=_shape("profile derivativeSha256", removed=[None]), importHints=_REPORT["importHints"],
        authority=_AUTHORITY, acquisition=_shape("at"), consumption=_CONSUMPTION,
    ),
    "recordConsumption": _shape("v sha256", consumption=_CONSUMPTION, authority=_AUTHORITY),
}
_REQUIRED_OUTPUT = {
    "providers": ("providers",), "search": ("items",), "preview": ("ref", "name", "kind", "licenseStatus"),
    "acquire": ("ref", "sha256", "bytes", "state", "revision"),
    "validate": ("sha256", "state", "passed", "checks"),
    "promote": ("sha256", "assetId", "version", "path"),
    "get": ("sha256", "state", "provenance", "revisions"),
    "receipt": ("schema", "origin", "license", "content", "validation", "compat", "authority", "acquisition"),
    "recordConsumption": ("sha256", "consumption", "authority"),
}
_DROPPED = object()


def _project(value, shape):
    if shape is dict and isinstance(value, dict):
        # Receipt maps have dynamic names and portable scalar values.
        items = ((key, _project(item, None)) for key, item in value.items() if not _local_path(key))
        return {key: item for key, item in items if item is not _DROPPED}
    if isinstance(shape, dict) and isinstance(value, dict):
        entries = ((key, _project(value[key], child)) for key, child in shape.items() if key in value)
        return {key: item for key, item in entries if item is not _DROPPED}
    if isinstance(shape, list) and isinstance(value, list):
        items = (_project(item, shape[0]) for item in value)
        return [item for item in items if item is not _DROPPED]
    if shape is None:
        if isinstance(value, str) and not _local_path(value):
            return value
        if value is None or type(value) in (bool, int):
            return value
        if type(value) is float and abs(value) != float("inf"):
            return value
    return _DROPPED


def _fit(op, result, limit):
    reply = {"ok": True, "op": op, "result": result}
    if len(compact(reply)) <= limit:
        return reply

    # Keep identifiers and counts on a small response, then fit leading list entries.
    reduced = {key: value for key, value in result.items()
               if key in {"ref", "sha256", "state", "licenseStatus", "bytes", "assetId", "version", "passed"}}
    reply.update(result=reduced, truncated=True, omitted=0)
    for key, value in result.items():
        if key in reduced:
            continue
        if isinstance(value, list):
            reduced[key] = []
            reply["omitted"] += len(value)
        else:
            reply["omitted"] += 1
    for key in reversed(tuple(reduced)):
        if len(compact(reply)) > limit:
            value = reduced.pop(key)
            if value != []:
                reply["omitted"] += 1
    size = len(compact(reply))
    for key, items in result.items():
        if key not in reduced or not isinstance(items, list):
            continue
        for item in items:
            omitted = reply["omitted"] - 1
            growth = len(compact(item)) + bool(reduced[key])
            growth += len(str(omitted)) - len(str(reply["omitted"]))
            if size + growth > limit:
                break
            reduced[key].append(item)
            reply["omitted"] = omitted
            size += growth
    return reply


def _stop(process):
    if os.name == "nt":
        # taskkill also handles Windows trees when the parent exits during cleanup.
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                           timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            _kill_windows_descendants(process.pid)
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait()


def _capture(command, config):
    env = {key: value for key, value in os.environ.items() if key.upper() in INHERITED_ENV}
    process = subprocess.Popen(
        command, env=env, cwd=config.forge_dir, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        start_new_session=os.name != "nt", bufsize=0,
    )
    output = Queue(maxsize=1)

    def read():
        with process.stdout as stdout:
            try:
                data = bytearray()
                limit = config.max_resposta_bytes + 1
                while len(data) < limit:
                    chunk = stdout.read(limit - len(data))
                    if not chunk:
                        break
                    data.extend(chunk)
                output.put(data)
            except OSError as error:
                output.put(error)

    reader = Thread(target=read, daemon=True)
    deadline = time.monotonic() + config.timeout_s
    try:
        reader.start()
        raw = output.get(timeout=max(0, deadline - time.monotonic()))
        if isinstance(raw, OSError):
            raise raw
        if len(raw) > config.max_resposta_bytes:
            raise AssetsError("forge_response_too_large", truncated=True, bytesRead=len(raw))
        return process.wait(timeout=max(0, deadline - time.monotonic())), raw
    except (Empty, subprocess.TimeoutExpired):
        _stop(process)
        raise AssetsError("forge_timeout") from None
    except BaseException:
        _stop(process)
        raise


def _invoke(config, op, req, remote):
    script = config.forge_dir / "scripts" / "asset-bank.mjs"
    node = shutil.which(config.node)
    if not node or not script.is_file() or Path(node).suffix.lower() in {".bat", ".cmd"}:
        raise AssetsError("forge_unavailable")
    command = [str(Path(node).resolve()), str(script), op, "--allow", SCOPES[op],
               "--home", str(config.forge_home), "--project", str(config.project_root),
               "--catalog", str(config.catalog)]
    if remote:
        command.extend(("--remote", REMOTE))
    command.extend(("--json", req))
    try:
        status, raw = _capture(command, config)
    except OSError:
        raise AssetsError("forge_unavailable") from None
    lines = raw.splitlines()
    try:
        payload = decode(lines[0]) if len(lines) == 1 else None
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict) or type(payload.get("v")) is not int or payload["v"] != 1:
        raise AssetsError("forge_response_invalid")
    if status != 0 or "error" in payload:
        error = payload.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if status in (1, 2) and isinstance(code, str) and code in FORGE_ERRORS:
            details = {"op": op, "forgeCode": code}
            if code == "PERMISSION_DENIED":
                details["required"] = "assets." + SCOPES[op]
            raise AssetsError(code.lower(), **details)
        raise AssetsError("forge_response_invalid")
    shape = _OUTPUT[op]
    if (op == "receipt" and payload.get("schema") != RECEIPT_SCHEMA
            or any(key not in payload or not _matches(payload[key], shape[key])
                   for key in _REQUIRED_OUTPUT[op])):
        raise AssetsError("forge_response_invalid")
    return _fit(op, _project(payload, shape), config.max_resposta_bytes)


def _matches(value, shape):
    if isinstance(shape, dict):
        return isinstance(value, dict)
    if isinstance(shape, list):
        return isinstance(value, list)
    return type(value) in (str, int)


@contextmanager
def _writer_lock(path):
    # Forge coordinates its writers within one Node process. Separate Hub calls
    # use separate processes, so serialize mutations for this Hub authority.
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise AssetsError("forge_busy") from None
        yield


class AssetGateway:
    def __init__(self, authority, logs, load_config):
        self.authority = authority
        self.logs = logs
        self.load_config = load_config

    def call(self, read_envelope):
        started = time.monotonic()
        consumer = op = scope = None
        admitted = False
        try:
            envelope = read_envelope()
            candidate = envelope.get("op") if isinstance(envelope, dict) else None
            if isinstance(candidate, str) and candidate in SCOPES:
                op, scope = candidate, "assets." + SCOPES[candidate]
            op, req, remote = _request(envelope)
            consumer = self.authority.consumer(envelope["token"])
            denied = AssetsError("permission_denied", required=scope, op=op)
            remote_grant = REMOTE if remote else None
            if ((remote and op != "acquire") or not self.authority.permits(consumer, op, remote_grant)):
                raise denied
            config = self.load_config()
            if remote and REMOTE not in config.remotos_permitidos:
                raise denied

            lock = (_writer_lock(self.authority.db.with_name("asset-bank-writer.lock"))
                    if SCOPES[op] != "query" else nullcontext())
            with lock:
                if not self.authority.permits(consumer, op, remote_grant):
                    raise denied
                admitted = True
                reply = _invoke(config, op, req, remote)
        except AssetsError as exc:
            reply = {"ok": False, "error": exc.error}
        except ExecutionError as exc:
            reply = {"ok": False, "error": {"code": exc.code}}
        except (OSError, sqlite3.Error):
            reply = {"ok": False, "error": {"code": "unavailable"}}

        self.authority.audit(self.logs, {
            "consumer": consumer, "op": op, "scope": scope,
            "decision": "allowed" if admitted else "denied",
            "code": "ok" if reply["ok"] else reply["error"]["code"],
            "durationMs": round((time.monotonic() - started) * 1000),
        })
        return reply
