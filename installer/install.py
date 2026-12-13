"""AudiobookAI Linux installer. Only the optional OS package step runs under sudo."""
from __future__ import annotations

import argparse
import ctypes
import fcntl
import hashlib
import io
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / '.venv-studio'
UV_VERSION = '0.13.9'
UV_URL = ('https://files.pythonhosted.org/packages/3d/aa/'
          '26d64642d808de4a652579ef950d7cd2d37f080a8babf9c67c6b75fc4c3f/'
          'uv-0.13.9-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl')
UV_SHA = 'd7f459fe4fd247d830351c75686d3996ace3c6f3f728eb0e85a30b7ada0cef19'
# Each tuple gives the Arch, Debian and Fedora provider of a shared library.
LIBS = {
    'libGL.so.1': ('libglvnd', 'libgl1', 'libglvnd-glx'),
    'libEGL.so.1': ('libglvnd', 'libegl1', 'libglvnd-egl'),
    'libxkbcommon-x11.so.0': ('libxkbcommon-x11', 'libxkbcommon-x11-0', 'libxkbcommon-x11'),
    'libxcb-cursor.so.0': ('xcb-util-cursor', 'libxcb-cursor0', 'xcb-util-cursor'),
    'libxcb-icccm.so.4': ('xcb-util-wm', 'libxcb-icccm4', 'xcb-util-wm'),
    'libxcb-keysyms.so.1': ('xcb-util-keysyms', 'libxcb-keysyms1', 'xcb-util-keysyms'),
    'libxcb-image.so.0': ('xcb-util-image', 'libxcb-image0', 'xcb-util-image'),
    'libxcb-render-util.so.0': ('xcb-util-renderutil', 'libxcb-render-util0', 'xcb-util-renderutil'),
    'libX11-xcb.so.1': ('libx11', 'libx11-xcb1', 'libX11-xcb'),
    'libxcb-xkb.so.1': ('libxcb', 'libxcb-xkb1', 'libxcb'),
    'libxcb-randr.so.0': ('libxcb', 'libxcb-randr0', 'libxcb'),
    'libxcb-shape.so.0': ('libxcb', 'libxcb-shape0', 'libxcb'),
    'libxcb-xfixes.so.0': ('libxcb', 'libxcb-xfixes0', 'libxcb'),
    'libXrender.so.1': ('libxrender', 'libxrender1', 'libXrender'),
    'libdbus-1.so.3': ('dbus', 'libdbus-1-3', 'dbus-libs'),
    'libfontconfig.so.1': ('fontconfig', 'libfontconfig1', 'fontconfig'),
}
MANAGERS = [('pacman', '-S', '--needed'), ('apt-get', 'install'), ('dnf', 'install')]


def distro():
    values = {}
    for row in Path('/etc/os-release').read_text().splitlines():
        key, _, value = row.partition('=')
        values[key] = value.strip('"')
    names = [values.get('ID', ''), *values.get('ID_LIKE', '').split()]
    for name in names:
        for idx, family in enumerate((('arch', 'manjaro'), ('debian', 'ubuntu', 'linuxmint'), ('fedora',))):
            if name in family:
                return values.get('PRETTY_NAME', name), idx
    return values.get('PRETTY_NAME', 'Linux'), None


def missing_tools():
    missing = []
    if not all(shutil.which(tool) for tool in ('ffmpeg', 'ffprobe')):
        missing.append('ffmpeg')
    for name in LIBS:
        try:
            ctypes.CDLL(name)
        except OSError:
            missing.append(name)
    return missing


def package_command(family, missing, yes):
    if family is None:
        raise RuntimeError('Install these system requirements manually: ' + ', '.join(missing))
    packages = sorted({LIBS[name][family] if name in LIBS else
                       ('ffmpeg-free' if family == 2 else 'ffmpeg') for name in missing})
    args = ['sudo', *MANAGERS[family]]
    if yes:
        args.append('--noconfirm' if family == 0 else '-y')
    return args + packages


