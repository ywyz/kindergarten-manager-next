"""Fixed GitHub Releases discovery and asset binding for product updates.

The public product source is the official GitHub REST endpoint for the fixed
repository. The formal channel uses ``/releases/latest``; the preview channel
uses a bounded ``/releases`` list and only admits non-draft, explicitly
prerelease preview tags: ``X.Y.Z-test.YYYYMMDD`` with optional ``vK``,
``X.Y.Z-test.N`` and historical ``X.Y.Z-listening-test.N`` (the legacy
listening spelling never takes the ``vK`` suffix). The API response is
discovery only:
a release is not installable until the signed manifest asset verifies with the
embedded Ed25519 keys and its package URL is bound to the same release
tag/asset. Preview manifest/download verification remains a later reviewed
slice; preview discovery never turns a GitHub Release into an installable
package by itself.

Release files (the signed manifest and the package zip) are fetched from the
fixed ``https://github.ywyz.tech/`` prefix followed by the original full
public GitHub file URL, with the official ``github.com`` URL kept as the
fallback.  The official discovery API contract, the repo/tag/asset binding,
digest lengths and signature checks are unchanged; the mirror is a product
constant, never a configurable origin, and redirects are not loosened.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from update_manifest import (
    MAX_RELEASE_NOTES,
    ManifestError,
    strict_json_loads,
)
from update_identity import (
    is_preview_version,
    preview_version_date,
    version_key,
)
from update_trust import ReleaseConfigError, ReleaseSource

GITHUB_REPO = "ywyz/kindergarten-manager-next"
GITHUB_API_ORIGIN = "https://api.github.com"
GITHUB_API_PATH = f"/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PATH = f"/repos/{GITHUB_REPO}/releases"
PREVIEW_RELEASES_PER_PAGE = 100
PREVIEW_RELEASES_MAX_PAGES = 3
MAX_RELEASES_PAGE_BYTES = 8 * 1024 * 1024
GITHUB_DOWNLOAD_ORIGIN = "https://github.com"
GITHUB_ASSET_HOST = "release-assets.githubusercontent.com"
# Fixed download mirror for release files. Its URL is the fixed host followed
# by the original full public GitHub file URL; it is a product constant, never
# a configurable origin, and it never applies to the official discovery API.
GITHUB_MIRROR_HOST = "github.ywyz.tech"
GITHUB_MIRROR_ORIGIN = f"https://{GITHUB_MIRROR_HOST}"
MANIFEST_ASSET = "update-manifest-windows-x64.json"
PACKAGE_ASSET = "KindergartenManager-windows-x64.zip"
MAX_API_BYTES = 256 * 1024
MAX_GITHUB_REDIRECTS = 3
MAX_CDN_QUERY = 2048
# Full-match, ASCII-only forms.  ``$`` also matches before a trailing newline
# and ``\d`` matches Unicode decimal digits; neither belongs in a release tag.
_TAG_RE = re.compile(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)")
_RELEASES_QUERY_RE = re.compile(r"per_page=100&page=(?:[1-9][0-9]*)")
# GitHub release assets redirect to a fixed host. The observed production
# shape is ``/github-production-release-asset/<tenant>/<uuid>``; the older
# ``github-production-release-asset-<tenant>`` prefix is retained as a strict
# compatibility shape, never as a wildcard.
_CDN_PATH_RE = re.compile(
    r"/github-production-release-asset(?:-[0-9a-f]{4,})?/[0-9]+/[0-9a-f-]{8,}"
)


@dataclass(frozen=True)
class GitHubRelease:
    tag: str
    version: str
    published_at: str
    release_notes: str
    assets: dict[str, str]
    assets_complete: bool
    missing_assets: tuple[str, ...]
    channel: str = "stable"


def _release_notes(value: object) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.encode("utf-8")
    if len(raw) <= MAX_RELEASE_NOTES:
        return value
    return raw[:MAX_RELEASE_NOTES].decode("utf-8", "ignore")


_SHANGHAI_TZ = timezone(timedelta(hours=8))


def _shanghai_calendar_day(value: object):
    """One GitHub ``published_at`` as a Shanghai local calendar day.

    Missing, offset-less or malformed timestamps return ``None`` so a
    date-bearing preview never receives a spurious stable offer.
    """
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    try:
        return parsed.astimezone(_SHANGHAI_TZ).date()
    except (OverflowError, ValueError):
        return None


def _release_assets(data: dict) -> tuple[dict[str, str], tuple[str, ...]]:
    assets_raw = data.get("assets")
    if not isinstance(assets_raw, list):
        raise ManifestError("UPDATE_METADATA_INVALID", "Release assets 不合法")
    assets: dict[str, str] = {}
    for item in assets_raw:
        if not isinstance(item, dict):
            raise ManifestError("UPDATE_METADATA_INVALID", "Release asset 项不合法")
        name = item.get("name")
        url = item.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str) or not url:
            raise ManifestError("UPDATE_METADATA_INVALID", "Release asset 名称或地址不合法")
        if name in assets:
            raise ManifestError("UPDATE_ASSETS_DUPLICATE", "Release 含重复资产名")
        assets[name] = url
    missing = tuple(
        name for name in (MANIFEST_ASSET, PACKAGE_ASSET) if name not in assets
    )
    return assets, missing


def parse_latest_release(raw: bytes, current_version: str) -> GitHubRelease:
    """Parse one latest-release response; only formal, newer releases pass."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ManifestError("UPDATE_METADATA_INVALID", "GitHub Release 响应为空")
    if len(raw) > MAX_API_BYTES:
        raise ManifestError("UPDATE_METADATA_INVALID", "GitHub Release 响应超过大小上限")
    try:
        data = strict_json_loads(bytes(raw))
    except ManifestError:
        raise
    if not isinstance(data, dict):
        raise ManifestError("UPDATE_METADATA_INVALID", "GitHub Release 响应不是对象")
    draft = data.get("draft")
    prerelease = data.get("prerelease")
    if not isinstance(draft, bool) or not isinstance(prerelease, bool):
        raise ManifestError("UPDATE_METADATA_INVALID", "Release draft/prerelease 必须是布尔值")
    if draft or prerelease:
        raise ManifestError("UPDATE_NO_RELEASE", "最新 Release 不是正式版本")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not _TAG_RE.fullmatch(tag):
        raise ManifestError("UPDATE_METADATA_INVALID", "Release tag 不是三段数值 SemVer")
    version = tag[1:] if tag.startswith("v") else tag
    try:
        target_key = version_key(version)
        current_key = version_key(current_version)
    except ValueError:
        raise ManifestError("UPDATE_METADATA_INVALID", "版本不是正式版或预览版形状") from None
    if target_key <= current_key:
        if is_preview_version(current_version):
            raise ManifestError(
                "UPDATE_STABLE_BELOW_INSTALLED",
                "正式渠道暂无匹配或高于已安装预览版的正式版本",
            )
        raise ManifestError("UPDATE_NO_NEW_VERSION", "当前已是最新版本")
    installed_preview_date = preview_version_date(current_version)
    if installed_preview_date is not None:
        # A date-bearing preview reports its own build day.  Only a stable
        # release published on a strictly later Shanghai local day may
        # replace it; a same-day or older stable is not an update even though
        # the SemVer tie-break sorts stable above the same-base preview.
        stable_day = _shanghai_calendar_day(data.get("published_at"))
        if stable_day is None or stable_day <= installed_preview_date:
            raise ManifestError(
                "UPDATE_STABLE_BELOW_INSTALLED",
                "正式版发布日期未晚于已安装的日期版预览，暂不提供更新",
            )
    assets, missing = _release_assets(data)
    return GitHubRelease(
        tag=tag,
        version=version,
        published_at=str(data.get("published_at") or ""),
        release_notes=_release_notes(data.get("body")),
        assets=assets,
        assets_complete=not missing,
        missing_assets=missing,
        channel="stable",
    )


