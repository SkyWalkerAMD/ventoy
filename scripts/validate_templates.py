"""Parse generated TEST fixtures; never run an installer or partition command."""

import base64
import gzip
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import hashlib

from pykickstart.parser import KickstartParser
from pykickstart.version import makeVersion
from kickstart_profiles import KICKSTART_VERSIONS
from validate_ubuntu_kernel import check_kernel_binding
from validate_update_policy_guard import check_update_policy_guard
import yaml

from validate_ubuntu_storage import check_storage_binding
from validate_ubuntu_injection import check_injection
from validate_network_keyfiles import check_network_keyfiles
from validate_install_failure import check_install_failure
from validate_ubuntu_reboot import check_ubuntu_reboot


def shell_check(source):
    # Native Windows may provide Git Bash via an explicit executable path.
    bash = os.environ.get("VENTOY_BASH") or shutil.which("bash")
    if not bash:
        raise RuntimeError("bash is required for template syntax validation")
    subprocess.run([bash, "-n"], input=source, text=True, check=True)
    for encoded in re.findall(r"printf '%b' '([^']*)'", source):
        decoded = re.sub(r"\\0([0-7]{3})", lambda match: chr(int(match.group(1), 8)), encoded)
        if decoded.startswith(("#!/bin/", "set -eu")):
            shell_check(decoded)
    # Follow only literal base64 scripts rendered into the fixture.
    for encoded in re.findall(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d", source):
        decoded = decode_script(encoded)
        if decoded.startswith("#!/bin/"):
            shell_check(decoded)


def decode_script(encoded):
    data = base64.b64decode(encoded, validate=True)
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    return data.decode("utf-8")


EL7_PROFILES = ("centos-7.6", "centos-7.9", "rhel-7")


def check_bootstrap_unit(source, label, is_el7=False):
    match = re.search(
        r"cat > (?:/target)?/etc/systemd/system/ventoy-center-bootstrap\.service <<'VCUNIT'\n(.*?)\n[ \t]*VCUNIT",
        source,
        re.DOTALL,
    )
    assert match, f"{label}: missing ventoy-center-bootstrap.service heredoc"
    unit = match.group(1) + "\n"
    sections = {}
    current = None
    for lineno, line in enumerate(unit.splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        assert line == line.lstrip(), f"{label}: unexpected leading whitespace in unit line {lineno}: {line!r}"
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            assert current not in sections, f"{label}: duplicate unit section [{current}]"
            sections[current] = []
        else:
            assert current is not None and "=" in line, f"{label}: invalid unit line {lineno}: {line!r}"
            key, val = line.split("=", 1)
            sections[current].append((key, val))
    assert set(sections) == {"Unit", "Service", "Install"}, f"{label}: unexpected unit sections {sorted(sections)}"
    svc_keys = [k for k, _ in sections["Service"]]
    assert len(svc_keys) == len(set(svc_keys)), f"{label}: duplicate keys in [Service]: {svc_keys}"
    svc = dict(sections["Service"])
    unit_sec = dict(sections["Unit"])
    inst = dict(sections["Install"])
    assert svc.get("Type") != "oneshot", f"{label}: ventoy-center-bootstrap.service must not use Type=oneshot with RestartForceExitStatus"
    assert svc.get("Type") == "simple", f"{label}: unexpected Type={svc.get('Type')!r}"
    assert svc.get("Restart") == "no", f"{label}: unexpected Restart={svc.get('Restart')!r}"
    assert svc.get("RestartForceExitStatus") == "75", f"{label}: unexpected RestartForceExitStatus"
    assert svc.get("RestartSec") == "5min", f"{label}: unexpected RestartSec"
    assert svc.get("UMask") == "0077", f"{label}: unexpected UMask"
    assert "network-online.target" in unit_sec.get("After", ""), f"{label}: missing network-online.target in After="
    assert inst.get("WantedBy") == "multi-user.target", f"{label}: unexpected WantedBy"
    if is_el7:
        assert "RuntimeMaxSec" not in svc, f"{label}: EL7 systemd 219 does not support RuntimeMaxSec"
        assert svc.get("ExecStart") == "/usr/bin/timeout --kill-after=30s 30m /usr/local/sbin/ventoy-center-bootstrap", f"{label}: EL7 ExecStart missing timeout cap"
    else:
        assert svc.get("RuntimeMaxSec") == "30min", f"{label}: missing RuntimeMaxSec=30min"
        assert svc.get("ExecStart") == "/usr/local/sbin/ventoy-center-bootstrap", f"{label}: unexpected ExecStart"
    verifier = shutil.which("systemd-analyze")
    if not verifier:
        if os.environ.get("VENTOY_REQUIRE_SYSTEMD_ANALYZE") == "1":
            raise AssertionError(f"{label}: systemd-analyze is required")
        return
    with tempfile.TemporaryDirectory() as tmp:
        unit_path = Path(tmp) / "ventoy-center-bootstrap.service"
        unit_path.write_text(unit, encoding="utf-8")
        proc = subprocess.run([verifier, "verify", str(unit_path)], capture_output=True, text=True)
        allowed_missing = re.compile(
            r"ventoy-center-bootstrap\.service: Command /usr/local/sbin/ventoy-center-bootstrap is not executable:"
        )
        # Ignore unrelated host unit warnings and only the absent fixture ExecStart binary.
        relevant = [
            line for line in (proc.stdout + proc.stderr).splitlines()
            if "ventoy-center-bootstrap.service" in line
        ]
        bad = [line for line in relevant if not allowed_missing.search(line)]
        assert not bad, f"{label}: systemd-analyze verify failed: {bad}"
        if proc.returncode != 0 and not relevant:
            raise AssertionError(f"{label}: systemd-analyze verify exited {proc.returncode} without expected fixture diagnostic: {proc.stdout + proc.stderr}")


root = Path(sys.argv[1])
check_update_policy_guard((root / "ubuntu-24.04" / "uefi" / "linux-update-policy.sh").read_text(encoding="utf-8"))
check_ubuntu_reboot((root / "ubuntu-24.04" / "uefi" / "ubuntu-reboot.sh").read_text(encoding="utf-8"))
count = 0
kickstart_versions = KICKSTART_VERSIONS
for profile, version in kickstart_versions.items():
    for firmware in ("bios", "uefi"):
        path = root / profile / firmware / "kickstart.cfg"
        handler = makeVersion(version)
        parser = KickstartParser(handler, followIncludes=False)
        parser.readKickstart(str(path))
        if profile in ("rocky-9", "almalinux-9", "rhel-9"):
            check_network_keyfiles(path.read_text(encoding="utf-8"))
        if profile in ("centos-7.6", "centos-7.9", "rhel-7", "centos-8.5", "rocky-8", "rocky-9"):
            # These initrds turn only the first network directive into
            # dracut ip=/bootdev=. iVentoy loads the NIC before udev renames it,
            # so an early ethN binding leaves dracut waiting on a vanished NIC.
            networks = handler.network.network
            assert len(networks) == 2
            assert networks[0].hostname and not networks[0].device
            assert networks[1].device == "02:00:00:00:01:01"
            assert networks[1].bootProto == "dhcp"
            if version == "RHEL7":
                # Anaconda must persist DHCP for the installed OS while keeping
                # the live iSCSI connection and its existing address in use.
                assert networks[1].activate is False
                assert networks[1].onboot is True
            else:
                assert networks[1].activate
            assert networks[1].bindto == "mac"
        # The include is generated by %pre at runtime, never read from this host.
        ks_text = path.read_text(encoding="utf-8")
        assert "/etc/tmpfiles.d/20-systemd-osc-context.conf" in ks_text
        assert "/etc/profile.d/80-systemd-osc-context.sh" in ks_text
        check_bootstrap_unit(ks_text, f"{profile}/{firmware}", is_el7=(profile in EL7_PROFILES))
        for script in handler.scripts:
            shell_check(script.script)
        count += 1

for release in ("20.04", "22.04", "24.04", "24.10", "25.04", "26.04"):
    for firmware in ("bios", "uefi"):
        path = root / ("ubuntu-" + release) / firmware / "user-data"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))["autoinstall"]
        assert config["version"] == 1
        assert config["storage"]["layout"]["match"] == {"path": "/dev/ventoy-center-unverified"}
        assert config["storage"]["grub"] == {"reorder_uefi": False, "remove_duplicate_entries": False}
        check_storage_binding(config)
        check_kernel_binding(config)
        check_install_failure(path.parent / "ubuntu-install-failed.py")
        reboot_source = (path.parent / "ubuntu-reboot.sh").read_text(encoding="utf-8")
        late = "\n".join(config["late-commands"])
        assert base64.b64encode(reboot_source.encode()).decode() in late
        assert "/etc/tmpfiles.d/20-systemd-osc-context.conf" in late
        assert "/etc/profile.d/80-systemd-osc-context.sh" in late
        check_bootstrap_unit(late, f"ubuntu-{release}/{firmware}")
        assert late.index("systemctl enable ventoy-center-bootstrap.service") < late.index("/bin/sh /run/ventoy-center-ubuntu-reboot.sh")
        if "/usr/local/sbin/ventoy-restore-apt" in late:
            if "copy-to-target.sh --automatic /target" in late:
                assert late.index("copy-to-target.sh --automatic /target") < late.index("/usr/local/sbin/ventoy-restore-apt")
            assert late.index("/usr/local/sbin/ventoy-restore-apt") < late.index("/bin/sh /run/ventoy-center-ubuntu-reboot.sh")
            restore_b64 = re.search(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d > /target/usr/local/sbin/ventoy-restore-apt", late)
            assert restore_b64, f"Missing restore-apt script in ubuntu-{release}/{firmware}"
            restore_src = decode_script(restore_b64.group(1))
            shell_check(restore_src)
            if release in ("24.10", "25.04"):
                assert "python3 - 'archived'" in restore_src
            else:
                assert "python3 - 'active'" in restore_src
        assert config["shutdown"] == "reboot"
        if True:
            with tarfile.open(path.parent / "ubuntu-iventoy.tar.gz", "r:gz") as archive:
                members = archive.getmembers()
                assert len(members) == 4
                for member in members:
                    assert member.isfile() and member.mode == 0o755
                    source = archive.extractfile(member).read().decode("utf-8")
                    shell_check(source)
                    if member.name.endswith(("hook.sh", "ubuntu-live.sh")):
                        assert hashlib.sha512(path.read_bytes()).hexdigest() in source
                check_injection(archive, path.read_bytes(), release)
        for phase in ("early-commands", "late-commands", "error-commands"):
            for script in config[phase]:
                shell_check(script)
        count += 1

for release in ("10", "11", "12", "13"):
    for firmware in ("bios", "uefi"):
        path = root / ("debian-" + release) / firmware / "preseed.cfg"
        text = path.read_text(encoding="utf-8").replace("\\\n", " ")
        commands = 0
        for line in text.splitlines():
            if line.startswith(("d-i partman/early_command string", "d-i preseed/late_command string")):
                cmd_text = line.split(" string ", 1)[1]
                shell_check(cmd_text)
                if line.startswith("d-i preseed/late_command string"):
                    decoded_parts = [
                        re.sub(r"\\0([0-7]{3})", lambda match: chr(int(match.group(1), 8)), m)
                        for m in re.findall(r"printf '%b' '([^']*)'", cmd_text)
                    ]
                    decoded_parts.extend(
                        decode_script(m) for m in re.findall(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d", cmd_text)
                    )
                    decoded_late = "\n".join(decoded_parts)
                    assert "/etc/tmpfiles.d/20-systemd-osc-context.conf" in decoded_late
                    assert "/etc/profile.d/80-systemd-osc-context.sh" in decoded_late
                    check_bootstrap_unit(decoded_late, f"debian-{release}/{firmware}")
                commands += 1
        assert commands == 2
        count += 1

print(f"Parsed {count} Linux templates; shell syntax checked. No OS installation performed.")

# The opt-in policy must be valid for native installers, not just Go templates.
policy_hash = "$6$policy$" + "b" * 86
policy_count = 0
for directory in sorted((root / "password-policy").iterdir()):
    if (directory / "kickstart.cfg").exists():
        profile = directory.name
        version = kickstart_versions[profile]
        handler = makeVersion(version)
        KickstartParser(handler, followIncludes=False).readKickstart(str(directory / "kickstart.cfg"))
        assert handler.rootpw.password == policy_hash and handler.rootpw.isCrypted and not handler.rootpw.lock
        assert handler.user.userList[0].password == policy_hash
        assert handler.user.userList[0].name == "admin"
        for script in handler.scripts:
            shell_check(script.script)
        check_bootstrap_unit((directory / "kickstart.cfg").read_text(encoding="utf-8"), f"password-policy/{profile}", is_el7=(profile in EL7_PROFILES))
    elif (directory / "user-data").exists():
        config = yaml.safe_load((directory / "user-data").read_text(encoding="utf-8"))["autoinstall"]
        assert "identity" not in config
        userdata = config["user-data"]
        user = userdata["users"][0]
        assert len(userdata["users"]) == 1 and user["name"] == "admin"
        assert user["passwd"] == policy_hash and user["lock_passwd"] is False
        assert user["shell"] == "/bin/bash" and "sudo" in user["groups"]
        assert user["sudo"] == "ALL=(ALL) ALL"
        assert userdata["hostname"] == "LAB-PASSWORD"
        assert userdata["package_update"] is False and userdata["package_upgrade"] is False
        assert userdata["disable_root"] is False and userdata["ssh_pwauth"] is True
        assert config["ssh"]["allow-pw"] is True
        assert "usermod --password '" + policy_hash + "' root" in config["late-commands"][0]
        for script in config["late-commands"]:
            shell_check(script)
        check_bootstrap_unit("\n".join(config["late-commands"]), f"password-policy/{directory.name}")
    else:
        text = (directory / "preseed.cfg").read_text(encoding="utf-8").replace("\\\n", " ")
        if directory.name == "ubuntu-22.04-desktop":
            command = next(line.split(" string ", 1)[1] for line in text.splitlines()
                           if line.startswith("ubiquity ubiquity/success_command string "))
            assert len(command.encode()) < 128 * 1024, "Ubiquity exec argument is too large"
            decoded = decode_script(re.search(r"printf '%s' '([A-Za-z0-9+/=]+)'", command).group(1))
            assert "usermod --password '" + policy_hash + "' root" in decoded
            shell_check(decoded)
            nested_late = decode_script(re.search(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d > /target/root/ventoy-center-late\.sh", decoded).group(1))
            check_bootstrap_unit(nested_late, f"password-policy/{directory.name}")
            if "/target/root/ventoy-restore-apt.sh" in decoded:
                assert decoded.index("apt-get install -y --no-install-recommends") < decoded.index("/target/root/ventoy-restore-apt.sh")
                assert decoded.index("/target/root/ventoy-restore-apt.sh") < decoded.index("/bin/sh /run/ventoy-center-ubuntu-reboot.sh")
        else:
            assert "passwd/root-password-crypted password " + policy_hash in text
        assert "passwd/user-password-crypted password " + policy_hash in text
        assert "passwd/username string vcinstall" in text
        for line in text.splitlines():
            if line.startswith("d-i preseed/late_command string"):
                cmd_text = line.split(" string ", 1)[1]
                shell_check(cmd_text)
                decoded_parts = [
                    re.sub(r"\\0([0-7]{3})", lambda match: chr(int(match.group(1), 8)), m)
                    for m in re.findall(r"printf '%b' '([^']*)'", cmd_text)
                ]
                decoded_parts.extend(
                    decode_script(m) for m in re.findall(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d", cmd_text)
                )
                check_bootstrap_unit("\n".join(decoded_parts), f"password-policy/{directory.name}")
    policy_count += 1
assert policy_count == 28
print(f"Validated shared administrator/root policy for {policy_count} Linux profiles.")
