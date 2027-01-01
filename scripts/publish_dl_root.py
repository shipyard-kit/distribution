#!/usr/bin/env python3
"""Render unified AI/SEO/GEO-friendly root discovery files for dl.xworktech.com & cn-dl.xworktech.com.

Reads live `release-matrix.json` for the core client apps (`xconnect`, `xworkmate`,
`xconnect-one`) from `catalog/products.yaml` and the curated Agent Plugins catalog
(`catalog/agent-plugins.json`, mirrored from `shipyard-kit/portal`), resolves latest
npm versions when `--fetch-agent-plugins` is set, and emits four files into `--output-dir`:
  - index.html  (semantic HTML + Schema.org SoftwareApplication JSON-LD, canonical -> xworktech.com/download/)
  - matrix.json (aggregated stable release matrix + curated Agent Plugins index)
  - robots.txt  (explicitly allows search + AI input crawlers with Content-Signal)
  - llms.txt    (structured plain-text download & Agent Plugin catalog for AI agents / LLMs)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import sys
from typing import Any
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml_compat as yaml


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PRODUCTS = ("xconnect", "xworkmate", "xconnect-one")
CANONICAL_DOWNLOAD_URL = "https://xworktech.com/download/"
CANONICAL_PLUGINS_URL = "https://xworktech.com/download?product=plugins"
GLOBAL_MIRROR = "https://dl.xworktech.com"
CN_MIRROR = "https://cn-dl.xworktech.com"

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

CATEGORY_LABELS: dict[str, dict[str, str]] = {
    "release_ops": {"zh": "发布与运维", "en": "Release & Ops"},
    "multi_agent_bridge": {"zh": "多智能体与桥接", "en": "Multi-Agent & Bridge"},
    "providers_connectors": {"zh": "模型与连接器", "en": "Providers & Connectors"},
    "workbench_sync": {"zh": "工作台与同步", "en": "Workbench & Sync"},
    "ecosystem": {"zh": "市场与生态", "en": "Market & Ecosystem"},
}

HOST_ORDER = ("AGY", "Codex", "GPT Actions", "DSH", "XWorkmate", "Grok Build", "QMD")

# Explicit support-level matrix for the three primary agent hosts:
#   - native:   ships native plugin / extension / MCP integration for that host
#   - skill:    reusable via SKILL.md / instructions (no native plugin.json)
#   - callable: runs inside DSH and invokes that host's CLI/protocol (not a host plugin)
#   - none:     not supported as a plugin for that host
SUPPORT_LEVEL_LABELS: dict[str, dict[str, str]] = {
    "native": {"zh": "✅ 原生支持", "en": "✅ Native", "plainEn": "Native", "cls": "lvl-native"},
    "skill": {"zh": "🟡 Skill 可复用", "en": "🟡 Skill Reusable", "plainEn": "Skill Reusable", "cls": "lvl-skill"},
    "callable": {"zh": "🔵 被调用", "en": "🔵 Callable via DSH", "plainEn": "Callable via DSH", "cls": "lvl-callable"},
    "none": {"zh": "— 不支持", "en": "— Not supported", "plainEn": "Not supported", "cls": "lvl-none"},
}


def _compute_host_support(item: dict[str, Any]) -> dict[str, dict[str, str]]:
    hosts = set(item.get("hosts") or [])
    guides = {str(g.get("host") or "") for g in (item.get("hostGuides") or [])}
    pkg = str(item.get("packageName") or "")

    def _entry(level: str, detail_zh: str = "", detail_en: str = "") -> dict[str, str]:
        meta = SUPPORT_LEVEL_LABELS[level]
        return {
            "level": level,
            "labelZh": meta["zh"],
            "label": meta["plainEn"],
            "detailZh": detail_zh,
            "detailEn": detail_en,
        }

    # DeepSeek DSH
    dsh_entry = (
        _entry("native", "dsh plugin add 原生插件", "Native plugin via dsh plugin add")
        if "DSH" in hosts
        else _entry("none")
    )

    # GPT Codex (OpenAI)
    if "Codex" in hosts or "Codex" in guides:
        codex_entry = _entry(
            "native",
            "Codex 原生插件 / Skill 接入" if "Codex" in guides else "原生支持 Codex",
            "Native Codex plugin / skill integration" if "Codex" in guides else "Native Codex support",
        )
    elif pkg == "@ai-workspace-lab/dsh-release-agent-loop":
        codex_entry = _entry(
            "skill",
            "内置 SKILL.md 可复用（无原生 plugin.json）",
            "Ships reusable SKILL.md (no native plugin.json)",
        )
    elif pkg == "@ai-workspace-lab/dsh-subagent-acp":
        codex_entry = _entry(
            "callable",
            "在 DSH 内经 ACP 调用 Codex CLI",
            "Invokes Codex CLI over ACP from inside DSH",
        )
    else:
        codex_entry = _entry("none")

    # Google AGY (Antigravity)
    if "AGY" in hosts or "AGY" in guides:
        agy_entry = _entry(
            "native",
            "AGY 原生插件 / 侧边栏接入" if "AGY" in guides else "原生支持 AGY",
            "Native AGY plugin / sidebar integration" if "AGY" in guides else "Native AGY support",
        )
    elif pkg == "@ai-workspace-lab/dsh-release-agent-loop":
        agy_entry = _entry(
            "skill",
            "内置 SKILL.md 可复用（无原生 plugin.json）",
            "Ships reusable SKILL.md (no native plugin.json)",
        )
    elif pkg == "@ai-workspace-lab/dsh-subagent-antigravity":
        agy_entry = _entry(
            "callable",
            "在 DSH 内调用 agy CLI",
            "Invokes agy CLI from inside DSH",
        )
    else:
        agy_entry = _entry("none")

    return {
        "deepseekDsh": dsh_entry,
        "gptCodex": codex_entry,
        "googleAgy": agy_entry,
    }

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
        help="Fetch live release-matrix.json from dl.xworktech.com / cn-dl.xworktech.com",
    )
    parser.add_argument(
        "--agent-plugins-catalog",
        default=str(ROOT_DIR / "catalog" / "agent-plugins.json"),
        help="Path to curated Agent Plugins catalog JSON",
    )
    parser.add_argument(
        "--fetch-agent-plugins",
        action="store_true",
        help="Resolve latest versions from registry.npmjs.org for Agent Plugins",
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


def _resolve_npm_latest(package_name: str) -> str | None:
    encoded = quote(package_name, safe="")
    url = f"https://registry.npmjs.org/{encoded}/latest"
    try:
        req = Request(
            url,
            headers={
                "User-Agent": "svc-plus-distribution/1.0",
                "Accept": "application/json",
            },
        )
        with urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            ver = str(data.get("version") or "").strip()
            return ver or None
    except (URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def load_agent_plugins(
    catalog_path: Path | None,
    fetch_versions: bool,
) -> list[dict[str, Any]]:
    if catalog_path is None or not catalog_path.is_file():
        return []
    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    items = raw.get("plugins") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    resolved: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("packageName"):
            continue
        pkg_name = str(item["packageName"])
        version = str(item.get("version") or item.get("fallbackVersion") or "")
        version_source = "fallback"
        if fetch_versions:
            live = _resolve_npm_latest(pkg_name)
            if live:
                version = live
                version_source = "npm"
        resolved.append(
            {
                "id": str(item.get("id") or pkg_name),
                "packageName": pkg_name,
                "collection": str(item.get("collection") or "first_party"),
                "category": str(item.get("category") or "ecosystem"),
                "categoryLabelZh": CATEGORY_LABELS.get(
                    str(item.get("category") or "ecosystem"),
                    {"zh": str(item.get("category") or ""), "en": str(item.get("category") or "")},
                )["zh"],
                "categoryLabelEn": CATEGORY_LABELS.get(
                    str(item.get("category") or "ecosystem"),
                    {"zh": str(item.get("category") or ""), "en": str(item.get("category") or "")},
                )["en"],
                "label": str(item.get("label") or pkg_name),
                "labelZh": str(item.get("labelZh") or item.get("label") or pkg_name),
                "description": str(item.get("description") or ""),
                "descriptionZh": str(item.get("descriptionZh") or item.get("description") or ""),
                "hosts": list(item.get("hosts") or []),
                "hostSupport": _compute_host_support(item),
                "hostGuides": list(item.get("hostGuides") or []),
                "version": version,
                "versionSource": version_source,
                "install": {
                    "dsh": f"dsh plugin add {pkg_name}",
                    "npm": f"npm i -g {pkg_name}",
                    "npx": f"npx -y {pkg_name}",
                },
                "npmUrl": str(item.get("npmUrl") or f"https://www.npmjs.com/package/{pkg_name}"),
                "githubUrl": str(item.get("githubUrl") or ""),
                "note": str(item.get("note") or ""),
                "noteZh": str(item.get("noteZh") or ""),
            }
        )
    return resolved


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
        "# XWork / svc.plus Public App Downloads & Agent Plugins",
        "",
        "> Official public download mirrors for XConnect, XWorkmate, and XConnect-One (stable channel), plus first-party @ai-workspace-lab/* and recommended community DSH Agent plugins.",
        f"> Canonical download portal: {CANONICAL_DOWNLOAD_URL}",
        f"> Agent plugins view: {CANONICAL_PLUGINS_URL}",
        f"> Aggregated matrix (Global R2): {GLOBAL_MIRROR}/matrix.json",
        f"> Aggregated matrix (China OSS): {CN_MIRROR}/matrix.json",
        f"> Supported OS: macOS, Windows, Linux, iOS, Android (HarmonyOS not supported).",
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

    agent_plugins = aggregated.get("agentPlugins") or []
    if agent_plugins:
        first_party = [p for p in agent_plugins if p.get("collection") == "first_party"]
        community = [p for p in agent_plugins if p.get("collection") == "community"]
        lines.append(f"## Agent Plugins (First-Party: {len(first_party)} · Community: {len(community)})")
        for title, subset in (
            (f"### First-Party (shipyard-products · {len(first_party)})", first_party),
            (f"### Recommended Community DSH Plugins (npm · {len(community)})", community),
        ):
            if not subset:
                continue
            lines.append(title)
            for p in subset:
                hs = p.get("hostSupport") or {}
                dsh_s = hs.get("deepseekDsh", {}).get("label", "?")
                codex_s = hs.get("gptCodex", {}).get("label", "?")
                agy_s = hs.get("googleAgy", {}).get("label", "?")
                ver = f"v{str(p['version']).lstrip('v')}" if p.get("version") else ""
                lines.append(
                    f"- {p['labelZh']} (`{p['packageName']}` {ver}) [{p['categoryLabelZh']}] "
                    f"— {p['descriptionZh']} | Support: DeepSeek DSH={dsh_s}, GPT Codex={codex_s}, Google AGY={agy_s} "
                    f"| Install: `{p['install']['dsh']}` | npm: {p['npmUrl']} | GitHub: {p['githubUrl']}"
                )
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _format_support_cell(entry: dict[str, str]) -> str:
    lvl = str(entry.get("level") or "none")
    meta = SUPPORT_LEVEL_LABELS.get(lvl, SUPPORT_LEVEL_LABELS["none"])
    detail_zh = html.escape(str(entry.get("detailZh") or ""))
    detail_en = html.escape(str(entry.get("detailEn") or ""))
    return (
        f'<span class="lvl {meta["cls"]} lang-zh" title="{detail_zh}">{html.escape(meta["zh"])}</span>'
        f'<span class="lvl {meta["cls"]} lang-en" title="{detail_en}">{html.escape(meta["en"])}</span>'
    )


def _bi(zh: str, en: str) -> str:
    return f'<span class="lang-zh">{zh}</span><span class="lang-en">{en}</span>'


def _render_plugin_table(plugins: list[dict[str, Any]]) -> str:
    rows = []
    for p in plugins:
        pkg = html.escape(p["packageName"])
        label_zh = html.escape(p["labelZh"])
        label_en = html.escape(p.get("label") or p["labelZh"])
        cat_zh = html.escape(p["categoryLabelZh"])
        cat_en = html.escape(p.get("categoryLabelEn") or p["categoryLabelZh"])
        ver = html.escape(f"v{str(p.get('version') or '').lstrip('v')}")
        desc_zh = html.escape(p["descriptionZh"])
        desc_en = html.escape(p.get("description") or p["descriptionZh"])
        note_zh = p.get("noteZh") or ""
        note_en = p.get("note") or note_zh
        note_html = (
            f'<div class="note">{_bi(html.escape(note_zh), html.escape(note_en))}</div>'
            if note_zh or note_en
            else ""
        )
        hs = p.get("hostSupport") or {}
        dsh_cell = _format_support_cell(hs.get("deepseekDsh") or {})
        codex_cell = _format_support_cell(hs.get("gptCodex") or {})
        agy_cell = _format_support_cell(hs.get("googleAgy") or {})
        cmd = html.escape(p["install"]["dsh"])
        links = [
            f'<a href="{html.escape(p["npmUrl"])}">npm</a>',
            f'<a href="{html.escape(p["githubUrl"])}">GitHub</a>',
        ]
        for g in p.get("hostGuides") or []:
            g_url = html.escape(g["url"])
            g_zh = html.escape(g.get("labelZh") or g.get("label") or "")
            g_en = html.escape(g.get("label") or g.get("labelZh") or "")
            links.append(f'<a href="{g_url}">{_bi(g_zh, g_en)}</a>')
        rows.append(
            f"<tr>"
            f"<td><strong>{_bi(label_zh, label_en)}</strong><div><code>{pkg}</code></div>"
            f'<div class="meta-sm">{_bi(cat_zh, cat_en)} · <code>{ver}</code></div></td>'
            f'<td class="sup">{dsh_cell}</td>'
            f'<td class="sup">{codex_cell}</td>'
            f'<td class="sup">{agy_cell}</td>'
            f"<td>{_bi(desc_zh, desc_en)}{note_html}<div class=\"cmd-wrap\"><code class=\"cmd\">{cmd}</code></div><div class=\"links\">{' · '.join(links)}</div></td>"
            f"</tr>"
        )
    return (
        "<table><thead><tr>"
        f"<th>{_bi('插件', 'Plugin')}</th>"
        "<th>DeepSeek DSH</th>"
        "<th>GPT Codex</th>"
        "<th>Google AGY</th>"
        f"<th>{_bi('说明与安装命令', 'Description &amp; Install')}</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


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
            store_items = f"<h3>{_bi('官方应用商店', 'Official App Stores')}</h3><ul>{li}</ul>"

        rows = []
        for plat in prod.get("platforms") or []:
            plat_label = html.escape(plat["label"])
            for pkg in plat.get("packages") or []:
                arch = html.escape(pkg.get("arch") or "-")
                name = html.escape(pkg["name"])
                ver_badge = html.escape(pkg.get("version") or prod.get("version") or prod.get("tag") or "-")
                links = [
                    f'<a href="{html.escape(pkg["globalUrl"])}">{_bi("全球 (R2)", "Global (R2)")}</a>',
                    f'<a href="{html.escape(pkg["cnUrl"])}">{_bi("中国大陆 (OSS)", "CN (OSS)")}</a>',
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
            f'<h2>{pname} <span class="badge">{ptag}</span> <span class="stats-pill" data-app-stats="{pid}" hidden></span></h2>'
            f'<p class="meta">{html.escape(prod.get("summary") or "")} · {_bi("发布时间", "Published")}: {html.escape(prod["publishedAt"])}'
            f' · <a href="{html.escape(prod["mirrors"]["globalMatrixUrl"])}">{_bi("全球矩阵", "Global matrix")}</a>'
            f' · <a href="{html.escape(prod["mirrors"]["cnMatrixUrl"])}">{_bi("国内矩阵", "CN matrix")}</a>'
            f'{release_link}</p>'
            f"{store_items}"
            f"<table><thead><tr>"
            f"<th>{_bi('平台', 'Platform')}</th>"
            f"<th>{_bi('版本', 'Version')}</th>"
            f"<th>{_bi('架构', 'Arch')}</th>"
            f"<th>{_bi('安装包', 'Package')}</th>"
            f"<th>{_bi('镜像下载', 'Mirrors')}</th>"
            f"<th>SHA-256</th>"
            f"</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            f"</section>"
        )

    agent_plugins = aggregated.get("agentPlugins") or []
    if agent_plugins:
        first_party = [p for p in agent_plugins if p.get("collection") == "first_party"]
        community = [p for p in agent_plugins if p.get("collection") == "community"]
        nav_links.append(
            f'<a href="#agent-plugins">{_bi("Agent 插件", "Agent Plugins")} <code>{len(agent_plugins)}</code></a>'
        )
        host_summary = " · ".join(
            f"{h} {sum(1 for p in agent_plugins if h in (p.get('hosts') or []))}"
            for h in HOST_ORDER
        )
        plugin_block = [
            '<section id="agent-plugins">',
            f'<h2>{_bi("Agent 插件", "Agent Plugins")} <span class="badge">{_bi(f"自有 {len(first_party)} · 社区 {len(community)}", f"1st-party {len(first_party)} · Community {len(community)}")}</span></h2>',
            f'<p class="meta">{_bi(f"覆盖 <code>shipyard-products</code> 自有 <code>@ai-workspace-lab/*</code> 插件与官方 npm 推荐社区 DSH 插件，支持原生 AGY (Antigravity)、Codex、GPT Actions、DSH 与 XWorkmate · <a href=\"{CANONICAL_PLUGINS_URL}\">独立视图</a>", f"Covers first-party <code>@ai-workspace-lab/*</code> plugins from <code>shipyard-products</code> and recommended community DSH plugins on npm, with native AGY (Antigravity), Codex, GPT Actions, DSH, and XWorkmate support · <a href=\"{CANONICAL_PLUGINS_URL}\">Standalone view</a>")}</p>',
            f'<p class="meta">{_bi("支持宿主", "Hosts")}: {html.escape(host_summary)}</p>',
            '<div class="legend">'
            + _bi(
                '<span class="lvl lvl-native">✅ 原生支持</span> 原生插件/MCP/侧边栏接入 · '
                '<span class="lvl lvl-skill">🟡 Skill 可复用</span> 内置 SKILL.md 可复用 · '
                '<span class="lvl lvl-callable">🔵 被调用</span> 在 DSH 内调用该 CLI/协议 · '
                '<span class="lvl lvl-none">— 不支持</span> 仅限其他宿主',
                '<span class="lvl lvl-native">✅ Native</span> Native plugin/MCP/sidebar · '
                '<span class="lvl lvl-skill">🟡 Skill Reusable</span> Reusable SKILL.md · '
                '<span class="lvl lvl-callable">🔵 Callable via DSH</span> Calls CLI/protocol inside DSH · '
                '<span class="lvl lvl-none">— Not supported</span> Other hosts only',
            )
            + '</div>',
        ]
        if first_party:
            plugin_block.append(
                f"<h3>{_bi(f'自有插件 (shipyard-products · {len(first_party)})', f'First-Party Plugins (shipyard-products · {len(first_party)})')}</h3>"
            )
            plugin_block.append(_render_plugin_table(first_party))
        if community:
            plugin_block.append(
                f"<h3>{_bi(f'推荐社区 DSH 插件 (官方 npm · {len(community)})', f'Recommended Community DSH Plugins (npm · {len(community)})')}</h3>"
            )
            plugin_block.append(_render_plugin_table(community))
        plugin_block.append("</section>")
        sections_html.append("".join(plugin_block))

    generated_esc = html.escape(aggregated["generatedAt"])
    return f"""<!doctype html>
