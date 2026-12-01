#!/usr/bin/env python3
"""Validate release metadata, agent routing, and knowledge governance invariants."""
from __future__ import annotations

import json
import re
import sys
from argparse import ArgumentParser
from datetime import date, datetime
from itertools import islice
from pathlib import Path
from urllib.parse import unquote

import yaml
from jsonschema import Draft202012Validator, FormatChecker

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ID = re.compile(r"^K-(?P<project>.+)-[0-9]{4}-[0-9]{3}$")
CHANGELOG_VERSION = re.compile(
    r"^## \[([0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?)\]",
    re.MULTILINE,
)
LINK = re.compile(r"(?<!!)\[[^]]*\]\(([^)]+)\)")
IGNORED_SCAN_DIRECTORIES = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "node_modules",
        "venv",
    }
)
CAPABILITY_LEVEL = {"luna": 0, "terra": 1, "sol": 2}
MAX_KNOWLEDGE_USE_BYTES = 65_536
MAX_CONNECTION_REGISTRY_BYTES = 65_536
MAX_OPERATION_RECEIPT_BYTES = 65_536
MAX_OPERATION_RECEIPTS = 256
MAX_OPERATION_ENVELOPE_BYTES = 65_536
COMMAND_HEADING = re.compile(r"^#{2,6}\s+(cmd:[a-z][a-z0-9_-]{1,63})\s*$", re.MULTILINE)
PROJECT_RULE_HEADING = re.compile(
    r"^#{2,6}\s+(project_rule:[a-z][a-z0-9_-]{1,63})\s*$", re.MULTILINE
)
RFC3339_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
DELEGATION_POLICY_REF = "workflows/knowledge-promotion.md#delegated-ai-authorization"
EXACT_HEAD_REF = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", re.IGNORECASE)


def relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def fail(root: Path, errors: list[str], path: Path, message: str) -> None:
    errors.append(f"{relative(root, path)}: {message}")


def is_ignored_scan_path(root: Path, path: Path) -> bool:
    return bool(IGNORED_SCAN_DIRECTORIES.intersection(path.relative_to(root).parts))


def parse_front_matter(root: Path, path: Path, errors: list[str]) -> dict | None:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        fail(root, errors, path, "knowledge entry must begin with YAML front matter")
        return None
    closing = re.search(r"^---\s*$", text[4:], re.MULTILINE)
    if closing is None:
        fail(root, errors, path, "YAML front matter is not closed")
        return None
    try:
        data = yaml.safe_load(text[4 : 4 + closing.start()])
    except yaml.YAMLError as error:
        fail(root, errors, path, f"invalid YAML front matter: {error}")
        return None
    if not isinstance(data, dict):
        fail(root, errors, path, "YAML front matter must be a mapping")
        return None
    return data


def validate_history(root: Path, path: Path, entry: dict, errors: list[str]) -> None:
    history, status = entry.get("promotion_history"), entry.get("status")
    if not isinstance(history, list) or not isinstance(status, str):
        return
    if not history:
        if status != "candidate":
            fail(root, errors, path, "empty promotion_history is only valid for status candidate")
        return
    if not isinstance(history[0], dict) or history[0].get("from_status") != "candidate":
        fail(root, errors, path, "promotion_history must begin from candidate")
    previous = "candidate"
    for number, transition in enumerate(history, 1):
        if not isinstance(transition, dict):
            continue
        if transition.get("from_status") != previous:
            fail(root, errors, path, f"promotion_history entry {number} is not contiguous")
        previous = transition.get("to_status")
    if previous != status:
        fail(root, errors, path, "promotion_history must end at the current status")


def validate_provenance(root: Path, path: Path, entry: dict, errors: list[str]) -> None:
    source_project = entry.get("source_project_ref")
    for field in ("id", "source_candidate_id"):
        value = entry.get(field)
        match = PROJECT_ID.match(value) if isinstance(value, str) else None
        if match and match.group("project") != source_project:
            fail(root, errors, path, f"{field} project prefix must match source_project_ref")


def validate_common_review(root: Path, path: Path, entry: dict, errors: list[str]) -> None:
    if entry.get("status") not in {"approved", "promoted", "standard-candidate", "standardized"}:
        return
    created_by, reviewers = entry.get("created_by"), entry.get("reviewed_by")
    if not isinstance(created_by, str) or not created_by.strip():
        fail(root, errors, path, "created_by must identify the candidate author")
        return
    if not isinstance(reviewers, list):
        fail(root, errors, path, "reviewed_by must list reviewer identities")
        return
    if not any(
        isinstance(reviewer, str) and reviewer.strip() and reviewer.strip() != created_by.strip()
        for reviewer in reviewers
    ):
        fail(root, errors, path, "reviewed_by must include an identity different from created_by")
    normalized = [item.strip() for item in reviewers if isinstance(item, str) and item.strip()]
    if len(normalized) != len(reviewers):
        fail(root, errors, path, "reviewed_by must list non-empty reviewer identities")
    if len(normalized) != len(set(normalized)):
        fail(root, errors, path, "reviewed_by must contain unique reviewer identities")
    if entry.get("approval_authority") == "delegated-ai":
        independent = [item for item in normalized if item != created_by.strip()]
        if len(independent) < 1:
            fail(root, errors, path, "delegated-ai approval requires one reviewer independent of created_by")
        if entry.get("delegation_policy_ref") != DELEGATION_POLICY_REF:
            fail(
                root,
                errors,
                path,
                f"delegated-ai approval requires canonical delegation_policy_ref {DELEGATION_POLICY_REF!r}",
            )
        if entry.get("approved_by") != "delegated-ai-panel":
            fail(root, errors, path, "delegated-ai approval requires approved_by delegated-ai-panel")
    elif entry.get("approval_authority") == "human" and entry.get("delegation_policy_ref") is not None:
        fail(root, errors, path, "human approval must not set delegation_policy_ref")


