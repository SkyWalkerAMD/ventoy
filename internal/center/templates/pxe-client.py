#!/usr/bin/env python
# Python 2.7 (CentOS 7) and Python 3. No writes to target disks here.
from __future__ import print_function
import base64
import glob
import io
import json
import os
import re
import select
import shlex
import socket
import subprocess
import sys
import tempfile
import time
try:
    from urllib.parse import urlsplit
except ImportError:
    from urlparse import urlsplit

SETTINGS = json.loads(base64.b64decode('{{.PXESettings}}').decode('utf-8'))
CONSOLE_VT = '9'
CONSOLE_PATH = '/dev/tty' + CONSOLE_VT
CONSOLE_HINT = 'Ventoy Center: answer the installation prompts on tty%s (Ctrl+Alt+F%s).' % (CONSOLE_VT, CONSOLE_VT)
# Leave three minutes of the controller's 15-minute ticket for final requests.
TICKET_REFRESH_AFTER = 12 * 60
failure_stage = 'pxe-initialize'
UNSUPPORTED_STORAGE = frozenset(('isw_raid_member', 'ddf_raid_member', 'zfs_member', 'bcache', 'btrfs', 'mpath_member'))
STORAGE_PROBE = r'''{{template "storage-probe.sh" .}}'''

def reserve_console():
    # logind starts autovt@ when changing VTs; masking only getty@ does not
    # block that alias. VT6 is also reserved for an emergency login by default.
    # Keep the installer/login terminals available and reserve an unused VT.
    units = [kind + '@tty' + CONSOLE_VT + '.service' for kind in ('getty', 'autovt')]
    subprocess.check_call(['systemctl', 'mask', '--runtime'] + units)
    subprocess.check_call(['systemctl', 'stop'] + units)

def announce_console():
    print(CONSOLE_HINT, file=sys.stderr)
    try:
        fd = os.open('/dev/tty1', os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            os.write(fd, ('\n' + CONSOLE_HINT + '\n').encode('ascii'))
        finally:
            os.close(fd)
    except OSError:
        # An installer may have no local display, but the log is still useful.
        pass

def output(args):
    return subprocess.check_output(args).decode('utf-8', 'replace').strip()

def read(path):
    with io.open(path, encoding='utf-8') as f:
        return f.read().strip()

def disk_location(row, properties=''):
    device = os.path.realpath('/sys/class/block/' + row['NAME'])
    transport = row['TRAN'].lower()
    props = dict(line.split('=', 1) for line in properties.splitlines() if '=' in line)
    bus = props.get('ID_BUS', '')
    if row['RM'] != '0' or 'usb' in (transport, bus) or re.search(r'/usb[0-9]+/', device):
        return 'external'
    # Network and virtual block devices must not become implicit install targets.
    remote = ('iscsi', 'fc', 'fcoe', 'tcp', 'rdma', 'fibre_channel')
    host = re.search(r'/(host[0-9]+)/', device)
    if (re.search(r'/(?:rport-[^/]+|fc_remote_ports|session[0-9]+|virtual)/', device) or
            re.search(r'-(?:fc|iscsi|fcoe)-', props.get('ID_PATH', '')) or
            (host and os.path.exists('/sys/class/fc_host/' + host.group(1))) or
            transport in remote or bus in remote or props.get('DM_MULTIPATH_DEVICE_PATH') == '1' or
            props.get('ID_FS_TYPE') == 'mpath_member'):
        return 'unknown'
    if transport in ('ata', 'sata', 'sas', 'spi', 'nvme', 'virtio'):
        return 'internal'
    # Hardware RAID logical disks and virtio disks can have no TRAN value.
    if transport == '' and re.search(r'/pci[0-9a-f:]+/', device):
        return 'internal'
    return 'unknown'

def write(path, content):
    if isinstance(content, bytes):
        content = content.decode('utf-8')
    with io.open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)
    os.chmod(path, 0o600)

def boot_mac():
    for arg in read('/proc/cmdline').split():
        if arg.startswith('BOOTIF=01-'):
            return arg[len('BOOTIF=01-'):].replace('-', ':').lower()
    # Some iVentoy firmware paths do not set BOOTIF. The live system's route
    # back to this controller identifies the working deployment interface.
    host = urlsplit(SETTINGS['url']).hostname
    family = '-6' if ':' in host else '-4'
    if family == '-4':
        host = socket.gethostbyname(host)
    route = output(['ip', family, '-o', 'route', 'get', host]).split()
    nic = route[route.index('dev') + 1]
    if not re.match(r'^[A-Za-z0-9_.:-]+$', nic):
        raise RuntimeError('Cannot determine deployment interface')
    return read('/sys/class/net/' + nic + '/address').lower()

def controller_healthy(url, ca_file):
    health = url.split('/pxe/', 1)[0] + '/healthz'
    try:
        if SETTINGS['installer'] in ('ubiquity', 'autoinstall'):
            import ssl
            import urllib.request
            with urllib.request.urlopen(health, context=ssl.create_default_context(cafile=ca_file), timeout=5) as response:
                return response.geturl() == health and json.load(response).get('status') == 'ok'
        trust = ['--cacert', ca_file] if ca_file else []
        answer = output(['curl', '--silent', '--fail', '--proto', '=https',
                         '--connect-timeout', '3', '--max-time', '5'] + trust + [health])
        return json.loads(answer).get('status') == 'ok'
    except (IOError, ValueError, AttributeError, subprocess.CalledProcessError):
        return False

def preferred_controller(primary, alternate, ca_file=None):
    if not alternate:
        return primary
    for url in (primary, alternate):
        if controller_healthy(url, ca_file):
            return url
    raise RuntimeError('Cannot reach the PXE controller over IPv4 or IPv6')

class Console(object):
    def __init__(self):
        import termios
        # select() observes the tty, not Python's read-ahead buffer. Keep input
        # unbuffered so pasted lines cannot disappear from the next prompt.
        self.reader = open(CONSOLE_PATH, 'rb', 0)
        self.writer = open(CONSOLE_PATH, 'w')
        attrs = termios.tcgetattr(self.reader.fileno())
        attrs[3] |= termios.ICANON | termios.ECHO | termios.ISIG
        termios.tcsetattr(self.reader.fileno(), termios.TCSANOW, attrs)
        termios.tcflush(self.reader.fileno(), termios.TCIFLUSH)
    def write(self, value):
        return self.writer.write(value)
    def flush(self):
        return self.writer.flush()
    def fileno(self):
        return self.reader.fileno()
    def readline(self, count):
        return self.reader.readline(count).decode('utf-8', 'replace')
    def close(self):
        self.reader.close()
        self.writer.close()