def parse_preview_release_page(
    raw: bytes,
) -> tuple[list[GitHubRelease], int, int]:
    """Parse one bounded ``/releases`` page for preview candidates.

    Returns ``(preview_releases, item_count, preview_count)``.  Drafts,
    non-prerelease records and tags outside the first-segment preview shape
    are skipped, so a marker/version mismatch never becomes a candidate.
    """
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ManifestError("UPDATE_METADATA_INVALID", "GitHub Release 列表为空")
    if len(raw) > MAX_RELEASES_PAGE_BYTES:
        raise ManifestError("UPDATE_METADATA_INVALID", "GitHub Release 列表超过大小上限")
    try:
        data = strict_json_loads(bytes(raw))
    except ManifestError:
        raise
    if not isinstance(data, list):
        raise ManifestError("UPDATE_METADATA_INVALID", "GitHub Release 列表不是数组")
    releases: list[GitHubRelease] = []
    for item in data:
        if not isinstance(item, dict):
            raise ManifestError("UPDATE_METADATA_INVALID", "GitHub Release 项不合法")
        draft = item.get("draft")
        prerelease = item.get("prerelease")
        if not isinstance(draft, bool) or not isinstance(prerelease, bool):
            raise ManifestError(
                "UPDATE_METADATA_INVALID", "Release draft/prerelease 必须是布尔值"
            )
        if draft or not prerelease:
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str):
            raise ManifestError("UPDATE_METADATA_INVALID", "Release tag 不是字符串")
        version = tag[1:] if tag.startswith("v") else tag
        if not is_preview_version(version):
            # A prerelease with a non-preview tag is not a candidate; it must
            # not be relabelled from a plain tag or an unrelated suffix.
            continue
        assets, missing = _release_assets(item)
        releases.append(
            GitHubRelease(
                tag=tag,
                version=version,
                published_at=str(item.get("published_at") or ""),
                release_notes=_release_notes(item.get("body")),
                assets=assets,
                assets_complete=not missing,
                missing_assets=missing,
                channel="preview",
            )
        )
    return releases, len(data), len(releases)


