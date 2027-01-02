#!/usr/bin/env python3
"""Mirror immutable GHCR images to GCP Artifact Registry for Cloud Run canary offloading.

Pure Python 3.9+ stdlib helper (reuses scripts/yaml_compat.py so PyYAML is optional).
Enforces:
- Catalog-declared source -> target repository mapping (no ad-hoc cross-repo copies).
- Immutable source references only (rejects :latest and mutable tags; requires sha-* or @sha256:...).
- TTL bounds strictly within 15..60 minutes (default 30) with GCP-compliant Unix-epoch labels.
- Fail-safe --dry-run planning without invoking external mirror tools.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_CATALOG = REPO_ROOT / "catalog" / "canary-images.yaml"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import yaml_compat  # noqa: E402

SHA_TAG_RE = re.compile(r"^sha-([0-9a-fA-F]{7,40})$")
DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
OCI_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
GCP_LABEL_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
GCP_LABEL_VALUE_RE = re.compile(r"^[a-z0-9_-]{1,63}$")
CANONICAL_TARGET_PREFIX = "asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/"


class MirrorError(ValueError):
    """Validation or execution error for canary image mirroring."""


def load_catalog(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise MirrorError(f"Catalog file not found: {path}")
    data = yaml_compat.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MirrorError(f"Catalog must be a YAML mapping: {path}")
    services = data.get("services")
    if not isinstance(services, dict) or not services:
        raise MirrorError(f"Catalog must declare a non-empty 'services' mapping: {path}")
    return data


def resolve_service(catalog: dict[str, Any], requested: str) -> tuple[str, dict[str, Any]]:
    key = requested.strip().lower()
    if not key:
        raise MirrorError("Service name must not be empty.")
    services = catalog["services"]
    if key in services and isinstance(services[key], dict):
        return key, services[key]
    for svc_name, cfg in services.items():
        if not isinstance(cfg, dict):
            continue
        aliases = cfg.get("aliases") or []
        if isinstance(aliases, list) and key in [str(a).strip().lower() for a in aliases]:
            return str(svc_name), cfg
    known = ", ".join(sorted(services.keys()))
    raise MirrorError(f"Unknown service '{requested}'. Known services: {known}")


def split_image_ref(ref: str) -> tuple[str, str | None, str | None]:
    """Split an OCI image reference into (repository, tag, digest)."""
    raw = ref.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise MirrorError(f"Invalid image reference: {ref!r}")

    digest: str | None = None
    name_part = raw
    if "@" in raw:
        parts = raw.split("@")
        if len(parts) != 2:
            raise MirrorError(f"Image reference must contain at most one '@': {ref!r}")
        name_part, digest = parts[0], parts[1]
        if not DIGEST_RE.match(digest):
            raise MirrorError(f"Invalid OCI digest (expected sha256:<64-hex>): {digest!r}")

    last_slash = name_part.rfind("/")
    last_colon = name_part.rfind(":")
    if last_colon > last_slash:
        repo = name_part[:last_colon]
        tag: str | None = name_part[last_colon + 1 :]
        if not tag:
            raise MirrorError(f"Empty tag in image reference: {ref!r}")
    else:
        repo = name_part
        tag = None

    if not repo:
        raise MirrorError(f"Missing repository in image reference: {ref!r}")
    return repo, tag, digest


def validate_source_ref(source_ref: str, expected_source_repo: str) -> dict[str, str | None]:
    repo, tag, digest = split_image_ref(source_ref)
    if repo != expected_source_repo:
        raise MirrorError(
            f"Source repository mismatch: got '{repo}', expected '{expected_source_repo}' from catalog."
        )

    if tag is not None and tag.lower() == "latest":
        raise MirrorError(f"Refusing mutable ':latest' image tag in source ref: {source_ref!r}")

    release_sha: str | None = None
    if tag is not None:
        m = SHA_TAG_RE.match(tag)
        if m:
            release_sha = m.group(1).lower()[:12]
        elif digest is None:
            raise MirrorError(
                f"Source tag must be immutable 'sha-<hex>' or accompanied by '@sha256:<64-hex>': {source_ref!r}"
            )
    elif digest is None:
        raise MirrorError(
            f"Source reference must include an immutable 'sha-<hex>' tag or '@sha256:<64-hex>' digest: {source_ref!r}"
        )

    if release_sha is None and digest is not None:
        release_sha = digest.split(":", 1)[1].lower()[:12]

    return {
        "repo": repo,
        "tag": tag,
        "digest": digest,
        "release_sha": release_sha,
    }


def resolve_target_tag(target_tag: str, parsed_source: dict[str, str | None]) -> str:
    candidate = target_tag.strip() if target_tag else ""
    if not candidate:
        release_sha = parsed_source.get("release_sha") or ""
        if not release_sha:
            raise MirrorError("Cannot derive canary target tag without release SHA or digest.")
        candidate = f"canary-{release_sha}"

    lower = candidate.lower()
    if lower == "latest" or lower.endswith("-latest") or lower.startswith("latest-"):
        raise MirrorError(f"Refusing mutable target tag containing 'latest': {candidate!r}")
    if ":" in candidate or not OCI_TAG_RE.match(candidate):
        raise MirrorError(f"Invalid OCI target tag: {candidate!r}")
    return candidate


def validate_target_repo(target_repo: str) -> str:
    repo = target_repo.strip()
    if not repo.startswith(CANONICAL_TARGET_PREFIX):
        raise MirrorError(
            f"Target repository must reside under '{CANONICAL_TARGET_PREFIX}': got '{repo}'"
        )
    if ":" in repo or "@" in repo:
        raise MirrorError(f"Catalog target_repo must not include a tag or digest: {repo!r}")
    return repo


def validate_ttl_minutes(ttl_minutes: int, defaults: dict[str, Any]) -> int:
    ttl_min = int(defaults.get("ttl_minutes_min", 15))
    ttl_max = int(defaults.get("ttl_minutes_max", 60))
    if not isinstance(ttl_minutes, int) or isinstance(ttl_minutes, bool):
        raise MirrorError(f"ttl-minutes must be an integer, got {ttl_minutes!r}")
    if ttl_minutes < ttl_min or ttl_minutes > ttl_max:
        raise MirrorError(
            f"ttl-minutes must be within [{ttl_min}, {ttl_max}], got {ttl_minutes}."
        )
    return ttl_minutes


def normalize_label_value(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-")
    if not cleaned:
        raise MirrorError(f"Cannot normalize empty GCP label value from {raw!r}")
    return cleaned[:63]


def validate_gcp_labels(labels: dict[str, str]) -> dict[str, str]:
    validated: dict[str, str] = {}
    for key, value in labels.items():
        if not GCP_LABEL_KEY_RE.match(key):
            raise MirrorError(f"Invalid GCP label key: {key!r}")
        if not GCP_LABEL_VALUE_RE.match(value):
            raise MirrorError(
                f"Invalid GCP label value for '{key}': {value!r} (lowercase [a-z0-9_-], no colons, <=63 chars)."
            )
        validated[key] = value
    return validated


def build_ttl_labels(
    *,
    service_name: str,
    release_sha: str,
    canary_mode: str,
    ttl_minutes: int,
    now_epoch: int,
) -> dict[str, str]:
    expires_at = now_epoch + ttl_minutes * 60
    labels = {
        "managed-by": "canary-offloader",
        "service-name": normalize_label_value(service_name),
        "release-sha": normalize_label_value(release_sha),
        "canary-mode": normalize_label_value(canary_mode),
        "ttl-minutes": str(ttl_minutes),
        "ttl-expires-at": str(expires_at),
    }
    return validate_gcp_labels(labels)


def select_mirror_tool(
    preferred: str,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> str | None:
    if preferred == "crane":
        return "crane" if which_fn("crane") else None
    if preferred == "docker":
        return "docker" if which_fn("docker") else None
    if which_fn("crane"):
        return "crane"
    if which_fn("docker"):
        return "docker"
    return None


def build_mirror_command(
    tool: str,
    source_ref: str,
    target_ref: str,
    platform: str,
) -> list[str]:
    if tool == "crane":
        return ["crane", "copy", "--platform", platform, source_ref, target_ref]
    if tool == "docker":
        return ["docker", "buildx", "imagetools", "create", "--tag", target_ref, source_ref]
    raise MirrorError(f"Unsupported mirror tool: {tool!r}")


def plan_mirror(
    *,
    catalog_path: Path,
    service: str,
    source_ref: str,
    target_tag: str = "",
    ttl_minutes: int | None = None,
    now_epoch: int | None = None,
    tool: str = "auto",
    dry_run: bool = False,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    catalog = load_catalog(catalog_path)
    defaults = catalog.get("defaults") or {}
    if not isinstance(defaults, dict):
        defaults = {}

    svc_name, svc_cfg = resolve_service(catalog, service)
    source_repo = str(svc_cfg.get("source_repo") or "").strip()
    target_repo = validate_target_repo(str(svc_cfg.get("target_repo") or ""))
    platform = str(svc_cfg.get("platform") or defaults.get("platform") or "linux/amd64").strip()
    canary_mode = str(svc_cfg.get("canary_mode") or defaults.get("canary_mode") or "mode-a").strip()
    keep_tags = int(
        svc_cfg.get("ttl_cleanup_keep_canary_tags", defaults.get("ttl_cleanup_keep_canary_tags", 0))
    )
    older_than_days = int(
        svc_cfg.get("ttl_cleanup_older_than_days", defaults.get("ttl_cleanup_older_than_days", 0))
    )
    older_than_minutes = int(
        svc_cfg.get("ttl_cleanup_older_than_minutes", defaults.get("ttl_cleanup_older_than_minutes", 60))
    )

    if ttl_minutes is None:
        ttl_minutes = int(defaults.get("ttl_minutes_default", 30))
    ttl_val = validate_ttl_minutes(ttl_minutes, defaults)

    parsed_source = validate_source_ref(source_ref, source_repo)
    resolved_tag = resolve_target_tag(target_tag, parsed_source)
    target_ref = f"{target_repo}:{resolved_tag}"
    source_digest = parsed_source.get("digest")
    target_digest_ref = f"{target_repo}@{source_digest}" if source_digest else None
    immutable_ref = target_digest_ref or target_ref

    epoch = int(time.time()) if now_epoch is None else int(now_epoch)
    release_sha = parsed_source["release_sha"] or ""
    labels = build_ttl_labels(
        service_name=svc_name,
        release_sha=release_sha,
        canary_mode=canary_mode,
        ttl_minutes=ttl_val,
        now_epoch=epoch,
    )

    detected_tool = select_mirror_tool(tool, which_fn=which_fn)
    planned_tool = detected_tool or ("docker" if tool == "docker" else "crane")
    command = build_mirror_command(planned_tool, source_ref.strip(), target_ref, platform)

    return {
        "schema_version": 1,
        "service": svc_name,
        "requested_service": service,
        "source_ref": source_ref.strip(),
        "source_repo": source_repo,
        "source_tag": parsed_source.get("tag"),
        "source_digest": source_digest,
        "target_repo": target_repo,
        "target_tag": resolved_tag,
        "target_ref": target_ref,
        "target_digest_ref": target_digest_ref,
        "immutable_ref": immutable_ref,
        "platform": platform,
        "canary_mode": canary_mode,
        "labels": labels,
        "cleanup_policy": {
            "ttl_cleanup_keep_canary_tags": keep_tags,
            "ttl_cleanup_older_than_days": older_than_days,
            "ttl_cleanup_older_than_minutes": older_than_minutes,
            "orphan_reaper_ceiling_minutes": int(defaults.get("orphan_reaper_ceiling_minutes", 60)),
        },
        "tool_selected": detected_tool,
        "planned_tool": planned_tool,
        "command": command,
        "dry_run": dry_run,
        "executed": False,
        "resolved_digest": source_digest,
    }


def execute_mirror(
    plan: dict[str, Any],
    *,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    result = dict(plan)
    if result.get("dry_run"):
        return result

    selected_tool = result.get("tool_selected")
    if not selected_tool:
        raise MirrorError(
            "Neither 'crane' nor 'docker' is installed; cannot execute mirror without --dry-run."
        )

    proc = run_fn(result["command"], check=False, text=True, capture_output=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise MirrorError(
            f"Mirror command failed with exit code {proc.returncode}: {detail}"
        )

    result["executed"] = True
    if selected_tool == "crane" and not result.get("resolved_digest"):
        dig_proc = run_fn(
            ["crane", "digest", "--platform", result["platform"], result["target_ref"]],
            check=False,
            text=True,
            capture_output=True,
        )
        digest_out = (dig_proc.stdout or "").strip()
        if dig_proc.returncode == 0 and DIGEST_RE.match(digest_out):
            result["resolved_digest"] = digest_out
            result["target_digest_ref"] = f"{result['target_repo']}@{digest_out}"
            result["immutable_ref"] = result["target_digest_ref"]
    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate and mirror immutable GHCR images to GCP Artifact Registry."
    )
    parser.add_argument(
        "--catalog",
        default=str(DEFAULT_CATALOG),
        help="Path to catalog/canary-images.yaml",
    )
    parser.add_argument(
        "--service",
        required=True,
        help="Catalog service name or alias (billing-service, accounts, console, portal)",
    )
    parser.add_argument(
        "--source-ref",
        required=True,
        help="Immutable GHCR source image reference (sha-* tag or @sha256:... digest)",
    )
    parser.add_argument(
        "--target-tag",
        default="",
        help="Optional explicit Artifact Registry tag (defaults to canary-<shortsha>)",
    )
    parser.add_argument(
        "--ttl-minutes",
        type=int,
        default=None,
        help="Cloud Run canary TTL in minutes (15..60, default from catalog: 30)",
    )
    parser.add_argument(
        "--now-epoch",
        type=int,
        default=None,
        help="Optional Unix epoch override for deterministic ttl-expires-at generation",
    )
    parser.add_argument(
        "--tool",
        choices=("auto", "crane", "docker"),
        default="auto",
        help="Mirror CLI tool preference (auto prefers crane, then docker)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and emit planned target ref + TTL labels without running copy commands",
    )
    parser.add_argument(
        "--output-json",
        default="",
        help="Optional path to write the JSON result document",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        plan = plan_mirror(
            catalog_path=Path(args.catalog),
            service=args.service,
            source_ref=args.source_ref,
            target_tag=args.target_tag,
            ttl_minutes=args.ttl_minutes,
            now_epoch=args.now_epoch,
            tool=args.tool,
            dry_run=args.dry_run,
        )
        result = execute_mirror(plan)
    except MirrorError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
