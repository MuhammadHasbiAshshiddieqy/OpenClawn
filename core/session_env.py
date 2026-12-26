"""Per-turn ContextVar binding & cleanup extracted from `core/agent_loop.py`.

Binds tenant ID, workdir allowlist, adaptive workspace root, custom sandbox
image, and persistent Docker sandbox container for the duration of one turn,
guaranteeing reverse-order reset on exit or error.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

import infra.config as _config_mod
from infra.logging import log
from infra.sandbox_image import CURRENT_SANDBOX_IMAGE, SessionSandboxImageStore
from infra.sandbox_lifecycle import CURRENT_PERSISTENT_SANDBOX, SessionSandboxContainerStore
from infra.tenant import CURRENT_TENANT_ID, current_tenant_id
from infra.workspace import (
    CURRENT_WORKDIR_ROOTS,
    CURRENT_WORKSPACE_ROOT,
    SessionWorkspaceStore,
    isolated_workspace_root,
    validate_workdir_candidate,
)
from tools.sandbox import DockerSandbox


@asynccontextmanager
async def session_runtime_context(cfg, db) -> AsyncIterator[None]:
    """Bind per-turn ContextVars and restore persisted session workspace/sandbox."""
    tid = current_tenant_id(cfg.tenant_id)
    tenant_token = CURRENT_TENANT_ID.set(tid)
    roots_token = None
    if cfg.workdir_roots is not None:
        roots_token = CURRENT_WORKDIR_ROOTS.set(tuple(cfg.workdir_roots))

    effective_override = cfg.workspace_override
    ws_token = CURRENT_WORKSPACE_ROOT.set(CURRENT_WORKSPACE_ROOT.get())
    # SECURITY: Always reset sandbox image & persistent container on entry so child
    # subagents and TaskGraph nodes NEVER inherit a parent's container or custom image.
    img_token = CURRENT_SANDBOX_IMAGE.set(None)
    persist_token = CURRENT_PERSISTENT_SANDBOX.set(None)
    try:
        app_cfg = _config_mod.CONFIG
        if not getattr(cfg, "ephemeral", False) and (
            tid != "default" or app_cfg.isolate_agent_workspaces
        ):
            CURRENT_WORKSPACE_ROOT.set(
                isolated_workspace_root(
                    app_cfg.workspace_root,
                    tenant_id=tid,
                    role=cfg.role,
                    isolate_agents=app_cfg.isolate_agent_workspaces,
                )
            )
        if not effective_override and cfg.persist_history:
            effective_override = await SessionWorkspaceStore(db).get(
                cfg.session_id, tenant_id=tid, role=cfg.role
            )
        if effective_override:
            validated, err = validate_workdir_candidate(effective_override)
            if err:
                log.warning(
                    "workdir_override_rejected",
                    session=cfg.session_id,
                    workdir=effective_override,
                    reason=err,
                )
            effective_override = validated

        if effective_override:
            CURRENT_WORKSPACE_ROOT.set(effective_override)

        sandbox_image = None
        if cfg.persist_history:
            sandbox_image = await SessionSandboxImageStore(db).get(
                cfg.session_id,
                tenant_id=tid,
                owner_user_id=cfg.user_id,
                role=cfg.role,
            )
        if sandbox_image:
            CURRENT_SANDBOX_IMAGE.set(sandbox_image)

        if cfg.persist_history:
            try:
                container = await SessionSandboxContainerStore(db).get(
                    cfg.session_id,
                    tenant_id=tid,
                    owner_user_id=cfg.user_id,
                    role=cfg.role,
                )
                if container is not None:
                    await SessionSandboxContainerStore(db).touch(cfg.session_id, tenant_id=tid)
                    if container["state"] == "paused":
                        sandbox = DockerSandbox()
                        result = await sandbox.resume_persistent(container["container_id"])
                        if result["ok"]:
                            await SessionSandboxContainerStore(db).set_state(
                                cfg.session_id, "running", tenant_id=tid
                            )
                        else:
                            log.warning(
                                "sandbox_persistent_resume_failed",
                                session=cfg.session_id,
                                error=result["error"],
                            )
                    CURRENT_PERSISTENT_SANDBOX.set(container["container_id"])
            except Exception as exc:  # noqa: BLE001 — Docker failure must not drop a turn
                log.warning(
                    "sandbox_persistent_restore_failed",
                    session=cfg.session_id,
                    error=str(exc),
                )
        yield
    finally:
        CURRENT_PERSISTENT_SANDBOX.reset(persist_token)
        CURRENT_SANDBOX_IMAGE.reset(img_token)
        CURRENT_WORKSPACE_ROOT.reset(ws_token)
        if roots_token is not None:
            CURRENT_WORKDIR_ROOTS.reset(roots_token)
        CURRENT_TENANT_ID.reset(tenant_token)
