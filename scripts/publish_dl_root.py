#!/usr/bin/env python3
"""Render unified AI/SEO/GEO-friendly root discovery files for dl.svc.plus & cn-dl.svc.plus.

Reads live `release-matrix.json` for the core client apps (`xconnect`, `xworkmate`,
`xconnect-one`) from `catalog/products.yaml`, optionally fetches the public DSH
agent plugin repositories (`shipyard-products` + `shipyard-kit/dsh-workspace-templates`),
and emits four files into `--output-dir`:
  - index.html  (semantic HTML + Schema.org SoftwareApplication JSON-LD, canonical -> xworktech.com/download/)
  - matrix.json (aggregated stable release matrix + DSH agent plugin index)
  - robots.txt  (explicitly allows search + AI input crawlers with Content-Signal)
  - llms.txt    (structured plain-text download & plugin catalog for AI agents / LLMs)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml_compat as yaml


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PRODUCTS = ("xconnect", "xworkmate", "xconnect-one")
CANONICAL_DOWNLOAD_URL = "https://xworktech.com/download/"
GLOBAL_MIRROR = "https://dl.svc.plus"
CN_MIRROR = "https://cn-dl.svc.plus"

# Exclude raw standalone CLI/helper executables (e.g. xconnect-windows-amd64.exe,
# xconnect-linux-amd64) and internal-only archives (e.g. XWorkmate.app.zip) from
# the public end-user download index.
EXCLUDED_FORMATS = {"binary", "exe"}
EXCLUDED_AUDIENCES = {"internal"}

# Standard end-user installer formats prioritized ahead of generic archives.
STANDARD_INSTALLER_FORMATS = {"dmg", "pkg", "msi", "msix", "deb", "rpm", "apk", "ipa", "appimage"}
INSTALLER_FORMAT_PRIORITY: dict[str, int] = {
    "dmg": 0,
    "pkg": 0,
    "msi": 1,
    "msix": 1,
    "deb": 2,
    "rpm": 3,
    "apk": 4,
    "ipa": 5,
    "appimage": 6,
    "zip": 7,
    "tar.gz": 8,
}

DSH_ORGS_AND_REPOS = (
    "shipyard-products",
)
EXTRA_DSH_REPOS = (
    "shipyard-kit/dsh-workspace-templates",
)

APP_STORE_LINKS: dict[str, list[dict[str, str]]] = {
    "xconnect": [
        {
            "platform": "iOS / iPadOS / Mac",
            "label": "TestFlight (Public Beta)",
            "url": "https://testflight.apple.com/join/5gPuRsBr",
        },
        {
            "platform": "Android",
            "label": "Google Play",
            "url": "https://play.google.com/store/apps/details?id=plus.svc.xconnect",
        },
        {
            "platform": "Windows",
            "label": "Microsoft Store",
            "url": "https://apps.microsoft.com/detail/9mx4zclgfk5h",
        },
    ],
}

OS_CATEGORY_MAP: dict[str, str] = {
    "xconnect": "NetworkingApplication",
    "xworkmate": "DeveloperApplication",
    "xconnect-one": "DeveloperApplication",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog",
        default=str(ROOT_DIR / "catalog" / "products.yaml"),
        help="Path to catalog/products.yaml",
    )
    parser.add_argument(
        "--products",
        default=",".join(DEFAULT_PRODUCTS),
        help="Comma-separated product IDs to aggregate (default: xconnect,xworkmate,xconnect-one)",
    )
    parser.add_argument(
        "--matrix-dir",
        default="",
        help="Optional local directory containing <product>.json or <product>/release-matrix.json",
    )
    parser.add_argument(
        "--fetch-matrices",
        action="store_true",
        help="Fetch live release-matrix.json from dl.svc.plus / cn-dl.svc.plus",
    )
    parser.add_argument(
        "--dsh-plugins-json",
        default="",
        help="Optional local JSON file containing pre-fetched DSH plugin entries",
    )
    parser.add_argument(
        "--fetch-dsh-plugins",
        action="store_true",
        help="Fetch public DSH agent plugin repos from GitHub API",
    )
    parser.add_argument(
        "--output-dir",
        default=str(ROOT_DIR / "dist-dl-root"),
        help="Output directory for index.html, matrix.json, robots.txt, llms.txt",
    )
    parser.add_argument(
        "--generated-at",
        default="",
        help="Optional ISO-8601 UTC timestamp override for deterministic tests",
    )
    return parser.parse_args()


def _github_headers() -> dict[str, str]:
    headers = {
        "User-Agent": "svc-plus-distribution/1.0",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def load_product_matrix(
    product_id: str,
    product_cfg: dict[str, Any],
    matrix_dir: Path | None,
    fetch_matrices: bool,
) -> dict[str, Any] | None:
    if matrix_dir is not None:
        for candidate in (
            matrix_dir / f"{product_id}.json",
            matrix_dir / product_id / "release-matrix.json",
        ):
            if candidate.is_file():
                return json.loads(candidate.read_text(encoding="utf-8"))

    if not fetch_matrices:
        return None

    for url in (
        product_cfg.get("release_matrix_url"),
        product_cfg.get("cn_release_matrix_url"),
    ):
        if not url:
            continue
        try:
            req = Request(str(url), headers={"User-Agent": "svc-plus-distribution/1.0"})
            with urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (URLError, TimeoutError, json.JSONDecodeError, OSError):
            continue
    return None


def _is_dsh_plugin_repo(repo: dict[str, Any]) -> bool:
    if repo.get("archived") or repo.get("private") or repo.get("disabled"):
        return False
    name = str(repo.get("name") or "").lower()
    return name.startswith("dsh-") or name.startswith("awesome-dsh")


def fetch_dsh_plugins_from_github() -> list[dict[str, Any]]:
    headers = _github_headers()
    found: dict[str, dict[str, Any]] = {}

    for org in DSH_ORGS_AND_REPOS:
        url = f"https://api.github.com/orgs/{org}/repos?per_page=100&type=public&sort=updated"
        try:
            with urlopen(Request(url, headers=headers), timeout=15) as resp:
                items = json.loads(resp.read().decode("utf-8"))
        except (URLError, TimeoutError, json.JSONDecodeError, OSError):
            items = []
        for repo in items if isinstance(items, list) else []:
            if not _is_dsh_plugin_repo(repo):
                continue
            full_name = str(repo.get("full_name") or f"{org}/{repo.get('name')}")
            found[full_name.lower()] = {
                "name": str(repo.get("name") or ""),
                "fullName": full_name,
                "url": str(repo.get("html_url") or ""),
                "description": str(repo.get("description") or "").strip(),
                "pushedAt": str(repo.get("pushed_at") or ""),
                "topics": list(repo.get("topics") or []),
            }

    for slug in EXTRA_DSH_REPOS:
        url = f"https://api.github.com/repos/{slug}"
        try:
            with urlopen(Request(url, headers=headers), timeout=15) as resp:
                repo = json.loads(resp.read().decode("utf-8"))
        except (URLError, TimeoutError, json.JSONDecodeError, OSError):
            continue
        if isinstance(repo, dict) and not repo.get("archived") and not repo.get("private"):
            full_name = str(repo.get("full_name") or slug)
            found[full_name.lower()] = {
                "name": str(repo.get("name") or slug.split("/")[-1]),
                "fullName": full_name,
                "url": str(repo.get("html_url") or f"https://github.com/{slug}"),
                "description": str(repo.get("description") or "").strip(),
                "pushedAt": str(repo.get("pushed_at") or ""),
                "topics": list(repo.get("topics") or []),
            }

    return sorted(found.values(), key=lambda x: x["name"].lower())


def load_dsh_plugins(
    dsh_plugins_json: Path | None,
    fetch_dsh_plugins: bool,
) -> list[dict[str, Any]]:
    if dsh_plugins_json is not None and dsh_plugins_json.is_file():
        data = json.loads(dsh_plugins_json.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return sorted(data, key=lambda x: str(x.get("name") or "").lower())
        if isinstance(data, dict) and isinstance(data.get("plugins"), list):
            return sorted(data["plugins"], key=lambda x: str(x.get("name") or "").lower())
    if fetch_dsh_plugins:
        return fetch_dsh_plugins_from_github()
    return []


def _select_stable_channel(matrix: dict[str, Any]) -> dict[str, Any]:
    channels = matrix.get("channels") or {}
    return (
        channels.get("stable")
        or channels.get(matrix.get("defaultChannel", "stable"))
        or channels.get("latest")
        or {}
    )


def _should_include_package(pkg: dict[str, Any]) -> bool:
    fmt = str(pkg.get("format") or "").strip().lower()
    audience = str(pkg.get("audience") or "").strip().lower()
    name = str(pkg.get("name") or "").strip().lower()
    if fmt in EXCLUDED_FORMATS:
        return False
    if audience in EXCLUDED_AUDIENCES:
        return False
    if name.endswith(".exe"):
        return False
    return True


def _has_version_in_name(name: str, version: str, tag: str) -> bool:
    low = name.lower()
    for token in (version, tag, tag.lstrip("v")):
        tok = str(token or "").strip().lower()
        if tok and tok in low:
            return True
    return False


def _package_sort_key(pkg: dict[str, Any], version: str, tag: str) -> tuple[int, int, int, str, str]:
    fmt = str(pkg.get("format") or "").strip().lower()
    has_ver = _has_version_in_name(str(pkg.get("name") or ""), version, tag)
    is_primary = bool(pkg.get("primary"))
    return (
        INSTALLER_FORMAT_PRIORITY.get(fmt, 99),
        0 if has_ver else 1,
        0 if is_primary else 1,
        str(pkg.get("arch") or ""),
        str(pkg.get("name") or ""),
    )


def _normalize_product_entry(
    product_id: str,
    product_cfg: dict[str, Any],
    matrix: dict[str, Any],
) -> dict[str, Any]:
    channel_data = _select_stable_channel(matrix)
    version = str(channel_data.get("version") or "").strip()
    tag = str(channel_data.get("tag") or version).strip()
    published_at = str(channel_data.get("publishedAt") or matrix.get("generatedAt") or "").strip()
    release_url = str(channel_data.get("releaseUrl") or product_cfg.get("homepage") or "").strip()
    platforms_out: list[dict[str, Any]] = []
    os_names: list[str] = []

    for plat in channel_data.get("platforms") or []:
        plat_id = str(plat.get("id") or "")
        plat_label = str(plat.get("label") or plat_id)
        candidates: list[dict[str, Any]] = []
        for pkg in plat.get("packages") or []:
            if not _should_include_package(pkg):
                continue
            rel_path = str(pkg.get("path") or "").strip()
            if not rel_path:
                continue
            rel_path = rel_path if rel_path.startswith("/") else f"/{rel_path}"
            pkg_name = str(pkg.get("name") or Path(rel_path).name)
            pkg_fmt = str(pkg.get("format") or "").strip().lower()
            candidates.append(
                {
                    "name": pkg_name,
                    "version": version or tag.lstrip("v"),
                    "versioned": _has_version_in_name(pkg_name, version, tag),
                    "arch": str(pkg.get("arch") or ""),
                    "format": pkg_fmt,
                    "size": pkg.get("size"),
                    "sha256": str(pkg.get("sha256") or ""),
                    "primary": bool(pkg.get("primary")),
                    "path": rel_path,
                    "globalUrl": f"{GLOBAL_MIRROR}{rel_path}",
                    "cnUrl": f"{CN_MIRROR}{rel_path}",
                    "githubUrl": str(pkg.get("githubUrl") or ""),
                }
            )
        # If a platform has standard installer formats (dmg/msi/deb/rpm/apk/ipa),
        # drop unversioned generic archives (zip/tar.gz) to keep the list clean.
        has_standard = any(p["format"] in STANDARD_INSTALLER_FORMATS for p in candidates)
        if has_standard:
            filtered = [
                p
                for p in candidates
                if p["format"] in STANDARD_INSTALLER_FORMATS or p["versioned"]
            ]
            if filtered:
                candidates = filtered

        pkgs_out = sorted(candidates, key=lambda p: _package_sort_key(p, version, tag))
        if pkgs_out:
            if plat_label and plat_label not in os_names:
                os_names.append(plat_label)
            platforms_out.append(
                {
                    "id": plat_id,
                    "label": plat_label,
                    "packages": pkgs_out,
                }
            )

    return {
        "id": product_id,
        "name": str(product_cfg.get("name") or product_id),
        "summary": str(product_cfg.get("summary") or ""),
        "homepage": str(product_cfg.get("homepage") or CANONICAL_DOWNLOAD_URL),
        "license": str(product_cfg.get("license") or "Apache-2.0"),
        "channel": "stable",
        "tag": tag,
        "version": version,
        "publishedAt": published_at,
        "releaseUrl": release_url,
        "mirrors": {
            "globalMatrixUrl": f"{GLOBAL_MIRROR}/releases/{product_id}/release-matrix.json",
            "cnMatrixUrl": f"{CN_MIRROR}/releases/{product_id}/release-matrix.json",
        },
        "stores": APP_STORE_LINKS.get(product_id, []),
        "operatingSystems": os_names,
        "platforms": platforms_out,
    }


def render_robots_txt() -> str:
    return (
        "User-agent: *\n"
        "Content-Signal: search=yes, ai-input=yes, ai-train=no\n"
        "Allow: /\n"
        "Allow: /index.html\n"
        "Allow: /matrix.json\n"
        "Allow: /llms.txt\n"
        "Allow: /releases/\n"
        "\n"
        "Sitemap: https://xworktech.com/sitemap.xml\n"
    )


def render_llms_txt(aggregated: dict[str, Any]) -> str:
    lines = [
        "# XWork / svc.plus Public App Downloads & DSH Agent Plugins",
        "",
        "> Official public download mirrors for XConnect, XWorkmate, and XConnect-One (stable channel), plus the DSH agent plugin catalog.",
        f"> Canonical download portal: {CANONICAL_DOWNLOAD_URL}",
        f"> Aggregated matrix (Global R2): {GLOBAL_MIRROR}/matrix.json",
        f"> Aggregated matrix (China OSS): {CN_MIRROR}/matrix.json",
        f"> Updated: {aggregated['generatedAt']}",
        "",
    ]

    for prod in aggregated["products"]:
        lines.append(f"## {prod['name']} ({prod['tag']})")
        if prod.get("summary"):
            lines.append(prod["summary"])
        lines.append(f"- Published: {prod['publishedAt']}")
        lines.append(f"- Matrix (Global R2): {prod['mirrors']['globalMatrixUrl']}")
        lines.append(f"- Matrix (China OSS): {prod['mirrors']['cnMatrixUrl']}")
        if prod.get("releaseUrl"):
            lines.append(f"- GitHub Release: {prod['releaseUrl']}")
        for store in prod.get("stores") or []:
            lines.append(f"- Store · {store['platform']} ({store['label']}): {store['url']}")
        for plat in prod.get("platforms") or []:
            for pkg in plat.get("packages") or []:
                parts = [
                    f"Global {pkg['globalUrl']}",
                    f"CN {pkg['cnUrl']}",
                ]
                if pkg.get("githubUrl"):
                    parts.append(f"GitHub {pkg['githubUrl']}")
                if pkg.get("sha256"):
                    parts.append(f"SHA256 {pkg['sha256']}")
                arch = f" {pkg['arch']}" if pkg.get("arch") else ""
                ver = pkg.get("version") or prod.get("version") or prod.get("tag") or ""
                ver_tag = f" v{ver.lstrip('v')}" if ver else ""
                lines.append(f"- {plat['label']}{arch}{ver_tag} (`{pkg['name']}`): " + " | ".join(parts))
        lines.append("")

    dsh_plugins = aggregated.get("dshPlugins") or []
    if dsh_plugins:
        lines.append(f"## DSH Agent Plugins ({len(dsh_plugins)})")
        lines.append("> Public DeepSeek Harness (dsh) plugins, connectors, bridges, and workspace templates.")
        for plugin in dsh_plugins:
            desc = plugin.get("description") or ""
            suffix = f" — {desc}" if desc else ""
            lines.append(f"- {plugin['name']}: {plugin['url']}{suffix}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_index_html(aggregated: dict[str, Any]) -> str:
    graph_items: list[dict[str, Any]] = []
    for prod in aggregated["products"]:
        graph_items.append(
            {
                "@type": "SoftwareApplication",
                "name": prod["name"],
                "description": prod.get("summary") or f"Official {prod['name']} client release.",
                "applicationCategory": OS_CATEGORY_MAP.get(prod["id"], "SoftwareApplication"),
                "operatingSystem": ", ".join(prod.get("operatingSystems") or []),
                "softwareVersion": prod.get("version") or prod.get("tag"),
                "datePublished": prod.get("publishedAt") or None,
                "license": prod.get("license") or "Apache-2.0",
                "url": CANONICAL_DOWNLOAD_URL,
                "downloadUrl": prod["mirrors"]["globalMatrixUrl"],
                "publisher": {
                    "@type": "Organization",
                    "name": "XWork Technologies",
                    "url": "https://xworktech.com/",
                },
            }
        )

    json_ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@graph": graph_items,
        },
        ensure_ascii=False,
        indent=2,
    )

    sections_html: list[str] = []
    nav_links: list[str] = []
    for prod in aggregated["products"]:
        pid = html.escape(prod["id"])
        pname = html.escape(prod["name"])
        ptag = html.escape(prod["tag"])
        nav_links.append(f'<a href="#{pid}">{pname} <code>{ptag}</code></a>')

        store_items = ""
        if prod.get("stores"):
            li = "".join(
                f'<li><strong>{html.escape(s["platform"])}</strong>: '
                f'<a href="{html.escape(s["url"])}">{html.escape(s["label"])}</a></li>'
                for s in prod["stores"]
            )
            store_items = f"<h3>Official App Stores</h3><ul>{li}</ul>"

        rows = []
        for plat in prod.get("platforms") or []:
            plat_label = html.escape(plat["label"])
            for pkg in plat.get("packages") or []:
                arch = html.escape(pkg.get("arch") or "-")
                name = html.escape(pkg["name"])
                ver_badge = html.escape(pkg.get("version") or prod.get("version") or prod.get("tag") or "-")
                links = [
                    f'<a href="{html.escape(pkg["globalUrl"])}">Global (R2)</a>',
                    f'<a href="{html.escape(pkg["cnUrl"])}">CN (OSS)</a>',
                ]
                if pkg.get("githubUrl"):
                    links.append(f'<a href="{html.escape(pkg["githubUrl"])}">GitHub</a>')
                sha_short = html.escape(pkg["sha256"][:12]) if pkg.get("sha256") else "-"
                sha_title = html.escape(pkg["sha256"]) if pkg.get("sha256") else ""
                rows.append(
                    f"<tr><td>{plat_label}</td><td><code>{ver_badge}</code></td><td>{arch}</td><td><code>{name}</code></td>"
                    f"<td>{' · '.join(links)}</td>"
                    f'<td><code title="{sha_title}">{sha_short}</code></td></tr>'
                )

        release_link = (
            f' · <a href="{html.escape(prod["releaseUrl"])}">GitHub Release</a>'
            if prod.get("releaseUrl")
            else ""
        )
        sections_html.append(
            f'<section id="{pid}">'
            f'<h2>{pname} <span class="badge">{ptag}</span></h2>'
            f'<p class="meta">{html.escape(prod.get("summary") or "")} · Published: {html.escape(prod["publishedAt"])}'
            f' · <a href="{html.escape(prod["mirrors"]["globalMatrixUrl"])}">Global matrix</a>'
            f' · <a href="{html.escape(prod["mirrors"]["cnMatrixUrl"])}">CN matrix</a>'
            f'{release_link}</p>'
            f"{store_items}"
            f"<table><thead><tr><th>Platform</th><th>Version</th><th>Arch</th><th>Package</th><th>Mirrors</th><th>SHA-256</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            f"</section>"
        )

    dsh_plugins = aggregated.get("dshPlugins") or []
    if dsh_plugins:
        nav_links.append(f'<a href="#dsh-plugins">DSH Plugins <code>{len(dsh_plugins)}</code></a>')
        plugin_rows = []
        for plugin in dsh_plugins:
            name = html.escape(plugin["name"])
            url = html.escape(plugin["url"])
            desc = html.escape(plugin.get("description") or "-")
            updated = html.escape(str(plugin.get("pushedAt") or "")[:10] or "-")
            plugin_rows.append(
                f'<tr><td><a href="{url}"><code>{name}</code></a></td>'
                f"<td>{desc}</td><td>{updated}</td></tr>"
            )
        sections_html.append(
            '<section id="dsh-plugins">'
            f'<h2>DSH Agent Plugins <span class="badge">{len(dsh_plugins)}</span></h2>'
            '<p class="meta">Public DeepSeek Harness (<code>dsh</code>) plugins, MCP/A2A bridges, connectors, and workspace templates synced from GitHub.</p>'
            "<table><thead><tr><th>Plugin</th><th>Description</th><th>Updated</th></tr></thead>"
            f"<tbody>{''.join(plugin_rows)}</tbody></table>"
            "</section>"
        )

    generated_esc = html.escape(aggregated["generatedAt"])
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>XWork / svc.plus Public App Downloads &amp; DSH Plugins</title>
  <meta name="description" content="Official public download mirrors for XConnect, XWorkmate, XConnect-One stable releases and the DSH agent plugin catalog (Cloudflare R2 &amp; Aliyun OSS).">
  <link rel="canonical" href="{CANONICAL_DOWNLOAD_URL}">
  <link rel="alternate" type="application/json" href="/matrix.json" title="Aggregated Stable Release &amp; DSH Plugin Matrix">
  <link rel="alternate" type="text/plain" href="/llms.txt" title="LLM Download &amp; Plugin Index">
  <script type="application/ld+json">{json_ld}</script>
  <style>
    body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1040px;margin:2rem auto;padding:0 1rem;line-height:1.6;color:#0f172a;background:#fff}}
    h1{{margin-bottom:.25rem}}
    h2{{margin-top:2.25rem;border-bottom:2px solid #e2e8f0;padding-bottom:.35rem}}
    h3{{margin:1rem 0 .35rem;font-size:1rem;color:#334155}}
    nav{{display:flex;flex-wrap:wrap;gap:.75rem;margin:1rem 0}}
    nav a{{background:#f1f5f9;padding:.35rem .75rem;border-radius:6px;font-weight:500}}
    table{{width:100%;border-collapse:collapse;margin:.75rem 0;font-size:.9rem}}
    th,td{{text-align:left;padding:.5rem .6rem;border-bottom:1px solid #e2e8f0;vertical-align:top}}
    th{{background:#f8fafc;font-weight:600}}
    a{{color:#2563eb;text-decoration:none}}
    a:hover{{text-decoration:underline}}
    code{{font-size:.82rem;background:#f1f5f9;padding:.1rem .3rem;border-radius:4px}}
    .badge{{font-size:.82rem;font-weight:600;background:#e0e7ff;color:#3730a3;padding:.15rem .5rem;border-radius:999px;vertical-align:middle}}
    .meta{{color:#475569;font-size:.88rem;margin:.25rem 0 .75rem}}
    footer{{margin-top:3rem;padding-top:1rem;border-top:1px solid #e2e8f0;color:#64748b;font-size:.85rem}}
    @media (max-width:640px){{table,thead,tbody,tr,th,td{{font-size:.8rem}}}}
  </style>
</head>
<body>
  <header>
    <h1>XWork / svc.plus Public App Downloads &amp; DSH Plugins</h1>
    <p class="meta">Updated: <strong>{generated_esc}</strong> · <a href="{CANONICAL_DOWNLOAD_URL}">Official Download Portal</a> · <a href="/matrix.json">matrix.json</a> · <a href="/llms.txt">llms.txt</a> · <a href="/robots.txt">robots.txt</a></p>
    <nav>{''.join(nav_links)}</nav>
  </header>
  <main>
    {''.join(sections_html)}
  </main>
  <footer>
    Mirrors: <a href="{GLOBAL_MIRROR}/">Global (Cloudflare R2)</a> · <a href="{CN_MIRROR}/">China Mainland / HK (Aliyun OSS)</a> · Canonical: <a href="{CANONICAL_DOWNLOAD_URL}">{CANONICAL_DOWNLOAD_URL}</a>
  </footer>
</body>
</html>
"""


