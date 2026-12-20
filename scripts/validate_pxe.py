"""Validate menu wrappers and exercise the client with mocked hardware/network.

Only generated test fixtures are read. No installer, network or disk operation
is executed by these tests.
"""
import ast
import base64
import copy
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

from pykickstart.parser import KickstartParser
from pykickstart.version import makeVersion
import yaml
from validate_pxe_debian import check_debian_client, debian_client_source


root = Path(sys.argv[1]) / "pxe"
bash = os.environ.get("VENTOY_BASH") or shutil.which("bash")
if not bash:
    raise RuntimeError("bash required")


def shell(source):
    subprocess.run([bash, "-n"], input=source, text=True, check=True)


for profile, version in [("rhel-7", "RHEL7"), ("rhel-8", "RHEL8"), ("rhel-9", "RHEL9"), ("almalinux-8", "RHEL8"), ("almalinux-9", "RHEL9"), ("centos-7.9", "RHEL7"), ("centos-8.5", "RHEL8"), ("centos-stream-9", "RHEL9"), ("centos-stream-10", "RHEL10"), ("rocky-8", "RHEL8"), ("rocky-9", "RHEL9"), ("rocky-10", "RHEL10")] + [(p, None) for p in ("ubuntu-20.04", "ubuntu-22.04", "ubuntu-24.04", "ubuntu-24.10", "ubuntu-25.04", "ubuntu-26.04", "ubuntu-26.04-desktop")]:
    folder = root / profile
    if version:
        for name in ("kickstart.cfg", "selected.cfg"):
            handler = makeVersion(version)
            parser = KickstartParser(handler, followIncludes=False)
            parser.readKickstart(str(folder / name))
            if version == "RHEL7" and name == "selected.cfg":
                networks = handler.network.network
                assert len(networks) == 2 and not networks[0].device
                assert networks[1].activate is False and networks[1].onboot is True
                assert networks[1].bootProto == "dhcp" and networks[1].bindto == "mac"
            for script in handler.scripts:
                shell(script.script)
    else:
        wrapper = yaml.safe_load((folder / "user-data").read_text(encoding="utf-8"))["autoinstall"]
        selected = yaml.safe_load((folder / "selected.cfg").read_text(encoding="utf-8"))["autoinstall"]
        assert selected["identity"]["username"] == "deployadmin"
        assert "early-commands" not in selected
        assert not selected.get("interactive-sections") and selected["shutdown"] == "reboot"
        for command in wrapper["early-commands"] + wrapper["error-commands"] + selected["late-commands"] + selected["error-commands"]:
            shell(command)
    shell((folder / "preinstall.sh").read_text(encoding="utf-8"))

    source = (folder / "client.py").read_text(encoding="utf-8")
    ast.parse(source)
    # The shared entry is self-contained; the embedded client must compile too.
    wrapper_text = (folder / ("kickstart.cfg" if version else "user-data")).read_text(encoding="utf-8")
    encoded = re.search(r"b64decode\(.+?([A-Za-z0-9+/=]{300,})", wrapper_text).group(1)
    ast.parse(base64.b64decode(encoded).decode())

for profile in ("debian-10", "debian-11", "debian-12", "debian-13"):
    folder = root / profile
    for name in ("preseed.cfg", "selected.cfg"):
        text = (folder / name).read_text(encoding="utf-8").replace("\\\n", " ")
        for line in text.splitlines():
            if line.startswith(("d-i partman/early_command string", "d-i preseed/late_command string")):
                shell(line.split(" string ", 1)[1])
    decoded = debian_client_source((folder / "preseed.cfg").read_text(encoding="utf-8"))
    shell(decoded)
    assert 'passwd/root-password-crypted password *' in (folder / "preseed.cfg").read_text(encoding="utf-8")
    assert 'python' not in decoded.lower().replace('python runtime', '')
    shell((folder / "preinstall.sh").read_text(encoding="utf-8"))
    check_debian_client((folder / "preseed.cfg").read_text(encoding="utf-8"))

desktop = root / 'ubuntu-22.04-desktop'
wrapper = (desktop / 'preseed.cfg').read_text(encoding='utf-8')
assert 'ubiquity/early_command string /bin/false' in wrapper
assert '/dev/ventoy-center-not-authorized' in wrapper
ast.parse((desktop / 'client.py').read_text(encoding='utf-8'))
shell((desktop / 'preinstall.sh').read_text(encoding='utf-8'))
selected = (desktop / 'selected.cfg').read_text(encoding='utf-8')
assert 'ubiquity/reboot boolean false' in selected and '/dev/ventoy-center-unverified' in selected

spec = importlib.util.spec_from_file_location("pxe_client", root / "ubuntu-22.04" / "client.py")
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)
mac = "02:00:00:00:01:01"

# Ubuntu Desktop 26.04's live media has Python but no curl. Discovery and
# authorization must work before target packages can be installed. Exercise
# success and HTTP rejection through TLS verification, without any subprocess.
import json
import urllib.error
import urllib.request
for installer in ('autoinstall', 'ubiquity'):
    with patch.dict(client.SETTINGS, installer=installer, ca='test-ca'), \
            patch.object(client, 'output', side_effect=AssertionError('curl must not be required')), \
            patch('ssl.create_default_context') as trust:
        class Response(io.BytesIO):
            pass
        with patch('urllib.request.urlopen', return_value=Response(b'{"ok":true}')) as request:
            assert client.api('/qa', 'discover', {'mac': mac}) == {'ok': True}
            trust.assert_called_with(cafile='/qa/ca.crt')
            sent = request.call_args.args[0]
            assert sent.full_url.endswith('/discover')
            assert json.loads(sent.data)['mac'] == mac
            assert sent.get_header('Authorization') == 'Bearer ' + client.SETTINGS['token']
            assert request.call_args.kwargs['timeout'] == 45
        error = urllib.error.HTTPError('https://qa/discover', 409, 'Conflict', {},
                                       io.BytesIO(b'{"error":"task already active"}'))
        with patch('urllib.request.urlopen', side_effect=error):
            try:
                client.api('/qa', 'discover', {})
            except RuntimeError as exc:
                assert str(exc) == 'task already active'
            else:
                raise AssertionError('Rejected discovery must stop installation')
assert "VC_UBI_CLAIM" in (root / 'ubuntu-26.04-desktop/preinstall.sh').read_text()