def select_preview_release(
    releases: list[GitHubRelease], current_version: str
) -> GitHubRelease | None:
    """Pick the highest strictly-newer preview; missing assets are kept."""
    try:
        current_key = version_key(current_version)
    except ValueError:
        raise ManifestError("UPDATE_METADATA_INVALID", "已安装版本形状不合法") from None
    try:
        eligible = [
            release
            for release in releases
            if version_key(release.version) > current_key
        ]
    except ValueError:
        raise ManifestError(
            "UPDATE_METADATA_INVALID", "预览版本形状不合法"
        ) from None
    if not eligible:
        return None
    return max(eligible, key=lambda release: version_key(release.version))


def _test_fields(
    *,
    test_only: bool,
    ca_pem: str | None,
    connect_host: str | None,
    connect_port: int | None,
    server_hostname: str | None,
) -> dict:
    return {
        "test_only": test_only,
        "ca_pem": ca_pem,
        "connect_host": connect_host,
        "connect_port": connect_port,
        "server_hostname": server_hostname,
    }


def api_source(
    public_keys: dict[str, bytes] | None = None,
    *,
    test_only: bool = False,
    ca_pem: str | None = None,
    connect_host: str | None = None,
    connect_port: int | None = None,
    server_hostname: str | None = None,
) -> ReleaseSource:
    return ReleaseSource(
        origin=GITHUB_API_ORIGIN,
        metadata_path=GITHUB_API_PATH,
        public_keys=dict(public_keys or {}),
        provider="github",
        github_repo=GITHUB_REPO,
        github_tag=None,
        allowed_redirect_hosts=(),
        **_test_fields(
            test_only=test_only,
            ca_pem=ca_pem,
            connect_host=connect_host,
            connect_port=connect_port,
            server_hostname=server_hostname,
        ),
    )


def load_github_source(path=None) -> ReleaseSource:
    """Load embedded public keys from the fixed package config if present.

    This is the ordinary product entry point. A configuration file can never
    enable the test transport: any test-only field is rejected, even when its
    value is false or null. Test TLS sources are built explicitly in memory by
    the controlled test entry points only.
    """
    import base64
    from pathlib import Path

    if path is None:
        import d1_paths

        path = d1_paths.package_root() / "update_release.json"
    candidate = Path(path)
    keys: dict[str, bytes] = {}
    if candidate.is_file():
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ReleaseConfigError("更新发行配置无法读取") from exc
        if not isinstance(data, dict):
            raise ReleaseConfigError("更新发行配置必须是对象")
        if set(data) & {
            "test_only",
            "ca_pem",
            "connect_host",
            "connect_port",
            "server_hostname",
        }:
            raise ReleaseConfigError("更新发行配置不得包含测试专用字段")
        raw_keys = data.get("public_keys")
        if isinstance(raw_keys, dict):
            for key_id, value in raw_keys.items():
                if not isinstance(value, str):
                    raise ReleaseConfigError("公钥必须是 base64 字符串")
                try:
                    key = base64.b64decode(value.encode("ascii"), validate=True)
                except Exception as exc:  # noqa: BLE001
                    raise ReleaseConfigError("公钥 base64 不合法") from exc
                if len(key) != 32:
                    raise ReleaseConfigError("Ed25519 公钥必须是 32 字节")
                keys[str(key_id)] = key
    return api_source(keys)