def validate_promotion_target(root: Path, path: Path, entry: dict, errors: list[str]) -> None:
    status, target = entry.get("status"), entry.get("promotion_target")
    expected_by_status = {
        "candidate": "knowledge",
        "approved": "knowledge",
        "promoted": "knowledge",
        "rejected": "knowledge",
        "standard-candidate": "standard",
        "standardized": "standard",
    }
    expected = expected_by_status.get(status)
    if status == "deprecated":
        history = entry.get("promotion_history")
        final_transition = history[-1] if isinstance(history, list) and history else None
        source = final_transition.get("from_status") if isinstance(final_transition, dict) else None
        expected = {
            "promoted": "knowledge",
            "standard-candidate": "standard",
            "standardized": "standard",
        }.get(source)
        if expected is None:
            fail(root, errors, path, "deprecated must end with a transition from promoted, standard-candidate, or standardized")
            return
    if expected is not None and target != expected:
        fail(root, errors, path, f"promotion_target must be {expected!r} for status {status!r}")


def validate_standard_review(root: Path, path: Path, entry: dict, errors: list[str]) -> None:
    if entry.get("status") not in {"standard-candidate", "standardized"}:
        return
    if entry.get("standard_approval_ref") == entry.get("approval_ref"):
        fail(root, errors, path, "standard_approval_ref must differ from approval_ref")
    if entry.get("standard_promotion_review_ref") == entry.get("promotion_review_ref"):
        fail(root, errors, path, "standard_promotion_review_ref must differ from promotion_review_ref")
    reviewers, common = entry.get("standard_reviewed_by"), entry.get("reviewed_by", [])
    if not isinstance(reviewers, list):
        fail(root, errors, path, "standard_reviewed_by must list standard reviewer identities")
        return
    normalized = [item.strip() for item in reviewers if isinstance(item, str) and item.strip()]
    if len(normalized) != len(reviewers):
        fail(root, errors, path, "standard_reviewed_by must list standard reviewer identities")
    common_ids = {
        item.strip() for item in common if isinstance(item, str) and item.strip()
    } if isinstance(common, list) else set()
    if normalized and not set(normalized).difference(common_ids):
        fail(root, errors, path, "standard_reviewed_by must include an identity absent from reviewed_by")
    if len(set(normalized)) < 2:
        fail(root, errors, path, "standard_reviewed_by must contain at least two unique reviewers")
    created_by = entry.get("created_by")
    if isinstance(created_by, str) and created_by.strip() in normalized:
        fail(root, errors, path, "standard_reviewed_by must exclude created_by")
    if entry.get("status") == "standardized":
        authority = entry.get("standard_approval_authority")
        classification = entry.get("standard_change_classification")
        policy_ref = entry.get("standard_delegation_policy_ref")
        approver = entry.get("standard_approved_by")
        if classification not in {"compatible", "breaking", "safety-weakening"}:
            fail(root, errors, path, "standardization requires an explicit change classification")
        if authority == "delegated-ai":
            if classification != "compatible":
                fail(root, errors, path, "delegated standardization requires compatible classification")
            if approver != "delegated-ai-panel":
                fail(root, errors, path, "delegated standardization requires delegated-ai-panel")
            if policy_ref != DELEGATION_POLICY_REF:
                fail(root, errors, path, "delegated standardization requires canonical policy ref")
        elif authority == "human":
            if approver == "delegated-ai-panel":
                fail(root, errors, path, "Human standardization must identify a Human approver")
            if policy_ref is not None:
                fail(root, errors, path, "Human standardization must not set standard_delegation_policy_ref")
        else:
            fail(root, errors, path, "standardization requires human or delegated-ai authority")


def validate_standard_approval_boundary(root: Path, path: Path, entry: dict, errors: list[str]) -> None:
    if entry.get("status") not in {"candidate", "approved", "promoted", "rejected"}:
        return
    null_fields = (
        "standard_approval_ref",
        "standard_approved_by",
        "standard_approved_at",
        "standard_approval_authority",
        "standard_change_classification",
        "standard_delegation_policy_ref",
        "standard_promotion_review_ref",
        "standard_reviewed_at",
        "standard_review_decision",
        "standard_pr_merge_ref",
    )
    for field in null_fields:
        if entry.get(field) is not None:
            fail(root, errors, path, f"{field} must remain null before standard-candidate")
    if entry.get("standard_reviewed_by") not in (None, []):
        fail(root, errors, path, "standard_reviewed_by must remain empty before standard-candidate")