def discover_bios_raid(physical_disks, firmware):
    by_name = dict((d['name'], d) for d in physical_disks)
    volumes = []
    for md_path in sorted(glob.glob('/sys/block/md*')):
        name = os.path.basename(md_path)
        if not re.match(r'^md[0-9]+$', name):
            continue
        size_path = md_path + '/size'
        meta_path = md_path + '/md/metadata_version'
        if not (os.path.isfile(size_path) and os.path.isfile(meta_path)):
            continue
        try:
            sectors = int(read(size_path))
        except (IOError, OSError, ValueError):
            continue
        if sectors <= 0:
            continue
        try:
            meta = read(meta_path)
        except (IOError, OSError):
            continue
        if not meta.startswith('external:'):
            continue
        container = meta[len('external:'):].lstrip('/-').split('/', 1)[0]
        cont_meta_path = '/sys/block/' + container + '/md/metadata_version'
        if (not re.match(r'^md[0-9]+$', container) or container == name or
                not os.path.isfile(cont_meta_path)):
            continue
        try:
            if read(cont_meta_path) != 'external:imsm':
                continue
        except (IOError, OSError):
            continue
        size_bytes = sectors * 512
        blocked = ''
        location = 'internal'
        serial = ''
        level = ''
        member_serials = []
        try:
            vol_export = dict(line.split('=', 1) for line in output(['mdadm', '--detail', '--export', '/dev/' + name]).splitlines() if '=' in line)
            cont_export = dict(line.split('=', 1) for line in output(['mdadm', '--detail', '--export', '/dev/' + container]).splitlines() if '=' in line)
            md_uuid = vol_export.get('MD_UUID', '').strip().lower()
            md_cont = vol_export.get('MD_CONTAINER', '').strip()
            if md_uuid and re.match(r'^[0-9a-f:]{8,80}$', md_uuid):
                serial = 'imsm:' + md_uuid
            if cont_export.get('MD_METADATA', '').strip() != 'imsm':
                blocked = 'BIOS RAID container is not Intel IMSM'
            elif not md_cont or os.path.realpath(md_cont) != os.path.realpath('/dev/' + container):
                blocked = 'BIOS RAID container identity mismatch'
        except (IOError, OSError, subprocess.CalledProcessError):
            blocked = 'Cannot inspect BIOS RAID metadata'
        try:
            ro = read(md_path + '/ro')
            level = read(md_path + '/md/level')
            array_state = read(md_path + '/md/array_state')
            deg_path = md_path + '/md/degraded'
            degraded = read(deg_path) if os.path.isfile(deg_path) else None
        except (IOError, OSError):
            ro, level, degraded, array_state = '1', '', '1', 'inactive'
            blocked = blocked or 'Cannot read BIOS RAID status'
        slaves = sorted(glob.glob(md_path + '/slaves/*'))
        slave_names = []
        if len(slaves) < 2:
            location = 'unknown'
            blocked = blocked or 'BIOS RAID requires at least two member disks'
        else:
            valid_members = True
            for slave in slaves:
                real = os.path.realpath(slave)
                if os.path.isfile(real + '/partition'):
                    valid_members = False
                    continue
                sname = os.path.basename(real)
                slave_names.append(sname)
                member = by_name.get(sname)
                if member is None:
                    valid_members = False
                    continue
                mserial = member.get('serial', '')
                if not re.match(r'^[A-Za-z0-9_.:/-]{1,120}$', mserial) or mserial.startswith('imsm:'):
                    valid_members = False
                    continue
                member_serials.append(mserial)
                if (member.get('location') != 'internal' or
                        member.get('blocked', '') not in ('', 'Unsupported storage metadata: isw_raid_member')):
                    valid_members = False
            member_serials = sorted(member_serials)
            if not valid_members or len(member_serials) != len(slaves) or len(set(member_serials)) != len(member_serials):
                location = 'unknown'
                blocked = blocked or 'BIOS RAID member is external, read-only or unverified'
        if not blocked:
            cont_slaves = sorted(os.path.basename(os.path.realpath(s)) for s in glob.glob('/sys/block/' + container + '/slaves/*'))
            if cont_slaves and cont_slaves != sorted(slave_names):
                blocked = 'Multi-volume or spare-bearing BIOS RAID container is not supported'
        if not blocked:
            for other_path in sorted(glob.glob('/sys/block/md*')):
                oname = os.path.basename(other_path)
                if oname in (name, container):
                    continue
                ometa_path = other_path + '/md/metadata_version'
                if not os.path.isfile(ometa_path):
                    continue
                try:
                    ometa = read(ometa_path)
                except (IOError, OSError):
                    continue
                if ometa.startswith('external:') and ometa[len('external:'):].lstrip('/-').split('/', 1)[0] == container:
                    blocked = 'Multi-volume or spare-bearing BIOS RAID container is not supported'
                    break
        if not blocked:
            if ro != '0':
                blocked = 'Read-only BIOS RAID volume'
            elif not serial:
                blocked = 'Missing or unsupported BIOS RAID UUID'
            elif level not in ('raid0', 'raid1', 'raid5', 'raid10'):
                blocked = 'Unsupported BIOS RAID level: ' + (level or 'unknown')
            elif (degraded is not None and degraded != '0') or (degraded is None and level != 'raid0') or array_state not in ('clean', 'active', 'active-idle', 'read-auto', 'write-pending'):
                blocked = 'BIOS RAID volume is degraded or inactive'
            elif size_bytes < 120000000000:
                blocked = 'BIOS RAID volume is smaller than 120 GB'
            elif SETTINGS.get('bios_raid', 'yes' if SETTINGS.get('installer') in ('autoinstall', 'kickstart', 'preseed') else 'no') != 'yes':
                blocked = 'This OS version does not support automatic BIOS IMSM RAID'
            elif SETTINGS.get('installer') == 'autoinstall' and firmware != 'uefi':
                blocked = 'Ubuntu automatic installation on BIOS IMSM RAID requires UEFI firmware'
            else:
                mounts = output(['lsblk', '-nr', '-o', 'MOUNTPOINT', '/dev/' + name]).split()
                try:
                    signatures = set(output(['sh', '-c', STORAGE_PROBE + '\nvc_disk_signatures "$1"', 'storage-probe', name]).split())
                except (OSError, subprocess.CalledProcessError):
                    blocked = 'Cannot verify storage signatures'
                else:
                    bad_sigs = signatures & (UNSUPPORTED_STORAGE | frozenset(('linux_raid_member',)))
                    if bad_sigs:
                        blocked = 'Unsupported storage metadata: ' + ', '.join(sorted(bad_sigs))
                    elif any(mount != '[SWAP]' for mount in mounts):
                        blocked = 'Mounted disk'
                    elif mounts:
                        blocked = 'Active swap'
                    elif 'LVM2_member' in signatures:
                        blocked = 'Existing LVM/RAID: prepare storage separately'
        model = 'Intel IMSM %s (%s; members: %s)' % ((level or 'RAID').upper(), name, ','.join(member_serials))
        if len(member_serials) >= 2 and len(set(member_serials)) == len(member_serials):
            volumes.append(dict(
                name=name, serial=serial, model=model[:200], size=size_bytes,
                blocked=blocked, location=location, kind='bios-raid-imsm',
                member_serials=member_serials))
    return volumes

