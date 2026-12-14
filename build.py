#!/usr/bin/env python3
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tomllib
import urllib.request
import uuid


ROOT = Path(__file__).resolve().parent
BUILD = ROOT / 'out'
SOURCE = ROOT / 'dev'
OUTPUT = BUILD
ROOTFS_CACHE = BUILD / 'ubuntu-rootfs'
sys.dont_write_bytecode = True

def stage_rootfs_tools(root):
    target = root / 'usr/local/sbin/skyward-android'
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SOURCE / 'tools/skyward-android', target)
    target.chmod(0o755)


def enable_shell_extension(root):
    mode = root / 'usr/share/gnome-shell/modes/ubuntu.json'
    if not mode.is_file():
        return
    # Ubuntu enables its own extensions through the session mode.
    settings = json.loads(mode.read_text())
    extensions = settings.setdefault('enabledExtensions', [])
    if SKYWARD_EXTENSION not in extensions:
        extensions.append(SKYWARD_EXTENSION)
    mode.write_text(json.dumps(settings, indent=4) + '\n')


SKYWARD_EXTENSION = 'skyward@oneplus.ace5pro'

ROOTFS_FILES = {
    'etc/gdm3/custom.conf': '[daemon]\nInitialSetupEnable=true\n',
    'etc/systemd/journald.conf.d/ace5pro.conf': '[Journal]\nStorage=persistent\nSystemMaxUse=128M\n',
    'etc/systemd/system.conf.d/ace5pro.conf': '[Manager]\nRuntimeWatchdogSec=0\nRebootWatchdogSec=0\n',
    'usr/lib/ace5pro/audio-ucm.batch': 'set _verb HiFi\nset _enadev Speaker\n',
    'usr/lib/ace5pro/preflight.sh': 'set -eu\ntrap \'result=$?; if [ "$result" -ne 0 ]; then printf "FAIL exit=%s\\n" "$result" > /run/userspace.status; fi\' EXIT\n. /etc/os-release\ntest "$ID" = ubuntu\ntest "$VERSION_ID" = 26.10\ntest "$(dpkg --print-architecture)" = arm64\ntest "$(uname -m)" = aarch64\ntest "$(uname -r)" = "$(cat /etc/ace5pro-kernel-release)"\ntest -x /usr/lib/systemd/systemd\ntest "$(cat /sys/module/ufshcd_core/parameters/use_mcq_mode)" = N\ntest "$(findmnt -n -o FSTYPE /)" = ext4\ncase ",$(findmnt -n -o OPTIONS /)," in *,rw,*) ;; *) exit 1 ;; esac\ngrep -qx \'WRITES=PERSISTENT\' /run/root-mode.txt\nstate=/var/lib/ace5pro\nmkdir -p "$state"\nprevious=none\nif test -f "$state/last-boot"; then previous=$(cat "$state/last-boot"); fi\ncurrent=$(cat /proc/sys/kernel/random/boot_id)\nprintf \'%s\\n\' "$current" > "$state/last-boot.new"\nsync -f "$state/last-boot.new"\ntest "$(cat "$state/last-boot.new")" = "$current"\nmv "$state/last-boot.new" "$state/last-boot"\nsync -f "$state"\nprintf \'PREVIOUS_BOOT=%s\\nCURRENT_BOOT=%s\\n\' "$previous" "$current" > /run/boot-persistence.txt\n{\n    printf \'UBUNTU_ID=%s\\nVERSION_ID=%s\\nCODENAME=%s\\n\' "$ID" "$VERSION_ID" "$VERSION_CODENAME"\n    printf \'ARCH=%s\\nKERNEL=%s\\n\' "$(dpkg --print-architecture)" "$(uname -r)"\n    printf \'UFS_WRITE_SYNC_READ=PASS\\nROOT_MODE=EXT4_RW\\n\'\n} > /run/ubuntu-info.txt\nprintf \'PASS\\n\' > /run/userspace.status\n',
    'usr/share/gnome-shell/extensions/skyward@oneplus.ace5pro/metadata.json': '''{
    "uuid": "skyward@oneplus.ace5pro",
    "name": "Skyward 系统切换",
    "description": "在电源菜单里加入“重启到 Android”和“重启到 Skyward”。",
    "shell-version": ["51"],
    "version": 1
}
''',
    'usr/share/gnome-shell/extensions/skyward@oneplus.ace5pro/extension.js': '''import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const TOOL = '/usr/local/sbin/skyward-android';
const ACTIONS = [
    ['重启到 Android', []],
    ['重启到 Recovery', ['--recovery']],
    ['重启到 fastboot', ['--fastboot']],
];
// The quick settings build their indicators asynchronously, so the Power Off
// menu they own shows up a moment after the panel does.
const WAIT_MS = 250;
const WAIT_TRIES = 80;

export default class SkywardSwitch extends Extension {
    enable() {
        this._items = [];
        this._tries = 0;
        this._timeout = 0;
        this._add();
    }

    disable() {
        if (this._timeout) {
            GLib.source_remove(this._timeout);
            this._timeout = 0;
        }
        for (const item of this._items)
            item.destroy();
        this._items = [];
    }

    _add() {
        const settings = Main.panel.statusArea.quickSettings;
        const power = settings?._system?._systemItem?.menu ?? null;
        if (power === null && this._tries++ < WAIT_TRIES) {
            this._timeout = GLib.timeout_add(GLib.PRIORITY_DEFAULT, WAIT_MS, () => {
                this._timeout = 0;
                this._add();
                return GLib.SOURCE_REMOVE;
            });
            return;
        }
        const menu = power ?? settings?.menu ?? null;
        if (menu === null)
            return;
        for (const [label, args] of ACTIONS) {
            this._items.push(menu.addAction(label, () => {
                Main.panel.closeQuickSettings();
                Gio.Subprocess.new(['pkexec', TOOL, ...args],
                    Gio.SubprocessFlags.NONE);
            }));
        }
    }
}
''',
    'usr/share/polkit-1/actions/com.oneplus.ace5pro.skyward-android.policy': '''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policyconfig PUBLIC
 "-//freedesktop//DTD PolicyKit Policy Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/PolicyKit/1/policyconfig.dtd">
<policyconfig>
  <vendor>OnePlus Ace 5 Pro</vendor>
  <action id="com.oneplus.ace5pro.skyward-android">
    <description>Start the installed Android system</description>
    <message>Authentication is required to switch systems</message>
    <defaults>
      <allow_any>no</allow_any>
      <allow_inactive>no</allow_inactive>
      <allow_active>yes</allow_active>
    </defaults>
    <annotate key="org.freedesktop.policykit.exec.path">/usr/local/sbin/skyward-android</annotate>
    <annotate key="org.freedesktop.policykit.exec.allow_gui">true</annotate>
  </action>
</policyconfig>
''',
}