def validate_stable_knowledge_refs(root: Path, path: Path, entry: dict, errors: list[str]) -> None:
    fields = (
        "approval_ref",
        "promotion_review_ref",
        "promotion_pr_merge_ref",
        "standard_approval_ref",
        "standard_promotion_review_ref",
        "standard_pr_merge_ref",
    )
    values = [(field, entry.get(field)) for field in fields]
    for section, section_fields in (
        ("sanitization_review", ("record_ref",)),
        ("dedupe_conflict_review", ("record_ref", "resolution_ref")),
    ):
        record = entry.get(section)
        if isinstance(record, dict):
            values.extend(
                (f"{section}.{field}", record.get(field)) for field in section_fields
            )
    history = entry.get("promotion_history")
    if isinstance(history, list):
        values.extend(
            (f"promotion_history.{index}.record_ref", transition.get("record_ref"))
            for index, transition in enumerate(history)
            if isinstance(transition, dict)
        )
    for field, value in values:
        if not isinstance(value, str):
            continue
        if EXACT_HEAD_REF.search(value) or "/actions/runs/" in value:
            fail(root, errors, path, f"{field} must be a stable review or PR record, not an exact head or CI run URL")


def validate_knowledge(root: Path, errors: list[str]) -> None:
    schema_path = root / "schemas" / "knowledge.schema.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    knowledge = root / "knowledge"
    seen_ids: set[str] = set()
    for path in sorted(knowledge.rglob("*.md")) if knowledge.exists() else []:
        if path.name.lower() == "readme.md":
            continue
        entry = parse_front_matter(root, path, errors)
        if entry is None:
            continue
        schema_errors = list(validator.iter_errors(entry))
        for error in schema_errors:
            field = ".".join(map(str, error.absolute_path)) or "front matter"
            fail(root, errors, path, f"schema validation failed at {field}: {error.message}")
        if schema_errors:
            continue
        record_id = entry["id"]
        if record_id in seen_ids:
            fail(root, errors, path, "knowledge ids must be unique")
        seen_ids.add(record_id)
        validate_provenance(root, path, entry, errors)
        if entry.get("schema_version") == 2:
            # New records have decision history, not mandatory review metadata.
            validate_history(root, path, entry, errors)
            if entry.get("supersedes") == record_id:
                fail(root, errors, path, "supersedes must not reference the same record")
            continue
        validate_history(root, path, entry, errors)
        validate_common_review(root, path, entry, errors)
        validate_promotion_target(root, path, entry, errors)
        validate_standard_review(root, path, entry, errors)
        validate_stable_knowledge_refs(root, path, entry, errors)

        validate_standard_approval_boundary(root, path, entry, errors)

