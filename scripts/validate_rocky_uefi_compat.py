"""Validate the opt-in Rocky 9 UEFI low-memory GRUB editor without an ISO."""
import argparse
import importlib.util
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
_orig_path = list(sys.path)
_orig_has_menus = 'menus' in sys.modules
spec = importlib.util.spec_from_file_location('rocky_uefi_compat', ROOT / 'tools/rocky-uefi-compat/build.py')
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)
assert sys.path == _orig_path, 'rocky-uefi-compat import polluted sys.path'
assert ('menus' in sys.modules) == _orig_has_menus, 'rocky-uefi-compat import polluted sys.modules["menus"]'

ROCKY98_GRUB = '''set default="1"

function load_video {
  insmod efi_gop
}

load_video
set timeout=60

search --no-floppy --set=root -l 'Rocky-9-8-x86_64-dvd'

menuentry 'Install Rocky Linux 9.8' --class fedora --class gnu-linux --class gnu --class os {
\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=Rocky-9-8-x86_64-dvd quiet
\tinitrdefi /images/pxeboot/initrd.img
}
menuentry 'Test this media & install Rocky Linux 9.8' --class fedora --class gnu-linux --class gnu --class os {
\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=Rocky-9-8-x86_64-dvd rd.live.check quiet
\tinitrdefi /images/pxeboot/initrd.img
}
menuentry 'AST/BMC display compatibility (install only)' --id ventoy-bmc-install {
\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=Rocky-9-8-x86_64-dvd quiet nomodeset ventoy.bmc=install
\tinitrdefi /images/pxeboot/initrd.img
}
'''.encode('ascii')


