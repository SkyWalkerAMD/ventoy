"""Exercise the documented acceptance command from each unpacked release."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile


def check_packages(packages):
    digest = 'a' * 64
    snapshot = f'''format=ventoy-acceptance-v2
node_id=11111111111111111111111111111111
attempt_id=ad47e201-9df6-434f-a8a0-c7158a575f21
hostname=fixture-node
kernel=fixture-kernel
system=fixture-system
mode=automatic
release=fixture-release
rootfs=xfs
disk_boot=yes
ssh_active=yes
permitrootlogin=yes
passwordauthentication=yes
dhcp_observed=yes
update_policy=verified
raid=not-present
setup=verified
setup_sha256={digest}
setup_expected_sha256={digest}
'''
    with tempfile.TemporaryDirectory() as directory:
        first = Path(directory) / 'first.txt'
        second = Path(directory) / 'second.txt'
        first.write_text(snapshot + 'boot_id=11111111-1111-4111-8111-111111111111\n', encoding='utf-8')
        second.write_text(snapshot + 'boot_id=22222222-2222-4222-8222-222222222222\n', encoding='utf-8')
        for package in packages:
            command = [sys.executable, 'scripts/validate_install_acceptance.py', '--require-setup']
            subprocess.run([*command, first, second], cwd=package, check=True)
            duplicate = subprocess.run([*command, first, first], cwd=package, capture_output=True, text=True)
            if duplicate.returncode != 1 or 'Two different boot IDs' not in duplicate.stdout:
                raise RuntimeError(f'{package}: unexpected result for two snapshots of the same boot')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packages', type=Path, nargs='+', help='unpacked release directories')
    check_packages(parser.parse_args().packages)