def inventory(mac):
    if not re.match(r'^[0-9a-f]{2}(:[0-9a-f]{2}){5}$', mac):
        raise RuntimeError('iVentoy did not supply a valid boot MAC')
    if mac not in [read(p) for p in glob.glob('/sys/class/net/*/address')]:
        raise RuntimeError('Boot MAC does not belong to this machine')
    subprocess.check_call(['udevadm', 'settle'])
    firmware = 'uefi' if os.path.isdir('/sys/firmware/efi') else 'bios'
    disks = []
    for line in output(['lsblk', '-bdnP', '-o', 'NAME,TYPE,SIZE,SERIAL,MODEL,TRAN,RO,RM']).splitlines():
        row = dict(part.split('=', 1) for part in shlex.split(line))
        if row['TYPE'] != 'disk' or int(row['SIZE']) <= 0:
            continue
        name = row['NAME']
        if not re.match(r'^[A-Za-z0-9_-]+$', name):
            raise RuntimeError('Unexpected disk name')
        # RHEL 9 installers expose compressed RAM swap as TYPE=disk. It is
        # installer memory, not a second installation disk. Keep other virtual
        # devices (especially network block devices) in the unknown inventory.
        if (re.match(r'^(?:zram|ram)[0-9]+$', name) and
                os.path.realpath('/sys/class/block/' + name) ==
                '/sys/devices/virtual/block/' + name):
            continue
        try:
            properties = output(['udevadm', 'info', '--query=property', '--name=/dev/' + name])
            location = disk_location(row, properties)
            if location == 'internal':
                for uuid in glob.glob('/sys/block/' + name + '/holders/*/dm/uuid'):
                    if read(uuid).startswith('mpath-'):
                        location = 'unknown'
        except (IOError, OSError, subprocess.CalledProcessError):
            properties = ''
            location = 'unknown'
        serial = row['SERIAL'].strip()
        for relative in ('device/serial', 'serial'):
            fallback = '/sys/block/' + name + '/' + relative
            if not serial and os.path.isfile(fallback):
                serial = read(fallback)
        if not serial and row['RO'] == '0' and location == 'internal':
            serial = next((line.split('=', 1)[1].strip() for line in properties.splitlines()
                           if line.startswith('ID_SERIAL_SHORT=')), '')
        blocked = ''
        if location != 'internal':
            blocked = 'External disk or unverified internal connection'
        elif row['RO'] != '0':
            blocked = 'Read-only disk'
        elif not re.match(r'^[A-Za-z0-9_.:/-]{1,120}$', serial):
            blocked = 'Missing or unsupported serial'
        else:
            mounts = output(['lsblk', '-nr', '-o', 'MOUNTPOINT', '/dev/' + name]).split()
            try:
                signatures = set(output(['sh', '-c', STORAGE_PROBE + '\nvc_disk_signatures "$1"', 'storage-probe', name]).split())
            except (OSError, subprocess.CalledProcessError):
                blocked = 'Cannot verify storage signatures'
            else:
                if any(mount != '[SWAP]' for mount in mounts):
                    blocked = 'Mounted disk'
                elif signatures & UNSUPPORTED_STORAGE:
                    blocked = 'Unsupported storage metadata: ' + ', '.join(sorted(signatures & UNSUPPORTED_STORAGE))
                elif mounts:
                    blocked = 'Active swap'
                elif signatures & {'LVM2_member', 'linux_raid_member'}:
                    blocked = 'Existing LVM/RAID: prepare storage separately'
        disks.append(dict(name=name,serial=serial,model=row['MODEL'],size=int(row['SIZE']),blocked=blocked,location=location))
    for disk in disks:
        if sum(d['serial'] == disk['serial'] for d in disks) != 1:
            disk['blocked'] = 'Duplicate disk serial'
    bios_raid = discover_bios_raid(disks, firmware)
    all_disks = bios_raid + disks
    for disk in all_disks:
        if disk['serial'] and sum(d['serial'] == disk['serial'] for d in all_disks) != 1:
            disk['blocked'] = 'Duplicate disk serial'
    return dict(version=2,mac=mac,firmware=firmware,disks=all_disks)

def wait_for_inventory(mac):
    for attempt in range(4):
        inv = inventory(mac)
        if any(d['location'] == 'internal' and d['serial'] for d in inv['disks']):
            return inv
        if attempt < 3:
            print('Waiting for internal storage to enumerate (%d/3)...' % (attempt + 1), file=sys.stderr)
            time.sleep(3)
    if not any(d['location'] == 'internal' for d in inv['disks']):
        raise RuntimeError('No internal disk detected. Check firmware storage settings, the controller driver and disk connections.')
    return inv

def single_internal_disk(inv):
    disks = [d for d in inv['disks'] if d.get('location') != 'external']
    if len(disks) > 1:
        raise RuntimeError('Multiple internal or unknown disks. Assign the target disk in the management page before retrying.')
    if len(disks) != 1 or disks[0].get('location') != 'internal':
        raise RuntimeError('No verified internal disk available for automatic installation')
    disk = disks[0]
    if disk.get('kind') == 'bios-raid-imsm':
        raise RuntimeError('BIOS RAID volume requires local confirmation')
    if disk['blocked']:
        raise RuntimeError(disk['blocked'])
    if (not re.match(r'^[A-Za-z0-9_.:/-]{1,120}$', disk['serial']) or
            sum(d['serial'] == disk['serial'] for d in inv['disks']) != 1):
        raise RuntimeError('Target disk serial must be present and unique')
    return disk['serial']

