#!/bin/sh
set -eu
python3 - '{{if .Target.Archived}}archived{{else}}active{{end}}' {{sh .InstallerCache}} {{sh .AltInstallerCache}} <<'VC_RESTORE_APT'
import ipaddress
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlsplit

mode = sys.argv[1]
configured_caches = []
for raw_cfg in sys.argv[2:]:
    raw_cfg = raw_cfg.rstrip("/")
    if not raw_cfg:
        continue
    try:
        cfg = urlsplit(raw_cfg)
        cfg_port = cfg.port
    except ValueError:
        continue
    if cfg.scheme == "http" and cfg.hostname and cfg_port is not None:
        try:
            cfg_host = ipaddress.ip_address(cfg.hostname)
        except ValueError:
            cfg_host = cfg.hostname.lower()
        configured_caches.append((cfg_host, cfg_port))

if mode == "archived":
    ORIGINS = {
        "ubuntu": "https://old-releases.ubuntu.com/ubuntu",
        "ubuntu-security": "https://old-releases.ubuntu.com/ubuntu",
        "ubuntu-archive": "https://old-releases.ubuntu.com/ubuntu",
    }
else:
    ORIGINS = {
        "ubuntu": "https://archive.ubuntu.com/ubuntu",
        "ubuntu-security": "https://security.ubuntu.com/ubuntu",
    }


def _rewrite_uri(token):
    try:
        parsed = urlsplit(token)
        port = parsed.port
    except ValueError:
        return token
    if parsed.scheme != "http" or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return token
    host = parsed.hostname
    if not host or port is None:
        return token
    try:
        host_key = ipaddress.ip_address(host)
        is_private = host_key.is_private or host_key.is_loopback
    except ValueError:
        host_key = host.lower()
        is_private = False
    configured_match = (host_key, port) in configured_caches
    if not configured_match and not is_private:
        return token
    match = re.fullmatch(r"/installer-cache/([^/]+)(/?)", parsed.path)
    if not match:
        return token
    origin, slash = match.group(1), match.group(2)
    replacement = ORIGINS.get(origin)
    if not replacement:
        return token
    return replacement + slash


def _has_cache_uri(token):
    return "/installer-cache/" in token


def _rewrite_list_text(text):
    out = []
    remaining_cache = False
    for raw in text.splitlines(keepends=True):
        ending = "\n" if raw.endswith("\n") else ""
        line = raw[:-1] if ending else raw
        m = re.match(
            r"^([ \t]*)(#[ \t]*)?(deb(?:-src)?[ \t]+(?:\[[^\]]*\][ \t]+)?)(\S+)(.*)$",
            line,
        )
        if m:
            is_comment = bool(m.group(2))
            updated_uri = _rewrite_uri(m.group(4))
            if not is_comment and _has_cache_uri(updated_uri):
                remaining_cache = True
            line = m.group(1) + (m.group(2) or "") + m.group(3) + updated_uri + m.group(5)
        out.append(line + ending)
    return "".join(out), remaining_cache


def _rewrite_deb822_text(text):
    out = []
    in_uris = False
    remaining_cache = False

    def rewrite_tokens(fragment):
        nonlocal remaining_cache

        def repl(tok):
            nonlocal remaining_cache
            updated = _rewrite_uri(tok.group(0))
            if _has_cache_uri(updated):
                remaining_cache = True
            return updated

        return re.sub(r"\S+", repl, fragment)

    for raw in text.splitlines(keepends=True):
        ending = "\n" if raw.endswith("\n") else ""
        line = raw[:-1] if ending else raw
        stripped = line.strip()
        if not stripped or line.startswith("#"):
            if not stripped:
                in_uris = False
            out.append(raw)
            continue
        if in_uris and line[:1] in (" ", "\t"):
            line = rewrite_tokens(line)
            out.append(line + ending)
            continue
        in_uris = False
        m = re.match(r"^(URIs:[ \t]*)(.*)$", line, re.IGNORECASE)
        if m:
            in_uris = True
            line = m.group(1) + rewrite_tokens(m.group(2))
        out.append(line + ending)
    return "".join(out), remaining_cache


def _read_regular_nofollow(path):
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, None
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks), st
    finally:
        os.close(fd)


def _atomic_write_if_changed(path, st, old_bytes, new_bytes):
    if new_bytes == old_bytes:
        return False
    pending = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=".ventoy-apt-restore-", delete=False
        ) as stream:
            pending = Path(stream.name)
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), st.st_uid, st.st_gid)
            os.fchmod(stream.fileno(), st.st_mode & 0o7777)
            stream.write(new_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
        pending = None
    finally:
        if pending is not None and pending.exists():
            pending.unlink()
    return True


def _process_file(path, is_deb822):
    try:
        old_bytes, st = _read_regular_nofollow(path)
    except OSError:
        return False
    if old_bytes is None:
        return False
    old_text = old_bytes.decode("utf-8", errors="surrogateescape")
    if is_deb822:
        new_text, remaining = _rewrite_deb822_text(old_text)
    else:
        new_text, remaining = _rewrite_list_text(old_text)
    new_bytes = new_text.encode("utf-8", errors="surrogateescape")
    _atomic_write_if_changed(path, st, old_bytes, new_bytes)
    return remaining


apt_root = Path("/etc/apt")
any_remaining_cache = False

sources_list = apt_root / "sources.list"
if sources_list.exists() and not sources_list.is_symlink():
    any_remaining_cache = _process_file(sources_list, False) or any_remaining_cache

sources_dir = apt_root / "sources.list.d"
if sources_dir.is_dir() and not sources_dir.is_symlink():
    for entry in sorted(sources_dir.iterdir()):
        if entry.name.endswith(".list"):
            any_remaining_cache = _process_file(entry, False) or any_remaining_cache
        elif entry.name.endswith(".sources"):
            any_remaining_cache = _process_file(entry, True) or any_remaining_cache

conf_dir = apt_root / "apt.conf.d"
if not any_remaining_cache and conf_dir.is_dir() and not conf_dir.is_symlink():
    cache_conf = conf_dir / "90ventoy-installer-cache"
    try:
        st = os.lstat(cache_conf)
    except (FileNotFoundError, NotADirectoryError):
        pass
    else:
        if stat.S_ISREG(st.st_mode):
            os.unlink(cache_conf)
VC_RESTORE_APT
