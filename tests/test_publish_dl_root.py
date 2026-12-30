"""Unit tests for scripts/publish_dl_root.py."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import yaml_compat as yaml

from scripts.publish_dl_root import (
    build_root_bundle,
    load_agent_plugins,
    render_index_html,
    render_llms_txt,
    render_robots_txt,
)


class PublishDlRootTests(unittest.TestCase):
    def test_renders_all_three_products_filters_raw_exe_and_includes_agent_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            matrix_dir = Path(tmp)
            fixtures = {
                "xconnect": {
                    "schemaVersion": 1,
                    "product": "xconnect",
                    "generatedAt": "2026-12-29T13:01:04Z",
                    "defaultChannel": "stable",
                    "channels": {
                        "stable": {
                            "tag": "v1.2.2",
                            "version": "1.2.2",
                            "publishedAt": "2026-12-29T13:01:04Z",
                            "releaseUrl": "https://github.com/shipyard-products/xconnect-app/releases/tag/v1.2.2",
                            "platforms": [
                                {
                                    "id": "macos",
                                    "label": "macOS",
                                    "packages": [
                                        {
                                            "name": "xconnect-v1.2.2.dmg",
                                            "arch": "arm64",
                                            "format": "dmg",
                                            "size": 123,
                                            "sha256": "a" * 64,
                                            "primary": True,
                                            "audience": "end_user",
                                            "path": "/releases/xconnect/v1.2.2/xconnect-v1.2.2.dmg",
                                            "githubUrl": "https://github.com/shipyard-products/xconnect-app/releases/download/v1.2.2/xconnect.dmg",
                                        }
                                    ],
                                }
                            ],
                        }
                    },
                },
                "xworkmate": {
                    "schemaVersion": 1,
                    "product": "xworkmate",
                    "generatedAt": "2026-12-30T06:56:00Z",
                    "defaultChannel": "stable",
                    "channels": {
                        "stable": {
                            "tag": "v1.2.8",
                            "version": "1.2.8",
                            "publishedAt": "2026-12-30T06:56:00Z",
                            "platforms": [
                                {
                                    "id": "ios",
                                    "label": "iOS",
                                    "packages": [
                                        {
                                            "name": "XWorkmate.app.zip",
                                            "arch": "universal",
                                            "format": "zip",
                                            "audience": "internal",
                                            "path": "/releases/xworkmate/v1.2.8/XWorkmate.app.zip",
                                        }
                                    ],
                                },
                                {
                                    "id": "windows",
                                    "label": "Windows",
                                    "packages": [
                                        {
                                            "name": "xworkmate-1.2.8-amd64.msi",
                                            "arch": "amd64",
                                            "format": "msi",
                                            "size": 456,
                                            "sha256": "b" * 64,
                                            "audience": "end_user",
                                            "path": "/releases/xworkmate/v1.2.8/xworkmate-1.2.8-amd64.msi",
                                        }
                                    ],
                                },
                            ],
                        }
                    },
                },
                "xconnect-one": {
                    "schemaVersion": 1,
                    "product": "xconnect-one",
                    "generatedAt": "2026-12-23T05:38:24Z",
                    "defaultChannel": "stable",
                    "channels": {
                        "stable": {
                            "tag": "v0.1.27",
                            "version": "0.1.27",
                            "publishedAt": "2026-12-23T05:38:24Z",
                            "platforms": [
                                {
                                    "id": "linux",
                                    "label": "Linux",
                                    "packages": [
                                        {
                                            "name": "xconnect-one_0.1.27_amd64.deb",
                                            "arch": "amd64",
                                            "format": "deb",
                                            "size": 789,
                                            "sha256": "c" * 64,
                                            "audience": "end_user",
                                            "path": "/releases/xconnect-one/v0.1.27/xconnect-one_0.1.27_amd64.deb",
                                        },
                                        {
                                            "name": "xconnect-linux-amd64",
                                            "arch": "amd64",
                                            "format": "binary",
                                            "audience": "end_user",
                                            "path": "/releases/xconnect-one/v0.1.27/xconnect-linux-amd64",
                                        },
                                    ],
                                },
                                {
                                    "id": "windows",
                                    "label": "Windows",
                                    "packages": [
                                        {
                                            "name": "xconnect-one-windows-amd64.zip",
                                            "arch": "amd64",
                                            "format": "zip",
                                            "audience": "end_user",
                                            "path": "/releases/xconnect-one/v0.1.27/xconnect-one-windows-amd64.zip",
                                        },
                                        {
                                            "name": "xconnect-windows-amd64.exe",
                                            "arch": "amd64",
                                            "format": "exe",
                                            "audience": "end_user",
                                            "path": "/releases/xconnect-one/v0.1.27/xconnect-windows-amd64.exe",
                                        },
                                    ],
                                },
                            ],
                        }
                    },
                },
            }
            for pid, payload in fixtures.items():
                (matrix_dir / f"{pid}.json").write_text(json.dumps(payload), encoding="utf-8")

            root = Path(__file__).resolve().parent.parent
            catalog = yaml.safe_load((root / "catalog" / "products.yaml").read_text(encoding="utf-8"))
            plugins = load_agent_plugins(root / "catalog" / "agent-plugins.json", fetch_versions=False)
            self.assertEqual(sum(1 for p in plugins if p["collection"] == "first_party"), 17)
            self.assertEqual(sum(1 for p in plugins if p["collection"] == "community"), 7)

            agg = build_root_bundle(
                catalog=catalog,
                product_ids=["xconnect", "xworkmate", "xconnect-one"],
                matrix_dir=matrix_dir,
                fetch_matrices=False,
                agent_plugins=plugins,
                generated_at="2026-12-30T08:00:00Z",
            )
            self.assertEqual([p["id"] for p in agg["products"]], ["xconnect", "xworkmate", "xconnect-one"])

            html_doc = render_index_html(agg)
            self.assertIn('rel="canonical" href="https://xworktech.com/download/"', html_doc)
            self.assertIn('"@type": "SoftwareApplication"', html_doc)
            self.assertIn("xconnect-one_0.1.27_amd64.deb", html_doc)
            self.assertNotIn("xconnect-windows-amd64.exe", html_doc)
            self.assertNotIn("xconnect-linux-amd64", html_doc)
            self.assertNotIn("XWorkmate.app.zip", html_doc)
            self.assertIn("@ai-workspace-lab/dsh-release-orchestrator", html_doc)
            self.assertIn("DeepSeek DSH", html_doc)
            self.assertIn("GPT Codex", html_doc)
            self.assertIn("Google AGY", html_doc)
            self.assertIn("🟡 Skill 可复用", html_doc)
            self.assertIn("🟡 Skill Reusable", html_doc)
            self.assertIn("🔵 被调用", html_doc)
            self.assertIn("🔵 Callable via DSH", html_doc)
            self.assertIn('data-set-lang="zh"', html_doc)
            self.assertIn('data-set-lang="en"', html_doc)
            self.assertIn("dshmarket", html_doc)
            self.assertIn("HarmonyOS", html_doc)

            llms_doc = render_llms_txt(agg)
            self.assertIn("## XConnect-APP (v1.2.2)", llms_doc)
            self.assertIn("## XWorkmate (v1.2.8)", llms_doc)
            self.assertIn("## XConnect-One (v0.1.27)", llms_doc)
            self.assertIn("First-Party: 17 · Community: 7", llms_doc)
            self.assertIn("DeepSeek DSH=Native, GPT Codex=Native, Google AGY=Native", llms_doc)
            self.assertIn("GPT Codex=Skill Reusable, Google AGY=Skill Reusable", llms_doc)
            self.assertIn("@ai-workspace-lab/dsh-chat-import", llms_doc)
            self.assertNotIn("xconnect-windows-amd64.exe", llms_doc)

            robots_doc = render_robots_txt()
            self.assertIn("Content-Signal: search=yes, ai-input=yes, ai-train=no", robots_doc)
            self.assertIn("Allow: /matrix.json", robots_doc)


if __name__ == "__main__":
    unittest.main()