def build_root_bundle(
    catalog: dict[str, Any],
    product_ids: list[str],
    matrix_dir: Path | None,
    fetch_matrices: bool,
    dsh_plugins: list[dict[str, Any]] | None = None,
    generated_at: str = "",
) -> dict[str, Any]:
    products_cfg = catalog.get("products") or {}
    entries: list[dict[str, Any]] = []
    for pid in product_ids:
        pcfg = products_cfg.get(pid)
        if not isinstance(pcfg, dict):
            continue
        raw_matrix = load_product_matrix(pid, pcfg, matrix_dir, fetch_matrices)
        if not raw_matrix:
            continue
        entries.append(_normalize_product_entry(pid, pcfg, raw_matrix))

    if not entries:
        raise RuntimeError(f"No release matrices loaded for products: {', '.join(product_ids)}")

    timestamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schemaVersion": 1,
        "generatedAt": timestamp,
        "canonicalPortal": CANONICAL_DOWNLOAD_URL,
        "mirrors": {
            "global": GLOBAL_MIRROR,
            "cn": CN_MIRROR,
        },
        "channel": "stable",
        "products": entries,
        "dshPlugins": list(dsh_plugins or []),
    }


def main() -> int:
    args = parse_args()
    catalog = yaml.safe_load(Path(args.catalog).read_text(encoding="utf-8"))
    if not isinstance(catalog, dict) or "products" not in catalog:
        raise ValueError(f"Invalid catalog format in {args.catalog}")

    product_ids = [p.strip() for p in args.products.split(",") if p.strip()]
    matrix_dir = Path(args.matrix_dir) if args.matrix_dir else None
    dsh_plugins_path = Path(args.dsh_plugins_json) if args.dsh_plugins_json else None
    dsh_plugins = load_dsh_plugins(dsh_plugins_path, args.fetch_dsh_plugins)
    aggregated = build_root_bundle(
        catalog=catalog,
        product_ids=product_ids,
        matrix_dir=matrix_dir,
        fetch_matrices=args.fetch_matrices,
        dsh_plugins=dsh_plugins,
        generated_at=args.generated_at,
    )

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "matrix.json").write_text(
        json.dumps(aggregated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "robots.txt").write_text(render_robots_txt(), encoding="utf-8")
    (out_dir / "llms.txt").write_text(render_llms_txt(aggregated), encoding="utf-8")
    (out_dir / "index.html").write_text(render_index_html(aggregated), encoding="utf-8")
    print(
        f"Rendered dl-root bundle ({len(aggregated['products'])} products, "
        f"{len(aggregated['dshPlugins'])} DSH plugins) to {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