WIFI_FIRMWARE = {
    'amss.bin': 'amss20.bin',
    'm3.bin': 'phy_ucode20.elf',
    'aux_ucode.bin': 'aux_ucode20.elf',
    'board.bin': 'bdwlan.elf',
    'regdb.bin': 'regdb.bin',
    'tmel.bin': 'tmel_peach_20.elf',
    'qdss_trace_config.bin': 'qdss_trace_config_v2.cfg',
}


def run(*command, **kwargs):
    return subprocess.run([str(value) for value in command], check=True, **kwargs)


def write(root, name, text, mode=0o644):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.parent.resolve().is_relative_to(root):
        raise ValueError(path)
    if path.is_symlink():
        path.unlink()
    path.write_text(text, encoding='utf-8')
    path.chmod(mode)


def stage_wifi_firmware(root):
    source = SOURCE / 'qcom-wifi'
    target = root / 'lib/firmware/ath12k/PEACH/hw2.0'
    target.mkdir(parents=True, exist_ok=True)
    for name, source_name in WIFI_FIRMWARE.items():
        path = source / source_name
        if not path.is_file():
            raise FileNotFoundError(path)
        shutil.copy2(path, target / name)


def stage_adsp_firmware(root):
    source = SOURCE / 'qcom-adsp'
    target = root / 'lib/firmware'
    files = sorted(path for path in source.glob('adsp*') if path.is_file())
    if not files:
        raise FileNotFoundError(source)
    target.mkdir(parents=True, exist_ok=True)
    for path in files:
        shutil.copy2(path, target / path.name)


def stage_gpu_firmware(root):
    shutil.copytree(SOURCE / 'qcom-gpu/qcom', root / 'lib/firmware/qcom',
                    dirs_exist_ok=True)