def validate_knowledge_uses(root: Path, errors: list[str]) -> None:
    """Validate small project-local use records without scanning the project repository."""
    schema_path = root / "schemas" / "knowledge-use.schema.json"
    uses_path = root / "knowledge-uses"
    if not schema_path.exists() and not uses_path.exists():
        return
    if not schema_path.exists():
        fail(root, errors, schema_path, "knowledge-use schema is required when knowledge-uses exists")
        return
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    if not uses_path.exists():
        return
    paths = sorted(set(uses_path.rglob("*.yml")) | set(uses_path.rglob("*.yaml")))
    for path in paths:
        try:
            if path.stat().st_size > MAX_KNOWLEDGE_USE_BYTES:
                fail(root, errors, path, f"knowledge-use record exceeds {MAX_KNOWLEDGE_USE_BYTES} bytes")
                continue
            record = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            fail(root, errors, path, f"cannot load knowledge-use record: {error}")
            continue
        if not isinstance(record, dict):
            fail(root, errors, path, "knowledge-use record must be a YAML mapping")
            continue
        for error in sorted(validator.iter_errors(record), key=lambda item: list(item.path)):
            field = ".".join(map(str, error.absolute_path)) or "record"
            fail(root, errors, path, f"schema validation failed at {field}: {error.message}")
        record_id = record.get("id")
        if isinstance(record_id, str) and path.stem != record_id:
            fail(root, errors, path, "filename must match the knowledge-use id")
        parsed_dates: dict[str, date] = {}
        for field in ("used_at", "recorded_at", "expires_at"):
            value = record.get(field)
            if isinstance(value, str):
                try:
                    parsed_dates[field] = date.fromisoformat(value)
                except ValueError:
                    pass
        if (
            "used_at" in parsed_dates
            and "recorded_at" in parsed_dates
            and parsed_dates["recorded_at"] < parsed_dates["used_at"]
        ):
            fail(root, errors, path, "recorded_at must not precede used_at")
        if "expires_at" in parsed_dates and any(
            parsed_dates["expires_at"] < parsed_dates[field]
            for field in ("used_at", "recorded_at")
            if field in parsed_dates
        ):
            fail(root, errors, path, "expires_at must not precede used_at or recorded_at")
        used_at = record.get("used_at")
        if isinstance(used_at, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", used_at):
            if path.parent.name != used_at[:4]:
                fail(root, errors, path, "parent directory must match the used_at year")
            if isinstance(record_id, str) and record_id[3:7] != used_at[:4]:
                fail(root, errors, path, "knowledge-use id year must match used_at")


def validate_connection_registries(root: Path, errors: list[str]) -> None:
    """Validate bounded connection indexes without probing any endpoint or credential."""
    schema_path = root / "schemas" / "connection-registry.schema.json"
    paths = [root / "CONNECTIONS.yml", root / "templates" / "connection-registry.yml"]
    existing = [path for path in paths if path.exists()]
    if not schema_path.exists() and not existing:
        return
    if not schema_path.exists():
        fail(root, errors, schema_path, "connection registry schema is required")
        return
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    for path in existing:
        try:
            if path.stat().st_size > MAX_CONNECTION_REGISTRY_BYTES:
                fail(
                    root,
                    errors,
                    path,
                    f"connection registry exceeds {MAX_CONNECTION_REGISTRY_BYTES} bytes",
                )
                continue
            registry = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            fail(root, errors, path, f"cannot load connection registry: {error}")
            continue
        if not isinstance(registry, dict):
            fail(root, errors, path, "connection registry must be a YAML mapping")
            continue
        for error in sorted(validator.iter_errors(registry), key=lambda item: list(item.path)):
            field = ".".join(map(str, error.absolute_path)) or "registry"
            fail(root, errors, path, f"schema validation failed at {field}: {error.message}")
        connections = registry.get("connections")
        if not isinstance(connections, list):
            continue
        identifiers = [
            connection.get("id")
            for connection in connections
            if isinstance(connection, dict) and isinstance(connection.get("id"), str)
        ]
        if len(identifiers) != len(set(identifiers)):
            fail(root, errors, path, "connection ids must be unique")
        available_connection_ids = set(identifiers)
        command_refs: set[str] = set()
        project_rule_refs: set[str] = set()
        catalog_source = registry.get("catalog_source")
        if isinstance(catalog_source, dict) and isinstance(
            catalog_source.get("locator_ref"), str
        ):
            project_rule_refs.add(catalog_source["locator_ref"])
        profiles = registry.get("execution_profiles", [])
        if not isinstance(profiles, list):
            profiles = []
        # An unused distributed scaffold must not require project setup records.
        # Actual project registries still resolve every declared reference.
        if path == root / "templates" / "connection-registry.yml" and not connections and not profiles:
            continue
        profile_ids = [
            profile.get("id")
            for profile in profiles
            if isinstance(profile, dict) and isinstance(profile.get("id"), str)
        ]
        available_profile_ids = set(profile_ids)
        if len(profile_ids) != len(available_profile_ids):
            fail(root, errors, path, "execution profile ids must be unique")
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            readiness_ref = profile.get("readiness_ref")
            if isinstance(readiness_ref, str):
                command_refs.add(readiness_ref)
            owner_ref = profile.get("owner_ref")
            if isinstance(owner_ref, str):
                project_rule_refs.add(owner_ref)
            constraints = profile.get("constraint_refs")
            if isinstance(constraints, list):
                project_rule_refs.update(
                    value for value in constraints if isinstance(value, str)
                )
            capabilities = profile.get("capability_ids")
            unavailable = profile.get("unavailable_capability_ids")
            if isinstance(capabilities, list) and isinstance(unavailable, list):
                overlap = {
                    value for value in capabilities if isinstance(value, str)
                }.intersection(value for value in unavailable if isinstance(value, str))
                if overlap:
                    fail(
                        root,
                        errors,
                        path,
                        "execution profile capabilities cannot be both available and unavailable",
                    )
            profile_connections = profile.get("connection_ids")
            if isinstance(profile_connections, list):
                for connection_id in profile_connections:
                    if (
                        isinstance(connection_id, str)
                        and connection_id not in available_connection_ids
                    ):
                        fail(
                            root,
                            errors,
                            path,
                            f"execution profile connection_id is not defined: {connection_id}",
                        )
            profile_freshness = profile.get("freshness")
            if isinstance(profile_freshness, dict):
                profile_dates: dict[str, date] = {}
                for field in ("verified_at", "reverify_after"):
                    value = profile_freshness.get(field)
                    if isinstance(value, str):
                        try:
                            profile_dates[field] = date.fromisoformat(value)
                        except ValueError:
                            pass
                if (
                    "verified_at" in profile_dates
                    and "reverify_after" in profile_dates
                    and profile_dates["reverify_after"] < profile_dates["verified_at"]
                ):
                    fail(
                        root,
                        errors,
                        path,
                        "execution profile reverify_after must not precede verified_at",
                    )
        for connection in connections:
            if not isinstance(connection, dict):
                continue
            freshness = connection.get("freshness")
            refs = connection.get("command_refs")
            if isinstance(refs, dict):
                command_refs.update(value for value in refs.values() if isinstance(value, str))
            execution_context = connection.get("execution_context")
            if isinstance(execution_context, dict):
                for field in ("handoff_ref", "receipt_readback_ref"):
                    value = execution_context.get(field)
                    if isinstance(value, str):
                        command_refs.add(value)
                allowed_profiles = execution_context.get("allowed_profile_ids")
                preferred_profile = execution_context.get("preferred_profile_id")
                if isinstance(allowed_profiles, list):
                    for profile_id in allowed_profiles:
                        if (
                            isinstance(profile_id, str)
                            and profile_id not in available_profile_ids
                        ):
                            fail(
                                root,
                                errors,
                                path,
                                f"execution context profile is not defined: {profile_id}",
                            )
                    if (
                        isinstance(preferred_profile, str)
                        and preferred_profile not in available_profile_ids
                    ):
                        fail(
                            root,
                            errors,
                            path,
                            f"execution context profile is not defined: {preferred_profile}",
                        )
                    if (
                        isinstance(preferred_profile, str)
                        and preferred_profile not in allowed_profiles
                    ):
                        fail(
                            root,
                            errors,
                            path,
                            "preferred execution profile must be listed in allowed_profile_ids",
                        )
            for field in (
                "owner_ref",
                "expected_identity_ref",
                "approval_boundary_ref",
                "bootstrap_or_recovery_ref",
            ):
                value = connection.get(field)
                if isinstance(value, str):
                    project_rule_refs.add(value)
            if not isinstance(freshness, dict):
                continue
            parsed: dict[str, date] = {}
            for field in ("verified_at", "reverify_after"):
                value = freshness.get(field)
                if isinstance(value, str):
                    try:
                        parsed[field] = date.fromisoformat(value)
                    except ValueError:
                        pass
            if (
                "verified_at" in parsed
                and "reverify_after" in parsed
                and parsed["reverify_after"] < parsed["verified_at"]
            ):
                fail(root, errors, path, "reverify_after must not precede verified_at")
        if command_refs:
            commands_path = root / "COMMANDS.md"
            if not commands_path.exists():
                commands_path = root / "templates" / "commands.md"
            try:
                command_headings = COMMAND_HEADING.findall(commands_path.read_text(encoding="utf-8"))
            except OSError as error:
                fail(root, errors, path, f"cannot read command registry: {error}")
                continue
            if len(command_headings) != len(set(command_headings)):
                fail(root, errors, commands_path, "command id headings must be unique")
            available = set(command_headings)
            for reference in sorted(command_refs.difference(available)):
                fail(root, errors, path, f"command reference is not defined as a heading: {reference}")
        if project_rule_refs:
            rules_path = root / "PROJECT_RULES.md"
            if not rules_path.exists():
                rules_path = root / "templates" / "project-rules.md"
            try:
                rule_headings = PROJECT_RULE_HEADING.findall(rules_path.read_text(encoding="utf-8"))
            except OSError as error:
                fail(root, errors, path, f"cannot read project rules: {error}")
                continue
            if len(rule_headings) != len(set(rule_headings)):
                fail(root, errors, rules_path, "project rule id headings must be unique")
            available_rules = set(rule_headings)
            for reference in sorted(project_rule_refs.difference(available_rules)):
                fail(root, errors, path, f"project rule reference is not defined as a heading: {reference}")


def parse_rfc3339(value: object) -> datetime | None:
    if not isinstance(value, str) or not RFC3339_TIMESTAMP.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def validate_operation_envelopes(root: Path, errors: list[str]) -> None:
    """Validate project-owned bounded-live authority without probing live targets."""
    schema_path = root / "schemas" / "operation-envelope.schema.json"
    paths = [root / "OPERATION_ENVELOPES.yml", root / "templates" / "operation-envelope.yml"]
    existing = [path for path in paths if path.exists()]
    if not schema_path.exists() and not existing:
        return
    if not schema_path.exists():
        fail(root, errors, schema_path, "operation-envelope schema is required")
        return
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    for path in existing:
        try:
            if path.stat().st_size > MAX_OPERATION_ENVELOPE_BYTES:
                fail(
                    root,
                    errors,
                    path,
                    f"operation-envelope registry exceeds {MAX_OPERATION_ENVELOPE_BYTES} bytes",
                )
                continue
            registry = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            fail(root, errors, path, f"cannot load operation-envelope registry: {error}")
            continue
        if not isinstance(registry, dict):
            fail(root, errors, path, "operation-envelope registry must be a YAML mapping")
            continue
        schema_errors = sorted(validator.iter_errors(registry), key=lambda item: list(item.path))
        for error in schema_errors:
            field = ".".join(map(str, error.absolute_path)) or "registry"
            fail(root, errors, path, f"schema validation failed at {field}: {error.message}")
        envelopes = registry.get("envelopes")
        if not isinstance(envelopes, list):
            continue
        identifiers = [
            envelope.get("id")
            for envelope in envelopes
            if isinstance(envelope, dict) and isinstance(envelope.get("id"), str)
        ]
        if len(identifiers) != len(set(identifiers)):
            fail(root, errors, path, "operation-envelope ids must be unique")
        command_refs: set[str] = set()
        project_rule_refs: set[str] = set()
        connection_ids: set[str] = set()
        for envelope in envelopes:
            if not isinstance(envelope, dict):
                continue
            for field in ("preflight_refs", "runtime_check_refs"):
                values = envelope.get(field)
                if isinstance(values, list):
                    command_refs.update(value for value in values if isinstance(value, str))
            rollback_ref = envelope.get("rollback_ref")
            if isinstance(rollback_ref, str):
                command_refs.add(rollback_ref)
            for field in ("target_refs", "limit_refs"):
                values = envelope.get(field)
                if isinstance(values, list):
                    project_rule_refs.update(
                        value for value in values if isinstance(value, str)
                    )
            for field in ("owner_ref", "stop_rule_ref"):
                value = envelope.get(field)
                if isinstance(value, str):
                    project_rule_refs.add(value)
            values = envelope.get("connection_ids")
            if isinstance(values, list):
                connection_ids.update(value for value in values if isinstance(value, str))
            parsed_dates: dict[str, date] = {}
            for field in ("approved_at", "expires_at"):
                value = envelope.get(field)
                if isinstance(value, str):
                    try:
                        parsed_dates[field] = date.fromisoformat(value)
                    except ValueError:
                        pass
            if (
                "approved_at" in parsed_dates
                and "expires_at" in parsed_dates
                and parsed_dates["expires_at"] < parsed_dates["approved_at"]
            ):
                fail(root, errors, path, "expires_at must not precede approved_at")
            if (
                envelope.get("status") == "active"
                and "expires_at" in parsed_dates
                and parsed_dates["expires_at"] < date.today()
            ):
                fail(root, errors, path, "active operation envelope is expired")
        if command_refs:
            commands_path = root / "COMMANDS.md"
            if not commands_path.exists():
                commands_path = root / "templates" / "commands.md"
            try:
                headings = COMMAND_HEADING.findall(commands_path.read_text(encoding="utf-8"))
            except OSError as error:
                fail(root, errors, path, f"cannot read command registry: {error}")
            else:
                for reference in sorted(command_refs.difference(headings)):
                    fail(root, errors, path, f"command reference is not defined: {reference}")
        if project_rule_refs:
            rules_path = root / "PROJECT_RULES.md"
            if not rules_path.exists():
                rules_path = root / "templates" / "project-rules.md"
            try:
                headings = PROJECT_RULE_HEADING.findall(rules_path.read_text(encoding="utf-8"))
            except OSError as error:
                fail(root, errors, path, f"cannot read project rules: {error}")
            else:
                for reference in sorted(project_rule_refs.difference(headings)):
                    fail(root, errors, path, f"project rule reference is not defined: {reference}")
        if connection_ids:
            registry_path = root / "CONNECTIONS.yml"
            if not registry_path.exists():
                registry_path = root / "templates" / "connection-registry.yml"
            try:
                connection_registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as error:
                fail(root, errors, path, f"cannot read connection registry: {error}")
            else:
                if not isinstance(connection_registry, dict):
                    fail(root, errors, registry_path, "connection registry must be a YAML mapping")
                    continue
                defined = {
                    item.get("id")
                    for item in connection_registry.get("connections", [])
                    if isinstance(item, dict) and isinstance(item.get("id"), str)
                }
                for connection_id in sorted(connection_ids.difference(defined)):
                    fail(root, errors, path, f"connection_id is not defined: {connection_id}")


def validate_operation_receipts(root: Path, errors: list[str]) -> None:
    """Validate non-secret operation receipts without treating history as live authority."""
    schema_path = root / "schemas" / "operation-receipt.schema.json"
    receipts_path = root / "operation-receipts"
    if not schema_path.exists() and not receipts_path.exists():
        return
    if not schema_path.exists():
        fail(root, errors, schema_path, "operation-receipt schema is required when receipts exist")
        return
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    # RFC3339 fields are checked explicitly below so validation is deterministic
    # whether or not jsonschema's optional format dependencies are installed.
    validator = Draft202012Validator(schema)
    if not receipts_path.exists():
        return
    receipt_paths = (
        path
        for path in receipts_path.rglob("*")
        if path.is_file() and path.suffix in {".yml", ".yaml"}
    )
    paths = list(islice(receipt_paths, MAX_OPERATION_RECEIPTS + 1))
    if len(paths) > MAX_OPERATION_RECEIPTS:
        fail(
            root,
            errors,
            receipts_path,
            f"operation-receipts exceeds {MAX_OPERATION_RECEIPTS} files",
        )
        return
    paths.sort()

    receipt_ids: list[str] = []
    for path in paths:
        try:
            if path.stat().st_size > MAX_OPERATION_RECEIPT_BYTES:
                fail(
                    root,
                    errors,
                    path,
                    f"operation receipt exceeds {MAX_OPERATION_RECEIPT_BYTES} bytes",
                )
                continue
            receipt = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            fail(root, errors, path, f"cannot load operation receipt: {error}")
            continue
        if not isinstance(receipt, dict):
            fail(root, errors, path, "operation receipt must be a YAML mapping")
            continue
        schema_errors = sorted(
            validator.iter_errors(receipt), key=lambda item: list(item.path)
        )
        for error in schema_errors:
            field = ".".join(map(str, error.absolute_path)) or "receipt"
            fail(root, errors, path, f"schema validation failed at {field}: {error.message}")
        if schema_errors:
            continue

        receipt_id = receipt.get("receipt_id")
        if isinstance(receipt_id, str):
            receipt_ids.append(receipt_id)
            if path.stem != receipt_id:
                fail(root, errors, path, "filename must match receipt_id")

        recorded_attempt_limit = receipt.get("operation_envelope_attempt_limit")
        attempt_number = receipt.get("attempt_number")
        if (
            isinstance(recorded_attempt_limit, int)
            and isinstance(attempt_number, int)
            and attempt_number > recorded_attempt_limit
        ):
            fail(root, errors, path, "attempt_number exceeds the recorded operation-envelope limit")

        artifacts = receipt.get("artifact_identities")
        if isinstance(artifacts, list):
            kinds = [
                item.get("kind")
                for item in artifacts
                if isinstance(item, dict) and isinstance(item.get("kind"), str)
            ]
            if len(kinds) != len(set(kinds)):
                fail(root, errors, path, "artifact identity kinds must be unique")

        recorded_at = parse_rfc3339(receipt.get("recorded_at"))
        if receipt.get("recorded_at") is not None and recorded_at is None:
            fail(root, errors, path, "recorded_at must be a valid RFC3339 timestamp with timezone")
        freshness = receipt.get("freshness")
        if isinstance(freshness, dict):
            verified_at = parse_rfc3339(freshness.get("verified_at"))
            reverify_after = parse_rfc3339(freshness.get("reverify_after"))
            if freshness.get("verified_at") is not None and verified_at is None:
                fail(
                    root,
                    errors,
                    path,
                    "verified_at must be a valid RFC3339 timestamp with timezone",
                )
            if freshness.get("reverify_after") is not None and reverify_after is None:
                fail(
                    root,
                    errors,
                    path,
                    "reverify_after must be a valid RFC3339 timestamp with timezone",
                )
            if recorded_at and verified_at and recorded_at < verified_at:
                fail(root, errors, path, "recorded_at must not precede verified_at")
            if verified_at and reverify_after and reverify_after < verified_at:
                fail(root, errors, path, "reverify_after must not precede verified_at")

    if len(receipt_ids) != len(set(receipt_ids)):
        fail(root, errors, receipts_path, "operation receipt ids must be unique")


def validate_agent_names(root: Path, errors: list[str]) -> None:
    schema_path = root / "schemas" / "agent-names.schema.json"
    registry_path = root / "config" / "agent-names.yml"
    if not registry_path.exists():
        registry_path = root / "AGENT_NAMES.yml"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    try:
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        fail(root, errors, registry_path, f"cannot load agent name registry: {error}")
        return
    validator = Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(registry), key=lambda item: list(item.path)):
        field = ".".join(map(str, error.absolute_path)) or "registry"
        fail(root, errors, registry_path, f"schema validation failed at {field}: {error.message}")


