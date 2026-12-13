"""Offline checks. Never install OS packages or change the user's launcher."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('studio_install', ROOT / 'installer/install.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'Studio $100% "Books"'
        self.root.mkdir()
        self.home = self.root / '.venv-studio'
        self.home.mkdir()
        self.enterContext(patch.multiple(setup, ROOT=self.root, HOME=self.home))
        self.enterContext(patch.dict(os.environ, XDG_DATA_HOME=str(self.root / 'data')))

    def test_legacy_precedence_and_explicit_switch(self):
        legacy = self.root / '.venv-chatterbox'
        (legacy / 'bin').mkdir(parents=True)
        (legacy / 'bin/python').touch()
        self.assertEqual(setup.choose('auto', 'NVIDIA'), ('auto', legacy))
        self.assertEqual(setup.choose('cpu', 'NVIDIA'), ('cpu', None))
        target = self.home / 'cpu-abcdef'
        target.mkdir()
        setup.activate(target)
        self.assertEqual(setup.choose('auto', 'NVIDIA'), ('cpu', None))
        self.assertTrue((legacy / 'bin/python').exists())

    def test_auto_backend_and_os_packages(self):
        self.assertEqual(setup.choose('auto', None), ('cpu', None))
        self.assertEqual(setup.choose('auto', 'GTX 1650'), ('cu124', None))
        for family, manager, package in [(0, 'pacman', 'xcb-util-cursor'),
                                          (1, 'apt-get', 'libxcb-cursor0'),
                                          (2, 'dnf', 'xcb-util-cursor')]:
            cmd = setup.package_command(family, ['libxcb-cursor.so.0'], False)
            self.assertEqual(cmd[:2], ['sudo', manager])
            self.assertIn(package, cmd)
            self.assertNotIn('ffmpeg', cmd)

    def test_download_rejects_bad_digest(self):
        with patch.object(setup.shutil, 'which', return_value=None), \
             patch.object(setup.urllib.request, 'urlopen', return_value=setup.io.BytesIO(b'wrong')):
            with self.assertRaisesRegex(RuntimeError, 'checksum'):
                setup.uv_tool(False)
        self.assertFalse(list(self.home.iterdir()))

    def test_repeat_shortcut_and_preserve_existing(self):
        path = self.root / 'data/applications/audiobookai-studio.desktop'
        path.parent.mkdir(parents=True)
        path.write_text('local custom entry')
        setup.install_desktop()
        setup.install_desktop()
        self.assertEqual(path.with_suffix('.desktop.pre-studio').read_text(), 'local custom entry')
        self.assertIn('100%%', path.read_text())
        if shutil.which('desktop-file-validate'):
            subprocess.run(['desktop-file-validate', str(path)], check=True)

    def test_failure_does_not_activate_or_modify_existing_environment(self):
        current = self.root / '.venv-chatterbox'
        current.mkdir()
        setup.activate(current)
        with patch.object(setup.os, 'geteuid', return_value=1000), \
             patch.object(setup, 'nvidia', return_value=None), \
             patch.object(setup, 'missing_tools', return_value=[]), \
             patch.object(setup, 'managed_python', side_effect=RuntimeError('failed smoke check')):
            with self.assertRaisesRegex(RuntimeError, 'smoke check'):
                setup.main(['--backend', 'cpu', '--no-launch'])
        self.assertEqual((self.home / 'current').resolve(), current)
        self.assertFalse((self.root / 'data').exists())

    def test_verified_rerun_skips_sync_and_rechecks(self):
        lock = self.root / 'installer/linux-cpu.txt'
        lock.parent.mkdir()
        lock.write_bytes(b'lock')
        digest = hashlib.sha256(b'lock').hexdigest()
        directory = self.home / ('cpu-' + digest[:16])
        directory.mkdir()
        (directory / '.verified').write_text(digest)
        with patch.object(setup, 'uv_tool', return_value='uv'), \
             patch.object(setup.subprocess, 'run') as run, patch.object(setup, 'verify') as check:
            self.assertEqual(setup.managed_python('cpu', True), directory)
        self.assertEqual(run.call_count, 1)
        self.assertIn('check', run.call_args.args[0])
        check.assert_called_once()

    def test_no_system_and_offline_never_elevate(self):
        with patch.object(setup.os, 'geteuid', return_value=1000), \
             patch.object(setup, 'nvidia', return_value=None), \
             patch.object(setup, 'missing_tools', return_value=['ffmpeg']), \
             patch.object(setup.subprocess, 'run') as run:
            for flag in ('--offline', '--no-system'):
                with self.assertRaisesRegex(RuntimeError, 'prerequisites'):
                    setup.main([flag, '--yes', '--no-launch'])
            run.assert_not_called()

    def test_lock_profiles(self):
        for backend in ('cpu', 'cu124'):
            data = (ROOT / f'installer/linux-{backend}.txt').read_text()
            entries = data.replace(chr(92) + chr(10), ' ').splitlines()
            for entry in entries:
                self.assertRegex(entry, r'^[A-Za-z0-9_.-]+==[A-Za-z0-9.+_-]+(\s+--hash=sha256:[0-9a-f]{64})+$')
            self.assertIn('pyside6==6.11.2 ', data)
            self.assertIn('setuptools==80.9.0 ', data)
            self.assertEqual('torch==2.6.0+cpu ' in data, backend == 'cpu')
            self.assertEqual('nvidia-cudnn-cu12==' in data, backend == 'cu124')