def stage_audio_topology(root):
    source = SOURCE / 'qcom-audio'
    target = root / 'lib/firmware/qcom/sm8750'
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / 'SM8750-MTP-tplg.bin', target / 'OnePlus Ace 5 Pro-tplg.bin')
    firmware = root / 'lib/firmware'
    shutil.copy2(source / 'sipa.bin', firmware / 'sipa.bin')
    base = root / 'usr/share/alsa/ucm2/Qualcomm/sm8750/MTP'
    if not (base / 'SM8750-MTP.conf').is_file():
        raise FileNotFoundError('SM8750 MTP UCM profile is missing')
    profile = root / 'usr/share/alsa/ucm2/Qualcomm/sm8750/OnePlus-Ace5Pro'
    card = (base / 'SM8750-MTP.conf').read_text()
    card = card.replace('/Qualcomm/sm8750/MTP/HiFi.conf',
                        '/Qualcomm/sm8750/OnePlus-Ace5Pro/HiFi.conf')
    card = re.sub(r'(?ms)^BootSequence \[.*?^\]\n', '', card)
    hifi = (base / 'HiFi.conf').read_text()
    hifi = hifi.replace('WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia2',
                        'SEC_MI2S_RX Audio Mixer MultiMedia2')
    hifi = re.sub(r'(?ms)^SectionDevice\."Mic" \{.*?^\}', '''SectionDevice."Mic" {
	Comment "Internal microphones"

	EnableSequence [
		cset "name='ADC1 MUX' CH1_AMIC1"
		cset "name='ADC1 Switch' 1"
		cset "name='ADC1_MIXER Switch' 1"
		cset "name='ADC1 Volume' 6"
		cset "name='ADC2 MUX' CH2_AMIC3"
		cset "name='ADC2 Switch' 1"
		cset "name='ADC2_MIXER Switch' 1"
		cset "name='ADC2 Volume' 6"
		cset "name='ADC4 MUX' CH4_AMIC5"
		cset "name='ADC4 Switch' 1"
		cset "name='ADC4_MIXER Switch' 1"
		cset "name='ADC4 Volume' 6"
		cset "name='TX0 MODE' ADC_LP"
		cset "name='TX1 MODE' ADC_LP"
		cset "name='TX2 MODE' ADC_NORMAL"
		cset "name='TX DEC0 MUX' SWR_MIC"
		cset "name='TX DEC1 MUX' SWR_MIC"
		cset "name='TX DEC2 MUX' SWR_MIC"
		cset "name='TX SMIC MUX0' SWR_MIC0"
		cset "name='TX SMIC MUX1' SWR_MIC1"
		cset "name='TX SMIC MUX2' SWR_MIC3"
		cset "name='TX_AIF1_CAP Mixer DEC0' 1"
		cset "name='TX_AIF1_CAP Mixer DEC1' 1"
		cset "name='TX_AIF1_CAP Mixer DEC2' 1"
		cset "name='DEC0 MODE' ADC_DEFAULT"
		cset "name='DEC1 MODE' ADC_DEFAULT"
		cset "name='DEC2 MODE' ADC_DEFAULT"
		cset "name='TX_DEC0 Volume' 84"
		cset "name='TX_DEC1 Volume' 84"
		cset "name='TX_DEC2 Volume' 84"
	]
	DisableSequence [
		cset "name='MBHC Switch' 0"
		cset "name='TX_AIF1_CAP Mixer DEC0' 0"
		cset "name='TX_AIF1_CAP Mixer DEC1' 0"
		cset "name='TX_AIF1_CAP Mixer DEC2' 0"
		cset "name='TX SMIC MUX0' ZERO"
		cset "name='TX SMIC MUX1' ZERO"
		cset "name='TX SMIC MUX2' ZERO"
		cset "name='ADC1_MIXER Switch' 0"
		cset "name='ADC1 MUX' CH1_AMIC_DISABLE"
		cset "name='ADC1 Switch' 0"
		cset "name='ADC2_MIXER Switch' 0"
		cset "name='ADC2 MUX' CH2_AMIC_DISABLE"
		cset "name='ADC2 Switch' 0"
		cset "name='ADC4_MIXER Switch' 0"
		cset "name='ADC4 MUX' CH4_AMIC_DISABLE"
		cset "name='ADC4 Switch' 0"
	]

	Value {
		CapturePCM "hw:${CardId},2"
	}
}''', hifi, count=1)
    unused = ('CapturePriority ', '/codecs/wsa883x/',
              '/codecs/qcom-lpass/wsa-macro/', 'MultiMedia4 Mixer VA_CODEC_DMA_TX_0')
    for name, content in [('OnePlus-Ace5Pro.conf', card), ('HiFi.conf', hifi)]:
        write(root, str(profile.relative_to(root)) + '/' + name,
              ''.join(line for line in content.splitlines(keepends=True)
                      if not any(value in line for value in unused)))
    ucm = root / 'usr/share/alsa/ucm2/conf.d/sm8750/OnePlus-Ace5Pro-hummer-24811.conf'
    ucm.parent.mkdir(parents=True, exist_ok=True)
    ucm.unlink(missing_ok=True)
    ucm.symlink_to('../../Qualcomm/sm8750/OnePlus-Ace5Pro/OnePlus-Ace5Pro.conf')
    write(root, 'etc/systemd/system/ace5pro-audio-ucm.service',
          '[Unit]\nRequires=dev-snd-controlC0.device\nAfter=dev-snd-controlC0.device\nBefore=display-manager.service\n'
          '[Service]\nType=oneshot\nExecStart=/usr/bin/alsaucm -c hw:0 -b /usr/lib/ace5pro/audio-ucm.batch\nRemainAfterExit=yes\n'
          '[Install]\nWantedBy=multi-user.target\n')
    write(root, 'etc/wireplumber/wireplumber.conf.d/51-ace5pro-ucm.conf',
          'monitor.alsa.rules = [\n'
          '  { matches = [ { device.name = "alsa_card.platform-sound" } ]\n'
          '    actions = { update-props = { api.alsa.use-ucm = true api.acp.auto-profile = true } } },\n'
          '  { matches = [ { node.name = "~alsa_output.platform-sound.pro-output-.*" }\n'
          '                { node.name = "~alsa_input.platform-sound.pro-input-.*" } ]\n'
          '    actions = { update-props = { audio.position = [ FL FR ] } } }\n'
          ']\n')
    wants = root / 'etc/systemd/system/multi-user.target.wants/ace5pro-audio-ucm.service'
    wants.parent.mkdir(parents=True, exist_ok=True)
    wants.unlink(missing_ok=True)
    wants.symlink_to('../ace5pro-audio-ucm.service')


def stage_bt_firmware(root):
    source = SOURCE / 'qcom-bt'
    target = root / 'lib/firmware/qca'
    files = sorted(path for path in source.glob('*') if path.is_file())
    if not files:
        raise FileNotFoundError(source)
    target.mkdir(parents=True, exist_ok=True)
    for path in files:
        shutil.copy2(path, target / path.name)


def sync_rootfs_kernel_payload(root, spec):
    root = Path(root)
    modules = Path(spec['modules']).resolve()
    if not modules.is_relative_to(OUTPUT):
        raise ValueError('Kernel modules must be staged inside out')
    release = spec['release']
    source = modules / 'lib/modules' / release
    modules_root = root / 'usr/lib/modules'
    if not source.is_dir() or modules_root.is_symlink():
        raise ValueError('Kernel module tree is incomplete')
    modules_root.mkdir(parents=True, exist_ok=True)
    target = modules_root / release
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)
    dependencies = {}
    for line in (source / 'modules.dep').read_text().splitlines():
        name, _, required = line.partition(':')
        dependencies[name.removeprefix('kernel/')] = [item.removeprefix('kernel/') for item in required.split()]
    required = {line.strip() for line in (SOURCE / 'init/rootfs-modules.txt').read_text().splitlines() if line.strip()}
    pending = list(required)
    while pending:
        name = pending.pop()
        if name not in dependencies:
            raise ValueError('Missing rootfs module: ' + name)
        for dependency in dependencies[name]:
            if dependency not in required:
                required.add(dependency)
                pending.append(dependency)
    target.mkdir(parents=True)
    for name in required:
        destination = target / 'kernel' / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / 'kernel' / name, destination)
    for name in ['modules.builtin', 'modules.builtin.modinfo']:
        shutil.copy2(source / name, target / name)
    order = (source / 'modules.order').read_text().splitlines()
    (target / 'modules.order').write_text(''.join(line + '\n' for line in order if line.removeprefix('kernel/') in required))
    write(root, 'etc/ace5pro-kernel-release', release + '\n')
    plymouth_theme = root / 'etc/alternatives/default.plymouth'
    if plymouth_theme.is_symlink() or plymouth_theme.exists():
        plymouth_theme.unlink()
    plymouth_theme.symlink_to('/usr/share/plymouth/themes/spinner/spinner.plymouth')
    for name, content in ROOTFS_FILES.items():
        write(root, name, content)
    stage_rootfs_tools(root)
    enable_shell_extension(root)
    stage_wifi_firmware(root)
    stage_adsp_firmware(root)
    stage_audio_topology(root)
    stage_bt_firmware(root)
    stage_gpu_firmware(root)
    package = root / 'tmp/mesa-sm8750.deb'
    shutil.copy2(BUILD / 'mesa/mesa-sm8750.deb', package)
    run('chroot', root, 'dpkg', '-i', '/tmp/mesa-sm8750.deb')
    package.unlink()
    run('depmod', '-b', root, release)


