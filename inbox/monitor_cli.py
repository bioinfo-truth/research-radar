"""Run subscription checks or register research monitoring over MCP stdio."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .monitor import INTERESTS, KINDS, Monitor
from .store import FIELDS, Store
from .standards_review import SOURCES as STANDARD_SOURCES, now as standard_timestamp

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
STRING = {"type": "string"}
INTEGER = {"type": "integer", "minimum": 0}
STANDARD_SUCCESS = ("baseline", "unchanged", "changed")


def object_schema(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


RULE_FIELDS = {"all": {"type": "array", "items": STRING}, "reason": STRING}
PROFILE_SCHEMA = object_schema({
    "name": STRING, "expected_version": INTEGER,
    "rules": {"type": "array", "items": object_schema(
        dict(RULE_FIELDS, category={"enum": list(INTERESTS)}), list(RULE_FIELDS))},
    "exclusions": {"type": "array", "items": object_schema(RULE_FIELDS, list(RULE_FIELDS)),
                   "description": "Matching exclusions take precedence. Omit to preserve them or pass [] to clear."},
}, ["name", "rules", "expected_version"])
SOURCE_SCHEMA = object_schema({
    "id": STRING, "kind": {"enum": list(KINDS)}, "name": STRING, "locator": STRING,
    "start": {"type": "string", "format": "date"}, "enabled": {"type": "boolean"},
    "expected_revision": INTEGER,
}, ["id", "kind", "name", "locator", "start", "expected_revision"])
TOPIC_FIELDS = {field: STRING for field in FIELDS}
TOPIC_ID = {"type": "integer", "minimum": 1}
SEED_WRITE_FIELDS = {"topic_id": TOPIC_ID, "expected_version": TOPIC_ID, "request_key": STRING}
TOOLS = [
    {"name": "topic_register", "description":
     "Owner only: register a topic with a stable request key; retry the same key and configuration safely.",
     "inputSchema": object_schema(dict(TOPIC_FIELDS, request_key=STRING), ["request_key", *FIELDS])},
    {"name": "topic_read", "description": "Owner only: read topic configurations and revision history.",
     "inputSchema": object_schema({"topic_id": TOPIC_ID}, [])},
    {"name": "topic_revise", "description": "Owner only: replace configuration using the current revision.",
     "inputSchema": object_schema(dict(TOPIC_FIELDS, topic_id=TOPIC_ID, expected_version=TOPIC_ID),
                                  ["topic_id", "expected_version", *FIELDS])},
    {"name": "topic_seed_register", "description":
     "Owner only: register an untracked seed in the selected topic's current version. "
     "Supply PMID or DOI and a stable request key; does not schedule collection.",
     "inputSchema": object_schema(dict(SEED_WRITE_FIELDS, pmid=STRING, doi=STRING, title=STRING,
                                      direction=STRING, reason=STRING, url=STRING),
                                  [*SEED_WRITE_FIELDS, "title", "direction", "reason"])},
    {"name": "topic_seed_read", "description":
     "Owner only: read the selected topic's current version, seeds and tracking markers.",
     "inputSchema": object_schema({"topic_id": TOPIC_ID}, ["topic_id"])},
    {"name": "topic_seed_set_tracking", "description":
     "Owner only: explicitly enable or disable a current seed's tracking marker, without scheduling collection. "
     "Supply a new request key per decision and a tracking reason when enabling.",
     "inputSchema": object_schema(dict(SEED_WRITE_FIELDS, seed_id=TOPIC_ID, tracking={"type": "boolean"},
                                      tracking_reason=STRING),
                                  [*SEED_WRITE_FIELDS, "seed_id", "tracking"])},
    {"name": "monitor_status", "description": "Read current and historical profiles, sources, and recent receipts.",
     "inputSchema": object_schema({}, [])},
    {"name": "monitor_save_profile", "description": "Save a profile revision and reevaluate observed content.",
     "inputSchema": PROFILE_SCHEMA},
    {"name": "monitor_save_source", "description":
     "Register or update a journal ISSN or authorized WeChat export subscription. Use revision 0 for a new source.",
     "inputSchema": SOURCE_SCHEMA},
    {"name": "monitor_assessments", "description":
     "Read observed content with matching and exclusion reasons for a profile version. Page with next_before_id.",
     "inputSchema": object_schema({"version": {"type": "integer", "minimum": 1},
                                   "before_id": {"type": "integer", "minimum": 1},
                                   "excluded_only": {"type": "boolean"}}, [])},
]


def _result(result, *, error=False):
    return {"isError": error, "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}


def _rpc_error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def serve_mcp(monitor, reader=sys.stdin, writer=sys.stdout):
    if monitor.store.read_only:
        raise ValueError("MCP requires the locally authorized owner database.")

    def register(request_key, name, scope, criteria, query, start, end):
        return monitor.store.register_topic(request_key, locals())

    def revise(topic_id, expected_version, name, scope, criteria, query, start, end):
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("请提供当前配置版本。")
        scoped = monitor.store.for_topic(topic_id)
        return {"topic_id": topic_id, "version": scoped.save(locals(), expected_version=expected_version)}

    def seed_register(topic_id, **arguments):
        return monitor.store.for_topic(topic_id).register_seed(**arguments)

    def seed_read(topic_id):
        return monitor.store.for_topic(topic_id).read_topic_seeds()

    def seed_set_tracking(topic_id, **arguments):
        return monitor.store.for_topic(topic_id).change_seed_tracking(**arguments)

    handlers = {"topic_register": register, "topic_read": monitor.store.topic_configurations,
                "topic_revise": revise, "topic_seed_register": seed_register, "topic_seed_read": seed_read,
                "topic_seed_set_tracking": seed_set_tracking,
                "monitor_status": monitor.status, "monitor_save_profile": monitor.save_profile,
                "monitor_save_source": monitor.save_source, "monitor_assessments": monitor.assessments}
    negotiated = False
    for line in reader:
        try:
            request = json.loads(line)
        except ValueError:
            print(json.dumps(_rpc_error(None, -32700, "Invalid JSON.")), file=writer, flush=True)
            continue
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(
                request.get("method"), str) or ("id" in request and type(request["id"]) not in (int, str)):
            print(json.dumps(_rpc_error(None, -32600, "Invalid request.")), file=writer, flush=True)
            continue
        if "id" not in request:
            continue
        request_id, method = request["id"], request["method"]
        params = request.get("params", {})
        base = {"jsonrpc": "2.0", "id": request_id}
        if not isinstance(params, dict):
            response = _rpc_error(request_id, -32602, "Expected object parameters.")
        elif method == "initialize" and not negotiated and isinstance(params.get("protocolVersion"), str):
            version = params["protocolVersion"]
            response = dict(base, result={"protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
                                          "capabilities": {"tools": {}},
                                          "serverInfo": {"name": "research-radar", "version": "1.0"}})
            negotiated = True
        elif method == "ping":
            response = dict(base, result={})
        elif not negotiated:
            response = _rpc_error(request_id, -32600, "Initialize before calling tools.")
        elif method == "tools/list":
            response = dict(base, result={"tools": TOOLS})
        elif method == "tools/call":
            handler = handlers.get(params.get("name")) if isinstance(params.get("name"), str) else None
            arguments = params.get("arguments", {})
            if handler is None or not isinstance(arguments, dict):
                response = _rpc_error(request_id, -32602, "Unknown tool or invalid arguments.")
            else:
                try:
                    result = _result(handler(**arguments))
                except (ValueError, TypeError) as error:
                    result = _result({"error": str(error)}, error=True)
                except sqlite3.Error:
                    result = _result({"error": "Monitor database operation failed."}, error=True)
                response = dict(base, result=result)
        else:
            response = _rpc_error(request_id, -32601, "Method not found.")
        print(json.dumps(response, ensure_ascii=False), file=writer, flush=True)


def check_all_standards(monitor):
    started_at = standard_timestamp()
    results = []
    for source_id, source in STANDARD_SOURCES.items():
        result = {"source_id": source_id, "detail_path": source.detail_path}
        try:
            receipt = monitor.run_standard(source_id)
        except Exception as error:
            # A runner error may occur before or after a write. Do not invent a receipt.
            result.update(state="check_error", error=type(error).__name__, receipt=None)
        else:
            result.update(state=receipt["state"], receipt=receipt)
        results.append(result)

    succeeded = sum(result["state"] in STANDARD_SUCCESS for result in results)
    failed = len(results) - succeeded
    if failed == 0:
        status = "succeeded"
    elif succeeded:
        status = "partial_failure"
    else:
        status = "failed"
    return dict(status=status, started_at=started_at, finished_at=standard_timestamp(),
                succeeded=succeeded, failed=failed, results=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mcp")
    commands.add_parser("status")
    standard = commands.add_parser("standard-check", help="check registered publisher directory snapshots")
    standard_selection = standard.add_mutually_exclusive_group(required=True)
    standard_selection.add_argument("--source", choices=tuple(STANDARD_SOURCES))
    standard_selection.add_argument("--all", action="store_true", help="check all registered standard sources")
    run = commands.add_parser("check")
    selection = run.add_mutually_exclusive_group(required=True)
    selection.add_argument("--source")
    selection.add_argument("--kind", choices=KINDS)
    run.add_argument("--until", help="exclusive UTC day boundary for a single source")
    run.add_argument("--wechat-dir", type=Path)
    options = parser.parse_args()
    path = options.db.expanduser().resolve()
    if not path.parent.is_dir():
        parser.error("Create the private database directory first.")
    monitor = Monitor(Store(path))
    if options.command == "mcp":
        serve_mcp(monitor)
        return 0
    if options.command == "status":
        print(json.dumps(monitor.status(), ensure_ascii=False))
        return 0
    if options.command == "standard-check":
        if options.all:
            summary = check_all_standards(monitor)
            print(json.dumps(summary, ensure_ascii=False))
            return int(summary["status"] != "succeeded")
        try:
            receipt = monitor.run_standard(options.source)
        except ValueError as error:
            parser.error(str(error))
        print(json.dumps(receipt, ensure_ascii=False))
        return int(receipt["state"] not in STANDARD_SUCCESS)
    if options.until and not options.source:
        parser.error("--until requires --source")
    try:
        if options.source:
            results = [monitor.run_source(options.source, until=options.until, wechat_root=options.wechat_dir)]
        else:
            results = monitor.run_kind(options.kind, wechat_root=options.wechat_dir)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(results, ensure_ascii=False))
    return int(not results or any(
        row["state"] not in ("succeeded", "up_to_date")
        and not (row["state"] == "superseded" and row["committed_run_id"] is not None)
        for row in results))


if __name__ == "__main__":
    sys.exit(main())