def validate_authority_policy(root: Path, errors: list[str]) -> None:
    schema_path = root / "schemas" / "authority-policy.schema.json"
    registry_path = root / "config" / "authority-policy.yml"
    if not registry_path.exists():
        registry_path = root / "AUTHORITY_POLICY.yml"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    try:
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        fail(root, errors, registry_path, f"cannot load authority policy: {error}")
        return
    validator = Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(registry), key=lambda item: list(item.path)):
        field = ".".join(map(str, error.absolute_path)) or "policy"
        fail(root, errors, registry_path, f"schema validation failed at {field}: {error.message}")


def validate_domain_packs(root: Path, errors: list[str]) -> None:
    schema_path = root / "schemas" / "domain-packs.schema.json"
    registry_path = root / "config" / "domain-packs.yml"
    if not registry_path.exists():
        registry_path = root / "DOMAIN_PACKS.yml"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    try:
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        fail(root, errors, registry_path, f"cannot load domain pack registry: {error}")
        return
    validator = Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(registry), key=lambda item: list(item.path)):
        field = ".".join(map(str, error.absolute_path)) or "registry"
        fail(
            root,
            errors,
            registry_path,
            f"schema validation failed at {field}: {error.message}",
        )


def resolve_profile_reference(
    reference: str,
    profiles: dict,
    aliases: dict,
) -> tuple[str | None, list[str] | None]:
    """Resolve compatibility aliases to a concrete profile and report alias cycles."""
    current = reference
    path: list[str] = []
    while current in aliases:
        if current in path:
            cycle_start = path.index(current)
            return None, path[cycle_start:] + [current]
        path.append(current)
        current = aliases[current]
    if current not in profiles:
        return None, None
    return current, None


