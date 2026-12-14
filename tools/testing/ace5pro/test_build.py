#!/usr/bin/env python3
import contextlib
import importlib.util
import io
import json
import os
import re
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('ace5pro_build', ROOT / 'build.py')
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class BuildTests(unittest.TestCase):
    def test_argument_modes(self):
        args = build.parse_args([])
        self.assertFalse(args.kernel_only)
        self.assertFalse(args.no_rootfs)
        args = build.parse_args(['-nr', '-b', '26.11.1', 'out/releases'])
        self.assertTrue(args.no_rootfs)
        self.assertEqual(args.build_id, '26.11.1')
        self.assertEqual(args.destination, Path('out/releases'))
        self.assertTrue(build.parse_args(['-k', '--out', 'out/debug', '-j', '2']).kernel_only)
        self.assertEqual(build.parse_args(['-r', 'out/cache']).rootfs, Path('out/cache'))
        self.assertEqual(build.parse_args(['--prepare-rootfs', 'out/spec.json']).prepare_rootfs, Path('out/spec.json'))
        for argv in [['-j', '0'], ['-k', '-nr'], ['--kernel-only'], ['--images-only', '-nr'],
                     ['-k', '-r', 'out/cache'], ['-k', '-b', 'test'],
                     ['--prepare-rootfs', 'out/spec.json', '-nr']]:
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                build.parse_args(argv)

    def test_gitignore_order_and_rules(self):
        text = (ROOT / '.gitignore').read_text()
        groups = text.strip().split('\n\n')
        self.assertEqual(len(groups), 2)
        files, folders = [group.splitlines() for group in groups]
        self.assertFalse(any(line.startswith('#') for line in text.splitlines()))
        self.assertTrue(all(not line.endswith('/') for line in files))
        self.assertTrue(all(line.endswith('/') for line in folders))
        key = lambda line: (line.lstrip('!').lstrip('/').casefold(), line)
        self.assertEqual(files, sorted(set(files), key=key))
        self.assertEqual(folders, sorted(set(folders), key=key))
        ignored_paths = ['out/test.bin', 'dev/init/__pycache__/test.pyc',
                         'dev/init/generated.pyc', 'drivers/test.bin', 'drivers/test.elf']
        result = subprocess.run(['git', '-C', str(ROOT), 'check-ignore', '--stdin'],
                                input='\n'.join(ignored_paths), text=True, capture_output=True)
        self.assertEqual(result.stdout.splitlines(), ignored_paths)
        visible_paths = ['.gitignore', '.clang-format', 'kernel/time/timeconst.bc',
                         'tags/index', 'dev/qcom-gpu/qcom/gen80000_gmu.bin',
                         'dev/qcom-wifi/bdwlan.elf']
        result = subprocess.run(['git', '-C', str(ROOT), 'check-ignore', '--no-index', '--stdin'],
                                input='\n'.join(visible_paths), text=True, capture_output=True)
        self.assertEqual(result.stdout, '')

    def test_kernel_new_and_existing_config(self):
        with tempfile.TemporaryDirectory(dir=build.BUILD) as directory:
            output = Path(directory) / 'kernel'
            calls = []
            def fake_run(*command, **kwargs):
                calls.append((command, kwargs['env']))
            with patch.object(build, 'run', side_effect=fake_run), patch.dict(os.environ, {'KBUILD_BUILD_USER': 'test-user'}):
                build.build_kernel(output, 2)
                self.assertEqual([call[0][-1] for call in calls[:2]], ['oneplus_ace5_pro_defconfig', 'olddefconfig'])
                self.assertIn('-j2', calls[-1][0])
                self.assertIn('Image', calls[-1][0])
                self.assertIn('modules', calls[-1][0])
                self.assertEqual(calls[-1][1]['KBUILD_BUILD_USER'], 'test-user')
                output.joinpath('.config').write_text('CONFIG_TEST=y\n')
                calls.clear()
                build.build_kernel(output, 3)
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[0][0][-1], 'olddefconfig')
                self.assertEqual(output.joinpath('.config').read_text(), 'CONFIG_TEST=y\n')
            with self.assertRaises(ValueError):
                build.kernel_output(build.ROOT.parent / 'outside')
            with self.assertRaises(ValueError):
                build.kernel_output(build.BUILD)
            (Path(directory) / 'escape').symlink_to(build.ROOT.parent, target_is_directory=True)
            with self.assertRaises(ValueError):
                build.kernel_output(Path(directory) / 'escape/kernel')

    def test_ufs_disk_reference(self):
        rows = (ROOT / 'dev/init/disks.txt').read_text().splitlines()
        self.assertEqual(len(rows), 6)
        for row in rows:
            guid, capacity, block, name = row.split()
            self.assertRegex(guid, r'^[0-9a-f]{32}$')
            self.assertGreater(int(capacity), 0)
            self.assertEqual(int(block), 4096)
            self.assertEqual(int(capacity) % int(block), 0)
            self.assertRegex(name, r'^sd[a-z]$')

    def test_android_boot_images(self):
        cmdline = 'console=tty0 rdinit=/init'
        boot = build.android_boot_image(b'kernel-image', b'', cmdline)
        self.assertEqual(boot[:8], b'ANDROID!')
        kernel_size, ramdisk_size = struct.unpack_from('<II', boot, 8)
        self.assertEqual((kernel_size, ramdisk_size), (len(b'kernel-image'), 0))
        self.assertEqual(struct.unpack_from('<I', boot, 20)[0], 1584)
        self.assertEqual(struct.unpack_from('<I', boot, 40)[0], 4)
        self.assertEqual(boot[44:44 + len(cmdline)], cmdline.encode())
        self.assertEqual(boot[4096:4096 + kernel_size], b'kernel-image')
        init_boot = build.android_boot_image(b'', b'initramfs', '')
        kernel_size, ramdisk_size = struct.unpack_from('<II', init_boot, 8)
        self.assertEqual((kernel_size, ramdisk_size), (0, len(b'initramfs')))
        self.assertEqual(init_boot[4096:4096 + ramdisk_size], b'initramfs')
        for value in ['', '../bad', 'with space', 'x' * 64]:
            with self.assertRaises(ValueError):
                build.validate_build_id(value)

    def test_firmware_inputs_and_git_visibility(self):
        source = ROOT / 'dev'
        for line in (source / 'firmware.sha256').read_text().splitlines():
            checksum, name = line.split(maxsplit=1)
            self.assertEqual(build.digest(source / name), checksum, name)
        files = [str(path.relative_to(ROOT)) for path in source.rglob('*')
                 if path.is_file() and '__pycache__' not in path.parts]
        ignored = subprocess.run(['git', '-C', str(ROOT), 'check-ignore', '--stdin'],
                                 input='\n'.join(files), text=True, capture_output=True)
        self.assertEqual(ignored.stdout, '')
        self.assertFalse((source / 'qcom-wifi/pci.c').exists())
        self.assertFalse((source / 'qcom-gpu/android-sm8750.dtb').exists())
        self.assertFalse((ROOT / 'src').exists())
        self.assertFalse((source / 'bt-firmware').exists())
        self.assertFalse((source / 'qca').exists())
        self.assertFalse((source / 'wifi-wcn').exists())
        self.assertFalse((source / 'wifi-wcn-reference').exists())
        self.assertFalse((source / 'qcom-wifi/firmware').exists())
        self.assertEqual(sorted(path.name for path in source.glob('qcom-*')), ['qcom-adsp', 'qcom-audio', 'qcom-bt', 'qcom-gpu', 'qcom-wifi'])
        self.assertEqual(len(list((source / 'qcom-bt').iterdir())), 14)
        with tempfile.TemporaryDirectory(dir=build.BUILD) as directory:
            target = Path(directory)
            build.stage_wifi_firmware(target)
            build.stage_adsp_firmware(target)
            build.stage_gpu_firmware(target)
            build.stage_bt_firmware(target)
            for path in (source / 'qcom-bt').iterdir():
                self.assertEqual(build.digest(target / 'lib/firmware/qca' / path.name), build.digest(path))
            for name, original in build.WIFI_FIRMWARE.items():
                self.assertEqual(build.digest(target / 'lib/firmware/ath12k/PEACH/hw2.0' / name),
                                 build.digest(source / 'qcom-wifi' / original))

    def test_rootfs_guard_and_order(self):
        with tempfile.TemporaryDirectory(dir=build.BUILD) as directory:
            directory = Path(directory)
            spec_path = directory / 'spec.json'
            root = directory / 'ubuntu-test'
            spec = {'root': str(root), 'reuse': False}
            spec_path.write_text(json.dumps(spec))
            calls = []
            with patch.object(build.os, 'geteuid', return_value=0), \
                 patch.object(build.os, 'chown'), \
                 patch.object(build, 'provision', side_effect=lambda *a: calls.append('provision')), \
                 patch.object(build, 'sync_rootfs_kernel_payload', side_effect=lambda *a: calls.append('sync')), \
                 patch.object(build, 'make_image', side_effect=lambda *a: calls.append('image')):
                build.prepare_rootfs(spec_path)
                self.assertEqual(calls, ['provision', 'sync', 'image'])
                spec['reuse'] = True
                spec_path.write_text(json.dumps(spec))
                calls.clear()
                build.prepare_rootfs(spec_path)
                self.assertEqual(calls, ['sync', 'image'])
                spec['root'] = str(build.ROOT.parent / 'ubuntu-outside')
                spec_path.write_text(json.dumps(spec))
                with self.assertRaises(ValueError):
                    build.prepare_rootfs(spec_path)
            with patch.object(build.os, 'geteuid', return_value=1000), self.assertRaises(SystemExit):
                build.prepare_rootfs(spec_path)

    def test_dispatch_and_lock(self):
        with patch.object(build, 'build_kernel') as kernel, patch.object(build, 'build_images') as images:
            with patch.object(sys, 'argv', ['build.py', '-k']):
                build.main()
            kernel.assert_called_once()
            images.assert_not_called()
            with patch.object(sys, 'argv', ['build.py', '-nr']):
                build.main()
            self.assertTrue(images.call_args.args[0].no_rootfs)
            with (build.BUILD / 'build.lock').open('a') as lock:
                build.fcntl.flock(lock, build.fcntl.LOCK_EX | build.fcntl.LOCK_NB)
                with patch.object(sys, 'argv', ['build.py', '-k']), self.assertRaises(SystemExit):
                    build.main()

    def test_image_modes_without_network_or_root(self):
        for reuse in [False, True]:
            with self.subTest(reuse=reuse), tempfile.TemporaryDirectory(dir=build.BUILD) as directory:
                base = Path(directory)
                self.exercise_images(base, reuse)

    def exercise_images(self, base, reuse):
        out = base / 'out'
        out.mkdir()
        kernel = out / 'kernel'
        kernel.mkdir()
        for name, contents in {
            'arch/arm64/boot/Image': b'image',
            'arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer.dtb': b'dtb',
            'include/config/kernel.release': b'test-release\n',
            '.config': b'CONFIG_EXT4_FS=y\nCONFIG_BUILTIN_DTB=y\nCONFIG_EFI_PARTITION=y\n',
            'modules.order': b'drivers/test.o\n', 'drivers/test.ko': b'module',
            'modules.builtin': b'', 'modules.builtin.modinfo': b''}.items():
            path = kernel / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
        source = base / 'dev'
        (source / 'init').mkdir(parents=True)
        (source / 'init/modules.txt').write_text('drivers/test.ko\n')
        config = (ROOT / 'cfg.toml').read_text().replace('kernel = "out/kernel"', 'kernel = "' + str(kernel) + '"')
        downloads = out / 'downloads'
        downloads.mkdir()
        base_name = build.tomllib.loads(config)['ubuntu']['base_file']
        (downloads / base_name).write_bytes(b'base')
        base_hash = build.digest(downloads / base_name)
        (downloads / 'SHA256SUMS').write_text(base_hash + '  ' + base_name + '\n')
        (downloads / 'SHA256SUMS.gpg').write_bytes(b'signature')
        config = re.sub(r'^base_sha256 = .*$', 'base_sha256 = "' + base_hash + '"', config, flags=re.M)
        (base / 'cfg.toml').write_text(config)
        cache = out / 'ubuntu-rootfs'
        if reuse:
            cache.mkdir()
        commands = []
        def fake_command(command, **kwargs):
            command = [str(item) for item in command]
            commands.append(command)
            if '--prepare-rootfs' in command:
                spec_path = Path(command[-1])
                spec = json.loads(spec_path.read_text())
                self.assertEqual(spec['reuse'], reuse)
                self.assertTrue(Path(spec['root']).is_relative_to(out))
                self.assertEqual(Path(spec['modules']).parent, out)
                Path(spec['root']).mkdir(exist_ok=True)
                Path(spec['image']).write_bytes(b'rootfs')
                Path(spec['package_manifest']).write_text('test-package\t1\tarm64\n')
            elif command[0] == 'img2simg':
                Path(command[2]).write_bytes(b'sparse-rootfs')
            elif command[0] == 'lz4':
                return subprocess.CompletedProcess(command, 0, stdout=b'\x02\x21\x4c\x18')
            return subprocess.CompletedProcess(command, 0)
        class FakeProcess:
            def __init__(self, command, **kwargs):
                fake_command(command, **kwargs)
                read, write = os.pipe()
                os.close(write)
                self.stdout = os.fdopen(read, 'rb')
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stdout.close()
            def wait(self):
                return 0
        args = build.parse_args(['-b', 'full'] + (['-r', str(cache)] if reuse else []))
        binfmt = Path('/proc/sys/fs/binfmt_misc/qemu-aarch64')
        is_file = Path.is_file
        read_text = Path.read_text
        def fake_is_file(path):
            return True if path == binfmt else is_file(path)
        def fake_read_text(path, *a, **kw):
            return 'enabled\nflags: POF\n' if path == binfmt else read_text(path, *a, **kw)
        with patch.object(Path, 'is_file', fake_is_file), patch.object(Path, 'read_text', fake_read_text), \
             patch.multiple(build, ROOT=base, BUILD=out, OUTPUT=out, SOURCE=source, ROOTFS_CACHE=cache), \
             patch.object(build.shutil, 'which', return_value='/usr/bin/test'), \
             patch.object(build.subprocess, 'run', side_effect=fake_command), \
             patch.object(build.subprocess, 'Popen', FakeProcess), \
             patch.object(build.subprocess, 'check_output', return_value='test-release SMP'), \
             patch.object(build, 'build_kernel') as compile_kernel, \
             patch.object(build, 'make_cpio', return_value=b'cpio'), \
             patch.object(build, 'stage_wifi_firmware'), patch.object(build, 'stage_bt_firmware'), \
             patch.object(build, 'stage_gpu_firmware'), patch.object(build.shutil, 'copy2'):
            build.build_images(args)
            compile_kernel.assert_called_once()
            compile_kernel.reset_mock()
            manifest = json.loads((out / 'full/manifest.json').read_text())
            self.assertTrue(manifest['rootfs_built'])
            self.assertEqual(manifest['fastboot_image'], 'rootfs-fastboot.img')
            self.assertTrue((out / 'rootfs.img').is_file())
            previous_root = (out / 'rootfs.img').resolve()
            commands.clear()
            args = build.parse_args(['-nr', '-b', 'boot'])
            build.build_images(args)
            compile_kernel.assert_not_called()
            manifest = json.loads((out / 'boot/manifest.json').read_text())
            self.assertFalse(manifest['rootfs_built'])
            self.assertEqual((out / 'rootfs.img').resolve(), previous_root)
            self.assertEqual((out / 'latest').resolve(), out / 'boot')
            self.assertFalse(any('--prepare-rootfs' in command for command in commands))
            self.assertFalse(any(command[0] in ['sudo', 'gpgv', 'img2simg'] for command in commands))
            self.assertFalse((base / 'build').exists())


if __name__ == '__main__':
    build.BUILD.mkdir(parents=True, exist_ok=True)
    unittest.main(verbosity=2)