def manifest_source(
    release: GitHubRelease,
    public_keys: dict[str, bytes],
    *,
    test_only: bool = False,
    ca_pem: str | None = None,
    connect_host: str | None = None,
    connect_port: int | None = None,
    server_hostname: str | None = None,
) -> ReleaseSource:
    return ReleaseSource(
        origin=GITHUB_DOWNLOAD_ORIGIN,
        metadata_path=(
            f"/{GITHUB_REPO}/releases/download/{release.tag}/{MANIFEST_ASSET}"
        ),
        public_keys=dict(public_keys),
        channel=release.channel,
        provider="github",
        github_repo=GITHUB_REPO,
        github_tag=release.tag,
        allowed_redirect_hosts=(GITHUB_ASSET_HOST,),
        **_test_fields(
            test_only=test_only,
            ca_pem=ca_pem,
            connect_host=connect_host,
            connect_port=connect_port,
            server_hostname=server_hostname,
        ),
    )


def expected_package_url(release: GitHubRelease) -> str:
    return f"/{GITHUB_REPO}/releases/download/{release.tag}/{PACKAGE_ASSET}"


def validate_manifest_binding(manifest, release: GitHubRelease) -> None:
    if manifest.channel != release.channel:
        raise ManifestError("UPDATE_METADATA_INVALID", "签名清单渠道与 Release 不一致")
    try:
        manifest_key = version_key(manifest.version)
        release_key = version_key(release.version)
    except ValueError:
        raise ManifestError(
            "UPDATE_METADATA_INVALID", "签名清单或 Release 版本形状不合法"
        ) from None
    if manifest_key != release_key:
        raise ManifestError("UPDATE_METADATA_INVALID", "签名清单版本与 Release tag 不一致")
    expected = expected_package_url(release)
    if manifest.package_url != expected:
        raise ManifestError("UPDATE_METADATA_INVALID", "签名包地址未绑定当前 Release 资产")


def validate_github_manifest_for_version(manifest, version: str) -> None:
    """Helper-side binding without trusting a mutable plan-supplied tag.

    The manifest is already signature-verified with the updater's embedded
    key. Its own version must match the plan target, and its signed package
    path must be one of the two fixed tag spellings for that version.
    """
    try:
        manifest_key = version_key(manifest.version)
        target_key = version_key(version)
    except ValueError:
        raise ManifestError(
            "UPDATE_METADATA_INVALID", "签名清单或安装目标版本形状不合法"
        ) from None
    if manifest_key != target_key:
        raise ManifestError("UPDATE_METADATA_INVALID", "签名清单版本与安装目标不一致")
    allowed = {
        f"/{GITHUB_REPO}/releases/download/{tag}/{PACKAGE_ASSET}"
        for tag in (version, f"v{version}")
    }
    if manifest.package_url not in allowed:
        raise ManifestError("UPDATE_METADATA_INVALID", "签名包地址未绑定固定 GitHub Release 资产")


def release_download_urls(source: ReleaseSource, url: str) -> tuple[str, ...]:
    """Candidate fetch URLs for one official release file: mirror first.

    The original URL is validated first with the exact official
    ``github.com`` release-file rules (fixed repo/tag, fixed asset names,
    HTTPS, no userinfo/query/fragment).  Only such a canonical URL is
    wrapped: the fixed mirror prefix is concatenated in front of the
    untouched original URL string.  The discovery API and any disallowed
    shape (explicit ports, fragments, query, other repos) are returned
    unchanged, so the regular hop validation still refuses them; they are
    never silently translated into a different valid URL.
    """
    parts = urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() != "github.com":
        return (url,)
    try:
        if parts.port is not None or parts.fragment:
            return (url,)
        validate_github_url(source, url)
    except (ReleaseConfigError, ValueError):
        return (url,)
    return (f"{GITHUB_MIRROR_ORIGIN}/{url}", url)