# Rocky 8's Python 3.6 installer uses an ASCII locale. Exercise actual response
# decoding and configuration writes with non-ASCII profile labels in that mode.
with tempfile.TemporaryDirectory(prefix="vc-pxe-encoding-") as encoding_work:
    probe = r'''
import importlib.util,json,pathlib,sys
spec=importlib.util.spec_from_file_location('client',sys.argv[1])
c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
work=pathlib.Path(sys.argv[2]);content='# Rocky '+chr(0xff08)+chr(0x4e2d)+chr(0xff09)+'\n'
def response(args):
    (work/'response.json').write_bytes(json.dumps({'config':content},ensure_ascii=False).encode('utf-8'))
    return '200'
c.output=response
result=c.api(str(work),'install',{})
c.write(str(work/'selected.cfg'),result['config'])
assert (work/'selected.cfg').read_bytes()==content.encode('utf-8')
assert c.read(str(work/'selected.cfg'))==content.strip()
'''
    subprocess.run([sys.executable, "-c", probe, str(root / "rocky-8/client.py"), encoding_work],
                   env=dict(os.environ, LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0"), check=True)

# Subiquity 23.08 re-reads the file with yaml.safe_load and looks up each
# controller's key directly. A cloud-init wrapper here silently chooses the
# default mirror, LVM layout and kernel instead of the confirmed job settings.
selected_source = (root / "ubuntu-22.04" / "selected.cfg").read_text(encoding="utf-8")
direct = yaml.safe_load(client.selected_config("autoinstall", selected_source))
expected_autoinstall = yaml.safe_load(selected_source)["autoinstall"]
assert direct == expected_autoinstall and direct["version"] == 1 and "autoinstall" not in direct
assert direct["storage"]["layout"]["match"]["path"] == "/dev/ventoy-center-unverified"
assert direct["apt"]["primary"][0]["uri"] == "https://archive.ubuntu.com/ubuntu"
assert direct["identity"]["username"] == "deployadmin" and direct["late-commands"]
for invalid in ("{}", "[]", "autoinstall: null", "autoinstall: {version: 2}",
                "autoinstall: {version: 1}", "autoinstall: {version: 1}\nusers: []"):
    try:
        client.selected_config("autoinstall", invalid)
    except RuntimeError:
        pass
    else:
        raise AssertionError("invalid configuration could select installer defaults")
assert client.selected_config("kickstart", "# kickstart\n") == "# kickstart\n"

# admin is supplied through cloud-init because Subiquity reserves this name.
admin_source = (root.parent / "password-policy" / "ubuntu-22.04" / "user-data").read_text(encoding="utf-8")
admin_config = yaml.safe_load(client.selected_config("autoinstall", admin_source))
assert "identity" not in admin_config
assert admin_config["user-data"]["users"][0]["name"] == "admin"
for users in ([], ["default"], [{}], [{"name": "admin"}]):
    broken = yaml.safe_load(admin_source)
    broken["autoinstall"]["user-data"]["users"] = users
    try:
        client.selected_config("autoinstall", yaml.safe_dump(broken))
    except RuntimeError:
        pass
    else:
        raise AssertionError("unusable administrator accepted")


def fake_output(args):
    if args[:2] == ["lsblk", "-bdnP"]:
        return 'NAME="sda" TYPE="disk" SIZE="137438953472" SERIAL="DISK-ONE" MODEL="Test Disk" TRAN="sata" RO="0" RM="0"'
    if "MOUNTPOINT" in args or "storage-probe" in args or args[0] == 'udevadm':
        return ""
    raise AssertionError(args)


with patch.object(client, "output", side_effect=fake_output), patch.object(client, "read", return_value=mac), patch.object(client.glob, "glob", side_effect=lambda path: ["/mock/address"] if path.endswith('/address') else []), patch.object(client.subprocess, "check_call"), patch.object(client.os.path, "isdir", return_value=True):
    inv = client.inventory(mac)
    assert inv["disks"][0]["blocked"] == ""
    assert inv["disks"][0]["serial"] == "DISK-ONE"
    assert inv["version"] == 2 and inv["disks"][0]["location"] == "internal"
    for blocked_case in ("MOUNTPOINT", "storage-probe"):
        def blocked(args):
            if blocked_case in args:
                return "/target" if blocked_case == "MOUNTPOINT" else "LVM2_member"
            return fake_output(args)
        with patch.object(client, "output", side_effect=blocked):
            assert client.inventory(mac)["disks"][0]["blocked"]
    for signature in ('isw_raid_member', 'ddf_raid_member', 'zfs_member', 'bcache', 'btrfs', 'mpath_member'):
        with patch.object(client, 'output', side_effect=lambda args: signature if 'storage-probe' in args else fake_output(args)):
            assert client.inventory(mac)['disks'][0]['blocked'] == 'Unsupported storage metadata: ' + signature
    for probe, expected_block_reason in [('btrfs_single', ''), (None, 'Cannot verify storage signatures')]:
        def probe_output(args):
            if 'storage-probe' in args:
                if probe is None:
                    raise subprocess.CalledProcessError(8, 'blkid')
                return probe
            return fake_output(args)
        with patch.object(client, 'output', side_effect=probe_output):
            assert client.inventory(mac)['disks'][0]['blocked'] == expected_block_reason
    for properties in ('ID_BUS=scsi\nID_PATH=pci-0000:01:00.0-fc-0x123-lun-0', 'DM_MULTIPATH_DEVICE_PATH=1'):
        with patch.object(client, 'output', side_effect=lambda args: properties if args[0] == 'udevadm' else fake_output(args)):
            assert client.inventory(mac)['disks'][0]['location'] == 'unknown'

    def missing_lsblk_serial(args):
        if args[0] == 'udevadm':
            return 'ID_SERIAL_SHORT=DISK-ONE'
        return fake_output(args).replace('SERIAL="DISK-ONE"', 'SERIAL=""')

    with patch.object(client, 'output', side_effect=missing_lsblk_serial), patch.object(client.os.path, 'isfile', return_value=False):
        assert client.inventory(mac)['disks'][0]['serial'] == 'DISK-ONE'

    # lsblk marks swap as [SWAP]; a real mount must still take precedence.
    for mounts, reason in [('[SWAP]', 'Active swap'),
                           ('/target\n[SWAP]', 'Mounted disk'),
                           ('[SWAP]\n/target', 'Mounted disk')]:
        def with_swap(args):
            return mounts if 'MOUNTPOINT' in args else fake_output(args)
        with patch.object(client, 'output', side_effect=with_swap):
            assert client.inventory(mac)['disks'][0]['blocked'] == reason
    # Unsupported onboard RAID metadata must take precedence over Active swap so
    # an unassembled isw_raid_member disk with swap is never misclassified as bare.
    def isw_with_swap(args):
        if 'MOUNTPOINT' in args:
            return '[SWAP]'
        if 'storage-probe' in args:
            return 'isw_raid_member'
        return fake_output(args)
    with patch.object(client, 'output', side_effect=isw_with_swap):
        assert client.inventory(mac)['disks'][0]['blocked'] == 'Unsupported storage metadata: isw_raid_member'

    # Real RHEL 9 installer inventory contains zram0 TYPE=disk. Ignore only
    # verified RAM-backed nodes; an NBD or an unrecognized disk still blocks
    # implicit single-disk installation.
    for name, path, ignored in (
            ("zram0", "/sys/devices/virtual/block/zram0", True),
            ("ram0", "/sys/devices/virtual/block/ram0", True),
            ("nbd0", "/sys/devices/virtual/block/nbd0", False),
            ("zram0", "/sys/devices/platform/unrecognized/block/zram0", False)):
        def ram_inventory(args):
            value = fake_output(args)
            if args[:2] == ["lsblk", "-bdnP"]:
                value += '\nNAME="%s" TYPE="disk" SIZE="3044016128" SERIAL="" MODEL="" TRAN="" RO="0" RM="0"' % name
            return value
        def device_path(value):
            return path if value.endswith("/" + name) else "/sys/devices/pci0000:00/host0/block/sda"
        with patch.object(client, "output", side_effect=ram_inventory), patch.object(client.os.path, "realpath", side_effect=device_path):
            actual = client.inventory(mac)
            assert len(actual["disks"]) == (1 if ignored else 2)
            if ignored:
                assert client.single_internal_disk(actual) == "DISK-ONE"
            else:
                try: client.single_internal_disk(actual)
                except RuntimeError: pass
                else: raise AssertionError("unknown virtual disk was silently ignored")

# A hardware RAID volume with empty TRAN is internal when attached through PCI.
# USB, BMC virtual media and remote block devices are never automatic targets.
for transport, removable, path, location in [
        ("", "0", "/sys/devices/pci0000:00/0000:00:01.0/host0/target0:0:0/block/sda", "internal"),
        ("nvme", "0", "/sys/devices/pci0000:00/0000:00:01.0/nvme/nvme0/nvme0n1", "internal"),
        ("usb", "0", "/sys/devices/pci0000:00/usb1/1-1/block/sda", "external"),
        ("", "0", "/sys/devices/pci0000:00/usb1/1-1/block/sda", "external"),
        ("sata", "1", "/sys/devices/pci0000:00/block/sda", "external"),
        ("", "0", "/sys/devices/virtual/block/nbd0", "unknown"),
        ("nvme", "0", "/sys/devices/virtual/nvme-fabrics/ctl/nvme0n1", "unknown"),
        ("", "0", "/sys/devices/pci0000:00/host0/session1/block/sda", "unknown"),
        ("", "0", "/sys/devices/pci0000:00/host2/rport-2:0-0/target2:0:0/block/sda", "unknown"),
        ("fc", "0", "/sys/devices/pci0000:00/host0/block/sda", "unknown"),
        ("", "0", "/sys/devices/platform/unrecognized/block/sda", "unknown")]:
    with patch.object(client.os.path, "realpath", return_value=path):
        with patch.object(client.os.path, 'exists', return_value=False):
            assert client.disk_location(dict(NAME="sda", TRAN=transport, RM=removable)) == location
with patch.object(client.os.path, 'realpath', return_value='/sys/devices/pci0000:00/host2/target2:0:1/block/sda'), \
        patch.object(client.os.path, 'exists', side_effect=lambda path: path == '/sys/class/fc_host/host2'):
    assert client.disk_location(dict(NAME='sda', TRAN='', RM='0')) == 'unknown'

assert client.single_internal_disk(inv) == "DISK-ONE"
initial = dict(inv, disks=[])
v4, v6 = 'https://192.0.2.2:26080/pxe/entry', 'https://[2001:db8::2]:26080/pxe/entry'
with patch.object(client, 'controller_healthy', side_effect=[False, True]) as probe:
    assert client.preferred_controller(v4, v6, '/qa/ca.crt') == v6
    assert [call.args for call in probe.call_args_list] == [(v4, '/qa/ca.crt'), (v6, '/qa/ca.crt')]
with patch.dict(client.SETTINGS, installer='kickstart'), patch.object(client, 'output', return_value='{"status":"ok"}') as command:
    assert client.controller_healthy(v6, '/qa/ca.crt')
    assert '--cacert' in command.call_args.args[0]
    assert command.call_args.args[0][-1] == 'https://[2001:db8::2]:26080/healthz'
with patch.dict(client.SETTINGS, url=v6), patch.object(client, 'output', return_value='2001:db8::2 dev eno1') as route, patch.object(client, 'read', side_effect=['', mac]):
    assert client.boot_mac() == mac
    route.assert_called_once_with(['ip', '-6', '-o', 'route', 'get', '2001:db8::2'])
with patch.object(client, 'inventory', side_effect=[initial, initial, inv]), patch.object(client.time, 'sleep') as delay:
    assert client.wait_for_inventory(mac) == inv
    assert delay.call_count == 2
with patch.object(client, 'inventory', return_value=initial), patch.object(client.time, 'sleep') as delay:
    try:
        client.wait_for_inventory(mac)
    except RuntimeError as error:
        assert 'controller driver' in str(error)
    else:
        raise AssertionError('missing disk was accepted')
    assert delay.call_count == 3
external = dict(name="sdb",serial="USB",model="USB disk",size=1000,blocked="USB",location="external")
assert client.single_internal_disk(dict(inv, disks=inv["disks"]+[external])) == "DISK-ONE"
for disks in ([], [external],
              [dict(inv["disks"][0],blocked="Mounted disk")],
              [dict(inv["disks"][0],serial="")],
              [dict(inv["disks"][0],location="unknown")],
              inv["disks"]+[dict(external,serial="DISK-ONE")],
              inv["disks"]+[dict(external,location="internal",blocked="LVM")],
              inv["disks"]+[dict(external,location="unknown")]):
    try:
        client.single_internal_disk(dict(inv,disks=disks))
    except RuntimeError:
        pass
    else:
        raise AssertionError("unsafe single-disk selection accepted")

console = io.StringIO()
with patch.object(client, "prompt", side_effect=["1", "yes"]):
    assert client.choose(inv, {}, console) == ("DISK-ONE", "ERASE DISK-ONE", None)
for values in (["1", "", "yes"], ["1", "y", "YES"]):
    retry_console = io.StringIO()
    with patch.object(client, "prompt", side_effect=values):
        assert client.choose(inv, {}, retry_console) == ("DISK-ONE", "ERASE DISK-ONE", None)
    assert "Nothing has been erased" in retry_console.getvalue()
for values in (["q"], ["99", "", "-1"], ["1", "q"], ["1", "no"], ["1", "NO"], ["1", "", "", ""], ["1", "y", "true", "1"]):
    with patch.object(client, "prompt", side_effect=values):
        try:
            client.choose(inv, {}, io.StringIO())
        except RuntimeError:
            pass
        else:
            raise AssertionError("invalid confirmation accepted")

# Refresh only aged tickets and stop if the selection assumptions changed.
original_auth = dict(ticket="first", disk_policy="console", preset_job="", preset_disk="", automatic_disk="", filesystem="xfs", preset_filesystem="")
renewed_auth = dict(original_auth, ticket="renewed")
with patch.object(client, "uptime_seconds", return_value=100), patch.object(client, "api") as renew:
    assert client.current_ticket("/mock", inv, original_auth, 0) == "first"
    renew.assert_not_called()
with patch.object(client, "uptime_seconds", return_value=1200):
    with patch.object(client, "api", return_value=renewed_auth) as renew:
        assert client.current_ticket("/mock", inv, original_auth, 0) == "renewed"
        renew.assert_called_once_with("/mock", "discover", inv)
    for change in (dict(preset_disk="NEW-DISK"), dict(preset_job="replacement")):
        with patch.object(client, "api", return_value=dict(renewed_auth, **change)):
            try:
                client.current_ticket("/mock", inv, original_auth, 0)
            except RuntimeError as exc:
                assert "authorization changed" in str(exc)
            else:
                raise AssertionError("changed authorization accepted")

# A timeout must identify the unanswered prompt.
with patch.object(client.select, "select", return_value=([], [], [])):
    for phase in ("filesystem selection", "target disk selection", "RAID member selection", "erase confirmation"):
        try:
            client.prompt(io.StringIO(), phase)
        except RuntimeError as exc:
            assert str(exc) == "Console confirmation timed out during %s on tty9" % phase
        else:
            raise AssertionError("console timeout accepted")

with patch.object(client.os, "open", return_value=87) as tty, patch.object(client.os, "write") as write, patch.object(client.os, "close") as close:
    client.announce_console()
    assert tty.call_args.args[0] == "/dev/tty1"
    assert b"Ctrl+Alt+F9" in write.call_args.args[1]
    close.assert_called_once_with(87)

# Real tty input must remain readable when two lines arrive together, as with
# KVM paste or a duplicated Enter. A buffered reader can consume the second
# line while select() waits on an empty fd for ten minutes.
if os.name == "posix":
    import pty
    master, slave = pty.openpty()
    real_select = client.select.select
    try:
        with patch.object(client, "CONSOLE_PATH", os.ttyname(slave)):
            terminal = client.Console()
        try:
            os.write(master, b"1\n\nyes\n")
            with patch.object(client.select, "select", side_effect=lambda r,w,e,t: real_select(r,w,e,1)):
                assert client.prompt(terminal, "test input") == "1"
                assert client.prompt(terminal, "test input") == ""
                assert client.prompt(terminal, "test input") == "yes"
        finally:
            terminal.close()
    finally:
        os.close(master)
        os.close(slave)

# Filesystem input is explicit and cannot inject a storage recipe.
for answer, wanted in [('', 'ext4'), ('1','ext4'), ('ext4','ext4'), ('2','xfs'), ('XFS','xfs')]:
    with patch.object(client, 'prompt', return_value=answer):
        assert client.choose_filesystem(io.StringIO()) == wanted
for answers in (['q'], ['ntfs', 'ext4;reboot', 'bogus']):
    with patch.object(client, 'prompt', side_effect=answers):
        try: client.choose_filesystem(io.StringIO())
        except RuntimeError: pass
        else: raise AssertionError('Invalid filesystem accepted')

# A failed confirmation must never issue or claim an install job.
with patch.dict(client.SETTINGS, disk_policy="console"), patch.object(client, "boot_mac", return_value=mac), patch.object(client, "inventory", return_value=inv), patch.object(client.tempfile, "mkdtemp", return_value="/mock"), patch.object(client, "write"), patch.object(client, "api", return_value=dict(ticket="ticket", preset_disk="", disk_policy="console")) as request, patch.object(client, "announce_console"), patch.object(client, "reserve_console"), patch.object(client, "Console", return_value=io.StringIO()), patch.object(client, "prompt", side_effect=["", "1", "", "", ""]), patch.object(client.subprocess, "check_call") as execute, patch.object(client.os, "umask"):
    try:
        client.main()
    except RuntimeError as exc:
        assert "3 attempts" in str(exc)
    else:
        raise AssertionError("failed confirmation allowed installation")
    assert request.call_count == 1 and request.call_args[0][1] == "discover"
    execute.assert_called_once_with(["chvt", client.CONSOLE_VT])

# Preset tasks retain their authorized filesystem without opening an input TTY.
# Shared entries ask for a filesystem even when one internal disk is selected.
# Changes before issuing or claiming the job must stop the installation.
for scenario in ("automatic", "xfs", "preset", "changed-before-issue", "changed-before-guard", "policy-mismatch", "target-mismatch", "multi-disk"):
    calls, writes = [], {}
    def fake_api(work, endpoint, body):
        calls.append(endpoint)
        if endpoint == "discover":
            return dict(ticket="ticket", preset_disk="DISK-ONE" if scenario == "preset" else "",
                        disk_policy="console" if scenario == "policy-mismatch" else "single-internal",
                        automatic_disk="WRONG-DISK" if scenario == "target-mismatch" else "DISK-ONE")
        assert body["disk_serial"] == "DISK-ONE" and body["confirmation"] == ""
        assert body['filesystem'] == ('xfs' if scenario == 'xfs' else 'ext4')
        return dict(installer="autoinstall", config=selected_source, preinstall="test-guard", install_failure="pass\n")
    different = copy.deepcopy(inv)
    different["disks"].append(dict(external,location="internal",blocked="LVM"))
    inventories = [inv, inv, inv]
    if scenario == "changed-before-issue": inventories[1] = different
    if scenario == "changed-before-guard": inventories[2] = different
    if scenario in ("multi-disk", "preset"): inventories = [different] * 3
    with patch.dict(client.SETTINGS, disk_policy="single-internal"), patch.object(client, "boot_mac", return_value=mac), patch.object(client, "inventory", side_effect=inventories), patch.object(client.tempfile, "mkdtemp", return_value="/mock"), patch.object(client, "write", side_effect=lambda p, s: writes.update({p:s})), patch.object(client, "api", side_effect=fake_api), patch.object(client.subprocess, "check_call") as execute, patch.object(client.os, "unlink"), patch.object(client.os, "umask"), patch.object(client, "Console") as console, patch.object(client, "prompt", return_value="2" if scenario == "xfs" else "") as prompt, patch.object(client.subprocess, "call"), patch.object(client, "announce_console"), patch.object(client, "reserve_console") as reserve:
        if scenario not in ("automatic", "xfs", "preset"):
            try:
                client.main()
            except RuntimeError:
                pass
            else:
                raise AssertionError("unsafe unattended installation accepted")
            assert calls == (["discover", "install"] if scenario == "changed-before-guard" else ["discover"])
            assert not any(c.args[0] == ['/bin/bash','/mock/preinstall.sh'] for c in execute.call_args_list)
        else:
            client.main()
            assert calls == ["discover", "install"]
            assert execute.call_args_list[-1].args[0] == ["/bin/bash", "/mock/preinstall.sh"]
            assert yaml.safe_load(writes["/autoinstall.yaml"]) == expected_autoinstall
            assert writes["/run/ventoy-center-install-failed.py"] == "pass\n"
        if scenario in ('preset','policy-mismatch','target-mismatch','multi-disk'):
            console.assert_not_called(); prompt.assert_not_called(); reserve.assert_not_called()
        else:
            console.assert_called_once(); prompt.assert_called_once(); reserve.assert_called_once()

# The new policy requires no registration or pre-created job. Multiple disks
# use the real chooser; single disks only ask for the filesystem. Confirming the
# second disk must propagate that exact serial to the server and final guard.
for scenario in ("single", "second", "blocked-first", "bad-choice", "cancel", "blank", "changed", "mismatch"):
    first = dict(inv['disks'][0])
    second = dict(first, name='sdb', serial='SECOND', size=200000000000)
    if scenario == 'blocked-first': first['blocked'] = 'Existing LVM'
    local_inv = dict(inv, disks=[first] if scenario == 'single' else [first, second])
    assert client.automatic_disk(local_inv, 'single-or-console') == ('DISK-ONE' if scenario == 'single' else '')
    calls, writes = [], {}
    def local_api(work, endpoint, body):
        calls.append(endpoint)
        if endpoint == 'discover':
            return dict(ticket='ticket', preset_disk='', disk_policy='single-or-console',
                        automatic_disk='DISK-ONE' if scenario in ('single', 'mismatch') else '')
        assert body['disk_serial'] == ('DISK-ONE' if scenario == 'single' else 'SECOND')
        assert body['confirmation'] == ('' if scenario == 'single' else 'ERASE SECOND')
        assert body['filesystem'] == 'ext4'
        return dict(installer='autoinstall', config=selected_source, preinstall='test-guard', install_failure='pass\n')
    answers = ['2', 'yes']
    if scenario == 'bad-choice': answers = ['', '99', '2', 'yes']
    if scenario == 'blocked-first': answers = ['1', '2', 'yes']
    if scenario == 'cancel': answers = ['2', 'no']
    if scenario == 'blank': answers = ['2', '', '', '']
    answers = [''] + ([] if scenario == 'single' else answers)
    inventories = [local_inv] * 3
    if scenario == 'changed': inventories[1] = dict(local_inv, disks=[second])
    success = scenario in ('single', 'second', 'blocked-first', 'bad-choice')
    with patch.dict(client.SETTINGS, disk_policy='single-or-console'), patch.object(client, 'boot_mac', return_value=mac), patch.object(client, 'inventory', side_effect=inventories), patch.object(client.tempfile, 'mkdtemp', return_value='/mock'), patch.object(client, 'write', side_effect=lambda p,s: writes.update({p:s})), patch.object(client, 'api', side_effect=local_api), patch.object(client.subprocess, 'check_call') as execute, patch.object(client.subprocess, 'call'), patch.object(client.os, 'unlink'), patch.object(client.os, 'umask'), patch.object(client, 'Console', return_value=io.StringIO()) as console, patch.object(client, 'prompt', side_effect=answers) as prompt, patch.object(client, 'announce_console'), patch.object(client, 'reserve_console'):
        if success:
            client.main()
            assert calls == ['discover', 'install']
            assert execute.call_args_list[-1].args[0] == ['/bin/bash','/mock/preinstall.sh']
        else:
            try: client.main()
            except RuntimeError: pass
            else: raise AssertionError('unsafe local selection accepted: ' + scenario)
            assert calls == ['discover'], (scenario, calls)
        if scenario == 'single':
            console.assert_called_once(); prompt.assert_called_once()
# Reinstalling old LVM requires a local yes even with only one internal disk.
# USB disks remain outside the plan; changed inventory/cancellation issues no job.
for reason in ('Existing LVM/RAID: prepare storage separately', 'Active swap'):
    for scenario in ('rebuild', 'cancel', 'changed', 'mismatch'):
        old_inv=dict(inv,disks=[dict(inv['disks'][0],blocked=reason),external])
        assert client.automatic_disk(old_inv,'single-or-console') == ''
        calls=[]
        def rebuild_api(work, endpoint, body):
            calls.append(endpoint)
            if endpoint=='discover':
                return dict(ticket='ticket',preset_disk='',disk_policy='single-or-console',automatic_disk='DISK-ONE' if scenario=='mismatch' else '')
            assert body['storage_plan']=={'mode':'single-rebuild','disk_serials':['DISK-ONE']}
            assert body['disk_serial']=='DISK-ONE' and body['confirmation']=='ERASE REBUILD DISK-ONE'
            return dict(installer='autoinstall',config=selected_source,preinstall='checked-rebuild-guard',install_failure='pass\n')
        inventories=[old_inv]*3
        if scenario=='changed':inventories[1]=inv
        with patch.dict(client.SETTINGS,disk_policy='single-or-console'), patch.object(client,'boot_mac',return_value=mac), patch.object(client,'inventory',side_effect=inventories), patch.object(client.tempfile,'mkdtemp',return_value='/mock'), patch.object(client,'write'), patch.object(client,'api',side_effect=rebuild_api), patch.object(client.subprocess,'check_call') as execute, patch.object(client.subprocess,'call'), patch.object(client.os,'unlink'), patch.object(client.os,'umask'), patch.object(client,'Console',return_value=io.StringIO()), patch.object(client,'prompt',side_effect=['','1','no' if scenario=='cancel' else 'yes']), patch.object(client,'announce_console'), patch.object(client,'reserve_console'):
            if scenario=='rebuild':
                client.main()
                assert calls==['discover','install']
                assert execute.call_args_list[-1].args[0]==['/bin/bash','/mock/preinstall.sh']
            else:
                try:client.main()
                except RuntimeError:pass
                else:raise AssertionError('Unsafe rebuild request: '+scenario)
                assert calls==['discover']

raid_inv = dict(inv, disks=[dict(inv['disks'][0], size=128*1024**3),
                           dict(inv['disks'][0], name='sdb', serial='SECOND', size=128*1024**3, blocked='Active swap'),
                           dict(inv['disks'][0], name='sdc', serial='KEEP', size=128*1024**3)])
with patch.object(client, 'prompt', side_effect=['r','1 2','yes']):
    serial, confirmation, plan = client.choose(raid_inv, {'disk_policy':'single-or-console'}, io.StringIO())
    assert serial == 'DISK-ONE' and confirmation == 'ERASE RAID1 DISK-ONE SECOND'
    assert plan == {'mode':'raid1-lvm','disk_serials':['DISK-ONE','SECOND']}
for answers in (['1 1']*3, ['1 2','no'], ['1 2','','',''], ['1 2 3']*3):
    with patch.object(client, 'prompt', side_effect=answers):
        try: client.choose_raid(raid_inv, io.StringIO())
        except RuntimeError: pass
        else: raise AssertionError('unsafe RAID selection accepted')
for field, value in [('blocked','Mounted disk'), ('location','external'), ('size',1), ('serial','DISK-ONE')]:
    bad=copy.deepcopy(raid_inv);bad['disks'][1][field]=value
    with patch.object(client,'prompt',side_effect=['1 2']*3):
        try: client.choose_raid(bad,io.StringIO())
        except RuntimeError: pass
        else: raise AssertionError('unsafe RAID member accepted: '+field)

# Intel IMSM BIOS RAID logical volume discovery, selection, UEFI enforcement,
# refusal to auto-erase, refusal in r software-RAID mode, and full main() flow.
imsm_uuid = '1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809'
imsm_vol = dict(
    name='md126', serial='imsm:' + imsm_uuid,
    model='Intel IMSM RAID1 (md126; members: MEMBER-A,MEMBER-B)',
    size=456092811264, blocked='', location='internal',
    kind='bios-raid-imsm', member_serials=['MEMBER-A', 'MEMBER-B'],
)
imsm_inv = dict(version=2, mac=mac, firmware='uefi', disks=[
    imsm_vol,
    dict(name='sda', serial='MEMBER-A', model='SSD', size=480103981056, blocked='Unsupported storage metadata: isw_raid_member', location='internal'),
    dict(name='sdb', serial='MEMBER-B', model='SSD', size=480103981056, blocked='Unsupported storage metadata: isw_raid_member', location='internal'),
    external,
])
assert client.automatic_disk(imsm_inv, 'single-or-console') == ''
assert client.automatic_disk(dict(imsm_inv, disks=[imsm_vol]), 'single-or-console') == ''
try:
    client.single_internal_disk(dict(imsm_inv, disks=[imsm_vol]))
except RuntimeError:
    pass
else:
    raise AssertionError('BIOS RAID volume auto-selected under single-internal')

with patch.dict(client.SETTINGS, installer='autoinstall', bios_raid='yes', auto_raid='yes'), patch.object(client, 'prompt', side_effect=['yes']):
    out = io.StringIO()
    serial, conf, plan = client.choose(imsm_inv, {'disk_policy': 'single-or-console', 'recommended_mode': 'bios-raid-imsm', 'recommended_disks': 'imsm:' + imsm_uuid + ' MEMBER-A MEMBER-B'}, out, 'ext4')
    assert serial == 'imsm:' + imsm_uuid
    assert conf == 'ERASE BIOSRAID imsm:' + imsm_uuid + ' MEMBER-A MEMBER-B'
    assert plan == {'mode': 'bios-raid-imsm', 'disk_serials': ['imsm:' + imsm_uuid, 'MEMBER-A', 'MEMBER-B']}
    assert 'Onboard Intel IMSM BIOS RAID detected' in out.getvalue() and 'IMSM metadata preserved' in out.getvalue()

# Operator can press m at the auto-proposed BIOS RAID prompt to enter the manual disk menu.
with patch.dict(client.SETTINGS, installer='autoinstall', bios_raid='yes'), patch.object(client, 'prompt', side_effect=['m', '1', 'yes']):
    out = io.StringIO()
    serial, conf, plan = client.choose(imsm_inv, {'disk_policy': 'single-or-console'}, out, 'ext4')
    assert plan == {'mode': 'bios-raid-imsm', 'disk_serials': ['imsm:' + imsm_uuid, 'MEMBER-A', 'MEMBER-B']}
    assert 'Switching to manual disk selection menu' in out.getvalue()

# Ubuntu autoinstall must reject Legacy BIOS for BIOS IMSM RAID; Kickstart allows BIOS (auto-proposed).
with patch.dict(client.SETTINGS, installer='autoinstall', bios_raid='yes'), patch.object(client, 'prompt', side_effect=['1', '1', '1']):
    try:
        client.choose(dict(imsm_inv, firmware='bios'), {'disk_policy': 'single-or-console'}, io.StringIO(), 'ext4')
    except RuntimeError:
        pass
    else:
        raise AssertionError('Ubuntu autoinstall accepted Legacy BIOS IMSM RAID')
with patch.dict(client.SETTINGS, installer='kickstart', bios_raid='yes'), patch.object(client, 'prompt', side_effect=['yes']):
    serial, conf, plan = client.choose(dict(imsm_inv, firmware='bios'), {'disk_policy': 'single-or-console'}, io.StringIO(), 'xfs')
    assert plan['mode'] == 'bios-raid-imsm'

# BIOS RAID volume cannot be selected in two-disk software RAID1 (r) mode, and raw isw_raid_member stays blocked.
with patch.object(client, 'prompt', side_effect=['1 2'] * 3):
    try:
        client.choose_raid(imsm_inv, io.StringIO())
    except RuntimeError:
        pass
    else:
        raise AssertionError('BIOS RAID volume accepted in software RAID1 mode')
with patch.dict(client.SETTINGS, installer='autoinstall', bios_raid='yes'), patch.object(client, 'prompt', side_effect=['m', '2', '3', '4']):
    try:
        client.choose(imsm_inv, {'disk_policy': 'single-or-console'}, io.StringIO())
    except RuntimeError:
        pass
    else:
        raise AssertionError('isw_raid_member physical disk accepted for direct install')

# Auto-detection of software RAID1 + LVM when no onboard BIOS RAID exists:
# 2 matching internal disks (<= 10% capacity spread) auto-propose RAID1 + LVM with yes/m/no/q.
pair_inv = dict(version=2, mac=mac, firmware='uefi', disks=[
    dict(name='sda', serial='PAIR-A', model='SSD-480', size=480000000000, blocked='', location='internal'),
    dict(name='sdb', serial='PAIR-B', model='SSD-500', size=500000000000, blocked='', location='internal'),
    external,
])
with patch.dict(client.SETTINGS, installer='autoinstall'), patch.object(client, 'prompt', side_effect=['yes']):
    out = io.StringIO()
    serial, conf, plan = client.choose(pair_inv, {'disk_policy': 'single-or-console', 'recommended_mode': 'raid1-lvm', 'recommended_disks': 'PAIR-A PAIR-B'}, out, 'ext4')
    assert serial == 'PAIR-A' and conf == 'ERASE RAID1 PAIR-A PAIR-B'
    assert plan == {'mode': 'raid1-lvm', 'disk_serials': ['PAIR-A', 'PAIR-B']}
    assert 'Software RAID1 mirror + LVM' in out.getvalue()

# Pressing m at the auto-proposed software RAID1 prompt drops cleanly into the manual disk menu.
with patch.dict(client.SETTINGS, installer='autoinstall'), patch.object(client, 'prompt', side_effect=['m', '2', 'yes']):
    serial, conf, plan = client.choose(pair_inv, {'disk_policy': 'single-or-console'}, io.StringIO(), 'ext4')
    assert serial == 'PAIR-B' and conf == 'ERASE PAIR-B' and plan is None

# Canceling or leaving empty Enter at the auto-proposed prompt erases nothing.
for bad_answers in (['no'], ['q'], ['', '', '']):
    with patch.dict(client.SETTINGS, installer='autoinstall'), patch.object(client, 'prompt', side_effect=bad_answers):
        try:
            client.choose(pair_inv, {'disk_policy': 'single-or-console'}, io.StringIO(), 'ext4')
        except RuntimeError:
            pass
        else:
            raise AssertionError('Auto RAID1 accepted cancel/empty: ' + repr(bad_answers))

# Server/client disagreement on recommended_mode must fail safe to manual menu (never auto-propose).
with patch.dict(client.SETTINGS, installer='autoinstall'), patch.object(client, 'prompt', side_effect=['2', 'yes']):
    serial, conf, plan = client.choose(pair_inv, {'disk_policy': 'single-or-console', 'recommended_mode': '', 'recommended_disks': ''}, io.StringIO(), 'ext4')
    assert serial == 'PAIR-B' and conf == 'ERASE PAIR-B' and plan is None
# Reverse disagreement (server proposes while client rejects >10% spread) keeps client's rejection status.
mismatch_pair = copy.deepcopy(pair_inv)
mismatch_pair['disks'][1]['size'] = 960000000000
with patch.dict(client.SETTINGS, installer='autoinstall'), patch.object(client, 'prompt', side_effect=['2', 'yes']):
    out = io.StringIO()
    serial, conf, plan = client.choose(mismatch_pair, {'disk_policy': 'single-or-console', 'recommended_mode': 'raid1-lvm', 'recommended_disks': 'PAIR-A PAIR-B', 'raid_status': 'eligible'}, out, 'ext4')
    assert serial == 'PAIR-B' and plan is None and '>10%' in out.getvalue() and 'eligible' not in out.getvalue()
# Desktop profiles (auto_raid='no', e.g. ubuntu-26.04-desktop) must never auto-propose RAID.
with patch.dict(client.SETTINGS, installer='autoinstall', auto_raid='no'):
    assert client.detect_auto_raid(pair_inv, {'disk_policy': 'single-or-console'})[0] == ''
    assert client.detect_auto_raid(imsm_inv, {'disk_policy': 'single-or-console'})[0] == ''

# Reverse disagreement with empty server raid_status must show disagreement (never client's positive message).
with patch.dict(client.SETTINGS, installer='autoinstall'), patch.object(client, 'prompt', side_effect=['2', 'yes']):
    out = io.StringIO()
    serial, conf, plan = client.choose(pair_inv, {'disk_policy': 'single-or-console', 'recommended_mode': '', 'recommended_disks': '', 'raid_status': ''}, out, 'ext4')
    assert serial == 'PAIR-B' and plan is None and 'differed' in out.getvalue() and 'eligible' not in out.getvalue()

# "2 smallest OS SSDs + N larger data disks" (>1.5x separation) auto-proposes OS pair in original order and lists untouched data disks.
os_data_inv = dict(version=2, mac=mac, firmware='uefi', disks=[
    dict(name='sda', serial='DATA-1', model='HDD-4T', size=4000000000000, blocked='', location='internal'),
    dict(name='nvme0n1', serial='OS-A', model='SSD-480', size=480000000000, blocked='', location='internal'),
    dict(name='sdb', serial='DATA-2', model='HDD-4T', size=4000000000000, blocked='', location='internal'),
    dict(name='nvme1n1', serial='OS-B', model='SSD-500', size=500000000000, blocked='', location='internal'),
    external,
])
with patch.dict(client.SETTINGS, installer='autoinstall'), patch.object(client, 'prompt', side_effect=['yes']):
    out = io.StringIO()
    serial, conf, plan = client.choose(os_data_inv, {'disk_policy': 'single-or-console', 'recommended_mode': 'raid1-lvm', 'recommended_disks': 'OS-A OS-B'}, out, 'ext4')
    assert serial == 'OS-A' and conf == 'ERASE RAID1 OS-A OS-B'
    assert plan == {'mode': 'raid1-lvm', 'disk_serials': ['OS-A', 'OS-B']}
    assert 'Data disk(s) left untouched:' in out.getvalue() and 'DATA-1' in out.getvalue() and 'DATA-2' in out.getvalue()
# Ambiguous 2x480G + 1x512G must NOT auto-propose.
ambig_3 = copy.deepcopy(pair_inv)
ambig_3['disks'].append(dict(name='sdc', serial='PAIR-C', model='SSD', size=512000000000, blocked='', location='internal'))
assert client.detect_auto_raid(ambig_3, {'disk_policy': 'single-or-console'})[0] == ''

# >10% capacity spread, 3 internal disks, unknown-location 3rd disk, and unassembled isw_raid_member
# must NOT auto-propose software RAID1.
assert client.detect_auto_raid(mismatch_pair, {'disk_policy': 'single-or-console'})[0] == ''
three_disks = copy.deepcopy(pair_inv)
three_disks['disks'].append(dict(name='nvme0n1', serial='PAIR-C', model='SSD', size=480000000000, blocked='', location='internal'))
assert client.detect_auto_raid(three_disks, {'disk_policy': 'single-or-console'})[0] == ''
unknown_third = copy.deepcopy(pair_inv)
unknown_third['disks'].append(dict(name='sdd', serial='ISCSI-1', model='SAN', size=480000000000, blocked='', location='unknown'))
assert client.detect_auto_raid(unknown_third, {'disk_policy': 'single-or-console'})[0] == ''
broken_isw = copy.deepcopy(pair_inv)
broken_isw['disks'][0]['blocked'] = 'Unsupported storage metadata: isw_raid_member'
broken_isw['disks'][1]['blocked'] = 'Unsupported storage metadata: isw_raid_member'
m_mode, _, m_status = client.detect_auto_raid(broken_isw, {'disk_policy': 'single-or-console'})
assert m_mode == '' and 'Onboard RAID metadata' in m_status
# Extra internal disk alongside BIOS RAID must NOT auto-propose.
imsm_extra = copy.deepcopy(imsm_inv)
imsm_extra['disks'].append(dict(name='nvme0n1', serial='EXTRA-NVME', model='SSD', size=480000000000, blocked='', location='internal'))
assert client.detect_auto_raid(imsm_extra, {'disk_policy': 'single-or-console'})[0] == ''

# End-to-end client.main() with auto-proposed software RAID1 + LVM (only filesystem Enter + single yes).
auto_calls = []
def auto_raid_api(work, endpoint, body):
    auto_calls.append(endpoint)
    if endpoint == 'discover':
        return dict(ticket='ticket', preset_disk='', disk_policy='single-or-console', automatic_disk='',
                    recommended_mode='raid1-lvm', recommended_disks='PAIR-A PAIR-B')
    assert body['disk_serial'] == 'PAIR-A' and body['confirmation'] == 'ERASE RAID1 PAIR-A PAIR-B'
    assert body['storage_plan'] == {'mode': 'raid1-lvm', 'disk_serials': ['PAIR-A', 'PAIR-B']}
    return dict(installer='autoinstall', config=selected_source, preinstall='raid1-guard', install_failure='pass\n')
with patch.dict(client.SETTINGS, disk_policy='single-or-console', installer='autoinstall'), patch.object(client, 'boot_mac', return_value=mac), patch.object(client, 'inventory', side_effect=[pair_inv]*3), patch.object(client.tempfile, 'mkdtemp', return_value='/mock'), patch.object(client, 'write'), patch.object(client, 'api', side_effect=auto_raid_api), patch.object(client.subprocess, 'check_call') as execute, patch.object(client.subprocess, 'call'), patch.object(client.os, 'unlink'), patch.object(client.os, 'umask'), patch.object(client, 'Console', return_value=io.StringIO()), patch.object(client, 'prompt', side_effect=['', 'yes']), patch.object(client, 'announce_console'), patch.object(client, 'reserve_console'):
    client.main()
    assert auto_calls == ['discover', 'install']
    assert execute.call_args_list[-1].args[0] == ['/bin/bash', '/mock/preinstall.sh']

# Exercise real discover_bios_raid() against synthetic sysfs and mocked mdadm.
with tempfile.TemporaryDirectory() as tmp:
    t = Path(tmp)
    md127 = t / 'sys/block/md127'
    md126 = t / 'sys/block/md126'
    (md127 / 'md').mkdir(parents=True)
    (md127 / 'slaves').mkdir()
    (md127 / 'size').write_text('0\n')
    (md127 / 'md/metadata_version').write_text('external:imsm\n')
    (md126 / 'md').mkdir(parents=True)
    (md126 / 'slaves').mkdir()
    (md126 / 'size').write_text('890806272\n')
    (md126 / 'ro').write_text('0\n')
    (md126 / 'md/metadata_version').write_text('external:/md127/0\n')
    (md126 / 'md/level').write_text('raid1\n')
    (md126 / 'md/degraded').write_text('0\n')
    (md126 / 'md/array_state').write_text('clean\n')
    for s in ('sda', 'sdb'):
        d = t / 'sys/devices/pci0000:00' / s
        d.mkdir(parents=True)
        (md126 / 'slaves' / s).symlink_to(d)
        (md127 / 'slaves' / s).symlink_to(d)
    phys = [
        dict(name='sda', serial='MEMBER-B', model='SSD', size=480103981056, blocked='Unsupported storage metadata: isw_raid_member', location='internal'),
        dict(name='sdb', serial='MEMBER-A', model='SSD', size=480103981056, blocked='Unsupported storage metadata: isw_raid_member', location='internal'),
    ]
    def imsm_output(args):
        if args[0] == 'mdadm':
            if args[-1].endswith('/md126'):
                return 'MD_UUID=%s\nMD_CONTAINER=/dev/md/imsm0\n' % imsm_uuid.upper()
            return 'MD_METADATA=imsm\nMD_UUID=aaaa1111:bbbb2222:cccc3333:dddd4444\n'
        return ''
    def imsm_glob(pattern):
        if pattern == '/sys/block/md*':
            return [str(p) for p in sorted((t / 'sys/block').glob('md*'))]
        if pattern.startswith('/sys/block/') and pattern.endswith('/slaves/*'):
            base = t / pattern[1:-2]
            return [str(p) for p in sorted(base.iterdir())] if base.is_dir() else []
        if pattern.endswith('/slaves/*'):
            base = Path(pattern[:-2])
            return [str(p) for p in sorted(base.iterdir())] if base.is_dir() else []
        return []
    orig_isfile = os.path.isfile
    orig_realpath = os.path.realpath
    def imsm_isfile(p):
        p = str(p)
        if p.startswith('/sys/block/'):
            p = str(t) + p
        return orig_isfile(p)
    def imsm_read(p):
        p = str(p)
        if p.startswith('/sys/block/'):
            p = str(t) + p
        return Path(p).read_text().strip()
    def imsm_realpath(p):
        if p == '/dev/md/imsm0':
            return '/dev/md127'
        return orig_realpath(p)
    with patch.dict(client.SETTINGS, installer='autoinstall', bios_raid='yes'), patch.object(client, 'output', side_effect=imsm_output), patch.object(client.glob, 'glob', side_effect=imsm_glob), patch.object(client.os.path, 'isfile', side_effect=imsm_isfile), patch.object(client, 'read', side_effect=imsm_read), patch.object(client.os.path, 'realpath', side_effect=imsm_realpath):
        vols = client.discover_bios_raid(phys, 'uefi')
        assert len(vols) == 1 and vols[0]['name'] == 'md126' and vols[0]['serial'] == 'imsm:' + imsm_uuid
        assert vols[0]['member_serials'] == ['MEMBER-A', 'MEMBER-B'] and vols[0]['blocked'] == ''
        bios_vols = client.discover_bios_raid(phys, 'bios')
        assert 'UEFI firmware' in bios_vols[0]['blocked']
        # Ubuntu 20.04 (bios_raid='no') must block BIOS IMSM RAID.
        with patch.dict(client.SETTINGS, bios_raid='no'):
            u20_vols = client.discover_bios_raid(phys, 'uefi')
            assert 'does not support automatic BIOS IMSM RAID' in u20_vols[0]['blocked']
        # Linux md.c omits md/degraded for raid0; raid0 without degraded must be healthy, raid1 without degraded must be blocked.
        (md126 / 'md/degraded').unlink()
        (md126 / 'md/level').write_text('raid0\n')
        r0_vols = client.discover_bios_raid(phys, 'uefi')
        assert r0_vols[0]['blocked'] == '', r0_vols
        (md126 / 'md/level').write_text('raid1\n')
        r1_nodeg = client.discover_bios_raid(phys, 'uefi')
        assert 'degraded' in r1_nodeg[0]['blocked'], r1_nodeg
        (md126 / 'md/degraded').write_text('1\n')
        deg_vols = client.discover_bios_raid(phys, 'uefi')
        assert 'degraded' in deg_vols[0]['blocked']
        (md126 / 'md/degraded').write_text('0\n')
        # Multi-volume container and extra container spare must both be blocked.
        md125 = t / 'sys/block/md125'
        (md125 / 'md').mkdir(parents=True)
        (md125 / 'size').write_text('890806272\n')
        (md125 / 'md/metadata_version').write_text('external:/md127/1\n')
        mv_vols = client.discover_bios_raid(phys, 'uefi')
        assert 'Multi-volume' in mv_vols[0]['blocked'], mv_vols
        (md125 / 'md/metadata_version').unlink()
        (md125 / 'size').unlink()
        (md125 / 'md').rmdir()
        md125.rmdir()
        sdc_d = t / 'sys/devices/pci0000:00/sdc'
        sdc_d.mkdir(parents=True)
        (md127 / 'slaves/sdc').symlink_to(sdc_d)
        sp_vols = client.discover_bios_raid(phys, 'uefi')
        assert 'Multi-volume' in sp_vols[0]['blocked'], sp_vols

print('PXE wrappers, automatic single disk, local disk/RAID/BIOS-RAID selection, exact confirmation, cancellation and changed hardware verified')