def provision(root, spec):
    ubuntu = spec['config']['ubuntu']
    settings = spec['config']['rootfs']
    run('tar', '--extract', '--gzip', '--file', spec['base'], '--directory', root,
        '--numeric-owner', '--same-owner', '--xattrs', '--xattrs-include=*')
    for directory in ['dev', 'proc', 'sys', 'run', 'tmp']:
        (root / directory).mkdir(exist_ok=True)
    mounts = []

    def mount(kind, target, options=None):
        args = ['mount', '-t', kind]
        if options:
            args += ['-o', options]
        run(*args, kind, root / target)
        mounts.append(root / target)

    def bind(source, target):
        (root / target).mkdir(parents=True, exist_ok=True)
        run('mount', '--bind', source, root / target)
        mounts.append(root / target)

    def chroot(*command, **kwargs):
        return run('chroot', root, '/usr/bin/env', 'DEBIAN_FRONTEND=noninteractive',
                   'LC_ALL=C.UTF-8', 'SYSTEMD_OFFLINE=1', *command, **kwargs)

    try:
        mount('tmpfs', 'dev', 'mode=0755')
        for name, major, minor, mode in [('null', 1, 3, 0o666), ('zero', 1, 5, 0o666),
                                       ('random', 1, 8, 0o666), ('urandom', 1, 9, 0o666),
                                       ('tty', 5, 0, 0o666)]:
            os.mknod(root / 'dev' / name, stat.S_IFCHR | mode, os.makedev(major, minor))
            (root / 'dev' / name).chmod(mode)
        (root / 'dev/pts').mkdir()
        (root / 'dev/shm').mkdir()
        mount('devpts', 'dev/pts', 'newinstance,ptmxmode=0666,mode=0620,gid=5')
        mount('tmpfs', 'dev/shm', 'mode=1777')
        for name, target in [('ptmx', 'pts/ptmx'), ('fd', '/proc/self/fd'),
                             ('stdin', '/proc/self/fd/0'), ('stdout', '/proc/self/fd/1'),
                             ('stderr', '/proc/self/fd/2')]:
            (root / 'dev' / name).symlink_to(target)
        mount('proc', 'proc', 'nosuid,nodev,noexec')
        mount('sysfs', 'sys', 'ro,nosuid,nodev,noexec')
        mount('tmpfs', 'run', 'mode=0755')
        archives = BUILD / 'apt-archives'
        apt_cache = root / 'var/cache/apt/archives'
        archives.mkdir(parents=True, exist_ok=True)
        bind(archives, 'var/cache/apt/archives')
        write(root, 'etc/resolv.conf', Path('/etc/resolv.conf').read_text())
        write(root, 'etc/ssl/certs/ca-certificates.crt',
              Path('/etc/ssl/certs/ca-certificates.crt').read_text())
        write(root, 'etc/apt/apt.conf.d/99-build-ca',
              'Acquire::https::CaInfo "/etc/ssl/certs/ca-certificates.crt";\n')
        write(root, 'usr/sbin/policy-rc.d', '#!/bin/sh\nexit 101\n', 0o755)
        write(root, 'etc/apt/sources.list', '')
        write(root, 'etc/apt/sources.list.d/ubuntu.sources',
              f'Types: deb\nURIs: {ubuntu["archive"]}\n'
              f'Suites: {ubuntu["suite"]} {ubuntu["suite"]}-updates {ubuntu["suite"]}-security\n'
              'Components: main restricted universe multiverse\nArchitectures: arm64\n'
              'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n')
        write(root, 'etc/apt/preferences.d/ace5pro-kernel',
              'Package: linux-image-* linux-headers-* linux-modules-* linux-generic* linux-virtual*\n'
              'Pin: version *\nPin-Priority: -1\n')
        write(root, 'etc/apt/preferences.d/no-snap',
              'Package: snapd gnome-software-plugin-snap firefox thunderbird chromium-browser chromium-chromedriver\n'
              'Pin: version *\nPin-Priority: -1\n')
        chroot('dpkg', '--print-architecture')
        chroot('apt', '-o', 'Acquire::Retries=3', '-o', 'Acquire::https::Timeout=20',
               '-o', 'APT::Update::Error-Mode=any', 'update')
        chroot('apt', '-y', '-o', 'Dpkg::Options::=--force-confold', 'install', *spec['packages'])
        chroot('dpkg', '--audit')
        chroot('update-ca-certificates', '--fresh')
        (root / 'etc/apt/apt.conf.d/99-build-ca').unlink()
        chroot('locale-gen', settings['locale'])
        chroot('update-locale', 'LANG=' + settings['locale'])
        write(root, 'etc/timezone', settings['timezone'] + '\n')
        (root / 'etc/localtime').unlink(missing_ok=True)
        (root / 'etc/localtime').symlink_to('/usr/share/zoneinfo/' + settings['timezone'])
        write(root, 'etc/hostname', settings['hostname'] + '\n')
        write(root, 'etc/hosts', '127.0.0.1 localhost\n127.0.1.1 ' + settings['hostname'] +
              '\n::1 localhost ip6-localhost ip6-loopback\n')
        write(root, 'etc/fstab', f'UUID={settings["uuid"]} / ext4 defaults,noatime,x-systemd.growfs,errors=remount-ro 0 1\n')
        write(root, 'etc/crypttab', '')
        write(root, 'etc/machine-id', '')
        write(root, 'etc/ace5pro-kernel-release', spec['release'] + '\n')
        for name, content in ROOTFS_FILES.items():
            write(root, name, content)
        stage_rootfs_tools(root)
        enable_shell_extension(root)
        for name in ['etc/systemd/system-generators/systemd-gpt-auto-generator',
                     'etc/systemd/system/udisks2.service',
                     'etc/systemd/system/systemd-pstore.service']:
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.unlink(missing_ok=True)
            destination.symlink_to('/dev/null')
        run('systemctl', '--root', root, 'set-default', 'graphical.target')
        chroot('passwd', '-l', 'root')
        for path in (root / 'var/lib/apt/lists').iterdir():
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        (root / 'usr/sbin/policy-rc.d').unlink()
        (root / 'etc/resolv.conf').unlink()
        (root / 'etc/resolv.conf').symlink_to('../run/systemd/resolve/stub-resolv.conf')
        for path in (root / 'var/log').rglob('*'):
            if path.is_file() and not path.is_symlink():
                path.write_bytes(b'')
        (root / 'var/lib/dbus').mkdir(parents=True, exist_ok=True)
        (root / 'var/lib/dbus/machine-id').unlink(missing_ok=True)
        (root / 'var/lib/dbus/machine-id').symlink_to('/etc/machine-id')
        run('umount', apt_cache)
        mounts.remove(apt_cache)
        chroot('apt', 'clean')
    finally:
        for path in reversed(mounts):
            run('umount', path)