def validate_github_url(source: ReleaseSource, url: str) -> str:
    """Validate one GitHub/API/CDN hop; never accepts arbitrary hosts."""
    if source.provider != "github":
        raise ReleaseConfigError("非 GitHub 来源不能使用 GitHub 跳转")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise ReleaseConfigError("GitHub 更新必须使用 HTTPS")
    if parts.username is not None or parts.password is not None:
        raise ReleaseConfigError("GitHub 更新不得包含 userinfo")
    if parts.port not in (None, 443):
        raise ReleaseConfigError("GitHub 更新只允许 HTTPS 443")
    if parts.fragment:
        raise ReleaseConfigError("GitHub 更新不得包含 fragment")
    host = (parts.hostname or "").lower()
    if "\\" in parts.path or ".." in parts.path.split("/"):
        raise ReleaseConfigError("GitHub 更新路径不合法")
    if host == "api.github.com":
        if parts.path == GITHUB_API_PATH and not parts.query:
            return url
        if (
            parts.path == GITHUB_RELEASES_PATH
            and _RELEASES_QUERY_RE.fullmatch(parts.query)
        ):
            return url
        raise ReleaseConfigError("GitHub API 路径不是固定 latest/列表资源")
    if host == "github.com":
        if source.github_tag is None:
            raise ReleaseConfigError("GitHub 下载缺少固定 tag")
        prefix = f"/{GITHUB_REPO}/releases/download/{source.github_tag}/"
        if not parts.path.startswith(prefix) or parts.query:
            raise ReleaseConfigError("GitHub 下载路径不是固定仓库/tag 资产")
        name = parts.path[len(prefix):]
        if name not in (MANIFEST_ASSET, PACKAGE_ASSET):
            raise ReleaseConfigError("GitHub 下载资产名不在固定清单")
        return url
    if host == GITHUB_MIRROR_HOST:
        # The mirror must carry the original full public GitHub file URL for
        # this source's fixed repo/tag and one of the two fixed assets.
        if source.github_tag is None:
            raise ReleaseConfigError("GitHub 镜像下载缺少固定 tag")
        prefix = (
            f"/https://github.com/{GITHUB_REPO}/releases/download/"
            f"{source.github_tag}/"
        )
        if not parts.path.startswith(prefix) or parts.query:
            raise ReleaseConfigError("GitHub 镜像路径不是固定仓库/tag 资产")
        name = parts.path[len(prefix):]
        if name not in (MANIFEST_ASSET, PACKAGE_ASSET):
            raise ReleaseConfigError("GitHub 镜像资产名不在固定清单")
        return url
    if host == GITHUB_ASSET_HOST:
        if GITHUB_ASSET_HOST not in source.allowed_redirect_hosts:
            raise ReleaseConfigError("该 GitHub 来源不允许 CDN 跳转")
        if not _CDN_PATH_RE.fullmatch(parts.path):
            raise ReleaseConfigError("GitHub CDN 资产路径不合法")
        if len(parts.query) > MAX_CDN_QUERY:
            raise ReleaseConfigError("GitHub CDN 查询过长")
        return url
    raise ReleaseConfigError("GitHub 更新主机不在固定允许列表")


def public_ipv4_or_ipv6(host: str) -> str:
    """Resolve one host to a public address for the pinned TLS connection."""
    import socket

    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ReleaseConfigError("GitHub 更新主机无法解析") from exc
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            continue
        return str(ip)
    raise ReleaseConfigError("GitHub 更新主机没有公网地址")


__all__ = [
    "GITHUB_API_ORIGIN",
    "GITHUB_API_PATH",
    "GITHUB_RELEASES_PATH",
    "MAX_RELEASES_PAGE_BYTES",
    "PREVIEW_RELEASES_MAX_PAGES",
    "PREVIEW_RELEASES_PER_PAGE",
    "GITHUB_ASSET_HOST",
    "GITHUB_MIRROR_HOST",
    "GITHUB_MIRROR_ORIGIN",
    "GITHUB_REPO",
    "GitHubRelease",
    "MANIFEST_ASSET",
    "PACKAGE_ASSET",
    "api_source",
    "expected_package_url",
    "load_github_source",
    "manifest_source",
    "parse_latest_release",
    "parse_preview_release_page",
    "public_ipv4_or_ipv6",
    "release_download_urls",
    "select_preview_release",
    "validate_github_manifest_for_version",
    "validate_github_url",
    "validate_manifest_binding",
]
