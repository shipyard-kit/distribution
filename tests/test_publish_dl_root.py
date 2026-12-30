"""Unit tests for scripts/publish_dl_root.py."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import yaml_compat as yaml

from scripts.publish_dl_root import (
    build_root_bundle,
    render_index_html,
    render_llms_txt,
    render_robots_txt,
)


class PublishDlRootTests(unittest.TestCase):
    def test_renders_all_three_products_and_files(self) -> None:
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
                                    "id": "windows",
                                    "label": "Windows",
                                    "packages": [
                                        {
                                            "name": "xworkmate-1.2.8-amd64.msi",
                                            "arch": "amd64",
                                            "format": "msi",
                                            "size": 456,
                                            "sha256": "b" * 64,
                                            "path": "/releases/xworkmate/v1.2.8/xworkmate-1.2.8-amd64.msi",
                                        }
                                    ],
                                }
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
                                            "name": "xconnect-linux-amd64",
                                            "arch": "amd64",
                                            "format": "bin",
                                            "size": 789,
                                            "sha256": "c" * 64,
                                            "path": "/releases/xconnect-one/v0.1.27/xconnect-linux-amd64",
                                        }
                                    ],
                                }
                            ],
                        }
                    },
                },
            }
            for pid, payload in fixtures.items():
                (matrix_dir / f"{pid}.json").write_text(json.dumps(payload), encoding="utf-8")

            catalog = yaml.safe_load(
                (Path(__file__).resolve().parent.parent / "catalog" / "products.yaml").read_text(
                    encoding="utf-8"
                )
            )
            agg = build_root_bundle(
                catalog=catalog,
                product_ids=["xconnect", "xworkmate", "xconnect-one"],
                matrix_dir=matrix_dir,
                fetch_matrices=False,
                generated_at="2026-12-30T08:00:00Z",
            )
            self.assertEqual([p["id"] for p in agg["products"]], ["xconnect", "xworkmate", "xconnect-one"])

            html_doc = render_index_html(agg)
            self.assertIn('rel="canonical" href="https://xworktech.com/download/"', html_doc)
            self.assertIn('"@type": "SoftwareApplication"', html_doc)
            self.assertIn("https://dl.svc.plus/releases/xworkmate/v1.2.8/xworkmate-1.2.8-amd64.msi", html_doc)
            self.assertIn("https://cn-dl.svc.plus/releases/xconnect-one/v0.1.27/xconnect-linux-amd64", html_doc)
            self.assertIn("https://testflight.apple.com/join/5gPuRsBr", html_doc)

            llms_doc = render_llms_txt(agg)
            self.assertIn("## XConnect-APP (v1.2.2)", llms_doc)
            self.assertIn("## XWorkmate (v1.2.8)", llms_doc)
            self.assertIn("## XConnect-One (v0.1.27)", llms_doc)
            self.assertIn("https://dl.svc.plus/matrix.json", llms_doc)

            robots_doc = render_robots_txt()
            self.assertIn("Content-Signal: search=yes, ai-input=yes, ai-train=no", robots_doc)
            self.assertIn("Allow: /matrix.json", robots_doc)


if __name__ == "__main__":
    unittest.main()
