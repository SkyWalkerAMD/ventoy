#!/usr/bin/env python3
"""Unit tests for tools/linux-uefi-low-memory/build.py."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / 'tools' / 'linux-uefi-low-memory' / 'build.py'
SPEC = importlib.util.spec_from_file_location('linux_uefi_low_memory', TOOL)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


EL_CFG = (
    'set default="1"\n'
    'set timeout=60\n'
    "search --no-floppy --set=root -l 'AlmaLinux-8-10-x86_64-dvd'\n"
    "menuentry 'Install AlmaLinux 8.10' --class fedora --class os {\n"
    '\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=AlmaLinux-8-10-x86_64-dvd quiet\n'
    '\tinitrdefi /images/pxeboot/initrd.img\n'
    '}\n'
    "menuentry 'Test this media & install AlmaLinux 8.10' --class fedora {\n"
    '\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=AlmaLinux-8-10-x86_64-dvd rd.live.check quiet\n'
    '\tinitrdefi /images/pxeboot/initrd.img\n'
    '}\n'
    "menuentry 'Install AlmaLinux 8.10 in FIPS mode' --class fedora {\n"
    '\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=AlmaLinux-8-10-x86_64-dvd quiet fips=1\n'
    '\tinitrdefi /images/pxeboot/initrd.img\n'
    '}\n'
    "menuentry 'AST/BMC display compatibility (install only)' --id ventoy-bmc-install {\n"
    '\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=AlmaLinux-8-10-x86_64-dvd quiet nomodeset ventoy.bmc=install\n'
    '\tinitrdefi /images/pxeboot/initrd.img\n'
    '}\n'
)

DEBIAN_CFG = (
    "menuentry --hotkey=g 'Graphical install' {\n"
    '    set background_color=black\n'
    '    linux    /install.amd/vmlinuz vga=788 --- quiet \n'
    '    initrd   /install.amd/gtk/initrd.gz\n'
    '}\n'
    "menuentry --hotkey=i 'Install' {\n"
    '    set background_color=black\n'
    '    linux    /install.amd/vmlinuz vga=788 --- quiet \n'
    '    initrd   /install.amd/initrd.gz\n'
    '}\n'
    "submenu --hotkey=a 'Advanced options ...' {\n"
    "    menuentry '... Rescue mode' {\n"
    '        linux /install.amd/vmlinuz vga=788 rescue/enable=true --- quiet\n'
    '        initrd /install.amd/initrd.gz\n'
    '    }\n'
    '}\n'
)

UBUNTU_22_CFG = (
    'set timeout=30\n'
    'menuentry "Try or Install Ubuntu Server" {\n'
    '\tset gfxpayload=keep\n'
    '\tlinux\t/casper/vmlinuz  ---\n'
    '\tinitrd\t/casper/initrd\n'
    '}\n'
    'menuentry "Ubuntu Server with the HWE kernel" {\n'
    '\tset gfxpayload=keep\n'
    '\tlinux\t/casper/hwe-vmlinuz  ---\n'
    '\tinitrd\t/casper/hwe-initrd\n'
    '}\n'
)

UBUNTU_DESKTOP_CFG = (
    'set timeout=30\n'
    'menuentry "Try or Install Ubuntu" {\n'
    '\tset gfxpayload=keep\n'
    '\tlinux\t/casper/vmlinuz file=/cdrom/preseed/ubuntu.seed maybe-ubiquity quiet splash --- \n'
    '\tinitrd\t/casper/initrd\n'
    '}\n'
    'menuentry "Ubuntu (safe graphics)" {\n'
    '\tset gfxpayload=keep\n'
    '\tlinux\t/casper/vmlinuz nomodeset file=/cdrom/preseed/ubuntu.seed maybe-ubiquity quiet splash --- \n'
    '\tinitrd\t/casper/initrd\n'
    '}\n'
    'menuentry "OEM install (for manufacturers)" {\n'
    '\tset gfxpayload=keep\n'
    '\tlinux\t/casper/vmlinuz file=/cdrom/preseed/ubuntu.seed only-ubiquity oem-config/enable=true quiet splash --- \n'
    '\tinitrd\t/casper/initrd\n'
    '}\n'
)


class UniversalUEFILowMemoryTests(unittest.TestCase):
    def _check_grub(self, content):
        checker = shutil.which('grub2-script-check') or shutil.which('grub-script-check')
        if not checker:
            if os.environ.get('VENTOY_REQUIRE_GRUB_CHECK') == '1':
                self.fail('grub script checker required')
            return
        with tempfile.NamedTemporaryFile('wb', delete=False) as tf:
            tf.write(content)
            path = Path(tf.name)
        try:
            proc = subprocess.run([checker, str(path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        finally:
            path.unlink(missing_ok=True)

    def test_el_preserves_bytes_and_tab_prefixed_linuxefi(self):
        before = EL_CFG.encode('utf-8')
        after, title = MOD.patch_config(before)
        self.assertTrue(after.startswith(before))
        self.assertIn('AlmaLinux 8.10', title)
        self.assertIn(b'\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=AlmaLinux-8-10-x86_64-dvd quiet\n', after)
        self.assertIn(b'\tinitrdefi /images/pxeboot/initrd.img\n', after)
        self.assertIn(b'if [ "$grub_platform" = "efi" ]; then\n', after)
        self.assertIn(b'if rmmod tpm; then\n', after)
        self.assertIn(b'sleep --interruptible 10\n    # Explicit exit', after)
        self.assertIn(b'exit 1\n', after)
        self._check_grub(after)

    def test_debian_prefers_text_installer_compact_title(self):
        before = DEBIAN_CFG.encode('utf-8')
        after, title = MOD.patch_config(before)
        self.assertTrue(after.startswith(before))
        self.assertEqual(title, 'Install (low-memory; skips GRUB TPM)')
        self.assertIn(b'initrd   /install.amd/initrd.gz\n', after)
        self.assertEqual(after.count(b'/install.amd/gtk/initrd.gz'), 1)
        self._check_grub(after)

    def test_ubuntu_server_and_desktop_preserve_args(self):
        for cfg, expected_arg in (
            (UBUNTU_22_CFG, b'\tlinux\t/casper/vmlinuz  ---\n'),
            (UBUNTU_DESKTOP_CFG, b'file=/cdrom/preseed/ubuntu.seed maybe-ubiquity quiet splash --- \n'),
        ):
            before = cfg.encode('utf-8')
            after, _ = MOD.patch_config(before)
            self.assertTrue(after.startswith(before))
            self.assertIn(b'\tset gfxpayload=keep\n', after)
            self.assertIn(expected_arg, after)
            self._check_grub(after)

    def test_refuses_already_patched_and_unsafe_policy(self):
        patched, _ = MOD.patch_config(EL_CFG.encode('utf-8'))
        with self.assertRaises(ValueError):
            MOD.patch_config(patched)
        for bad in (
            EL_CFG + '# ventoy-rocky-uefi-low-memory-v1\n',
            EL_CFG + 'source /other.cfg\n',
            EL_CFG.replace('\n', '\r\n'),
            EL_CFG + 'set default="2"\n',
        ):
            with self.assertRaises(ValueError):
                MOD.patch_config(bad.encode('utf-8'))

    def test_refuses_ambiguous_primary_entries(self):
        dup = (
            "menuentry 'Install A' {\n\tlinuxefi /images/pxeboot/vmlinuz quiet\n\tinitrdefi /images/pxeboot/initrd.img\n}\n"
            "menuentry 'Install B' {\n\tlinuxefi /images/pxeboot/vmlinuz quiet\n\tinitrdefi /images/pxeboot/initrd.img\n}\n"
        )
        with self.assertRaises(ValueError):
            MOD.patch_config(dup.encode('utf-8'))

    def test_forwarding_stub_and_detection(self):
        known = {
            '/EFI/debian/grub.cfg': b"search --no-floppy --set=root --file /boot/grub/grub.cfg\nconfigfile /boot/grub/grub.cfg\n",
            '/boot/grub/grub.cfg': DEBIAN_CFG.encode('utf-8'),
        }
        self.assertTrue(MOD._is_forwarding_stub(
            b"search --no-floppy --set=root -l 'Debian'\nconfigfile /EFI/debian/grub.cfg\n",
            '::/efi/debian/grub.cfg',
            ['/boot/grub/grub.cfg'],
            known,
        ))
        deb12_known = {
            '/boot/grub/x86_64-efi/grub.cfg': b'source /boot/grub/grub.cfg\n',
            '/boot/grub/i386-efi/grub.cfg': b'source /boot/grub/grub.cfg\n',
            '/boot/grub/grub.cfg': DEBIAN_CFG.encode('utf-8'),
        }
        self.assertTrue(MOD._is_forwarding_stub(
            b'search --file --set=root /.disk/id/abc\nset prefix=($root)/boot/grub\nsource $prefix/${grub_cpu}-efi/grub.cfg\n',
            '::/efi/debian/grub.cfg',
            ['/boot/grub/grub.cfg'],
            deb12_known,
        ))
        self.assertFalse(MOD._is_forwarding_stub(
            b'search --file --set=root /.disk/id/abc\nset prefix=($root)/boot/grub\nsource $prefix/${grub_cpu}-efi/grub.cfg\n',
            '::/efi/debian/grub.cfg',
            ['/boot/grub/grub.cfg'],
            {'/boot/grub/grub.cfg': DEBIAN_CFG.encode('utf-8')},
        ))
        self.assertFalse(MOD._is_forwarding_stub(
            b"configfile /EFI/centos/grub.cfg\n",
            '::/EFI/BOOT/grub.cfg',
            ['/EFI/BOOT/grub.cfg'],
            {'/EFI/centos/grub.cfg': b"linuxefi /images/pxeboot/vmlinuz\n"},
        ))
        self.assertFalse(MOD._is_forwarding_stub(
            b"configfile /boot/grub2/grub.cfg\n",
            '::/EFI/BOOT/grub.cfg',
            ['/EFI/BOOT/grub.cfg'],
            {},
        ))
        self.assertFalse(MOD.has_existing_low_memory(b'# note: rmmod tpm is documented\n'))
        self.assertTrue(MOD.has_existing_low_memory(b'    if rmmod tpm; then\n'))
        self.assertFalse(MOD._is_forwarding_stub(
            b"linuxefi /images/pxeboot/vmlinuz quiet\nconfigfile /EFI/BOOT/grub.cfg\n",
            '::/EFI/BOOT/grub.cfg',
            ['/EFI/BOOT/grub.cfg'],
        ))

    def test_refuses_linux16(self):
        bios_only = (
            "menuentry 'Install BIOS' {\n\tlinux16 /images/pxeboot/vmlinuz quiet\n\tinitrd16 /images/pxeboot/initrd.img\n}\n"
        )
        with self.assertRaises(ValueError):
            MOD.patch_config(bios_only.encode('utf-8'))


if __name__ == '__main__':
    unittest.main()
