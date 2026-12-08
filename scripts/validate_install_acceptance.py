"""Compare two read-only installed-system snapshots; never connects or reboots."""
import argparse
from pathlib import Path
import re


def parse(path):
    result = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        if line.startswith('['):
            break
        if '=' in line:
            key, value = line.split('=', 1)
            if key in result:
                raise ValueError('Duplicate field: ' + key)
            result[key] = value
    if result.get('format') not in ('ventoy-acceptance-v1', 'ventoy-acceptance-v2', 'ventoy-acceptance-v3'):
        raise ValueError('Not a Ventoy acceptance snapshot')
    return result


def raid1_members(row, boot, problems, expected_members):
    groups = []
    for mount in ('root', 'boot'):
        label = 'Boot %s: %s' % (boot, '/' if mount == 'root' else '/boot')
        if not row.get(mount + '_source') or not row.get(mount + '_md'):
            problems.append(label + ' has no recorded path to an MD array')
            continue
        if (row.get(mount + '_level'), row.get(mount + '_raid_disks'), row.get(mount + '_degraded')) != ('raid1', '2', '0'):
            problems.append(label + ' requires a healthy two-member RAID1')
        members = row.get(mount + '_members', '').split(',')
        if (len(members) != 2 or members[0] == members[1] or
                not all(re.fullmatch(r'[A-Za-z0-9_.:/-]{1,120}', item) for item in members)):
            problems.append(label + ' lacks two distinct physical member serials')
            continue
        groups.append(sorted(members))
    if len(groups) != 2:
        return None
    if row['root_md'] == row['boot_md'] or groups[0] != groups[1]:
        problems.append('Boot %s: root and /boot must use separate mirrors on the same two disks' % boot)
    if 'raid1_target_members' in row:
        if sorted(row['raid1_target_members'].split(',')) != groups[0]:
            problems.append('Boot %s: mirror members differ from the installation targets' % boot)
    elif expected_members is None:
        problems.append('Boot %s: no installation target serials; supply the two approved serials with --raid1-members' % boot)
    if expected_members is not None and sorted(expected_members) != groups[0]:
        problems.append('Boot %s: mirror members differ from the supplied target serials' % boot)
    return groups[0]


def check(first, second, require_setup=False, ipv6_only=False, require_raid1=False, raid1_targets=None):
    problems = []
    if not first.get('boot_id') or not second.get('boot_id') or first.get('boot_id') == second.get('boot_id'):
        problems.append('Two different boot IDs are required')
    for key in ('hostname', 'kernel', 'rootfs', 'mode', 'setup_sha256', 'release', 'system'):
        if not first.get(key) or first[key] != second.get(key):
            problems.append('Changed or missing ' + key)
    for key in ('node_id', 'attempt_id'):
        if not first.get(key) or first[key] != second.get(key):
            problems.append('Changed or missing ' + key)
    mirrors = []
    for i, row in enumerate((first, second), 1):
        actual = row.get('setup_sha256', '')
        expected = row.get('setup_expected_sha256', '')
        if row.get('format') == 'ventoy-acceptance-v1':
            problems.append('Boot %s: legacy snapshot only recorded the checksum file; collect a new snapshot of the actual setup runner' % i)
        elif not re.fullmatch(r'[a-f0-9]{64}', actual) or not re.fullmatch(r'[a-f0-9]{64}', expected):
            problems.append('Boot %s: missing measured setup SHA-256 or expected checksum' % i)
        elif actual != expected:
            problems.append('Boot %s: setup runner does not match the expected SHA-256' % i)
        network = (('ipv4_global', 'no'), ('ipv6_global', 'yes')) if ipv6_only else (('dhcp_observed', 'yes'),)
        for key, wanted in (('disk_boot', 'yes'), ('ssh_active', 'yes'), ('permitrootlogin', 'yes'), ('passwordauthentication', 'yes'), ('update_policy', 'verified')) + network:
            if row.get(key) != wanted:
                problems.append('Boot %s: %s=%s (expected %s)' % (i, key, row.get(key), wanted))
        if require_raid1 or raid1_targets is not None:
            mirrors.append(raid1_members(row, i, problems, raid1_targets))
        elif row.get('raid') not in ('healthy-or-syncing', 'not-present'):
            problems.append('Boot %s: RAID needs attention' % i)
        if require_setup:
            applied = row.get('setup_applied_sha256', '')
            payload = row.get('setup_applied_payload_sha256', '')
            if row.get('format') != 'ventoy-acceptance-v3' or not all(re.fullmatch(r'[a-f0-9]{64}', d) for d in (applied, payload)):
                problems.append('Boot %s: missing full-application evidence linking the applied setup runner and payload; collect a v3 snapshot after full setup' % i)
            elif applied != actual:
                problems.append('Boot %s: last applied setup runner differs from the currently preloaded runner' % i)
            if row.get('setup', '').split(' ', 1)[0].lower() != 'verified':
                problems.append('Boot %s: setup verification incomplete' % i)
    if require_setup and first.get('setup_applied_payload_sha256') != second.get('setup_applied_payload_sha256'):
        problems.append('Applied setup payload changed across boots')
    if mirrors and mirrors[0] and mirrors[1] and mirrors[0] != mirrors[1]:
        problems.append('RAID1 physical member serials changed across boots')
    return problems


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('first')
    p.add_argument('second')
    p.add_argument('--require-setup', action='store_true')
    p.add_argument('--ipv6-only', action='store_true')
    p.add_argument('--require-raid1', action='store_true')
    p.add_argument('--raid1-members', nargs=2, metavar=('SERIAL1', 'SERIAL2'),
                   help='require RAID1 on these two approved physical disk serials')
    args = p.parse_args()
    errors = check(parse(args.first), parse(args.second), args.require_setup, args.ipv6_only, args.require_raid1, args.raid1_members)
    print('\n'.join(errors) if errors else 'Two-boot software checks PASS. Real SSH/KVM login and storage/driver acceptance remain separate.')
    raise SystemExit(bool(errors))
