from __future__ import annotations

from typing import Any

try:
    from helpers.api import ApiHandler, Request, Response
except ModuleNotFoundError:
    class ApiHandler:  # type: ignore[no-redef]
        pass

    Request = object  # type: ignore[assignment]
    Response = object  # type: ignore[assignment]

from usr.plugins.tree_ring_memory.helpers.cli import TreeRingCli, TreeRingCliError
from usr.plugins.tree_ring_memory.helpers.config import load_config
from usr.plugins.tree_ring_memory.helpers.context import InvocationContext
from usr.plugins.tree_ring_memory.helpers.activation import (
    ActivationBindingStatus,
    load_activation_binding,
)
from usr.plugins.tree_ring_memory.helpers.legacy import LegacyMigrationError, LegacyMigrator
from usr.plugins.tree_ring_memory.helpers.upgrade import SchemaUpgradeError
from usr.plugins.tree_ring_memory.helpers.values import parse_bool
from usr.plugins.tree_ring_memory.runtime.lifecycle import latest_lifecycle_result


def envelope(
    data: Any = None,
    *,
    ok: bool = True,
    warnings: list[str] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    return {"ok": ok, "data": {} if data is None else data, "warnings": warnings or [], "error": error}


class MemoryApi(ApiHandler):
    async def process(self, input: dict, request: Request) -> dict | Response:
        del request
        if _contains_capability_field(input):
            return envelope(
                ok=False,
                error=(
                    "Coordinator capabilities are never accepted by the Tree Ring API. "
                    "Configure only authorized profile names; keep the capability in the host environment."
                ),
            )
        action = str(input.get("action") or "search").strip().lower().replace("-", "_")
        if action == "preflight":
            unsupported = _preflight_caller_fields(input)
            if unsupported:
                return envelope(
                    ok=False,
                    error=(
                        "Preflight identity and task text are server-derived; caller fields "
                        "are not accepted: " + ", ".join(unsupported)
                    ),
                )
        try:
            require_context = action in {
                "remember",
                "evidence",
                "forget",
                "consolidate",
                "maintain",
                "sync_dox",
                "sync_revolve",
                "rebuild_fts",
                "preflight",
            }
            if action == "migrate" and parse_bool(input.get("confirm"), False):
                require_context = True
            bridge, config = self._bridge(
                {} if action == "activation_status" else input,
                require_context=require_context,
            )
            if action == "activation_status":
                status = load_activation_binding(config)
                if status.binding is None or status.state != "configured-awaiting-proof":
                    return envelope(_binding_status_payload(status))
                cli_status = bridge.activation_status(status.binding)
                data = _redacted_activation_payload(status, cli_status)
                data["binding_state"] = status.state
                return envelope(data)
            if action == "preflight":
                status = load_activation_binding(config)
                if status.binding is None or status.state != "configured-awaiting-proof":
                    return envelope(_binding_status_payload(status))
                return envelope(bridge.preflight_activation(status.binding))
            if action == "status":
                status = dict(bridge.status())
                binding_status = load_activation_binding(config)
                cli_status = None
                if (
                    binding_status.binding is not None
                    and binding_status.state == "configured-awaiting-proof"
                ):
                    try:
                        cli_status = bridge.activation_status(binding_status.binding)
                    except (TreeRingCliError, OSError, ValueError):
                        cli_status = None
                status["activation"] = _redacted_activation_payload(
                    binding_status, cli_status
                )
                return envelope(
                    status, ok=bool(status.get("ok")), error=status.get("error")
                )
            if action == "policy_status":
                return envelope(bridge.policy_status())
            if action == "policy_audit":
                return envelope(
                    bridge.policy_audit(limit=int(input.get("limit") or 100))
                )
            if action == "search":
                data = bridge.recall(
                    str(input.get("query") or ""),
                    project=_optional_text(input.get("project")),
                    agent_profile=_optional_text(input.get("agent_profile")),
                    workflow_id=_optional_text(input.get("workflow_id")),
                    session_id=_optional_text(input.get("session_id")),
                    include_all_agents=parse_bool(
                        input.get("include_all_agents"), False
                    ),
                    scope=_optional_text(input.get("scope")),
                    rings=_string_list(input.get("rings")) or None,
                    event_types=_string_list(input.get("event_types")) or None,
                    include_sensitive=parse_bool(input.get("include_sensitive"), False),
                    include_superseded=parse_bool(input.get("include_superseded"), False),
                    limit=int(input.get("limit") or (config.get("recall") or {}).get("max_results_default", 8)),
                    explain_ranking=parse_bool(input.get("explain_ranking"), False),
                )
                return envelope(data)
            if action == "remember":
                payload = dict(input.get("memory") or input)
                unsupported = _unsupported_remember_fields(payload)
                if unsupported:
                    return envelope(
                        ok=False,
                        error=(
                            "tree-ring 0.15 remember does not accept: "
                            + ", ".join(unsupported)
                            + ". Use the evidence action for evaluated details or store a concise summary."
                        ),
                    )
                event = bridge.remember(
                    str(payload.get("summary") or ""),
                    event_type=str(payload.get("event_type") or "lesson"),
                    ring=str(payload.get("ring") or "cambium"),
                    scope=str(payload.get("scope") or "agent"),
                    project=_optional_text(payload.get("project")),
                    operation_id=_optional_text(payload.get("operation_id")),
                    source_ref=_optional_text(payload.get("source_ref")),
                    tags=_string_list(payload.get("tags")),
                )
                return envelope({"memory_id": event.get("id"), "memory": event})
            if action == "evidence":
                event = bridge.evidence(
                    str(input.get("summary") or ""),
                    evidence_ref=str(input.get("evidence_ref") or ""),
                    outcome=str(input.get("outcome") or "observed"),
                    project=_optional_text(input.get("project")),
                    operation_id=_optional_text(input.get("operation_id")),
                    details=_optional_text(input.get("details")),
                    score=_optional_float(input.get("score")),
                    tags=_string_list(input.get("tags")),
                )
                return envelope({"memory_id": event.get("id"), "memory": event})
            if action == "memory":
                event = bridge.get_memory(
                    str(input.get("id") or input.get("memory_id") or ""),
                    include_sensitive=parse_bool(input.get("include_sensitive"), False),
                )
                if event is None:
                    return envelope(ok=False, error="Memory not found")
                return envelope(event)
            if action in {"rings", "stats"}:
                return envelope(bridge.stats())
            if action == "consolidate":
                return envelope(
                    bridge.consolidate(
                        period_type=str(input.get("period_type") or "daily"),
                        period_key=_optional_text(input.get("period_key")),
                        project=_optional_text(input.get("project")),
                        agent_profile=_optional_text(input.get("agent_profile")),
                        workflow_id=_optional_text(input.get("workflow_id")),
                        session_id=_optional_text(input.get("session_id")),
                        dry_run=parse_bool(input.get("dry_run"), False),
                        force=parse_bool(input.get("force"), False),
                    )
                )
            if action == "forget":
                memory_id = str(input.get("memory_id") or "")
                reason = str(input.get("reason") or "")
                if not memory_id:
                    return envelope(ok=False, error="memory_id is required; broad-query forget is not exposed by tree-ring 0.15")
                if not reason.strip():
                    return envelope(ok=False, error="reason is required")
                return envelope(
                    bridge.forget(memory_id, mode=str(input.get("mode") or "delete"), reason=reason)
                )
            if action == "audit":
                return envelope(bridge.audit(str(input.get("audit_type") or "all")))
            if action == "maintain":
                return envelope(
                    bridge.maintain(
                        project=_optional_text(input.get("project")),
                        include_superseded=parse_bool(input.get("include_superseded"), False),
                        apply_expired=parse_bool(input.get("apply_expired"), False),
                        apply_secret_redactions=parse_bool(input.get("apply_secret_redactions"), False),
                        repair_fts=parse_bool(input.get("repair_fts"), False),
                    )
                )
            if action == "sync_dox":
                return envelope(
                    bridge.sync_dox(
                        source_root=_optional_text(input.get("source_root") or input.get("root_path")),
                        project=_optional_text(input.get("project")),
                        dry_run=parse_bool(input.get("dry_run"), True),
                    )
                )
            if action == "sync_revolve":
                return envelope(
                    bridge.sync_revolve(
                        source_root=_optional_text(input.get("source_root") or input.get("revolve_root")),
                        project=_optional_text(input.get("project") or input.get("project_id")),
                        dry_run=parse_bool(input.get("dry_run"), True),
                    )
                )
            if action == "integrations":
                return envelope(
                    bridge.integrations_scan(source_root=_optional_text(input.get("source_root")))
                )
            if action == "export":
                if str(input.get("format") or "jsonl") != "jsonl":
                    return envelope(ok=False, error="tree-ring 0.15 exports canonical JSONL only")
                if input.get("memory_ids"):
                    return envelope(ok=False, error="tree-ring 0.15 does not expose selected-memory export")
                return envelope(
                    bridge.export_to_file(
                        output_path=_optional_text(input.get("output_path")),
                        include_sensitive=parse_bool(input.get("include_sensitive"), False),
                        include_superseded=parse_bool(input.get("include_superseded"), False),
                    )
                )
            if action == "import_preview":
                path = str(input.get("path") or "")
                if not path:
                    return envelope(ok=False, error="path is required")
                return envelope(bridge.import_file(path, dry_run=True))
            if action == "migrate":
                return envelope(
                    LegacyMigrator(config, cli=bridge).migrate(
                        confirm=parse_bool(input.get("confirm"), False),
                        force=parse_bool(input.get("force"), False),
                    )
                )
            if action == "prepare_schema_upgrade":
                return envelope(
                    bridge.prepare_schema_upgrade(
                        confirm_offline=parse_bool(
                            input.get("confirm_offline"), False
                        )
                    )
                )
            if action == "apply_schema_upgrade":
                return envelope(
                    bridge.apply_schema_upgrade(
                        confirm_offline=parse_bool(
                            input.get("confirm_offline"), False
                        )
                    )
                )
            if action == "rebuild_fts":
                return envelope(bridge.maintain(repair_fts=True))
            if action == "export_diagnostics":
                return envelope(
                    {
                        "status": bridge.status(),
                        "audit": bridge.audit("all"),
                        "export": bridge.export_to_file(),
                    }
                )
            return envelope(ok=False, error=f"Unknown action: {action}")
        except (
            TreeRingCliError,
            LegacyMigrationError,
            SchemaUpgradeError,
            ValueError,
            OSError,
        ) as exc:
            return envelope(ok=False, error=str(exc))

    def _bridge(
        self, input: dict[str, Any], *, require_context: bool
    ) -> tuple[TreeRingCli, dict[str, Any]]:
        context_id = _optional_text(input.get("context_id") or input.get("ctxid"))
        if not context_id:
            if require_context:
                raise ValueError(
                    "context_id is required for Tree Ring mutations so Agent Zero can derive the writer identity."
                )
            config = load_config()
            return TreeRingCli(config), config

        agent_context = self.use_context(context_id, create_if_not_exists=False)
        if agent_context is None:
            raise ValueError("The requested Agent Zero context does not exist.")
        agent = (
            agent_context.get_agent()
            if callable(getattr(agent_context, "get_agent", None))
            else getattr(agent_context, "agent0", None)
        )
        configured: dict[str, Any] = {}
        try:
            from helpers import plugins as framework_plugins

            value = framework_plugins.get_plugin_config(
                "tree_ring_memory", agent=agent
            )
            if isinstance(value, dict):
                configured = value
        except (ImportError, AttributeError, OSError, TypeError, ValueError):
            configured = {}
        config = load_config(configured)
        return (
            TreeRingCli(config, context=InvocationContext.from_agent(agent)),
            config,
        )


def _unsupported_remember_fields(payload: dict[str, Any]) -> list[str]:
    unsupported = []
    for key in (
        "agent_profile",
        "workflow_id",
        "session_id",
        "details",
        "source",
        "links",
        "salience",
        "confidence",
        "sensitivity",
        "retention",
        "expires_at",
        "supersedes",
        "superseded_by",
        "review",
    ):
        value = payload.get(key)
        if value not in (None, "", [], {}):
            unsupported.append(key)
    return unsupported


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    if isinstance(value, str) and value:
        return [value]
    return []


def _contains_capability_field(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in {
                "capability",
                "coordinator_capability",
                "coordinator_token",
                "tree_ring_coordinator_token",
            }:
                return True
            if _contains_capability_field(item):
                return True
    elif isinstance(value, list):
        return any(_contains_capability_field(item) for item in value)
    return False


def _binding_status_payload(status: ActivationBindingStatus) -> dict[str, Any]:
    data: dict[str, Any] = {
        "state": status.state,
        "next_step": status.next_step,
    }
    if status.store_id:
        data["store_id"] = status.store_id
    if status.error:
        data["error"] = status.error
    return data


def _redacted_activation_payload(
    status: ActivationBindingStatus, cli_status: dict[str, Any] | None = None
) -> dict[str, Any]:
    state = status.state
    next_step = status.next_step
    receipt_age_seconds = None
    recalled = None
    if isinstance(cli_status, dict):
        activation = _agent_zero_activation_status(cli_status)
        if isinstance(activation.get("state"), str) and activation["state"].strip():
            state = activation["state"].strip()
        if isinstance(activation.get("next_step"), str) and activation["next_step"].strip():
            next_step = activation["next_step"].strip()
        age = activation.get("receipt_age_seconds")
        if isinstance(age, (int, float)) and not isinstance(age, bool) and age >= 0:
            receipt_age_seconds = age
            count = activation.get("last_recall_result_count")
            if type(count) is int and count >= 0:
                recalled = count

    lifecycle = latest_lifecycle_result(status.store_id)
    if (
        lifecycle is not None
        and not lifecycle.injected
        and lifecycle.state == "configured-awaiting-proof"
    ):
        # A core receipt alone must not claim that Agent Zero actually accepted
        # the returned prompt context. Keep the public state awaiting proof when
        # this process observed an injection failure.
        state = "configured-awaiting-proof"
        receipt_age_seconds = None
        next_step = (
            "Tree Ring context injection did not complete; start a new Agent Zero "
            "turn after repairing activation."
        )

    data: dict[str, Any] = {
        "state": state,
        "receipt_age_seconds": receipt_age_seconds,
        "next_step": next_step,
    }
    if state == "active" and recalled is not None:
        data["last_recall_result_count"] = recalled
    if status.store_id:
        data["store_id"] = status.store_id
    return data


def _agent_zero_activation_status(cli_status: dict[str, Any]) -> dict[str, Any]:
    integrations = cli_status.get("integrations")
    if isinstance(integrations, list):
        for integration in integrations:
            if isinstance(integration, dict) and integration.get("id") == "agent-zero":
                return integration
    return cli_status


def _preflight_caller_fields(value: Any) -> list[str]:
    rejected = {
        "agent_profile",
        "operation_id",
        "project",
        "project_root",
        "prompt",
        "query",
        "session_id",
        "task",
        "task_hint",
        "task_text",
        "workflow_id",
    }
    found: set[str] = set()

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            for key, nested in item.items():
                normalized = str(key).strip().lower().replace("-", "_")
                if normalized in rejected:
                    found.add(normalized)
                visit(nested)
        elif isinstance(item, list):
            for nested in item:
                visit(nested)

    visit(value)
    return sorted(found)
