#!/usr/bin/env python3
"""Unit tests for scripts/mirror_canary_image.py (pure stdlib unittest)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
CATALOG_PATH = REPO_ROOT / "catalog" / "canary-images.yaml"
SCRIPT_PATH = SCRIPT_DIR / "mirror_canary_image.py"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import mirror_canary_image as mci  # noqa: E402

SAMPLE_DIGEST = "sha256:" + ("a" * 64)
RESOLVED_DIGEST = "sha256:" + ("b" * 64)
FIXED_EPOCH = 1766640000


class TestCanaryImageMirror(unittest.TestCase):
    def test_catalog_contains_expected_services_and_defaults(self) -> None:
        catalog = mci.load_catalog(CATALOG_PATH)
        defaults = catalog["defaults"]
        self.assertEqual(defaults["platform"], "linux/amd64")
        self.assertEqual(defaults["canary_mode"], "mode-a")
        self.assertEqual(defaults["ttl_cleanup_keep_canary_tags"], 0)
        self.assertEqual(defaults["ttl_cleanup_older_than_days"], 0)
        self.assertEqual(defaults["ttl_cleanup_older_than_minutes"], 60)
        self.assertEqual(defaults["orphan_reaper_ceiling_minutes"], 60)

        for svc in ("billing-service", "accounts", "console"):
            resolved_name, cfg = mci.resolve_service(catalog, svc)
            self.assertEqual(resolved_name, svc)
            self.assertEqual(cfg["source_repo"], f"ghcr.io/shipyard-kit/{svc}")
            self.assertEqual(
                cfg["target_repo"],
                f"asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/{svc}",
            )
            self.assertEqual(cfg["platform"], "linux/amd64")
            self.assertEqual(cfg["ttl_cleanup_keep_canary_tags"], 0)
            self.assertEqual(cfg["ttl_cleanup_older_than_days"], 0)
            self.assertEqual(cfg["ttl_cleanup_older_than_minutes"], 60)
            self.assertEqual(cfg["canary_mode"], "mode-a")

        alias_name, alias_cfg = mci.resolve_service(catalog, "portal")
        self.assertEqual(alias_name, "console")
        self.assertEqual(alias_cfg["source_repo"], "ghcr.io/shipyard-kit/console")

    def test_rejects_latest_and_mutable_source_refs(self) -> None:
        bad_refs = [
            "ghcr.io/shipyard-kit/billing-service:latest",
            "ghcr.io/shipyard-kit/billing-service:LATEST",
            f"ghcr.io/shipyard-kit/billing-service:latest@{SAMPLE_DIGEST}",
            "ghcr.io/shipyard-kit/billing-service:main",
            "ghcr.io/shipyard-kit/billing-service:v1.2.3",
            "ghcr.io/shipyard-kit/billing-service",
            "ghcr.io/shipyard-kit/billing-service:sha-123",
            "ghcr.io/shipyard-kit/billing-service@sha256:deadbeef",
            "ghcr.io/shipyard-kit/accounts:sha-7d00cdfb",
        ]
        for ref in bad_refs:
            with self.subTest(source_ref=ref):
                with self.assertRaises(mci.MirrorError):
                    mci.plan_mirror(
                        catalog_path=CATALOG_PATH,
                        service="billing-service",
                        source_ref=ref,
                        now_epoch=FIXED_EPOCH,
                        dry_run=True,
                    )

    def test_rejects_mutable_target_tags(self) -> None:
        for bad_tag in ("latest", "canary-latest", "latest-1", "bad:tag", "a" * 129):
            with self.subTest(target_tag=bad_tag):
                with self.assertRaises(mci.MirrorError):
                    mci.plan_mirror(
                        catalog_path=CATALOG_PATH,
                        service="accounts",
                        source_ref="ghcr.io/shipyard-kit/accounts:sha-7d00cdfb",
                        target_tag=bad_tag,
                        now_epoch=FIXED_EPOCH,
                        dry_run=True,
                    )

    def test_accepts_sha_tag_and_digest_refs(self) -> None:
        plan_sha = mci.plan_mirror(
            catalog_path=CATALOG_PATH,
            service="billing-service",
            source_ref="ghcr.io/shipyard-kit/billing-service:sha-7d00cdfb1234",
            now_epoch=FIXED_EPOCH,
            dry_run=True,
        )
        self.assertEqual(
            plan_sha["target_ref"],
            "asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/billing-service:canary-7d00cdfb1234",
        )
        self.assertEqual(plan_sha["immutable_ref"], plan_sha["target_ref"])
        self.assertIsNone(plan_sha["target_digest_ref"])

        plan_digest = mci.plan_mirror(
            catalog_path=CATALOG_PATH,
            service="portal",
            source_ref=f"ghcr.io/shipyard-kit/console@{SAMPLE_DIGEST}",
            now_epoch=FIXED_EPOCH,
            dry_run=True,
        )
        self.assertEqual(plan_digest["service"], "console")
        self.assertEqual(
            plan_digest["target_ref"],
            f"asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/console:canary-{'a' * 12}",
        )
        self.assertEqual(
            plan_digest["target_digest_ref"],
            f"asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/console@{SAMPLE_DIGEST}",
        )
        self.assertEqual(plan_digest["immutable_ref"], plan_digest["target_digest_ref"])

        plan_both = mci.plan_mirror(
            catalog_path=CATALOG_PATH,
            service="accounts",
            source_ref=f"ghcr.io/shipyard-kit/accounts:sha-7d00cdfb@{SAMPLE_DIGEST}",
            target_tag="canary-7d00cdfb-mode-a",
            now_epoch=FIXED_EPOCH,
            dry_run=True,
        )
        self.assertEqual(
            plan_both["target_ref"],
            "asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/accounts:canary-7d00cdfb-mode-a",
        )
        self.assertEqual(
            plan_both["immutable_ref"],
            f"asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/accounts@{SAMPLE_DIGEST}",
        )

    def test_ttl_bounds_enforced(self) -> None:
        for invalid_ttl in (0, -15, 14, 61, 120):
            with self.subTest(ttl=invalid_ttl):
                with self.assertRaises(mci.MirrorError):
                    mci.plan_mirror(
                        catalog_path=CATALOG_PATH,
                        service="billing-service",
                        source_ref="ghcr.io/shipyard-kit/billing-service:sha-7d00cdfb",
                        ttl_minutes=invalid_ttl,
                        now_epoch=FIXED_EPOCH,
                        dry_run=True,
                    )

        for valid_ttl in (15, 30, 60):
            with self.subTest(ttl=valid_ttl):
                plan = mci.plan_mirror(
                    catalog_path=CATALOG_PATH,
                    service="billing-service",
                    source_ref="ghcr.io/shipyard-kit/billing-service:sha-7d00cdfb",
                    ttl_minutes=valid_ttl,
                    now_epoch=FIXED_EPOCH,
                    dry_run=True,
                )
                self.assertEqual(plan["labels"]["ttl-minutes"], str(valid_ttl))
                self.assertEqual(
                    plan["labels"]["ttl-expires-at"],
                    str(FIXED_EPOCH + valid_ttl * 60),
                )

    def test_gcp_labels_unix_epoch_no_colons_and_length_limit(self) -> None:
        plan = mci.plan_mirror(
            catalog_path=CATALOG_PATH,
            service="billing-service",
            source_ref="ghcr.io/shipyard-kit/billing-service:sha-7d00cdfb",
            now_epoch=FIXED_EPOCH,
            dry_run=True,
        )
        labels = plan["labels"]
        self.assertEqual(labels["managed-by"], "canary-offloader")
        self.assertEqual(labels["canary-mode"], "mode-a")
        self.assertEqual(labels["ttl-minutes"], "30")
        self.assertEqual(labels["ttl-expires-at"], str(FIXED_EPOCH + 1800))
        self.assertTrue(labels["ttl-expires-at"].isdigit())

        for key, value in labels.items():
            self.assertNotIn(":", key)
            self.assertNotIn(":", value)
            self.assertLessEqual(len(key), 63)
            self.assertLessEqual(len(value), 63)
            self.assertEqual(key, key.lower())
            self.assertEqual(value, value.lower())

        with self.assertRaises(mci.MirrorError):
            mci.validate_gcp_labels({"ttl-expires-at": "2026-12-25T05:00:00Z"})
        with self.assertRaises(mci.MirrorError):
            mci.validate_gcp_labels({"managed-by": "a" * 64})
        with self.assertRaises(mci.MirrorError):
            mci.validate_gcp_labels({"BadKey": "ok"})

    def test_dry_run_cli_and_output_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / "mirror-plan.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--dry-run",
                    "--catalog",
                    str(CATALOG_PATH),
                    "--service",
                    "portal",
                    "--source-ref",
                    "ghcr.io/shipyard-kit/console:sha-7d00cdfb",
                    "--target-tag",
                    "canary-7d00cdfb",
                    "--now-epoch",
                    str(FIXED_EPOCH),
                    "--output-json",
                    str(out_file),
                ],
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(out_file.is_file())
            stdout_doc = json.loads(proc.stdout)
            file_doc = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(stdout_doc, file_doc)
            self.assertTrue(file_doc["dry_run"])
            self.assertFalse(file_doc["executed"])
            self.assertEqual(
                file_doc["target_ref"],
                "asia-northeast1-docker.pkg.dev/xworktech-canary/serverless/console:canary-7d00cdfb",
            )
            self.assertEqual(file_doc["labels"]["ttl-expires-at"], str(FIXED_EPOCH + 1800))

    def test_execute_mirror_crane_docker_and_missing_tool(self) -> None:
        plan_missing = mci.plan_mirror(
            catalog_path=CATALOG_PATH,
            service="billing-service",
            source_ref="ghcr.io/shipyard-kit/billing-service:sha-7d00cdfb",
            now_epoch=FIXED_EPOCH,
            dry_run=False,
            which_fn=lambda _: None,
        )
        with self.assertRaises(mci.MirrorError):
            mci.execute_mirror(plan_missing)

        calls: list[list[str]] = []

        def fake_crane_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[1] == "digest":
                return subprocess.CompletedProcess(cmd, 0, stdout=RESOLVED_DIGEST + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        plan_crane = mci.plan_mirror(
            catalog_path=CATALOG_PATH,
            service="billing-service",
            source_ref="ghcr.io/shipyard-kit/billing-service:sha-7d00cdfb",
            now_epoch=FIXED_EPOCH,
            dry_run=False,
            which_fn=lambda name: "/usr/bin/crane" if name == "crane" else None,
        )
        res_crane = mci.execute_mirror(plan_crane, run_fn=fake_crane_run)
        self.assertTrue(res_crane["executed"])
        self.assertEqual(calls[0][:3], ["crane", "copy", "--platform"])
        self.assertEqual(calls[1][0:2], ["crane", "digest"])
        self.assertEqual(res_crane["resolved_digest"], RESOLVED_DIGEST)
        self.assertTrue(res_crane["immutable_ref"].endswith(f"@{RESOLVED_DIGEST}"))

        plan_docker = mci.plan_mirror(
            catalog_path=CATALOG_PATH,
            service="accounts",
            source_ref="ghcr.io/shipyard-kit/accounts:sha-7d00cdfb",
            now_epoch=FIXED_EPOCH,
            dry_run=False,
            which_fn=lambda name: "/usr/bin/docker" if name == "docker" else None,
        )
        self.assertEqual(
            plan_docker["command"][:5],
            ["docker", "buildx", "imagetools", "create", "--tag"],
        )


if __name__ == "__main__":
    unittest.main()