def make_image(root, spec):
    image = Path(spec['image'])
    manifest = Path(spec['package_manifest'])
    if image.parent.resolve() != manifest.parent.resolve() or image.exists():
        raise ValueError('Rootfs image and package manifest must share a new output directory')
    result = run('chroot', root, 'dpkg-query', '-W',
                 '-f=${binary:Package}\t${Version}\t${Architecture}\n',
                 capture_output=True, text=True)
    if any(line.split('\t')[0].split(':')[0] in ['snapd', 'gnome-software-plugin-snap']
           for line in result.stdout.splitlines()):
        raise ValueError('Unexpected Snap package in rootfs')
    manifest.write_text(result.stdout)
    used = int(subprocess.check_output(['du', '-sx', '-B1', str(root)], text=True).split()[0])
    size = ((used * 5 // 4 + 1024 ** 3 + 256 * 1024 ** 2 - 1) // (256 * 1024 ** 2)) * (256 * 1024 ** 2)
    settings = spec['config']['rootfs']
    with image.open('xb') as output:
        output.truncate(size)
    run('mkfs.ext4', '-q', '-b', '4096', '-m', '0', '-U', settings['uuid'],
        '-L', settings['label'], '-E', 'lazy_itable_init=0,lazy_journal_init=0', '-d', root, image)
    result = run('e2fsck', '-fn', image, capture_output=True, text=True)
    image.with_suffix('.fsck.txt').write_text(result.stdout + result.stderr)
    if (image.stat().st_uid, image.stat().st_gid) != (spec['uid'], spec['gid']):
        os.chown(image, spec['uid'], spec['gid'])
    image.chmod(0o644)


def prepare_rootfs(spec_path):
    if os.geteuid() != 0:
        raise SystemExit('Run through build.py')
    spec = json.loads(spec_path.read_text())
    root = Path(spec['root']).resolve()
    if not root.is_relative_to(BUILD) or not root.name.startswith('ubuntu-'):
        raise ValueError('Rootfs must be a cache directory inside out')
    if spec['reuse']:
        if not root.is_dir():
            raise FileNotFoundError(root)
    else:
        root.mkdir(parents=True, exist_ok=True)
        # The chroot's / must be root's, or polkit's postinst refuses the tree.
        os.chown(root, 0, 0)
        provision(root, spec)
    sync_rootfs_kernel_payload(root, spec)
    make_image(root, spec)


def cpio_entry(name, mode, data, ino):
    name_bytes = name.encode()
    fields = [
        0x070701,
        ino,
        mode,
        0,
        0,
        1,
        0,
        len(data),
        0,
        0,
        0,
        0,
        len(name_bytes) + 1,
        0,
    ]
    header = b"070701" + b"".join(f"{field:08x}".encode() for field in fields[1:])
    record = header + name_bytes + b"\0"
    record += b"\0" * ((-len(record)) % 4)
    record += data
    return record + b"\0" * ((-len(record)) % 4)


def make_cpio(root):
    entries = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if path.is_dir():
            mode |= stat.S_IFDIR
            data = b""
        elif path.is_file():
            mode |= stat.S_IFREG
            data = path.read_bytes()
        else:
            raise ValueError(f"unsupported initramfs entry: {path}")
        entries.append((relative, mode, data))
    output = bytearray()
    for index, (name, mode, data) in enumerate(entries, 1):
        output.extend(cpio_entry(name, mode, data, index))
    output.extend(cpio_entry("TRAILER!!!", 0, b"", len(entries) + 1))
    return bytes(output)


ANDROID_BOOT_MAGIC = b'ANDROID!'
ANDROID_BOOT_HEADER_SIZE = 1584
ANDROID_BOOT_PAGE = 4096
# The OS version the phone's current init_boot carries (PKR110_17.0.0.102).
ANDROID_OS_VERSION = 0x220001AB
ANDROID_BOOT_CMDLINE = (
    'console=tty0 rdinit=/init loglevel=8 ignore_loglevel log_buf_len=4M '
    'cpuidle.off=1 clk_ignore_unused pd_ignore_unused '
    'regulator_ignore_unused fw_devlink=permissive '
    'ufshcd_core.use_mcq_mode=0 efi=noruntime acpi=off '
    'nokaslr earlycon keep_bootcon'
)

def android_boot_image(kernel, ramdisk, cmdline, os_version=0):
    encoded = cmdline.encode('ascii')
    if len(encoded) >= 1536:
        raise ValueError('Android boot image cmdline is longer than 1535 bytes')
    header = bytearray(ANDROID_BOOT_HEADER_SIZE)
    struct.pack_into('<8sIIII', header, 0, ANDROID_BOOT_MAGIC, len(kernel),
                     len(ramdisk), os_version, ANDROID_BOOT_HEADER_SIZE)
    struct.pack_into('<I', header, 40, 4)
    header[44:44 + len(encoded)] = encoded
    output = bytearray(header)
    output.extend(bytes((-len(output)) % ANDROID_BOOT_PAGE))
    output.extend(kernel)
    if ramdisk:
        output.extend(bytes((-len(output)) % ANDROID_BOOT_PAGE))
        output.extend(ramdisk)
    return bytes(output)


def validate_build_id(build_id):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,62}', build_id):
        raise ValueError('Build ID must be ASCII [A-Za-z0-9._-], up to 63 characters')


def digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()

def save_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')

def rootfs_cache():
    return ROOTFS_CACHE


def kernel_output(path):
    output = path.expanduser().resolve()
    if not output.is_relative_to(BUILD.resolve()) or output == BUILD.resolve():
        raise ValueError('Kernel --out must be a subdirectory inside this repository\'s out directory')
    return output


def build_kernel(output, jobs):
    output = kernel_output(output)
    output.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.setdefault('KBUILD_BUILD_USER', 'hummer')
    environment.setdefault('KBUILD_BUILD_HOST', 'builder')
    environment.setdefault('KBUILD_BUILD_TIMESTAMP', '2026-10-09 00:00:00 +0000')
    environment.setdefault('KBUILD_BUILD_VERSION', '1')
    command = ['make', '-C', str(ROOT), 'O=' + str(output), 'ARCH=arm64',
               'LLVM=1', 'LLVM_IAS=1', 'LOCALVERSION=']
    if not (output / '.config').is_file():
        run(*command, 'oneplus_ace5_pro_defconfig', env=environment)
    run(*command, 'olddefconfig', env=environment)
    run(*command, '-j' + str(jobs), 'Image', 'modules',
        'qcom/sm8750-oneplus-hummer.dtb', env=environment)
    print('Kernel:', output / 'arch/arm64/boot/Image', flush=True)
    print('DTB:', output / 'arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer.dtb', flush=True)
    print('Modules:', output / 'modules.order', flush=True)


def build_images(args):
    reuse = args.rootfs is not None
    build_dir = BUILD
    out_dir = OUTPUT
    artifact_root = args.destination.expanduser().resolve() if args.destination else out_dir
    downloads = build_dir / 'downloads'
    downloads.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    artifact_root.mkdir(parents=True, exist_ok=True)
    config = tomllib.loads((ROOT / 'cfg.toml').read_text())
    uuid.UUID(config['rootfs']['uuid'])
    if config['ubuntu']['version'] != '26.10' or config['ubuntu']['suite'] != 'stonking':
        raise ValueError('This configuration targets Ubuntu 26.10 stonking')
    inputs = {name: (ROOT / value).resolve() for name, value in config['inputs'].items()}
    kernel = kernel_output(args.out or inputs['kernel'])
    inputs['kernel'] = kernel
    if not args.no_rootfs:
        build_kernel(kernel, args.jobs)
    image = kernel / 'arch/arm64/boot/Image'
    dtb = kernel / 'arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer.dtb'
    release = (kernel / 'include/config/kernel.release').read_text().strip()
    if not re.fullmatch(r'[A-Za-z0-9._+-]+', release):
        raise ValueError('Invalid kernel release')
    tools = ['depmod', 'modinfo', 'llvm-strip', 'aarch64-linux-gnu-gcc']
    if not args.no_rootfs:
        tools += ['sudo', 'unshare', 'tar', 'gpgv', 'mkfs.ext4', 'e2fsck',
                  'qemu-aarch64', 'img2simg']
    missing = [name for name in tools if shutil.which(name) is None]
    if missing:
        raise ValueError('Missing dependencies: ' + ', '.join(missing))
    if not args.no_rootfs:
        registration = Path('/proc/sys/fs/binfmt_misc/qemu-aarch64')
        if not registration.is_file() or 'enabled' not in registration.read_text() or 'F' not in registration.read_text().split('flags:')[-1].splitlines()[0]:
            raise ValueError('Enable qemu-user-binfmt with the F flag before building')
        subprocess.run(['sudo', '-v'], check=True)
    for path in [image, dtb]:
        if not path.is_file():
            raise FileNotFoundError(path)
    if dtb.stat().st_size > 512 * 1024:
        raise ValueError('Device tree is larger than the built-in copy in the kernel')
    kernel_config = (kernel / '.config').read_text()
    for option in ['CONFIG_EXT4_FS=y', 'CONFIG_BUILTIN_DTB=y', 'CONFIG_EFI_PARTITION=y']:
        if option not in kernel_config.splitlines():
            raise ValueError('Kernel missing ' + option)
    packages = ['sudo', 'curl', 'iputils-ping', 'systemd-resolved', 'systemd-timesyncd',
                'openssh-server',
                'ubuntu-desktop',
                'language-pack-zh-hans', 'language-pack-gnome-zh-hans',
                'fonts-noto-cjk']
    build_id = args.build_id or datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    validate_build_id(build_id)
    output = artifact_root / build_id.lower()
    output.mkdir(parents=True, exist_ok=False)
    work = output / 'work'
    work.mkdir()
    log = (output / 'build.log').open('w')
    def run(*command, **kwargs):
        log.write('\n$ ' + ' '.join(str(value) for value in command) + '\n')
        log.flush()
        command = [str(value) for value in command]
        sys.stdout.flush()
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              bufsize=0, **kwargs) as process:
            while chunk := os.read(process.stdout.fileno(), 65536):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                log.buffer.write(chunk)
                log.buffer.flush()
            result = process.wait()
        if result:
            raise subprocess.CalledProcessError(result, command)
        return subprocess.CompletedProcess(command, result)
    def stage(message):
        print(message, flush=True)
    stage(f'{build_id}: {output}\nBuild log: {output / "build.log"}')
    try:
        ubuntu = config['ubuntu']
        base = downloads / ubuntu['base_file']
        if not reuse and not args.no_rootfs:
            stage('Verifying the official Ubuntu Base archive')
            for name in ['SHA256SUMS', 'SHA256SUMS.gpg', ubuntu['base_file']]:
                path = downloads / name
                if not path.exists():
                    temporary = path.with_name(path.name + '.part')
                    with urllib.request.urlopen(ubuntu['base_url'] + name, timeout=60) as source, temporary.open('wb') as target:
                        shutil.copyfileobj(source, target)
                    temporary.replace(path)
            # 26.04 ships the cdimage key under /etc/apt/trusted.gpg.d;
            # 26.10 ships it under /usr/share/keyrings.
            keyring = next((path for path in (
                Path('/usr/share/keyrings/ubuntu-cdimage-keyring.gpg'),
                Path('/etc/apt/trusted.gpg.d/ubuntu-keyring-2012-cdimage.gpg'),
            ) if path.is_file()), None)
            if keyring is None:
                raise ValueError('ubuntu-keyring provides no cdimage keyring')
            run('gpgv', '--keyring', keyring,
                downloads / 'SHA256SUMS.gpg', downloads / 'SHA256SUMS')
            sums = {}
            for line in (downloads / 'SHA256SUMS').read_text().splitlines():
                checksum, filename = line.split(maxsplit=1)
                sums[filename.lstrip('*')] = checksum
            if digest(base) != ubuntu['base_sha256'] or sums.get(base.name) != ubuntu['base_sha256']:
                raise ValueError('Ubuntu Base checksum mismatch')
        stage('Checking and staging matching kernel modules')
        module_paths = [str(Path(name).with_suffix('.ko')) for name in
                        (kernel / 'modules.order').read_text().splitlines()]
        module_hashes = {}
        for name in module_paths:
            if not (kernel / name).resolve().is_relative_to(kernel) or not name.endswith('.ko'):
                raise ValueError('Invalid module path: ' + name)
            module_hashes[name] = digest(kernel / name)
        early_modules = (SOURCE / 'init/modules.txt').read_text().splitlines()
        for name in early_modules:
            if name not in module_hashes:
                raise ValueError('Missing early module: ' + name)
            magic = subprocess.check_output(['modinfo', '-F', 'vermagic', str(kernel / name)], text=True).split()[0]
            if magic != release:
                raise ValueError('Kernel/module version mismatch: ' + name)
        staged_module_paths = early_modules if args.no_rootfs else module_paths
        staged_module_hashes = {name: module_hashes[name] for name in staged_module_paths}
        module_key = hashlib.sha256(json.dumps([release, staged_module_hashes], sort_keys=True).encode()).hexdigest()
        modules = out_dir / ('modules-' + module_key[:16] + ('-boot' if args.no_rootfs else ''))
        if not (modules / 'ready').exists():
            if modules.exists():
                shutil.rmtree(modules)
            module_root = modules / 'lib/modules' / release
            batch = []
            for name in staged_module_paths:
                target = module_root / 'kernel' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(kernel / name, target)
                batch.append(target)
                if len(batch) == 128:
                    run('llvm-strip', '--strip-debug', *batch)
                    batch.clear()
            if batch:
                run('llvm-strip', '--strip-debug', *batch)
            for name in ['modules.builtin', 'modules.builtin.modinfo']:
                shutil.copy2(kernel / name, module_root / name)
            (module_root / 'modules.order').write_text(''.join('kernel/' + name + '\n' for name in staged_module_paths))
            run('depmod', '-b', modules, release)
            (modules / 'ready').write_text(module_key)
        if args.rootfs:
            root_cache = args.rootfs.resolve()
        else:
            root_cache = rootfs_cache()
        if not root_cache.is_relative_to(build_dir):
            raise ValueError('Rootfs cache must be inside out')
        if args.no_rootfs:
            stage('Building boot only; no rootfs cache required')
        else:
            run(sys.executable, SOURCE / 'mesa/build.py')
            root_cache.mkdir(parents=True, exist_ok=True)
            spec = {'config': config, 'base': str(base), 'root': str(root_cache),
                    'modules': str(modules), 'release': release, 'packages': packages,
                    'package_manifest': str(output / 'packages.tsv'), 'image': str(output / 'rootfs.img'),
                    'reuse': reuse or (root_cache / 'var/lib/dpkg/status').is_file(),
                    'uid': os.getuid(), 'gid': os.getgid()}
            save_json(work / 'rootfs.json', spec)
            stage('Building Ubuntu Desktop in an isolated ARM64 chroot; this can take a while' if not reuse else
                  f'Reusing rootfs cache {root_cache}; syncing kernel modules')
            run('sudo', '-n', '--preserve-env=http_proxy,https_proxy,no_proxy,HTTP_PROXY,HTTPS_PROXY,NO_PROXY',
                'unshare', '--mount', '--pid', '--fork', '--mount-proc',
                sys.executable, '-u', '-B', Path(__file__).resolve(), '--prepare-rootfs', work / 'rootfs.json')
        stage('Building initramfs for a persistent read-write UFS root')
        staging = work / 'initramfs'
        for name in ['dev', 'proc', 'sys', 'run', 'tmp', 'modules', 'reference', 'lib']:
            (staging / name).mkdir(parents=True, exist_ok=True)
        for name, target in [('init', 'init'), ('probe', 'hardware-probe')]:
            run('aarch64-linux-gnu-gcc', '-static', '-Os', '-s', '-Wall', '-Wextra', '-Werror',
                '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                f'-DUBUNTU_ROOT_UUID="{config["rootfs"]["uuid"]}"',
                '-o', staging / target, SOURCE / 'init' / (name + '.c'))
        if not args.no_rootfs:
            run('qemu-aarch64', staging / 'init', '--check-root-image', output / 'rootfs.img')
        for name in early_modules:
            shutil.copy2(modules / 'lib/modules' / release / 'kernel' / name, staging / 'modules' / Path(name).name)
        (staging / 'modules/load-order').write_text(''.join(Path(name).name + '\n' for name in early_modules))
        shutil.copy2(SOURCE / 'init/disks.txt', staging / 'reference/disks.txt')
        initrd = output / 'initramfs.cpio.lz4'
        initrd.write_bytes(subprocess.run(
            ['lz4', '-l', '-9', '-f', '-'], input=make_cpio(staging),
            stdout=subprocess.PIPE, check=True).stdout)
        stage('Packing the kernel into boot.img and the initramfs into init_boot.img')
        (output / 'boot.img').write_bytes(android_boot_image(image.read_bytes(), b'', ANDROID_BOOT_CMDLINE))
        (output / 'init_boot.img').write_bytes(
            android_boot_image(b'', initrd.read_bytes(), '', os_version=ANDROID_OS_VERSION))
        if not args.no_rootfs:
            stage('Converting rootfs to Android sparse format for fastboot')
            run('img2simg', output / 'rootfs.img', output / 'rootfs-fastboot.img', '4096')
        files = ['boot.img', 'init_boot.img', 'initramfs.cpio.lz4']
        if not args.no_rootfs:
            files += ['rootfs.img', 'rootfs-fastboot.img', 'packages.tsv']
        checksums = {name: digest(output / name) for name in files}
        (output / 'SHA256SUMS').write_text(''.join(f'{value}  {name}\n' for name, value in checksums.items()))
        manifest = {
            'build_id': build_id, 'status': 'HOST_BUILT_HARDWARE_NOT_TESTED',
            'ubuntu': ubuntu, 'kernel-release': release, 'root_uuid': config['rootfs']['uuid'],
            'boot': {'image': 'boot.img', 'cmdline': ANDROID_BOOT_CMDLINE},
            'init_boot': {'image': 'init_boot.img', 'ramdisk': 'initramfs.cpio.lz4'},
            'root_mode': 'UFS ext4 read-write; persistent root filesystem',
            'root_auto_grow': True,
            'ufs_writes_enabled': True, 'esp_required': False,
            'kernel': {'path': str(image), 'sha256': digest(image)},
            'dtb': {'path': str(dtb), 'sha256': digest(dtb)},
            'modules': module_hashes if not args.no_rootfs else staged_module_hashes,
            'rootfs_cache': str(root_cache) if root_cache.is_dir() else None,
            'rootfs_built': not args.no_rootfs, 'outputs': checksums,
            'first_login': 'GNOME Initial Setup; no preset user or password'}
        if not args.no_rootfs:
            manifest['fastboot_image'] = 'rootfs-fastboot.img'
        save_json(output / 'manifest.json', manifest)
        shutil.rmtree(work)
        rootfs_targets = {}
        if args.no_rootfs:
            for name in ['rootfs.img', 'rootfs-fastboot.img']:
                link = out_dir / name
                if link.is_symlink():
                    target = link.resolve()
                    if target.is_file():
                        rootfs_targets[name] = os.path.relpath(target, out_dir)
        latest = out_dir / 'latest'
        latest.unlink(missing_ok=True)
        latest.symlink_to(os.path.relpath(output, out_dir), target_is_directory=True)
        link_names = ['boot.img', 'init_boot.img', 'initramfs.cpio.lz4', 'SHA256SUMS']
        if not args.no_rootfs:
            link_names += ['rootfs.img', 'rootfs-fastboot.img']
        for name in link_names:
            link = out_dir / name
            if link.is_symlink():
                link.unlink()
            if not link.exists():
                link.symlink_to('latest/' + name)
        for name, target in rootfs_targets.items():
            link = out_dir / name
            if link.is_symlink():
                link.unlink()
            if not link.exists():
                link.symlink_to(target)
        if args.no_rootfs:
            stage(f'Built: {output / "boot.img"}\nBuilt: {output / "init_boot.img"}\n'
                  f'No rootfs generated.\nNo phone operation performed.')
        else:
            stage(f'Built: {output / "boot.img"}\nBuilt: {output / "init_boot.img"}\n'
                  f'Built: {output / "rootfs.img"}\n'
                  f'Built: {output / "rootfs-fastboot.img"}\nNo phone operation performed.')
    finally:
        log.close()
