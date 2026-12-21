#!/usr/bin/env python3
"""Functional tests for internal/center/templates/ubuntu-restore-apt.sh."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

TEMPLATE = Path(__file__).resolve().parents[1] / 'internal/center/templates/ubuntu-restore-apt.sh'


def render_script(apt_root, archived=False, cache_url='http://192.168.1.2:26081/installer-cache', alt_url=''):
    raw = TEMPLATE.read_text(encoding='utf-8')
    raw = raw.replace("{{if .Target.Archived}}archived{{else}}active{{end}}", "archived" if archived else "active")
    raw = raw.replace("{{sh .InstallerCache}}", shlex.quote(cache_url))
    raw = raw.replace("{{sh .AltInstallerCache}}", shlex.quote(alt_url))
    assert 'apt_root = Path("/etc/apt")' in raw
    raw = raw.replace('apt_root = Path("/etc/apt")', f'apt_root = Path({str(apt_root)!r})')
    return raw


class UbuntuRestoreAPTTests(unittest.TestCase):
    def _run_restore(self, apt_root, archived=False, cache_url='http://192.168.1.2:26081/installer-cache', alt_url=''):
        script = render_script(apt_root, archived=archived, cache_url=cache_url, alt_url=alt_url)
        proc = subprocess.run(['sh', '-eu', '-c', script], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_classic_sources_list_active_and_global_unicast_ipv6(self):
        with tempfile.TemporaryDirectory() as tmp:
            apt = Path(tmp) / 'apt'
            (apt / 'sources.list.d').mkdir(parents=True)
            (apt / 'apt.conf.d').mkdir(parents=True)
            src = apt / 'sources.list'
            src.write_bytes(
                b'# comment http://192.168.1.2:26081/installer-cache/ubuntu \xff\xfe\n'
                b'deb http://192.168.1.2:26081/installer-cache/ubuntu jammy main restricted\n'
                b'# deb-src http://192.168.1.2:26081/installer-cache/ubuntu jammy main restricted\n'
                b'#deb-src [arch=amd64] http://192.168.1.2:26081/installer-cache/ubuntu-security/ jammy-security main\n'
                b'# deb http://[240e:0001:0002::2]:26081/installer-cache/ubuntu jammy universe\n'
                b'# deb-src http://example.com:26081/installer-cache/ubuntu jammy multiverse\n'
                b'deb-src [arch=amd64] http://192.168.1.2:26081/installer-cache/ubuntu/ jammy-updates main\n'
                b'deb http://192.168.1.2:26081/installer-cache/ubuntu-security jammy-security main\n'
                b'deb http://[240e:0001:0002::2]:26081/installer-cache/ubuntu jammy universe\n'
                b'deb http://example.com:26081/installer-cache/ubuntu jammy multiverse\n'
                b'deb https://packages.example.org/ubuntu jammy main\n'
            )
            # Symlink target must stay untouched.
            real_third = Path(tmp) / 'third.list'
            real_third.write_text('deb http://192.168.1.2:26081/installer-cache/ubuntu jammy main\n', encoding='utf-8')
            (apt / 'sources.list.d' / 'linked.list').symlink_to(real_third)
            # Keep 99-ventoy-center-no-auto-updates; remove 90ventoy-installer-cache ONLY if no cache URI remains.
            cache_conf = apt / 'apt.conf.d' / '90ventoy-installer-cache'
            cache_conf.write_text('Acquire::http::Timeout "1200";\n')
            keep = apt / 'apt.conf.d' / '99-ventoy-center-no-auto-updates'
            keep.write_text('APT::Periodic::Enable "0";\n')

            # Unrewritten example.com cache URI must keep 90ventoy-installer-cache.
            self._run_restore(
                apt,
                archived=False,
                cache_url='http://192.168.1.2:26081/installer-cache',
                alt_url='http://[240e:1:2::2]:26081/installer-cache',
            )
            got = src.read_bytes()
            self.assertIn(b'# comment http://192.168.1.2:26081/installer-cache/ubuntu \xff\xfe\n', got)
            self.assertIn(b'deb https://archive.ubuntu.com/ubuntu jammy main restricted\n', got)
            self.assertIn(b'# deb-src https://archive.ubuntu.com/ubuntu jammy main restricted\n', got)
            self.assertIn(b'#deb-src [arch=amd64] https://security.ubuntu.com/ubuntu/ jammy-security main\n', got)
            self.assertIn(b'# deb https://archive.ubuntu.com/ubuntu jammy universe\n', got)
            self.assertIn(b'# deb-src http://example.com:26081/installer-cache/ubuntu jammy multiverse\n', got)
            self.assertIn(b'deb-src [arch=amd64] https://archive.ubuntu.com/ubuntu/ jammy-updates main\n', got)
            self.assertIn(b'deb https://security.ubuntu.com/ubuntu jammy-security main\n', got)
            self.assertIn(b'deb https://archive.ubuntu.com/ubuntu jammy universe\n', got)
            self.assertIn(b'deb http://example.com:26081/installer-cache/ubuntu jammy multiverse\n', got)
            self.assertIn(b'deb https://packages.example.org/ubuntu jammy main\n', got)
            self.assertIn('192.168.1.2:26081', real_third.read_text(encoding='utf-8'))
            self.assertTrue(cache_conf.exists())
            self.assertTrue(keep.exists())

            # Once no active /installer-cache/ URI remains (even with an unrewritten commented # deb-src),
            # 90ventoy-installer-cache is removed.
            src.write_bytes(
                got.replace(
                    b'deb http://example.com:26081/installer-cache/ubuntu jammy multiverse\n',
                    b'deb https://example.com/ubuntu jammy multiverse\n',
                )
            )
            self._run_restore(apt, archived=False, cache_url='http://192.168.1.2:26081/installer-cache')
            self.assertFalse(cache_conf.exists())
            self.assertTrue(keep.exists())
            # Idempotent re-run.
            final_bytes = src.read_bytes()
            self._run_restore(apt, archived=False, cache_url='http://192.168.1.2:26081/installer-cache')
            self.assertEqual(src.read_bytes(), final_bytes)

    def test_deb822_folded_uris_archived_and_symlink_apt_conf(self):
        with tempfile.TemporaryDirectory() as tmp:
            apt = Path(tmp) / 'apt'
            d = apt / 'sources.list.d'
            d.mkdir(parents=True)
            real_conf_d = Path(tmp) / 'real-conf-d'
            real_conf_d.mkdir()
            (real_conf_d / '90ventoy-installer-cache').write_text('keep\n')
            (apt / 'apt.conf.d').symlink_to(real_conf_d)
            (apt / 'sources.list').write_text('# Ubuntu sources moved to ubuntu.sources\n', encoding='utf-8')
            u = d / 'ubuntu.sources'
            u.write_text(
                'Types: deb\n'
                'URIs:\n'
                ' http://192.168.1.2:26081/installer-cache/ubuntu-archive\n'
                ' http://[240e:1:2::2]:26081/installer-cache/ubuntu\n'
                'Suites: oracular oracular-updates\n'
                'Components: main restricted\n'
                'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n'
                '\n'
                'Types: deb\n'
                'URIs: http://192.168.1.2:26081/installer-cache/ubuntu-security/ http://10.0.0.5:26081/installer-cache/ubuntu\n'
                'Suites: oracular-security\n'
                'Components: main\n'
                'X-Note:\n'
                ' URIs: http://192.168.1.2:26081/installer-cache/ubuntu\n',
                encoding='utf-8',
            )
            (d / 'ubuntu.sources.before-ventoy-cache').write_text('URIs: http://192.168.1.2:26081/installer-cache/ubuntu\n')
            self._run_restore(
                apt,
                archived=True,
                cache_url='http://192.168.1.2:26081/installer-cache',
                alt_url='http://[240e:1:2::2]:26081/installer-cache',
            )
            got = u.read_text(encoding='utf-8')
            self.assertEqual(got.count('https://old-releases.ubuntu.com/ubuntu'), 4)
            self.assertNotIn('archive.ubuntu.com', got)
            self.assertNotIn('security.ubuntu.com', got)
            # Indented continuation line of X-Note must NOT be rewritten.
            self.assertIn('X-Note:\n URIs: http://192.168.1.2:26081/installer-cache/ubuntu\n', got)
            self.assertTrue((real_conf_d / '90ventoy-installer-cache').exists())


if __name__ == '__main__':
    unittest.main()
