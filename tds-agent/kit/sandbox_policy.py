"""
Sanitised path traversal / symlink / hardlink safety guards, archive extraction checks,
SSRF / IPv4-mapped IPv6 / redirect / DNS-rebinding validators, and Linux `bwrap` builder.
"""

from __future__ import annotations

import ipaddress
import os
import posixpath
import socket
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse


def check_path_safety(
    target_path: Path | str,
    allowed_roots: Iterable[Path | str],
    *,
    allow_hardlinks: bool = False,
) -> Path:
    """Resolve `target_path`, rejecting symlinks, `..` escapes, hardlinks, and outside paths."""
    raw = Path(target_path)
    if raw.is_symlink():
        raise PermissionError(f"Symlink access blocked: {target_path}")
    for cur in [raw, *raw.parents]:
        if cur.is_symlink():
            raise PermissionError(f"Parent symlink blocked: {cur}")

    resolved = raw.resolve(strict=False)
    roots = [Path(r).resolve(strict=False) for r in allowed_roots]
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise PermissionError(f"Path outside allowed roots blocked: {resolved}")

    if not allow_hardlinks and resolved.exists() and resolved.is_file():
        if resolved.stat().st_nlink > 1:
            raise PermissionError(f"Hardlink blocked (st_nlink > 1): {resolved}")
    return resolved


def check_archive_member_safety(
    member_name: str,
    *,
    uncompressed_size: int = 0,
    compressed_size: int = 0,
    is_symlink: bool = False,
    max_file_bytes: int = 50 * 1024 * 1024,
    max_ratio: float = 100.0,
) -> str:
    """Validate zip/tar member metadata before extraction (blocks zip-slip, symlinks, zip bombs)."""
    if is_symlink:
        raise PermissionError(f"Archive symlink member blocked: {member_name}")
    raw = (member_name or "").replace("\\", "/")
    if not raw or raw.startswith("/"):
        raise PermissionError(f"Absolute archive member path blocked: {member_name}")
    norm = posixpath.normpath(raw)
    if norm in {".", ".."} or norm.startswith("../") or "/../" in f"/{norm}/":
        raise PermissionError(f"Archive traversal blocked: {member_name}")
    if uncompressed_size > max_file_bytes:
        raise PermissionError(f"Archive member exceeds size cap ({uncompressed_size} bytes): {member_name}")
    if compressed_size > 0 and (uncompressed_size / compressed_size) > max_ratio:
        raise PermissionError(f"Suspicious compression ratio blocked: {member_name}")
    return norm


def validate_ip_public(ip_str: str) -> None:
    """Reject non-public IPv4, IPv6, and IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1)."""
    ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        validate_ip_public(str(mapped))
        return
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
        or str(ip) == "169.254.169.254"
    ):
        raise PermissionError(f"Non-public IP blocked: {ip_str}")


def validate_public_url(url: str, *, resolve_dns: bool = False) -> str:
    """Allow only public http(s) URLs; block credentials in URL, localhost, internal TLDs, private IPs."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise PermissionError(f"Unsupported URL scheme: {parsed.scheme}")
    if parsed.username or parsed.password:
        raise PermissionError("Embedded URL credentials blocked")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        not host
        or host in {"localhost", "metadata.google.internal"}
        or host.endswith((".local", ".localhost", ".internal"))
    ):
        raise PermissionError(f"Restricted hostname blocked: {host}")

    try:
        validate_ip_public(host)
    except ValueError:
        pass

    if resolve_dns:
        infos = socket.getaddrinfo(host, None)
        if not infos:
            raise PermissionError(f"Empty DNS resolution for host: {host}")
        for info in infos:
            validate_ip_public(info[4][0])

    return url


def resolve_and_validate_url(url: str) -> tuple[str, list[str]]:
    """Resolve DNS once and return validated public IPs to pin downstream sockets against DNS rebinding."""
    validated = validate_public_url(url, resolve_dns=False)
    host = urlparse(validated).hostname or ""
    infos = socket.getaddrinfo(host, None)
    ips: list[str] = []
    for info in infos:
        addr = info[4][0]
        validate_ip_public(addr)
        if addr not in ips:
            ips.append(addr)
    if not ips:
        raise PermissionError(f"Unable to resolve public IPs for: {host}")
    return validated, ips


def build_bwrap_args(
    *,
    task_dir: str,
    home_dir: str,
    runtime_dirs: Iterable[str] = (),
    cmd: list[str],
) -> list[str]:
    """Build Linux bubblewrap (`bwrap`) allowlist mount-namespace arguments."""
    args = [
        "bwrap",
        "--die-with-parent",
        "--unshare-pid",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind-try", "/usr", "/usr",
        "--ro-bind-try", "/bin", "/bin",
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", "/etc/ssl", "/etc/ssl",
        "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf",
        "--tmpfs", home_dir,
    ]
    for rd in runtime_dirs:
        if rd:
            args.extend(["--bind-try", rd, rd])
    args.extend([
        "--bind", task_dir, task_dir,
        "--chdir", task_dir,
        "--",
        *cmd,
    ])
    return args