def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='Build the OnePlus Ace 5 Pro Linux kernel and system images')
    parser.add_argument('-k', dest='kernel_only', action='store_true', help='build only the kernel, DTB and modules')
    parser.add_argument('--out', type=Path, metavar='DIR', help='kernel output directory (default: cfg.toml inputs.kernel, or out/kernel)')
    parser.add_argument('-j', '--jobs', type=int, default=min(os.cpu_count() or 1, 12))
    parser.add_argument('-b', '--build-id', help='image build identifier (default: current date and time)')
    parser.add_argument('-r', '--rootfs', type=Path, metavar='DIR', help='reuse a rootfs cache inside out')
    parser.add_argument('-nr', '--no-rootfs', action='store_true', help='reuse the existing kernel and build boot without generating rootfs')
    parser.add_argument('--prepare-rootfs', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('destination', nargs='?', type=Path, metavar='DESTINATION', help='image output parent (default: out)')
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error('--jobs must be positive')
    if args.kernel_only and (args.rootfs or args.no_rootfs or args.build_id or args.destination):
        parser.error('-k cannot be combined with image options')
    if args.prepare_rootfs and (args.kernel_only or args.out or args.rootfs or args.no_rootfs or args.build_id or args.destination):
        parser.error('--prepare-rootfs is an internal operation')
    return args


def main():
    args = parse_args()
    if args.prepare_rootfs:
        prepare_rootfs(args.prepare_rootfs)
        return
    BUILD.mkdir(parents=True, exist_ok=True)
    with (BUILD / 'build.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Another build is still running')
        if args.kernel_only:
            build_kernel(args.out or BUILD / 'kernel', args.jobs)
        else:
            build_images(args)


if __name__ == '__main__':
    main()