def automatic_disk(inv, policy):
    if policy == 'console':
        return ''
    if policy == 'single-or-console':
        if len([d for d in inv['disks'] if d.get('location') != 'external']) > 1:
            return ''
        if any(d.get('kind') == 'bios-raid-imsm' for d in inv['disks']):
            return ''
        if any(d.get('location') == 'internal' and
               d['blocked'] in ('Existing LVM/RAID: prepare storage separately', 'Active swap') for d in inv['disks']):
            return ''
    elif policy != 'single-internal':
        raise RuntimeError('Unknown PXE disk policy')
    return single_internal_disk(inv)

def api(work, endpoint, body):
    if SETTINGS['installer'] in ('ubiquity', 'autoinstall'):
        # Both Desktop installers can omit curl from the live system. Ubuntu
        # already provides Python 3; keep discovery independent of extra packages.
        import ssl
        import urllib.request
        import urllib.error
        request = urllib.request.Request(SETTINGS['url'] + '/' + endpoint,
            data=json.dumps(body).encode('utf-8'), headers={
                'Authorization': 'Bearer ' + SETTINGS['token'], 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, context=ssl.create_default_context(cafile=work + '/ca.crt' if SETTINGS['ca'] else None), timeout=45) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                result = json.load(error)
            except ValueError:
                result = {}
            raise RuntimeError(result.get('error', 'Server rejected request: ' + str(error.code)))
    write(work + '/request.json', json.dumps(body))
    # Keep bearer credentials out of the process command line and console logs.
    write(work + '/curl.conf', 'header = "Authorization: Bearer ' + SETTINGS['token'] + '"\n')
    trust = ['--cacert', work + '/ca.crt'] if SETTINGS['ca'] else []
    status = output(['curl', '--config', work + '/curl.conf'] + trust + [
                     '--silent', '--show-error', '--connect-timeout', '10', '--max-time', '45',
                     '--proto', '=https', '--output', work + '/response.json', '--write-out', '%{http_code}',
                     '-H', 'Content-Type: application/json', '--data-binary', '@' + work + '/request.json',
                     SETTINGS['url'] + '/' + endpoint])
    with io.open(work + '/response.json', encoding='utf-8') as f:
        result = json.load(f)
    if status != '200':
        raise RuntimeError(result.get('error', 'Server rejected request: ' + status))
    return result

def confirm_erase(console, message):
    print(message, file=console)
    for attempt in range(1, 4):
        print('Type yes to erase and install, or no / q to cancel. Attempt %d/3:' % attempt, file=console)
        console.flush()
        value = prompt(console, 'erase confirmation').lower()
        if value in ('no', 'q'):
            raise RuntimeError('Installation canceled at the console')
        if value == 'yes':
            return
        print('Please type yes, no or q. Empty Enter does not confirm. Nothing has been erased.', file=console)
    raise RuntimeError('Erase confirmation did not match after 3 attempts; stopped')

def choose_filesystem(console, default='ext4'):
    if default not in ('ext4', 'xfs'):
        raise RuntimeError('Invalid default filesystem')
    print('Filesystem for /, /tmp, /var and /home:', file=console)
    print('  1. ext4\n  2. XFS\n/boot stays ext4; EFI stays FAT32.', file=console)
    for attempt in range(1, 4):
        print('Select 1/ext4 or 2/xfs; Enter keeps %s; q cancels. Attempt %d/3:' % (default, attempt), file=console)
        console.flush()
        value = prompt(console, 'filesystem selection').lower()
        if value == 'q':
            raise RuntimeError('Installation canceled at the console')
        if value == '':
            return default
        if value in ('1', 'ext4'):
            return 'ext4'
        if value in ('2', 'xfs'):
            return 'xfs'
        print('Invalid filesystem. No disk has been erased.', file=console)
    raise RuntimeError('No valid filesystem selected after 3 attempts')

def partition_preview(disks, filesystem, firmware):
    """Same decimal disk tiers and MiB allocations as storage-sizing.sh."""
    capacity = min(d['size'] for d in disks)
    if capacity < 120000000000:
        raise RuntimeError('Default partition layout requires at least 120 GB per disk')
    quarters, threshold = 1, 240000000000
    while capacity >= threshold:
        quarters *= 2
        threshold *= 2
    bios_raid = len(disks) == 1 and disks[0].get('kind') == 'bios-raid-imsm'
    boot_label = 'UEFI /boot/efi' if firmware == 'uefi' else 'BIOS boot'
    if len(disks) == 2:
        boot_label += ' (each disk)'
    sizes = [(boot_label,
              1024 if firmware == 'uefi' else 1, 'FAT32' if firmware == 'uefi' else 'bios_grub'),
             ('/boot', 2048, 'ext4'), ('/tmp', 1280*quarters, filesystem),
             ('SWAP', 8192*quarters, 'swap'), ('/var', 16384*quarters, filesystem),
             ('/', 32768*quarters, filesystem)]
    remaining = capacity // 1048576 - sum(row[1] for row in sizes)
    layout_label = 'RAID1 mirror + LVM' if len(disks) == 2 else ('BIOS RAID (IMSM) single volume' if bios_raid else 'single disk')
    lines = ['\nPARTITION PREVIEW - no changes yet',
             'Layout: ' + layout_label,
             'Capacity basis: %.2f GiB%s' % (capacity/float(1024**3), ' (RAID1 uses the smaller disk)' if len(disks) == 2 else '')]
    for d in disks:
        lines.append('Target: /dev/%s  SERIAL=%s' % (d['name'], d['serial']))
        if d.get('kind') == 'bios-raid-imsm' and d.get('member_serials'):
            lines.append('Members (IMSM metadata preserved): ' + ', '.join(d['member_serials']))
    for mount, size, fs in sizes:
        lines.append('  %-30s %9.2f GiB  %s' % (mount, size/1024.0, fs))
    lines.append('  /home: remaining, approximately %.2f-%.2f GiB  %s' %
                 ((remaining-256)/1024.0, remaining/1024.0, filesystem))
    lines.append('Final sizes vary slightly with partition alignment and RAID/LVM metadata.\n')
    return '\n'.join(lines)

def choose_raid(inv, console, filesystem='ext4'):
    allowed = ('', 'Existing LVM/RAID: prepare storage separately', 'Active swap')
    for attempt in range(1, 4):
        print('RAID1 + LVM: enter TWO disk numbers separated by a space (example: 1 2), or q:', file=console)
        console.flush()
        value = prompt(console, 'RAID member selection')
        if value.lower() == 'q':
            raise RuntimeError('Installation canceled at the console')
        numbers = value.split()
        if (len(numbers) != 2 or not all(n.isdigit() and 1 <= int(n) <= len(inv['disks']) for n in numbers)
                or int(numbers[0]) == int(numbers[1])):
            print('Choose two different disk numbers. Nothing has been erased.', file=console)
            continue
        members = [inv['disks'][int(n)-1] for n in numbers]
        if any(d.get('kind', '') != '' or d.get('location') != 'internal' or d['blocked'] not in allowed or d['size'] < 120000000000
               or not re.match(r'^[A-Za-z0-9_.:/-]{1,120}$', d['serial'])
               or sum(x['serial'] == d['serial'] for x in inv['disks']) != 1 for d in members):
            print('A selected member is unavailable, mounted, ambiguous, or smaller than 120 GB.', file=console)
            continue
        serials = [d['serial'] for d in members]
        for d in members:
            print('Selected RAID member: /dev/%s  %.1f GiB  SERIAL=%s' % (d['name'], d['size']/float(1024**3), d['serial']), file=console)
        print(partition_preview(members, filesystem, inv.get('firmware', 'uefi')), file=console)
        confirm_erase(console, 'ALL DATA ON BOTH SELECTED DISKS WILL BE ERASED.\nRebuild: RAID1 mirror + LVM. Usable capacity is approximately the smaller disk.\nStorage spanning any unselected disk will stop this installation.')
        return serials[0], 'ERASE RAID1 ' + ' '.join(serials), dict(mode='raid1-lvm', disk_serials=serials)
    raise RuntimeError('No valid RAID member pair selected after 3 attempts')

def similar_disk_capacity(a, b):
    if a <= 0 or b <= 0:
        return False
    lo, hi = (a, b) if a <= b else (b, a)
    return (hi - lo) <= (lo // 10)

def detect_auto_raid(inv, info):
    if (info.get('disk_policy') != 'single-or-console' or
            SETTINGS.get('installer') not in ('autoinstall', 'kickstart', 'preseed') or
            SETTINGS.get('auto_raid', 'yes') != 'yes'):
        return '', [], ''
    allowed = ('', 'Existing LVM/RAID: prepare storage separately', 'Active swap')
    bios_vols = []
    internal_phys = []
    has_unknown = False
    has_onboard_meta = False
    serial_counts = {}
    for d in inv['disks']:
        s = d.get('serial', '')
        if s:
            serial_counts[s] = serial_counts.get(s, 0) + 1
        kind = d.get('kind', '')
        if kind == 'bios-raid-imsm':
            bios_vols.append(d)
            continue
        if kind:
            has_unknown = True
            continue
        loc = d.get('location')
        if loc == 'internal':
            internal_phys.append(d)
            blk = d.get('blocked', '')
            if 'isw_raid_member' in blk or 'ddf_raid_member' in blk:
                has_onboard_meta = True
        elif loc != 'external':
            has_unknown = True
    if bios_vols:
        if len(bios_vols) > 1:
            return '', [], 'Multiple BIOS RAID volumes detected; select target manually.'
        if has_unknown:
            return '', [], 'BIOS RAID detected alongside unverified storage; select target manually.'
        if SETTINGS.get('bios_raid', 'yes' if SETTINGS.get('installer') in ('autoinstall', 'kickstart', 'preseed') else 'no') != 'yes':
            return '', [], 'BIOS IMSM RAID detected, but this OS profile does not support automatic BIOS RAID.'
        if SETTINGS.get('installer') == 'autoinstall' and inv.get('firmware') != 'uefi':
            return '', [], 'BIOS IMSM RAID detected, but Ubuntu automatic BIOS RAID requires UEFI firmware.'
        vol = bios_vols[0]
        vserial = vol.get('serial', '')
        members = list(vol.get('member_serials') or [])
        if (vol.get('location') != 'internal' or vol.get('size', 0) < 120000000000 or
                vol.get('blocked', '') not in allowed or
                not re.match(r'^imsm:[0-9a-f:]{8,80}$', vserial) or
                serial_counts.get(vserial, 0) != 1 or
                len(members) < 2 or len(members) > 16 or members != sorted(set(members))):
            return '', [], 'BIOS RAID detected, but target is not eligible for automatic selection.'
        member_set = set(members)
        if len(internal_phys) != len(members):
            return '', [], 'BIOS RAID detected with additional internal disk(s); select target manually.'
        for d in internal_phys:
            ms = d.get('serial', '')
            if (ms not in member_set or serial_counts.get(ms, 0) != 1 or
                    d.get('blocked', '') not in ('', 'Unsupported storage metadata: isw_raid_member')):
                return '', [], 'BIOS RAID detected, but physical member verification failed; select target manually.'
        return 'bios-raid-imsm', [vol], 'Onboard Intel IMSM BIOS RAID detected; will preserve RAID metadata.'
    if has_unknown:
        return '', [], 'Unverified or unknown-location storage detected; select target manually.'
    if has_onboard_meta:
        return '', [], 'Onboard RAID metadata detected without a healthy logical volume; check BIOS RAID settings.'
    if len(internal_phys) <= 1:
        return '', [], ''
    skipped = []
    if len(internal_phys) == 2:
        d1, d2 = internal_phys[0], internal_phys[1]
    else:
        ordered = sorted(enumerate(internal_phys), key=lambda pair: (pair[1].get('size', 0), pair[0]))
        s0, s1, s2 = ordered[0], ordered[1], ordered[2]
        if (not similar_disk_capacity(s0[1].get('size', 0), s1[1].get('size', 0)) or
                s2[1].get('size', 0) <= s1[1].get('size', 0) or
                (s2[1].get('size', 0) - s1[1].get('size', 0)) <= (s1[1].get('size', 0) // 2)):
            return '', [], 'No onboard BIOS RAID detected (%d internal disks found without a unique smallest OS pair; select target manually).' % len(internal_phys)
        d1, d2 = (s0[1], s1[1]) if s0[0] < s1[0] else (s1[1], s0[1])
        skipped = [item[1] for item in ordered[2:]]
    for d in (d1, d2):
        ms = d.get('serial', '')
        if (d.get('blocked', '') not in allowed or d.get('size', 0) < 120000000000 or
                not re.match(r'^[A-Za-z0-9_.:/-]{1,120}$', ms) or ms.startswith('imsm:') or
                serial_counts.get(ms, 0) != 1):
            return '', [], 'No onboard BIOS RAID detected (candidate OS pair is not eligible for automatic software RAID1).'
    if d1['serial'] == d2['serial']:
        return '', [], 'No onboard BIOS RAID detected (candidate OS pair lacks distinct verified serials).'
    if len(internal_phys) == 2 and not similar_disk_capacity(d1['size'], d2['size']):
        return '', [], 'No onboard BIOS RAID detected (2 internal disks differ in capacity by >10%; select manually or press r for RAID1 + LVM).'
    if skipped:
        return 'raid1-lvm', [d1, d2], 'No onboard BIOS RAID detected; 2 smallest matching OS disks eligible for software RAID1 + LVM (%d larger data disk(s) left untouched).' % len(skipped)
    return 'raid1-lvm', [d1, d2], 'No onboard BIOS RAID detected; 2 matching internal disks eligible for automatic software RAID1 + LVM.'

def resolve_auto_raid(inv, info):
    mode, disks, status = detect_auto_raid(inv, info)
    if 'recommended_mode' in info:
        srv_mode = info.get('recommended_mode') or ''
        srv_disks = (info.get('recommended_disks') or '').split()
        if mode == 'bios-raid-imsm':
            local_serials = [disks[0]['serial']] + list(disks[0]['member_serials'])
        elif mode == 'raid1-lvm':
            local_serials = [d['serial'] for d in disks]
        else:
            local_serials = []
        if srv_mode != mode or srv_disks != local_serials:
            orig_mode = mode
            mode, disks = '', []
            if not srv_mode:
                status = info.get('raid_status') or 'Controller and client RAID recommendation differed; select target manually.'
            elif not orig_mode and status:
                pass
            else:
                status = 'Controller and client RAID recommendation differed; select target manually.'
    return mode, disks, status

def confirm_auto_raid(inv, info, console, filesystem='ext4'):
    mode, disks, status = resolve_auto_raid(inv, info)
    if not mode:
        return None, status
    print('\nVentoy Center - PXE automatic installation', file=console)
    print('System: ' + SETTINGS['iso'], file=console)
    print('Boot MAC: ' + inv['mac'], file=console)
    print('Kernel will be locked; automatic package updates will be disabled.', file=console)
    print('RAID Status: ' + status + '\n', file=console)
    if mode == 'bios-raid-imsm':
        vol = disks[0]
        print('Proposed Plan: BIOS RAID (Intel IMSM) volume (preserves RAID metadata)', file=console)
        print('Target: /dev/%s  %.1f GiB  %s  SERIAL=%s' % (
            vol['name'], vol['size']/float(1024**3), vol['model'], vol['serial']), file=console)
        print('Members (IMSM metadata preserved): ' + ', '.join(vol['member_serials']), file=console)
        if vol.get('blocked'):
            print('Old partitions, swap and LVM/RAID on this BIOS RAID volume will be removed after membership checks.', file=console)
        print(partition_preview([vol], filesystem, inv.get('firmware', 'uefi')), file=console)
        print('ALL DATA ON THIS BIOS RAID VOLUME WILL BE ERASED. The Intel IMSM RAID container and member metadata will be preserved.', file=console)
        ask = 'Type yes to erase this BIOS RAID volume and install, m for manual disk menu, or no / q to cancel. Attempt %d/3:'
    else:
        print('Proposed Plan: Software RAID1 mirror + LVM (2 matching internal disks)', file=console)
        for d in disks:
            note = ('  [' + d['blocked'] + ']') if d.get('blocked') else ''
            print('Member: /dev/%s  %.1f GiB  %s  SERIAL=%s%s' % (
                d['name'], d['size']/float(1024**3), d['model'], d['serial'], note), file=console)
        selected_names = set(d['name'] for d in disks)
        untouched = [d for d in inv['disks'] if d.get('kind', '') == '' and d.get('location') == 'internal' and d['name'] not in selected_names]
        if untouched:
            print('Data disk(s) left untouched: ' + ', '.join('/dev/%s (%.1f GiB, SERIAL=%s)' % (d['name'], d['size']/float(1024**3), d['serial']) for d in untouched), file=console)
        print(partition_preview(disks, filesystem, inv.get('firmware', 'uefi')), file=console)
        print('ALL DATA ON BOTH SELECTED DISKS WILL BE ERASED.\nRebuild: RAID1 mirror + LVM. Usable capacity is approximately the smaller disk.\nStorage spanning any unselected disk will stop this installation.', file=console)
        ask = 'Type yes to erase BOTH disks and install RAID1 + LVM, m for manual disk menu, or no / q to cancel. Attempt %d/3:'
    for attempt in range(1, 4):
        print(ask % attempt, file=console)
        console.flush()
        answer = prompt(console, 'erase confirmation').lower()
        if answer in ('no', 'q'):
            raise RuntimeError('Installation canceled at the console')
        if answer == 'm':
            print('Switching to manual disk selection menu. Nothing has been erased.', file=console)
            return None, status
        if answer == 'yes':
            if mode == 'bios-raid-imsm':
                vol = disks[0]
                serials = [vol['serial']] + list(vol['member_serials'])
                return (vol['serial'], 'ERASE BIOSRAID ' + ' '.join(serials), dict(mode='bios-raid-imsm', disk_serials=serials)), status
            serials = [d['serial'] for d in disks]
            return (serials[0], 'ERASE RAID1 ' + ' '.join(serials), dict(mode='raid1-lvm', disk_serials=serials)), status
        print('Please type yes, m, no or q. Empty Enter does not confirm. Nothing has been erased.', file=console)
    raise RuntimeError('Erase confirmation did not match after 3 attempts; stopped')

def choose(inv, info, console, filesystem='ext4'):
    proposed, raid_status = confirm_auto_raid(inv, info, console, filesystem)
    if proposed is not None:
        return proposed
    print('\nVentoy Center - PXE automatic installation', file=console)
    print('System: ' + SETTINGS['iso'], file=console)
    print('Boot MAC: ' + inv['mac'], file=console)
    print('Kernel will be locked; automatic package updates will be disabled.', file=console)
    if raid_status:
        print('RAID Status: ' + raid_status, file=console)
    print('', file=console)
    for index, disk in enumerate(inv['disks'], 1):
        status = disk['blocked']
        if disk.get('kind') == 'bios-raid-imsm':
            if info.get('disk_policy') == 'single-or-console' and status == '':
                status = 'BIOS RAID volume: select to install (preserves RAID metadata)'
            elif info.get('disk_policy') == 'single-or-console' and status in ('Existing LVM/RAID: prepare storage separately', 'Active swap'):
                status = 'BIOS RAID volume (old OS/swap): select to reinstall (preserves RAID metadata)'
        elif info.get('disk_policy') == 'single-or-console' and status == 'Existing LVM/RAID: prepare storage separately':
            status = 'Existing LVM/RAID: select to rebuild after membership checks'
        elif info.get('disk_policy') == 'single-or-console' and status == 'Active swap':
            status = 'Old swap in use: select to release it and rebuild'
        print('%d. /dev/%s  %.1f GiB  %s  SERIAL=%s  %s' % (
            index,disk['name'],disk['size']/float(1024**3),disk['model'],disk['serial'],status),file=console)
    disk = None
    bios_raid = False
    rebuild = False
    raid = SETTINGS['installer'] in ('autoinstall', 'kickstart', 'preseed') and info.get('disk_policy') == 'single-or-console'
    for attempt in range(1, 4):
        print('\nSelect a disk number for single-disk installation%s, or q to stop. Attempt %d/3:' %
              (', r for TWO-DISK RAID1 + LVM' if raid else '', attempt), file=console)
        console.flush()
        value = prompt(console, 'target disk selection')
        if value.lower() == 'q':
            raise RuntimeError('Installation canceled at the console')
        if value.lower() == 'r' and raid:
            return choose_raid(inv, console, filesystem)
        if not value.isdigit() or not 1 <= int(value) <= len(inv['disks']):
            print('Invalid disk number. Nothing has been erased.', file=console)
            continue
        candidate = inv['disks'][int(value)-1]
        is_bios_raid = candidate.get('kind') == 'bios-raid-imsm'
        if is_bios_raid:
            if not raid or SETTINGS.get('bios_raid', 'yes' if SETTINGS.get('installer') in ('autoinstall', 'kickstart', 'preseed') else 'no') != 'yes':
                print('This installer or policy does not support BIOS RAID volume installation.', file=console)
                continue
            if SETTINGS['installer'] == 'autoinstall' and inv.get('firmware') != 'uefi':
                print('This disk cannot be selected: Ubuntu automatic installation on BIOS IMSM RAID requires UEFI firmware', file=console)
                continue
            can_use = (candidate.get('location') == 'internal' and
                       candidate['blocked'] in ('', 'Existing LVM/RAID: prepare storage separately', 'Active swap') and
                       len(candidate.get('member_serials') or []) >= 2)
            if not can_use:
                print('This disk cannot be selected: ' + (candidate['blocked'] or 'Unavailable BIOS RAID volume'), file=console)
                continue
            disk = candidate
            bios_raid = True
            rebuild = False
            break
        rebuild = (info.get('disk_policy') == 'single-or-console' and
                   candidate['blocked'] in ('Existing LVM/RAID: prepare storage separately', 'Active swap'))
        if (candidate['blocked'] and not rebuild) or candidate.get('location') != 'internal':
            print('This disk cannot be selected: ' + (candidate['blocked'] or 'Unverified internal connection'), file=console)
            continue
        disk = candidate
        bios_raid = False
        break
    if disk is None:
        raise RuntimeError('No usable disk selected after 3 attempts')
    print('\nSelected: /dev/%s  %.1f GiB  %s  SERIAL=%s' % (
        disk['name'], disk['size']/float(1024**3), disk['model'], disk['serial']), file=console)
    if bios_raid:
        print('ALL DATA ON THIS BIOS RAID VOLUME WILL BE ERASED. The Intel IMSM RAID container and member metadata will be preserved.', file=console)
        print('Member disks: ' + ', '.join(disk['member_serials']), file=console)
    else:
        print('ALL DATA ON THIS DISK WILL BE ERASED. Other disks will not be selected for installation.', file=console)
    print(partition_preview([disk], filesystem, inv.get('firmware', 'uefi')), file=console)
    if rebuild:
        print('Old partitions and LVM/RAID on this disk will be removed; its active swap will be released.\nIf the old storage also uses another disk, installation stops and lists that disk; select all members for a rebuild.', file=console)
    for attempt in range(1, 4):
        print('Type yes to erase and install, or no / q to cancel. Attempt %d/3:' % attempt, file=console)
        console.flush()
        confirmation = prompt(console, 'erase confirmation')
        if confirmation.lower() in ('no', 'q'):
            raise RuntimeError('Installation canceled at the console')
        if confirmation.lower() == 'yes':
            # The server still binds confirmation to the exact inventoried disk.
            if bios_raid:
                serials = [disk['serial']] + list(disk['member_serials'])
                return disk['serial'], 'ERASE BIOSRAID ' + ' '.join(serials), dict(mode='bios-raid-imsm', disk_serials=serials)
            if rebuild:
                return disk['serial'], 'ERASE REBUILD ' + disk['serial'], dict(mode='single-rebuild', disk_serials=[disk['serial']])
            return disk['serial'], 'ERASE ' + disk['serial'], None
        print('Please type yes, no or q. Empty Enter does not confirm. Nothing has been erased.', file=console)
    raise RuntimeError('Erase confirmation did not match after 3 attempts; stopped')

def prompt(console, phase):
    if not select.select([console], [], [], 600)[0]:
        raise RuntimeError('Console confirmation timed out during %s on tty%s' % (phase, CONSOLE_VT))
    value = console.readline(256)
    if not value or len(value) >= 255:
        raise RuntimeError('Invalid console input')
    return value.strip()

def selected_config(installer, source):
    if installer != 'autoinstall':
        return source
    import yaml
    document = yaml.safe_load(source)
    # The API returns cloud-init user-data. Subiquity 23.08 (22.04.3)
    # re-reads /autoinstall.yaml as a bare mapping after early-commands;
    # leaving the cloud-init wrapper silently selects installer defaults,
    # including an unbound disk. Unwrap BEFORE the guard rewrites and claims it.
    if not isinstance(document, dict) or set(document) != {'autoinstall'}:
        raise RuntimeError('Expected cloud-config autoinstall response')
    config = document['autoinstall']
    if not isinstance(config, dict) or config.get('version') != 1:
        raise RuntimeError('Unsupported autoinstall response')
    identity = config.get('identity')
    userdata = config.get('user-data')
    users = userdata.get('users') if isinstance(userdata, dict) else None
    has_identity = (isinstance(identity, dict) and
                    all(identity.get(k) for k in ('hostname', 'username', 'password')))
    has_admin = (isinstance(users, list) and len(users) == 1 and
                 isinstance(users[0], dict) and users[0].get('name') == 'admin' and
                 users[0].get('passwd') and users[0].get('lock_passwd') is False and
                 'sudo' in users[0].get('groups', []) and userdata.get('hostname'))
    if not isinstance(config.get('storage'), dict) or not (has_identity or has_admin):
        raise RuntimeError('Incomplete autoinstall response; refusing installer defaults')
    return yaml.safe_dump(config, default_flow_style=False)

def uptime_seconds():
    return int(read('/proc/uptime').split()[0].split('.')[0])

def current_ticket(work, inv, info, issued_at):
    if uptime_seconds() - issued_at < TICKET_REFRESH_AFTER:
        return info['ticket']
    refreshed = api(work, 'discover', inv)
    for field in ('disk_policy', 'preset_job', 'preset_disk', 'automatic_disk', 'filesystem', 'preset_filesystem', 'recommended_mode', 'recommended_disks'):
        if refreshed.get(field) != info.get(field):
            raise RuntimeError('PXE authorization changed while waiting at the console; boot the entry again')
    return refreshed['ticket']

def main():
    global failure_stage
    os.umask(0o077)
    work = tempfile.mkdtemp(prefix='ventoy-pxe-',dir='/tmp')
    write(work + '/ca.crt',SETTINGS['ca'])
    # Never fall back after sending a one-use authorization request.
    failure_stage = 'pxe-network'
    SETTINGS['url'] = preferred_controller(SETTINGS['url'], SETTINGS.get('url6'),
                                           work + '/ca.crt' if SETTINGS['ca'] else None)
    mac = boot_mac()
    failure_stage = 'pxe-storage-discovery'
    inv = wait_for_inventory(mac)
    issued_at = uptime_seconds()
    failure_stage = 'pxe-controller-discovery'
    info = api(work,'discover',inv)
    failure_stage = 'pxe-console-selection'
    policy = SETTINGS['disk_policy']
    if info.get('disk_policy') != policy:
        raise RuntimeError('PXE disk policy changed. Refresh the menu and boot again.')
    serial = info['preset_disk']
    confirmation = ''
    storage_plan = None
    console = None
    if policy not in ('single-internal', 'single-or-console', 'console'):
        raise RuntimeError('Unknown PXE disk policy')
    if not serial:
        serial = automatic_disk(inv, policy)
        if info.get('automatic_disk', '') != serial:
            raise RuntimeError('Controller and client selected different disks; stopped')
    if info['preset_disk']:
        # A ready management task has already authorized its filesystem. Never
        # silently change its layout through a shared menu entry.
        filesystem = info.get('preset_filesystem') or 'ext4'
        if filesystem not in ('ext4', 'xfs'):
            raise RuntimeError('Invalid authorized filesystem')
        print('Ventoy Center: authorized task filesystem = ' + filesystem)
    else:
        reserve_console()
        console = Console()
        announce_console()
        subprocess.check_call(['chvt', CONSOLE_VT])
        print('\nVentoy Center - ' + SETTINGS['iso'], file=console)
        print(CONSOLE_HINT, file=console)
        filesystem = choose_filesystem(console, info.get('filesystem', 'ext4'))
        print('Selected filesystem: ' + filesystem, file=console)
        console.flush()
    if serial and info.get('automatic_disk'):
        print('Ventoy Center: installing %s on the only internal disk, SERIAL=%s' % (SETTINGS['iso'], serial))
        print(partition_preview([d for d in inv['disks'] if d['serial'] == serial], filesystem, inv['firmware']), file=console or sys.stdout)
    elif not serial and policy in ('console', 'single-or-console'):
        # Keep installer UI and keyboard input separate. No dependency on the
        # caller having a controlling terminal (Subiquity runs as a service).
        serial, confirmation, storage_plan = choose(inv,info,console,filesystem)
    failure_stage = 'pxe-storage-recheck'
    if inventory(mac) != inv:
        raise RuntimeError('Hardware or mount state changed before installation')
    failure_stage = 'pxe-ticket-refresh'
    ticket = current_ticket(work, inv, info, issued_at)
    body = dict(ticket=ticket, disk_serial=serial, confirmation=confirmation, filesystem=filesystem)
    if storage_plan:
        body['storage_plan'] = storage_plan
    failure_stage = 'pxe-controller-install'
    result = api(work, 'install', body)
    failure_stage = 'pxe-configuration'
    installer = SETTINGS['installer']
    if result['installer'] != installer:
        raise RuntimeError('Installer type mismatch')
    if installer == 'autoinstall':
        failure = result['install_failure']
        compile(failure, 'installation-failure-handler', 'exec')
        # The original entry's error controller is already loaded. Save its
        # job-specific callback before running any selected-config guard.
        write('/run/ventoy-center-install-failed.py', failure)
    destination = '/autoinstall.yaml' if installer == 'autoinstall' else '/tmp/ventoy-center-selected.ks'
    if installer == 'ubiquity':
        destination = '/tmp/ventoy-center-selected.cfg'
    write(destination,selected_config(installer,result['config']))
    write(work + '/preinstall.sh',result['preinstall'])
    if inventory(mac) != inv:
        raise RuntimeError('Hardware or mount state changed while obtaining installation config')
    # Guard rechecks OS, MAC, serial, storage and firmware, then atomically claims
    # the job. The real installer cannot run before this returns successfully.
    failure_stage = 'storage-guard'
    with open('/tmp/ventoy-center-guard.log', 'w') as guardlog:
        subprocess.check_call(['/bin/bash',work + '/preinstall.sh'], stdout=guardlog, stderr=subprocess.STDOUT)
    if installer == 'ubiquity':
        subprocess.check_call(['debconf-set-selections', destination])
    if console:
        print('Checks passed. Automatic installation is starting.',file=console);console.flush()
        console.close()
        subprocess.call(['chvt','1'])
    # Do not leave a replayable per-machine response in the shared entry.
    for name in ('response.json', 'curl.conf'):
        if os.path.exists(work + '/' + name):
            os.unlink(work + '/' + name)

if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        message = 'Ventoy Center stopped: ' + str(exc)
        print(message,file=sys.stderr)
        try:
            with open(CONSOLE_PATH,'w') as tty:
                print('\n' + message + '\nInstallation stopped. No new installation will start. Correct the reported condition, then boot PXE again.',file=tty)
            subprocess.call(['chvt', CONSOLE_VT])
        except Exception:
            pass
        for support in ('/usr/local/lib/ventoy-preload', '/ventoy-manual-preload'):
            if os.path.isfile(support + '/support-diagnostic.sh'):
                subprocess.call(['/bin/sh', support + '/support-diagnostic.sh', 'failure', str(exc),
                                 failure_stage, str(getattr(exc, 'returncode', 1))])
                break
        sys.exit(1)