<html lang="zh-CN" data-lang="zh">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>XWork / svc.plus Public App Downloads &amp; Agent Plugins</title>
  <meta name="description" content="Official public download mirrors for XConnect, XWorkmate, XConnect-One stable releases and the Agent Plugins catalog (Cloudflare R2 &amp; Aliyun OSS).">
  <link rel="canonical" href="{CANONICAL_DOWNLOAD_URL}">
  <link rel="alternate" type="application/json" href="/matrix.json" title="Aggregated Stable Release &amp; Agent Plugins Matrix">
  <link rel="alternate" type="text/plain" href="/llms.txt" title="LLM Download &amp; Agent Plugins Index">
  <script type="application/ld+json">{json_ld}</script>
  <style>
    body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1380px;margin:2rem auto;padding:0 1rem;line-height:1.55;color:#0f172a;background:#fff}}
    .page-layout{{display:grid;grid-template-columns:minmax(0,1fr) 260px;gap:2rem;align-items:start}}
    .page-main{{min-width:0}}
    .sidebar-rail{{position:sticky;top:1.5rem}}
    .ad-card{{border:1px solid #e2e8f0;border-radius:12px;background:#f8fafc;padding:1rem;font-size:.86rem;line-height:1.5}}
    .ad-card+.ad-card{{margin-top:1rem}}
    .ad-eyebrow{{font-size:.72rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:#64748b;margin-bottom:.35rem}}
    .ad-title{{font-size:.98rem;font-weight:700;color:#0f172a;margin:0 0 .35rem}}
    .ad-desc{{color:#475569;margin:0 0 .75rem}}
    .ad-cta{{display:inline-flex;align-items:center;gap:.25rem;background:#0f172a;color:#fff;padding:.4rem .8rem;border-radius:8px;font-size:.82rem;font-weight:600;text-decoration:none}}
    .ad-cta:hover{{background:#1e293b;text-decoration:none}}
    .ad-meta{{margin-top:.6rem;font-size:.74rem;color:#64748b}}
    @media (max-width:1024px){{.page-layout{{grid-template-columns:minmax(0,1fr)}}.sidebar-rail{{position:static;display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:1rem}}.ad-card+.ad-card{{margin-top:0}}}}
    .topbar{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.75rem}}
    h1{{margin:0}}
    h2{{margin-top:2.25rem;border-bottom:2px solid #e2e8f0;padding-bottom:.35rem}}
    h3{{margin:1.25rem 0 .4rem;font-size:1rem;color:#334155}}
    nav{{display:flex;flex-wrap:wrap;gap:.75rem;margin:1rem 0}}
    nav a{{background:#f1f5f9;padding:.35rem .75rem;border-radius:6px;font-weight:500}}
    .lang-tabs{{display:inline-flex;border:1px solid #cbd5e1;border-radius:8px;overflow:hidden;background:#f8fafc}}
    .lang-btn{{border:0;background:transparent;padding:.35rem .8rem;font-size:.86rem;font-weight:600;color:#475569;cursor:pointer}}
    .lang-btn.active{{background:#0f172a;color:#fff}}
    html[data-lang="zh"] .lang-en{{display:none !important}}
    html[data-lang="en"] .lang-zh{{display:none !important}}
    table{{width:100%;border-collapse:collapse;margin:.75rem 0;font-size:.88rem}}
    th,td{{text-align:left;padding:.55rem .6rem;border-bottom:1px solid #e2e8f0;vertical-align:top}}
    th{{background:#f8fafc;font-weight:600}}
    a{{color:#2563eb;text-decoration:none}}
    a:hover{{text-decoration:underline}}
    code{{font-size:.8rem;background:#f1f5f9;padding:.1rem .3rem;border-radius:4px}}
    .cmd-wrap{{margin-top:.35rem}}
    .cmd{{display:inline-block;word-break:break-all;background:#0f172a;color:#e2e8f0;padding:.2rem .45rem;border-radius:4px}}
    .links{{margin-top:.3rem;font-size:.82rem}}
    .sup{{white-space:nowrap}}
    .lvl{{display:inline-block;font-size:.76rem;font-weight:600;padding:.14rem .48rem;border-radius:999px}}
    .lvl-native{{background:#dcfce7;color:#166534}}
    .lvl-skill{{background:#fef3c7;color:#92400e}}
    .lvl-callable{{background:#dbeafe;color:#1e40af}}
    .lvl-none{{background:#f1f5f9;color:#64748b}}
    .legend{{display:flex;flex-wrap:wrap;gap:.5rem;margin:.5rem 0 1rem;font-size:.82rem;color:#475569}}
    .note{{font-size:.8rem;color:#64748b;margin-top:.2rem}}
    .meta-sm{{font-size:.78rem;color:#64748b;margin-top:.2rem}}
    .badge{{font-size:.82rem;font-weight:600;background:#e0e7ff;color:#3730a3;padding:.15rem .5rem;border-radius:999px;vertical-align:middle}}
    .stats-pill{{font-size:.78rem;font-weight:500;background:#f1f5f9;color:#334155;border:1px solid #cbd5e1;padding:.16rem .55rem;border-radius:999px;vertical-align:middle;margin-left:.35rem;font-variant-numeric:tabular-nums}}
    .meta{{color:#475569;font-size:.88rem;margin:.25rem 0 .75rem}}
    footer{{margin-top:3rem;padding-top:1rem;border-top:1px solid #e2e8f0;color:#64748b;font-size:.85rem}}
    @media (max-width:640px){{table,thead,tbody,tr,th,td{{font-size:.78rem}}}}
  </style>
</head>
<body>
  <header>
    <div class="topbar">
      <h1>{_bi('XWork / svc.plus 公开应用下载与 Agent 插件索引', 'XWork / svc.plus Public App Downloads &amp; Agent Plugins')}</h1>
      <div class="lang-tabs" role="tablist" aria-label="Language">
        <button type="button" class="lang-btn active" data-set-lang="zh" role="tab" aria-selected="true">中文</button>
        <button type="button" class="lang-btn" data-set-lang="en" role="tab" aria-selected="false">English</button>
      </div>
    </div>
    <p class="meta">{_bi('更新时间', 'Updated')}: <strong>{generated_esc}</strong> · <a href="{CANONICAL_DOWNLOAD_URL}">{_bi('官方下载门户', 'Official Download Portal')}</a> · <a href="/matrix.json">matrix.json</a> · <a href="/llms.txt">llms.txt</a> · <a href="/robots.txt">robots.txt</a></p>
    <nav>{''.join(nav_links)}</nav>
  </header>
  <div class="page-layout">
    <main class="page-main">
      {''.join(sections_html)}
    </main>
    <aside class="sidebar-rail" aria-label="{_bi('推荐', 'Sponsored')}">
      <div class="ad-card">
        <div class="ad-eyebrow">{_bi('官方推荐 · XWorkmate', 'Featured · XWorkmate')}</div>
        <h3 class="ad-title">{_bi('桌面优先的 AI 智能体工作空间', 'Desktop-first AI Agent Workspace')}</h3>
        <p class="ad-desc">{_bi('原生集成 DSH、多智能体编排与 17 个自有插件，开箱即用。', 'Built-in DSH, multi-agent orchestration, and 17 first-party plugins.')}</p>
        <a class="ad-cta" href="https://xworktech.com/products/xworkmate/" target="_blank" rel="noopener">{_bi('了解详情', 'Learn more')} →</a>
      </div>
      <div class="ad-card">
        <div class="ad-eyebrow">{_bi('官方推荐 · XConnect', 'Featured · XConnect')}</div>
        <h3 class="ad-title">{_bi('跨平台零信任安全连接客户端', 'Cross-platform Zero-Trust Client')}</h3>
        <p class="ad-desc">{_bi('支持 macOS、Windows、Linux、iOS 与 Android，全端直装与商店同步。', 'Available on macOS, Windows, Linux, iOS, and Android.')}</p>
        <a class="ad-cta" href="https://xworktech.com/products/xconnect/" target="_blank" rel="noopener">{_bi('立即体验', 'Get started')} →</a>
      </div>
    </aside>
  </div>
  <footer>
    <p>{_bi('<strong>设备与系统支持说明</strong>：支持 macOS、Windows、Linux、iOS、Android 主流版本；华为鸿蒙系统（HarmonyOS）暂不支持。', '<strong>Platform Support</strong>: macOS, Windows, Linux, iOS, and Android mainstream versions are supported; HarmonyOS is not currently supported.')}</p>
    {_bi('镜像', 'Mirrors')}: <a href="{GLOBAL_MIRROR}/">{_bi('全球 (Cloudflare R2)', 'Global (Cloudflare R2)')}</a> · <a href="{CN_MIRROR}/">{_bi('中国大陆 / 香港 (Aliyun OSS)', 'China Mainland / HK (Aliyun OSS)')}</a> · {_bi('规范入口', 'Canonical')}: <a href="{CANONICAL_DOWNLOAD_URL}">{CANONICAL_DOWNLOAD_URL}</a>
  </footer>
  <script>
    (function () {{
      var root = document.documentElement;
      var btns = document.querySelectorAll('[data-set-lang]');
      function fmt(n, lang) {{
        var v = Number(n); v = isFinite(v) && v >= 0 ? Math.floor(v) : 0;
        try {{ return new Intl.NumberFormat(lang === 'en' ? 'en-US' : 'zh-CN').format(v); }} catch (e) {{ return '' + v; }}
      }}
      var statsCache = null;
      function renderStats(lang) {{
        if (!statsCache || !statsCache.apps) return;
        document.querySelectorAll('[data-app-stats]').forEach(function (el) {{
          var id = el.getAttribute('data-app-stats');
          var s = statsCache.apps[id];
          if (!s) return;
          el.textContent = lang === 'en'
            ? 'Total downloads: ' + fmt(s.total, 'en') + ' · Stores ' + fmt(s.store, 'en') + ' · Direct ' + fmt(s.direct, 'en')
            : '累计下载量：' + fmt(s.total, 'zh') + ' · 商店 ' + fmt(s.store, 'zh') + ' · 直装 ' + fmt(s.direct, 'zh');
          var bd = s.breakdown || {{}};
          el.title = (lang === 'en'
            ? 'Cloudflare R2 ' + fmt(bd.cfDirect, 'en') + ' · Aliyun CDN ' + fmt(bd.cnDirect, 'en') + ' · GitHub Releases ' + fmt(bd.githubReleases, 'en')
            : 'Cloudflare R2 ' + fmt(bd.cfDirect, 'zh') + ' · 阿里云 CDN ' + fmt(bd.cnDirect, 'zh') + ' · GitHub Releases ' + fmt(bd.githubReleases, 'zh'));
          el.hidden = false;
        }});
      }}
      function apply(lang) {{
        var next = lang === 'en' ? 'en' : 'zh';
        root.setAttribute('data-lang', next);
        root.setAttribute('lang', next === 'en' ? 'en' : 'zh-CN');
        btns.forEach(function (b) {{
          var active = b.getAttribute('data-set-lang') === next;
          b.classList.toggle('active', active);
          b.setAttribute('aria-selected', active ? 'true' : 'false');
        }});
        renderStats(next);
        try {{ localStorage.setItem('dl_root_lang', next); }} catch (e) {{}}
      }}
      btns.forEach(function (b) {{
        b.addEventListener('click', function () {{ apply(b.getAttribute('data-set-lang')); }});
      }});
      var initial = 'zh';
      try {{
        var qp = new URLSearchParams(location.search).get('lang');
        var saved = localStorage.getItem('dl_root_lang');
        if (qp === 'en' || qp === 'zh') initial = qp;
        else if (saved === 'en' || saved === 'zh') initial = saved;
        else if ((navigator.language || '').toLowerCase().startsWith('en')) initial = 'en';
      }} catch (e) {{}}
      apply(initial);
      if (window.fetch) {{
        fetch('https://xworktech.com/docs/_api/app-stats')
          .then(function (r) {{ return r.ok ? r.json() : null; }})
          .then(function (d) {{
            if (d && d.available === true && d.apps) {{
              statsCache = d;
              renderStats(root.getAttribute('data-lang') || initial);
            }}
          }})
          .catch(function () {{}});
      }}
    }})();
  </script>
</body>
</html>
"""


def build_root_bundle(
    catalog: dict[str, Any],
    product_ids: list[str],
    matrix_dir: Path | None,
    fetch_matrices: bool,
    agent_plugins: list[dict[str, Any]] | None = None,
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
        "pluginsPortal": CANONICAL_PLUGINS_URL,
        "mirrors": {
            "global": GLOBAL_MIRROR,
            "cn": CN_MIRROR,
        },
        "channel": "stable",
        "products": entries,
        "agentPlugins": list(agent_plugins or []),
    }


def main() -> int:
    args = parse_args()
    catalog = yaml.safe_load(Path(args.catalog).read_text(encoding="utf-8"))
    if not isinstance(catalog, dict) or "products" not in catalog:
        raise ValueError(f"Invalid catalog format in {args.catalog}")

    product_ids = [p.strip() for p in args.products.split(",") if p.strip()]
    matrix_dir = Path(args.matrix_dir) if args.matrix_dir else None
    plugins_path = Path(args.agent_plugins_catalog) if args.agent_plugins_catalog else None
    agent_plugins = load_agent_plugins(plugins_path, args.fetch_agent_plugins)
    aggregated = build_root_bundle(
        catalog=catalog,
        product_ids=product_ids,
        matrix_dir=matrix_dir,
        fetch_matrices=args.fetch_matrices,
        agent_plugins=agent_plugins,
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
        f"{len(aggregated['agentPlugins'])} Agent plugins) to {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
