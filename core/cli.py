"""Headless CLI / CI runner untuk OpenCLAWN (stdlib argparse + asyncio)."""

import argparse
import asyncio
import json
import sys
import uuid
from dataclasses import replace

from core.agent_loop import AgentConfig, AgentLoop
from core.audit_anchor import verify_against_anchors
from core.audit_chain import AuditChain
from core.trajectory_eval import TrajectoryEvaluator, load_eval_suite
from infra.config import CONFIG
from infra.database import create_database_manager
from roles.contracts import CONTRACT_REGISTRY
from roles.registry import available_roles
from security.policy_engine import evaluate_tool_policy


def _parse_contract(role: str, text: str) -> tuple[bool, dict | None, str | None]:
    contract_cls = CONTRACT_REGISTRY.get(role)
    if contract_cls is None:
        return True, None, None
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            raw = "\n".join(lines[1:-1]).strip()
    try:
        parsed = contract_cls.model_validate_json(raw)
        return True, parsed.model_dump(), None
    except Exception as exc:  # noqa: BLE001 — return validation error cleanly
        return False, None, str(exc)


async def _cmd_run(args: argparse.Namespace) -> int:
    if args.role not in available_roles():
        err = {"ok": False, "error": f"unknown role: '{args.role}'"}
        print(json.dumps(err) if args.json else err["error"], file=sys.stderr)
        return 1

    cfg = replace(CONFIG, db_path=args.db or CONFIG.db_path)
    db = create_database_manager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    try:
        session_id = args.session_id or f"cli-{uuid.uuid4().hex[:12]}"
        agent = AgentLoop(
            AgentConfig(
                role=args.role,
                session_id=session_id,
                autopilot=True,
                workspace_override=args.workdir or None,
            ),
            db=db,
            config=cfg,
        )
        tokens: list[str] = []
        tool_calls: list[dict] = []
        usage: dict = {}
        event_id = None
        async for ev in agent.run(args.prompt):
            if ev.type == "token":
                tokens.append(ev.text)
            elif ev.type == "status" and ev.text.startswith("tool"):
                tool_calls.append({"status": ev.text, "detail": ev.detail})
            elif ev.type == "usage" and ev.usage:
                usage = ev.usage
                event_id = ev.usage.get("event_id")

        response = "".join(tokens)
        exit_code = 0
        result: dict = {
            "ok": True,
            "role": args.role,
            "session_id": session_id,
            "event_id": event_id,
            "response": response,
            "tool_calls": tool_calls,
            "usage": usage,
        }
        if args.contract:
            ok, parsed, cerr = _parse_contract(args.role, response)
            result["contract_valid"] = ok
            result["contract_data"] = parsed
            result["contract_error"] = cerr
            if not ok:
                result["ok"] = False
                exit_code = 2

        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(response)
            if args.contract and not result["contract_valid"]:
                print(f"CONTRACT ERROR: {result['contract_error']}", file=sys.stderr)
        return exit_code
    except Exception as exc:  # noqa: BLE001 — fail loudly with structured error
        err = {"ok": False, "error": str(exc)}
        print(json.dumps(err) if args.json else f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        await db.close()


async def _cmd_audit_verify(args: argparse.Namespace) -> int:
    cfg = replace(CONFIG, db_path=args.db or CONFIG.db_path)
    db = create_database_manager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    try:
        chain = AuditChain(db)
        res = await chain.verify()
        payload = {**res, "head": await chain.head()}
        ok = bool(res.get("ok"))
        if args.anchors:
            anchors = await verify_against_anchors(db, args.anchors)
            payload["anchors"] = anchors
            ok = ok and bool(anchors.get("ok", True))
        payload["ok"] = ok
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            status = "VALID" if ok else "INVALID"
            print(f"audit_chain: {status} (checked={payload.get('checked', 0)})")
            if not ok and payload.get("reason"):
                print(f"reason: {payload['reason']}", file=sys.stderr)
        return 0 if ok else 1
    finally:
        await db.close()


def _cmd_policy_test(args: argparse.Namespace) -> int:
    try:
        tool_input = json.loads(args.input) if args.input else {}
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "error": f"invalid JSON input: {exc}"}))
        return 1
    if not isinstance(tool_input, dict):
        print(json.dumps({"ok": False, "error": "input must be a JSON object"}))
        return 1
    res = evaluate_tool_policy(args.role, args.tool, tool_input)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    dec = res.get("effective_decision")
    if dec == "allow":
        return 0
    if dec == "require_approval":
        return 2
    return 1