def nvidia():
    if not shutil.which('nvidia-smi'):
        return None
    try:
        devices = subprocess.check_output(
            ['nvidia-smi', '--query-gpu=name,driver_version', '--format=csv,noheader'],
            timeout=8, text=True, stderr=subprocess.DEVNULL)
        return devices.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def atomic_file(path, payload, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            temp.chmod(mode)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def uv_tool(offline):
    # Use the tested release, including for CPU wheel routing and hash checks.
    dest = HOME / ('uv-' + UV_VERSION)
    for candidate in (shutil.which('uv'), dest):
        if candidate and os.access(candidate, os.X_OK):
            result = subprocess.run([candidate, '--version'], text=True, capture_output=True)
            if result.stdout.split()[:2] == ['uv', UV_VERSION]:
                return str(candidate)
    if offline:
        raise RuntimeError(f'uv {UV_VERSION} is missing. Run once online to cache it.')
    print(f'Downloading verified uv {UV_VERSION} to this checkout…', flush=True)
    with urllib.request.urlopen(UV_URL, timeout=90) as response:
        blob = response.read(25_000_000)
    if hashlib.sha256(blob).hexdigest() != UV_SHA:
        raise RuntimeError('uv checksum mismatch. No downloaded code executed.')
    with zipfile.ZipFile(io.BytesIO(blob)) as wheel:
        executable, = [path for path in wheel.namelist() if path.endswith('.data/scripts/uv')]
        atomic_file(dest, wheel.read(executable), 0o755)
    return str(dest)


def managed_python(profile, offline):
    lock = ROOT / 'installer' / f'linux-{profile}.txt'
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    directory = HOME / f'{profile}-{digest[:16]}'
    python = directory / 'bin/python'
    marker = directory / '.verified'
    uv = [uv_tool(offline), '--no-config']
    if offline:
        uv.append('--offline')
    if directory.is_symlink():
        raise RuntimeError(f'Refusing a symlink at {directory}.')
    if not marker.is_file():
        if not directory.exists() and shutil.disk_usage(HOME).free < (3 if profile == 'cpu' else 9) * 2**30:
            raise RuntimeError('Insufficient free space for setup. Allow 3 GiB for CPU or 9 GiB for CUDA, plus model files.')
        if directory.exists() and not (directory / '.installing').is_file():
            raise RuntimeError(f'Refusing to modify an unrecognized environment at {directory}.')
        if not directory.exists():
            directory.mkdir()
            (directory / '.installing').touch()
        if not python.is_file():
            subprocess.run([*uv, 'venv', '--allow-existing', '--python', '3.11', str(directory)], check=True)
        print(f'Installing {profile} packages (large downloads on first use)…', flush=True)
        args = [*uv, 'pip', 'sync', '--python', str(python), '--strict', '--require-hashes', '--no-build']
        if profile == 'cpu':
            args.extend(['--torch-backend', 'cpu'])
        subprocess.run([*args, str(lock)], check=True)
    elif marker.read_text() != digest:
        raise RuntimeError(f'Unexpected lock identity in {directory}.')
    subprocess.run([*uv, 'pip', 'check', '--python', str(python)], check=True)
    verify(python, profile)
    atomic_file(marker, digest.encode(), 0o600)
    (directory / '.installing').unlink(missing_ok=True)
    return directory


def verify(python, profile):
    subprocess.run([str(python), str(ROOT / 'installer/check.py'), profile], check=True)


def desktop_entry(launcher):
    value = str(launcher)
    if any(ord(ch) < 32 for ch in value):
        raise ValueError('Desktop launcher paths cannot contain control characters.')
    # First quote the Exec argument, then apply desktop-entry string escaping.
    value = re.sub(r'([`"$\\])', r'\\\1', value).replace('%', '%%').replace('\\', '\\\\')
    return ('[Desktop Entry]\nType=Application\nName=AudiobookAI Studio\n'
            f'Exec="{value}" %f\nIcon=audio-headphones\nTerminal=false\n'
            'Categories=AudioVideo;Audio;\nStartupNotify=true\nX-AudiobookAI-Managed=true\n')


def install_desktop():
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    if not data.is_absolute():
        raise ValueError('XDG_DATA_HOME must be an absolute directory.')
    path = data / 'applications/audiobookai-studio.desktop'
    if path.is_symlink():
        raise RuntimeError(f'Desktop entry is a symlink. Use --no-desktop or review {path}.')
    if path.exists() and 'X-AudiobookAI-Managed=true' not in path.read_text().splitlines():
        backup = path.with_suffix('.desktop.pre-studio')
        with backup.open('xb') as output:
            output.write(path.read_bytes())
        print('Existing shortcut backed up at', backup)
    atomic_file(path, desktop_entry(ROOT / 'audiobookai').encode(), 0o644)
    print('Application menu shortcut:', path)


def activate(directory):
    current = HOME / 'current'
    if current.exists() and not current.is_symlink():
        raise RuntimeError(f'Cannot replace {current}. Expected a managed symlink.')
    with tempfile.TemporaryDirectory(dir=HOME) as tmp:
        pending = Path(tmp) / 'current'
        pending.symlink_to(directory)
        pending.replace(current)


def options(argv):
    parser = argparse.ArgumentParser(description='Install AudiobookAI Studio on Linux x86-64')
    parser.add_argument('--backend', choices=['auto', 'cpu', 'cuda'], default='auto',
                        help='Auto preserves a working environment, then prefers detected NVIDIA hardware.')
    parser.add_argument('--dry-run', action='store_true', help='Print the plan without writing files or installing.')
    parser.add_argument('--no-system', action='store_true', help='Report missing OS packages without running sudo.')
    parser.add_argument('--yes', action='store_true', help='Approve installation of missing OS packages.')
    parser.add_argument('--no-desktop', action='store_true', help='Skip application menu integration.')
    parser.add_argument('--no-launch', action='store_true', help='Finish without opening Studio.')
    parser.add_argument('--offline', action='store_true', help='Only use locally available tools and cached packages.')
    parser.add_argument('--models', action='store_true', help='Also fetch missing Chatterbox weights (about 3 GB).')
    args = parser.parse_args(argv)
    if args.models and args.offline:
        parser.error('--offline cannot be combined with --models')
    return args


def choose(backend, gpu):
    if backend != 'auto':
        return ('cpu' if backend == 'cpu' else 'cu124'), None
    current = HOME / 'current'
    if current.is_symlink():
        target = current.resolve()
        if target.parent == HOME and target.name.split('-')[0] in ('cpu', 'cu124'):
            return target.name.split('-')[0], None
        for legacy in (ROOT / '.venv-chatterbox', ROOT / '.venv'):
            if target == legacy.resolve():
                return 'auto', legacy
        raise RuntimeError('Unknown managed environment. Select --backend cpu or cuda explicitly.')
    for path in (ROOT / '.venv-chatterbox', ROOT / '.venv'):
        if (path / 'bin/python').is_file():
            return 'auto', path
    return ('cu124' if gpu else 'cpu'), None


def main(argv=None):
    args = options(argv)
    if platform.system() != 'Linux' or platform.machine() != 'x86_64' or platform.libc_ver()[0] != 'glibc':
        raise RuntimeError('This installer targets glibc-based x86-64 Linux desktops.')
    if os.geteuid() == 0 and not args.dry_run:
        raise RuntimeError('Run as your regular desktop user. Only OS packages need sudo.')
    if tuple(map(int, platform.libc_ver()[1].split('.')[:2])) < (2, 34):
        raise RuntimeError('PySide6 requires glibc 2.34 or newer on this platform.')
    name, family = distro()
    gpu = nvidia()
    profile, existing = choose(args.backend, gpu)
    print(f'AudiobookAI Studio · {name} · {ROOT}', flush=True)
    print('NVIDIA:', gpu or 'not detected by nvidia-smi')
    print('Environment:', f'verify existing {existing}' if existing else f'locked Python 3.11 / {profile}')
    print('Free on checkout volume: %.1f GiB' % (shutil.disk_usage(ROOT).free / 2**30))
    if profile == 'cu124' and not gpu:
        print('NVIDIA driver not detected. The CUDA check must succeed before activation.')
    missing = missing_tools()
    if missing:
        cmd = package_command(family, missing, args.yes)
        print('Missing system requirements:', shlex.join(cmd))
        if not args.dry_run:
            if args.no_system or args.offline:
                raise RuntimeError('Install the listed prerequisites and rerun setup.')
            if not args.yes and (not sys.stdin.isatty() or input('Install these packages? [y/N] ').lower() not in ('y', 'yes')):
                raise RuntimeError('System packages were not installed.')
            subprocess.run(cmd, check=True)
            if missing_tools():
                raise RuntimeError('Still missing: ' + ', '.join(missing_tools()))
    if args.dry_run:
        print(f'Desktop entry: {not args.no_desktop} · Download models: {args.models} · '
              f'Launch when graphical session available: {not args.no_launch}')
        return
    for key in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'UV_PYTHON', 'UV_PROJECT_ENVIRONMENT',
                'UV_TORCH_BACKEND', 'UV_SYSTEM_PYTHON', 'UV_TARGET', 'UV_PREFIX'):
        os.environ.pop(key, None)
    os.environ['PYTHONNOUSERSITE'] = '1'
    sys.stdout.flush()
    HOME.mkdir(exist_ok=True)
    with (HOME / 'install.lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another Studio installer is already running.') from None
        for folder in ('books', 'voices', 'output'):
            (ROOT / folder).mkdir(exist_ok=True)
        if existing:
            try:
                verify(existing / 'bin/python', profile)
            except (subprocess.CalledProcessError, OSError) as exc:
                raise RuntimeError('Existing environment was left intact. Try ./install.sh --backend cpu or --backend cuda.') from exc
            directory = existing
        else:
            directory = managed_python(profile, args.offline)
        if args.models:
            subprocess.run([str(directory / 'bin/python'), str(ROOT / 'scripts/audiobookai_models.py'),
                            'download'], check=True)
        if not args.no_desktop:
            install_desktop()
        activate(directory)
    print('Setup complete. Launch with ./audiobookai', flush=True)
    if not args.no_launch and (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        os.execl(str(ROOT / 'audiobookai'), 'audiobookai')


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        sys.exit(f'Setup stopped: {exc}')
    except KeyboardInterrupt:
        sys.exit('Setup interrupted. Rerun ./install.sh to continue.')
