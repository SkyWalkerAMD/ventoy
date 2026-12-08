#!/usr/bin/env python3
"""Report disk usage and retire old managed releases. Default is read-only.

Keep the current release and at least two newest releases, and retain every
release for seven days. Unknown directories, mounted trees, symlinks and the
last link to an ISO are never removed. This does not clean original ISOs.
"""
import argparse
from collections import Counter
import datetime
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
from release import read, read_config, real, child, save, has_active_jobs


def raise_walk_error(error):
    raise error


def tree_usage(folder, managed_links=None, iso_links=None):
    if managed_links is None:
        managed_links = Counter()
    if iso_links is None:
        iso_links = {}
    size, allocated, files, seen = 0, 0, 0, set()
    for base, dirs, names in os.walk(str(folder), followlinks=False, onerror=raise_walk_error):
        dirs[:] = [d for d in dirs if not (Path(base)/d).is_symlink()]
        for name in names:
            p = Path(base)/name
            st = p.lstat()
            if not stat.S_ISREG(st.st_mode):
                continue
            size += st.st_size
            files += 1
            inode = (st.st_dev, st.st_ino)
            if p.suffix.lower() == '.iso':
                iso_links[inode] = st.st_nlink
            # Single-link non-ISO files cannot alias an ISO elsewhere.
            if st.st_nlink > 1 or inode in iso_links:
                managed_links[inode] += 1
            if inode not in seen:
                allocated += st.st_blocks*512
                seen.add(inode)
    return dict(logical_bytes=size, allocated_bytes=allocated, files=files)


def safe_tree(folder, mounts, iso_inodes=None):
    if any(m == folder or folder in m.parents for m in mounts):
        return False, 'mounted tree'
    if iso_inodes is None:
        iso_inodes = set()
    inside = Counter()
    iso_links = {}
    device = folder.stat().st_dev

    for base, dirs, names in os.walk(str(folder), onerror=raise_walk_error, followlinks=False):
        for name in dirs+names:
            p = Path(base)/name
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                return False, 'symlink in release'
            if st.st_dev != device:
                return False, 'different filesystem'
            if stat.S_ISDIR(st.st_mode):
                continue
            if not stat.S_ISREG(st.st_mode):
                return False, 'special file'
            inode = (st.st_dev, st.st_ino)
            inside[inode] += 1
            if p.suffix.lower() == '.iso':
                iso_inodes.add(inode)
            if inode in iso_inodes:
                iso_links[inode] = st.st_nlink
    if any(inside[inode] >= links for inode, links in iso_links.items()):
        return False, 'last ISO link'
    transaction = folder/'transaction.json'
    if transaction.exists():
        try:
            state = read(transaction)['state']
        except (OSError, ValueError, KeyError, TypeError):
            return False, 'unreadable release transaction'
        if state not in ('published', 'rolled-back'):
            return False, 'incomplete release transaction'
    return True, ''


def inventory(base, current, mounts, now=None):
    now = time.time() if now is None else now
    releases, unknown = [], []
    for p in base.iterdir():
        if p.name == 'release.lock':
            continue
        if p.is_symlink() or not p.is_dir() or any(x.is_symlink() or not x.is_file() for x in (p/'.release-owned', p/'manifest.json')):
            unknown.append(p.name)
            continue
        real(p)
        m = read(p/'manifest.json')
        if m.get('name') != p.name or m.get('schema') != 1:
            unknown.append(p.name)
            continue
        releases.append((p, (p/'manifest.json').stat().st_mtime, m))
    releases.sort(key=lambda x: x[1], reverse=True)
    keep = {p.name for p, _, _ in releases[:2]} | {current}
    rows = []
    managed_links, iso_owners = Counter(), {}
    for p, modified, m in releases:
        if p.name in keep:
            reason = 'current or two newest releases'
        elif now-modified < 7*86400:
            reason = 'younger than seven days'
        else:
            _, reason = safe_tree(p, mounts)
        iso_links = {}
        usage = tree_usage(p, managed_links, iso_links)
        for inode, links in iso_links.items():
            if inode not in iso_owners or p.name == current:
                iso_owners[inode] = (p.name, links)
        rows.append(dict(name=p.name, version=m.get('version'), modified=modified,
                         eligible=not reason, reason=reason, **usage))
    # Keep a named ISO link when every alias lives in managed releases. A
    # differently named backup alone would not be recognized on a later run.
    keep_iso = {name for inode, (name, links) in iso_owners.items() if managed_links[inode] >= links}
    for row in rows:
        if row['eligible'] and row['name'] in keep_iso:
            row.update(eligible=False, reason='last ISO link')
    return rows, unknown


def idle(config):
    jobs = read(Path(config['data_dir'])/'state.json').get('jobs', [])
    if has_active_jobs(jobs):
        raise RuntimeError('Active installation task; cleanup deferred')
    connections = subprocess.check_output(['ss', '-Htn', 'state', 'established',
        '( sport = :3260 or sport = :10809 or sport = :12049 or sport = :10445 or sport = :16000 )'], universal_newlines=True)
    if connections.strip():
        raise RuntimeError('Network media clients still connected; cleanup deferred')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='/var/lib/ventoy-center/config.json')
    parser.add_argument('--releases', required=True)
    parser.add_argument('--apply', action='store_true', help='Remove eligible managed releases only')
    parser.add_argument('--report', action='store_true', help='Save public storage report for the management page')
    args = parser.parse_args()
    config = read_config(real(args.config))
    base = real(args.releases)
    if base == Path('/') or not base.is_dir():
        raise ValueError('Existing managed release directory required')
    data = real(config['data_dir'])
    public = data/'release-status.json'
    current = read(public).get('name', '') if public.exists() else ''
    mounts = [Path(x.split()[4].replace('\\040', ' ')) for x in Path('/proc/self/mountinfo').read_text().splitlines()]
    with (base/'release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows, unknown = inventory(base, current, mounts)
        removed = []
        if args.apply:
            idle(config)
            # An alias in a later candidate may have another suffix.
            iso_inodes = set()
            for item in rows:
                if item['eligible']:
                    target = child(base, item['name'])
                    safe, reason = safe_tree(target, mounts, iso_inodes)
                    if not safe:
                        raise RuntimeError('Cleanup recheck failed: '+reason)
                    shutil.rmtree(str(target))
                    removed.append(item['name'])
            rows, unknown = inventory(base, current, mounts)
        volumes = []
        for path in dict.fromkeys(['/', config['iventoy_root'], str(base)]):
            usage = shutil.disk_usage(path)
            percent = round(100.0*usage.used/usage.total, 1)
            volumes.append(dict(path=path, total=usage.total, used=usage.used, free=usage.free,
                                percent=percent, level='critical' if percent >= 95 else 'warning' if percent >= 85 else 'normal'))
        report = dict(time=datetime.datetime.utcnow().isoformat()+'Z', volumes=volumes,
                      releases=rows, unknown=unknown, removed=removed,
                      policy='keep current + newest two; minimum seven days; unknown paths retained')
        if args.report:
            save(data/'storage-status.json', report)
            st = (data/'state.json').stat()
            os.chown(data/'storage-status.json', st.st_uid, st.st_gid)
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