async def _cmd_eval(args: argparse.Namespace) -> int:
    cfg = replace(CONFIG, db_path=args.db or CONFIG.db_path)
    db = create_database_manager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    try:
        suite_name, cases = load_eval_suite(args.suite or None)
        report = await TrajectoryEvaluator(db, cfg).run_suite(
            cases,
            suite_name=suite_name,
            role_filter=args.role or None,
            live=bool(getattr(args, "live", False)),
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            status = "PASS" if report["ok"] else "FAIL"
            print(
                f"eval [{suite_name}]: {status} "
                f"({report['passed_cases']}/{report['total_cases']}, {report['pass_rate']}%)"
            )
            for c in report["cases"]:
                mark = "✓" if c["passed"] else "✗"
                print(f"  {mark} {c['case_id']} ({c['role']}) checks={c['checks']}")
        return 0 if report["ok"] else 1
    finally:
        await db.close()


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    try:
        import uvloop  # noqa: F401

        loop_impl = "uvloop"
    except ImportError:
        loop_impl = "auto"
    try:
        import httptools  # noqa: F401

        http_impl = "httptools"
    except ImportError:
        http_impl = "auto"

    uvicorn.run(
        "web.main:app",
        host=args.host,
        port=args.port,
        workers=args.workers,
        reload=args.reload,
        loop=loop_impl,
        http=http_impl,
        ws="none",
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="openclawn", description="OpenCLAWN headless CLI runner")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run an agent turn headlessly (autopilot mode)")
    p_run.add_argument("--role", required=True, help="Role name (e.g. pm, dev, qa, data, security)")
    p_run.add_argument("--prompt", required=True, help="Prompt text")
    p_run.add_argument("--json", action="store_true", help="Output structured JSON")
    p_run.add_argument("--contract", action="store_true", help="Validate role output contract")
    p_run.add_argument("--workdir", default="", help="Optional workspace override directory")
    p_run.add_argument("--db", default="", help="Optional SQLite DB path")
    p_run.add_argument("--session-id", default="", help="Optional session ID")

    p_audit = sub.add_parser("audit-verify", help="Verify audit hash chain integrity")
    p_audit.add_argument("--db", default="", help="Optional SQLite DB path")
    p_audit.add_argument("--anchors", default="", help="Optional anchor JSONL path")
    p_audit.add_argument("--json", action="store_true", help="Output structured JSON")

    p_pol = sub.add_parser("policy-test", help="Dry-run tool policy evaluation")
    p_pol.add_argument("--role", required=True, help="Role name")
    p_pol.add_argument("--tool", required=True, help="Tool name")
    p_pol.add_argument("--input", default="{}", help="JSON object tool input")

    p_srv = sub.add_parser("serve", help="Run OpenCLAWN server with uvloop + httptools")
    p_srv.add_argument("--host", default="127.0.0.1", help="Bind host")
    p_srv.add_argument("--port", type=int, default=8000, help="Bind port")
    p_srv.add_argument("--workers", type=int, default=1, help="Worker processes")
    p_srv.add_argument("--reload", action="store_true", help="Enable dev auto-reload")

    p_eval = sub.add_parser("eval", help="Run trajectory evaluation golden suite")
    p_eval.add_argument("--suite", default="", help="Optional YAML/JSON eval suite path")
    p_eval.add_argument("--db", default="", help="Optional SQLite DB path")
    p_eval.add_argument("--role", default="", help="Optional role filter")
    p_eval.add_argument(
        "--live",
        action="store_true",
        help="Run against real configured LLM providers instead of deterministic mock trajectories",
    )
    p_eval.add_argument("--json", action="store_true", help="Output structured JSON")

    p_mcp = sub.add_parser("mcp-serve", help="Run OpenCLAWN as a governed MCP server over stdio")
    p_mcp.add_argument("--db", default="", help="Optional SQLite DB path")

    return parser


def _cmd_mcp_serve(args: argparse.Namespace) -> int:
    from core.mcp_server import serve_mcp_stdio

    asyncio.run(serve_mcp_stdio(db_path=args.db or ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return asyncio.run(_cmd_run(args))
    if args.command == "audit-verify":
        return asyncio.run(_cmd_audit_verify(args))
    if args.command == "policy-test":
        return _cmd_policy_test(args)
    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "eval":
        return asyncio.run(_cmd_eval(args))
    if args.command == "mcp-serve":
        return _cmd_mcp_serve(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