class RockyUEFICompatTests(unittest.TestCase):
    def test_append_preserves_existing_bytes_and_ast_bmc(self):
        edited, title = compat.patch_config(ROCKY98_GRUB, 'Rocky-9-8-x86_64-dvd')
        self.assertEqual(edited[:len(ROCKY98_GRUB)], ROCKY98_GRUB)
        appended = edited[len(ROCKY98_GRUB):].decode('ascii')
        self.assertTrue(appended.startswith('\n' + compat.MARKER + '\n'))
        self.assertEqual(title, 'Rocky Linux 9.8 (low-memory compatibility; skips GRUB TPM measurement)')
        self.assertEqual(appended.count('menuentry '), 1)
        self.assertEqual(edited.count(b'set default="1"'), 1)
        self.assertNotIn('nomodeset', appended)
        self.assertNotIn('ventoy.bmc=', appended)
        self.assertNotIn('rd.live.check', appended)
        self.assertIn('\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL=Rocky-9-8-x86_64-dvd quiet\n', appended)
        self.assertIn('\tinitrdefi /images/pxeboot/initrd.img\n', appended)

    def test_tpm_change_scoped_to_efi_opt_in_entry(self):
        edited, _ = compat.patch_config(ROCKY98_GRUB, 'Rocky-9-8-x86_64-dvd')
        addition = edited[len(ROCKY98_GRUB):].decode('ascii')
        start = addition.index('menuentry ')
        self.assertLess(addition.index('if [ "$grub_platform" = "efi" ]; then'), start)
        self.assertGreater(addition.index('if rmmod tpm; then'), start)
        self.assertEqual(edited.decode('ascii').count('rmmod tpm'), 1)
        self.assertLess(addition.index('boot\n'), addition.index('insmod tpm'))
        self.assertEqual(addition.count('insmod tpm'), 1)
        self.assertLess(addition.index('insmod tpm'), addition.index('\n    else\n'))
        self.assertIn('Returning to UEFI without starting installation.', addition)
        self.assertIn('    sleep --interruptible 10\n    # Explicit exit prevents GRUB2 from implicitly calling boot on a kernel\n    # loaded before initrdefi failed (sleep resets grub_errno).\n    exit 1\n}\n', addition)
        self.assertEqual(addition.count('if [ "$?" = "0" ]; then'), 2)
        for unsafe in ('rmmod shim_lock', 'check_signatures', 'fwsetup', 'save_env', 'set default'):
            self.assertNotIn(unsafe, addition)

    def test_grub_script_check_when_available(self):
        checker = shutil.which('grub2-script-check') or shutil.which('grub-script-check')
        if not checker:
            if os.environ.get('VENTOY_REQUIRE_GRUB_CHECK') == '1':
                self.fail('grub2-script-check/grub-script-check is required')
            self.skipTest('GRUB syntax checker not installed')
        edited, _ = compat.patch_config(ROCKY98_GRUB, 'Rocky-9-8-x86_64-dvd')
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'grub.cfg'
            cfg.write_bytes(edited)
            proc = subprocess.run([checker, str(cfg)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_supports_rocky96_and_97_labels(self):
        for minor in ('6', '7'):
            label = f'Rocky-9-{minor}-x86_64-dvd'
            src = ROCKY98_GRUB.decode('ascii').replace('9.8', f'9.{minor}').replace('9-8', f'9-{minor}').encode('ascii')
            edited, title = compat.patch_config(src, label)
            self.assertEqual(edited[:len(src)], src)
            self.assertIn(f'Rocky Linux 9.{minor} (low-memory compatibility;', title)
            self.assertIn(f'inst.stage2=hd:LABEL={label} quiet', edited[len(src):].decode('ascii'))

    def test_rejects_duplicate_crlf_and_unexpected_configs(self):
        patched, _ = compat.patch_config(ROCKY98_GRUB, 'Rocky-9-8-x86_64-dvd')
        bad_cases = [
            patched,
            ROCKY98_GRUB + compat.MENU_ID.encode('ascii') + b'\n',
            ROCKY98_GRUB.replace(b'\n', b'\r\n'),
            ROCKY98_GRUB.rstrip(b'\n'),
            ROCKY98_GRUB + b'\x00',
            b'\xff' + ROCKY98_GRUB,
            ROCKY98_GRUB.replace(b'set default="1"', b'set default="0"'),
            ROCKY98_GRUB + b'set default="0"\n',
            ROCKY98_GRUB.replace(b'set timeout=60\n', b'set timeout=60; set default="0"\n'),
            ROCKY98_GRUB + b'rmmod tpm\n',
            ROCKY98_GRUB.replace(b'set timeout=60\n', b'set timeout=60; rmmod tpm\n'),
            ROCKY98_GRUB.replace(b'set timeout=60\n', b'set timeout=60; configfile /x.cfg\n'),
            ROCKY98_GRUB + b"search --no-floppy --set=root -l 'Rocky-9-8-x86_64-dvd'\n",
            ROCKY98_GRUB + ROCKY98_GRUB[ROCKY98_GRUB.index(b"menuentry 'Install Rocky Linux 9.8'"):ROCKY98_GRUB.index(b"menuentry 'Test this media")],
            ROCKY98_GRUB.replace(b'Rocky-9-8-x86_64-dvd quiet\n', b'Rocky-9-8-x86_64-dvd\n', 1),
        ]
        for data in bad_cases:
            with self.subTest(tail=data[-60:]), self.assertRaises(ValueError):
                compat.patch_config(data, 'Rocky-9-8-x86_64-dvd')
        with self.assertRaises(ValueError):
            compat.patch_config(ROCKY98_GRUB, 'CentOS-9-8-x86_64-dvd')

    def test_build_refuses_existing_output_bad_sha_symlinks_and_bad_label(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            iso = root / 'source.iso'
            iso.write_bytes(b'not an ISO')
            iso_sha = hashlib.sha256(iso.read_bytes()).hexdigest()
            link = root / 'link.iso'
            dangling = root / 'dangling-out'
            try:
                link.symlink_to(iso)
                dangling.symlink_to(root / 'missing-dir')
                have_symlinks = True
            except OSError:
                have_symlinks = False
            with patch.object(compat.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'already exists'):
                    compat.build(argparse.Namespace(source=iso, output=root, source_sha256='0' * 64))
                with self.assertRaisesRegex(ValueError, 'SHA256 mismatch'):
                    compat.build(argparse.Namespace(source=iso, output=root / 'new', source_sha256='0' * 64))
                if have_symlinks:
                    with self.assertRaisesRegex(ValueError, 'regular ISO file'):
                        compat.build(argparse.Namespace(source=link, output=root / 'new-link', source_sha256=iso_sha))
                    with self.assertRaisesRegex(ValueError, 'already exists or is a symlink'):
                        compat.build(argparse.Namespace(source=iso, output=dangling, source_sha256=iso_sha))
                with patch.object(compat.bmc_build, 'volume_id', return_value='CentOS-9-8-x86_64-dvd'):
                    with self.assertRaisesRegex(ValueError, 'unsupported Rocky volume ID'):
                        compat.build(argparse.Namespace(source=iso, output=root / 'new-vol', source_sha256=iso_sha))
                run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