def validate_agent_model_profiles(root: Path, errors: list[str]) -> None:
    schema_path = root / "schemas" / "agent-model-profiles.schema.json"
    registry_path = root / "config" / "agent-model-profiles.yml"
    if not registry_path.exists():
        registry_path = root / "AGENT_MODEL_PROFILES.yml"
    names_path = root / "config" / "agent-names.yml"
    if not names_path.exists():
        names_path = root / "AGENT_NAMES.yml"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        fail(root, errors, schema_path, f"cannot load a valid JSON Schema: {error}")
        return
    try:
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        fail(root, errors, registry_path, f"cannot load agent model profiles: {error}")
        return
    validator = Draft202012Validator(schema)
    schema_errors = sorted(validator.iter_errors(registry), key=lambda item: list(item.path))
    for error in schema_errors:
        field = ".".join(map(str, error.absolute_path)) or "registry"
        fail(root, errors, registry_path, f"schema validation failed at {field}: {error.message}")
    if schema_errors or not isinstance(registry, dict):
        return
    try:
        names_registry = yaml.safe_load(names_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        fail(root, errors, names_path, f"cannot load agent name registry: {error}")
        return

    names = names_registry.get("agent_names", []) if isinstance(names_registry, dict) else []
    profiles = registry["model_profiles"]
    aliases = registry.get("compatibility_aliases", {})

    for alias_name in aliases:
        if alias_name in profiles:
            fail(
                root,
                errors,
                registry_path,
                f"compatibility_aliases.{alias_name} must not shadow a model profile",
            )
            continue
        resolved, cycle = resolve_profile_reference(alias_name, profiles, aliases)
        if cycle:
            fail(
                root,
                errors,
                registry_path,
                "compatibility alias cycle detected: " + " -> ".join(cycle),
            )
        elif resolved is None:
            fail(
                root,
                errors,
                registry_path,
                f"compatibility_aliases.{alias_name} references unknown profile {aliases[alias_name]!r}",
            )

    for profile_name, profile in profiles.items():
        preferred_name = profile["preferred_agent_name"]
        fallback = profile["fallback_profile"]
        if preferred_name not in names:
            fail(
                root,
                errors,
                registry_path,
                f"model_profiles.{profile_name}.preferred_agent_name must be registered",
            )
        if fallback is None:
            continue
        resolved_fallback, alias_cycle = resolve_profile_reference(fallback, profiles, aliases)
        if alias_cycle:
            fail(
                root,
                errors,
                registry_path,
                f"model_profiles.{profile_name}.fallback_profile resolves through alias cycle: "
                + " -> ".join(alias_cycle),
            )
            continue
        if resolved_fallback is None:
            fail(
                root,
                errors,
                registry_path,
                f"model_profiles.{profile_name}.fallback_profile references unknown profile {fallback!r}",
            )
            continue
        if resolved_fallback == profile_name:
            fail(
                root,
                errors,
                registry_path,
                f"model_profiles.{profile_name}.fallback_profile must not resolve to itself",
            )
            continue
        source_tier = profile["capability_tier"]
        target_tier = profiles[resolved_fallback]["capability_tier"]
        if CAPABILITY_LEVEL[target_tier] < CAPABILITY_LEVEL[source_tier]:
            fail(
                root,
                errors,
                registry_path,
                f"model_profiles.{profile_name}.fallback_profile must not reduce capability "
                f"from {source_tier!r} to {target_tier!r}",
            )

    reported_cycles: set[frozenset[str]] = set()
    for profile_name in profiles:
        path: list[str] = []
        current: str | None = profile_name
        while current is not None and current in profiles:
            if current in path:
                cycle = frozenset(path[path.index(current) :])
                if cycle not in reported_cycles:
                    fail(
                        root,
                        errors,
                        registry_path,
                        "fallback_profile cycle detected: "
                        + " -> ".join(path[path.index(current) :] + [current]),
                    )
                    reported_cycles.add(cycle)
                break
            path.append(current)
            fallback = profiles[current]["fallback_profile"]
            if fallback is None:
                break
            resolved, alias_cycle = resolve_profile_reference(fallback, profiles, aliases)
            if alias_cycle or resolved is None:
                break
            current = resolved


def validate_links(root: Path, errors: list[str]) -> None:
    for path in sorted(root.rglob("*.md")):
        if is_ignored_scan_path(root, path):
            continue
        for target in LINK.findall(path.read_text(encoding="utf-8")):
            target = target.strip().split(maxsplit=1)[0].strip("<>")
            if not target or target.startswith(("#", "/", "//")) or ":" in target:
                continue
            destination = target.split("#", 1)[0].split("?", 1)[0]
            if destination and not (path.parent / unquote(destination)).exists():
                fail(root, errors, path, f"relative link target does not exist: {target}")


def validate_version(root: Path, errors: list[str]) -> None:
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    changelog = root / "CHANGELOG.md"
    match = CHANGELOG_VERSION.search(changelog.read_text(encoding="utf-8"))
    if not match:
        fail(root, errors, changelog, "does not contain a release version heading")
    elif match.group(1) != version:
        fail(root, errors, changelog, f"latest version {match.group(1)!r} does not match VERSION {version!r}")


def validate_whitespace(root: Path, errors: list[str]) -> None:
    for path in sorted(root.rglob("*")):
        if not path.is_file() or is_ignored_scan_path(root, path):
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if content and not content.endswith("\n"):
            fail(root, errors, path, "must end with a newline")
        for number, line in enumerate(content.splitlines(), 1):
            if line.rstrip(" \t") != line:
                fail(root, errors, path, f"trailing whitespace on line {number}")


def parse_args() -> tuple[Path, bool]:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="repository or adopted .agents directory to validate (default: common repository root)",
    )
    parser.add_argument(
        "--knowledge-only",
        action="store_true",
        help="skip common-repository VERSION and CHANGELOG validation",
    )
    args = parser.parse_args()
    return args.root.resolve(), args.knowledge_only


def main() -> int:
    root, knowledge_only = parse_args()
    errors: list[str] = []
    validate_agent_names(root, errors)
    validate_domain_packs(root, errors)
    validate_authority_policy(root, errors)
    validate_agent_model_profiles(root, errors)
    validate_knowledge(root, errors)
    validate_knowledge_uses(root, errors)
    validate_connection_registries(root, errors)
    validate_operation_envelopes(root, errors)
    validate_operation_receipts(root, errors)
    validate_links(root, errors)
    if not knowledge_only:
        validate_version(root, errors)
    validate_whitespace(root, errors)
    if errors:
        print("Repository validation failed:", file=sys.stderr)
        print(*[f"- {error}" for error in errors], sep="\n", file=sys.stderr)
        return 1
    print("Repository validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
