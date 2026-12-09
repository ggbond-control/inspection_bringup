"""Split-workspace deployment contracts; isolated directories, no robot/system changes."""
import json
import os
from pathlib import Path
import importlib.util
import shutil
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from inspection_bringup import config_loader as cfg
from tools import cooperation_workspace as workspace


class CooperationWorkspace(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='cooperation workspace ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.task = self.root / 'task_ws'
        self.coop = self.root / 'cooperation_ws'
        self.config = self.task / 'src/inspection_bringup/config'
        shutil.copytree(ROOT / 'config', self.config, ignore=shutil.ignore_patterns('robot.yaml'))
        self.robot = {'model': 'x30', 'robot_id': 'TEST-A',
                      'system': {'cooperation': {'mode': 'coordination'}}}
        self.save_robot()
        self.env = dict(os.environ, INSPECTION_CONFIG_DIR=str(self.config))

    def save_robot(self):
        (self.config / 'robot.yaml').write_text(yaml.safe_dump(self.robot))

    def command(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'tools/cooperation_workspace.py'), *args,
                               '--workspace', str(self.coop), '--task-workspace', str(self.task)],
                              env=self.env, capture_output=True, text=True)

    def test_check_rejects_legacy_artifacts_and_nested_workspaces(self):
        workspace.check(self.coop, self.task)
        for area in ('src', 'build', 'install'):
            path = self.task / area / 'coordination_robot_agent'
            path.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'legacy cooperation'):
                workspace.check(self.coop, self.task)
            shutil.rmtree(path)
        with self.assertRaises(ValueError):
            workspace.check(self.task / 'cooperation_ws', self.task)

    def test_disabled_condition_needs_no_ros_workspace_or_sensor_packages(self):
        self.robot['system']['cooperation']['mode'] = 'disabled'
        self.save_robot()
        env = {k: v for k, v in self.env.items() if k not in ('AMENT_PREFIX_PATH', 'PYTHONPATH')}
        args = [sys.executable, str(ROOT / 'runtime/check_cooperation.py'),
                '--workspace', str(self.coop), '--task-workspace', str(self.task)]
        result = subprocess.run(args, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.robot['system']['cooperation']['mode'] = 'coordination'
        self.save_robot()
        result = subprocess.run(args, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 255, result.stderr)
        self.assertIn('build cooperation_ws first', result.stderr)
        self.robot['system']['cooperation']['mode'] = 'typo'
        self.save_robot()
        result = subprocess.run(args, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 255)

    def test_manifest_contains_only_device_packages_and_main_branches(self):
        entries = yaml.safe_load((ROOT / 'config/cooperation_deps.repos').read_text())['repositories']
        self.assertEqual(set(entries), {'src/' + name for name in workspace.PACKAGES})
        self.assertEqual(len(entries), 10)
        for name, entry in entries.items():
            self.assertEqual(entry['main_branch'], 'main')
            self.assertEqual(entry['url'], 'https://github.com/ggbond-control/' + name[4:] + '.git')
            self.assertNotIn('version', entry)

    def test_swarm_has_one_data_root_and_coordination_has_package_roots(self):
        config = cfg.load_config('system', config_dir=self.config, resolve=False)
        for package, (stack, section) in workspace.DATA_PACKAGES.items():
            if stack == 'coordination':
                path = config['cooperation'][stack][section]['data_root']
                self.assertTrue(path.endswith('/cooperation_ws/src/' + package + '/runtime'))
            else:
                self.assertNotIn('data_root', config['cooperation']['swarm'].get(section, {}))
        self.assertTrue(config['cooperation']['swarm']['data_root'].endswith(
            '/cooperation_ws/src/swarm_mission_coordinator/runtime'))

    def test_deb_prefix_condition_and_service_rendering(self):
        prefix = self.root / 'deb/cooperation'
        prefix.mkdir(parents=True)
        (prefix / 'local_setup.bash').write_text('# installed deb overlay\n')
        args = [sys.executable, str(ROOT / 'runtime/check_cooperation.py'),
                '--workspace', str(self.coop), '--task-workspace', str(self.task),
                '--install-prefix', str(prefix)]
        result = subprocess.run(args, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.robot['services'] = {'cooperation': {'install_prefix': str(prefix)}}
        self.save_robot()
        result = subprocess.run(['bash', str(ROOT / 'ops/manage_inspection_services.sh'), 'render'],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, output)
        wrapper = (output / 'wrappers/run_inspection_cooperation.sh').read_text()
        self.assertIn(str(prefix / 'local_setup.bash'), wrapper)
        self.assertNotIn('cooperation_ws/install/local_setup.bash', wrapper)
        unit = (output / 'systemd/inspection-cooperation.service').read_text()
        self.assertIn('--install-prefix', unit)
        (prefix / 'local_setup.bash').unlink()
        result = subprocess.run(args, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 255)
        self.assertIn('missing cooperation installation', result.stderr)

    def repo(self, name):
        path = self.task / 'src' / name
        path.mkdir()
        subprocess.run(['git', 'init', '-q', str(path)], check=True)
        (path / 'local.txt').write_text('keep uncommitted work')
        return path

    def test_migration_backs_up_state_git_and_config_and_archives_old_install(self):
        repo = self.repo('coordination_robot_election')
        data = repo / 'runtime'
        data.mkdir()
        (data / 'election_state.json').write_text('{"term": 17, "voted_for": "TEST-A"}')
        artifact = self.task / 'install/coordination_robot_election'
        artifact.mkdir(parents=True)
        (artifact / 'old.txt').write_text('old build')
        before = (self.config / 'robot.yaml').read_text()
        result = self.command('migrate', '--robot-id', 'TEST-A')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(repo.exists())
        self.assertEqual((self.config / 'robot.yaml').read_text(), before)
        args = ['migrate', '--robot-id', 'TEST-A', '--apply', '--tasks-stopped']
        # Process state is simulated; never query/stop host services.
        with patch.object(sys, 'argv', ['migration', *args, '--workspace', str(self.coop),
                                       '--task-workspace', str(self.task)]), \
                patch.object(workspace.subprocess, 'run', return_value=type('Result', (), {'stdout': 'inactive'})()), \
                patch.object(workspace.subprocess, 'check_output', side_effect=lambda cmd, **_: str(repo) if cmd[0] == 'git' else ''):
            workspace.main()
        self.assertFalse(repo.exists())
        self.assertTrue((self.coop / 'src/coordination_robot_election/.git').exists())
        self.assertEqual((self.coop / 'src/coordination_robot_election/local.txt').read_text(), 'keep uncommitted work')
        state = self.coop / 'src/coordination_robot_election/runtime/election_state.json'
        self.assertEqual(json.loads(state.read_text())['term'], 17)
        self.assertFalse(artifact.exists())
        backup, = (self.root / 'cooperation-backups').iterdir()
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        with tarfile.open(backup / 'before-migration.tar.gz') as archive:
            self.assertTrue(any(name.endswith('/.git/HEAD') for name in archive.getnames()))
        self.assertEqual(cfg.read_yaml(self.config / 'robot.yaml')['system']['cooperation']['coordination']['election']['data_root'], str(self.coop / 'src/coordination_robot_election/runtime'))
        workspace.check(self.coop, self.task)
        # Also support cleanup after a repository was already moved manually.
        artifact.mkdir(parents=True)
        (artifact / 'old.txt').write_text('leftover install')
        with patch.object(sys, 'argv', ['migration', *args, '--workspace', str(self.coop),
                                       '--task-workspace', str(self.task)]), \
                patch.object(workspace.subprocess, 'run', return_value=type('Result', (), {'stdout': 'inactive'})()), \
                patch.object(workspace.subprocess, 'check_output', return_value=''):
            workspace.main()
        self.assertFalse(artifact.exists())
        self.assertEqual(json.loads(state.read_text())['term'], 17)
        workspace.check(self.coop, self.task)

    def test_conflicts_fail_without_moving_or_rewriting(self):
        repo = self.repo('coordination_robot_agent')
        (self.coop / 'src/coordination_robot_agent').mkdir(parents=True)
        result = self.command('migrate', '--robot-id', 'TEST-A', '--apply', '--tasks-stopped')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(repo.exists())
        self.assertFalse((self.root / 'cooperation-backups').exists())

    def test_external_swarm_state_moves_to_its_package_runtime(self):
        repo = self.repo('swarm_consensus')
        old = self.root / 'old-swarm/TEST-A/consensus'
        old.mkdir(parents=True)
        (old / 'state.json').write_text('{"term": 23}')
        args = ['migration', 'migrate', '--robot-id', 'TEST-A', '--apply', '--tasks-stopped',
                '--swarm-data', str(self.root / 'old-swarm'), '--workspace', str(self.coop),
                '--task-workspace', str(self.task)]
        with patch.object(sys, 'argv', args), \
                patch.object(workspace.subprocess, 'run', return_value=type('Result', (), {'stdout': 'inactive'})()), \
                patch.object(workspace.subprocess, 'check_output', side_effect=lambda cmd, **kw: str(repo) if cmd[0] == 'git' else ''):
            workspace.main()
        self.assertFalse(repo.exists())
        state = self.coop / 'src/swarm_consensus/runtime/state.json'
        self.assertEqual(json.loads(state.read_text())['term'], 23)
        self.assertFalse(old.exists())

    def test_cooperation_builder_fetch_and_update_preserve_local_files(self):
        remote = self.root / 'remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', '--initial-branch=main', str(remote)], check=True)
        seed = self.root / 'seed'
        subprocess.run(['git', 'clone', '-q', str(remote), str(seed)], check=True)
        env = dict(self.env, GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                   GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')
        def publish(text):
            (seed / 'version.txt').write_text(text)
            for args in (['add', '.'], ['commit', '-qm', text], ['push', '-q', 'origin', 'main']):
                subprocess.run(['git', '-C', str(seed), *args], env=env, check=True)
        publish('first')
        manifest = self.root / 'test.repos'
        packages = [name for name in workspace.PACKAGES if name.startswith('coordination_')]
        manifest.write_text(yaml.safe_dump({'repositories': {f'src/{name}': {
            'type': 'git', 'url': str(remote), 'main_branch': 'main'} for name in packages}}))
        command = ['bash', str(ROOT / 'tools/build_cooperation.sh'), '--workspace-root', str(self.coop),
                   '--task-workspace', str(self.task), '--repos-file', str(manifest), '--no-branch-check']
        result = subprocess.run([*command, '--fetch-only'], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in packages:
            repo = self.coop / 'src' / name
            self.assertEqual(subprocess.check_output(
                ['git', '-C', str(repo), 'branch', '--show-current'], text=True).strip(), 'main')
            (repo / 'local.txt').write_text('preserve me')
        publish('second')
        result = subprocess.run([*command, '--update-only'], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in packages:
            repo = self.coop / 'src' / name
            self.assertEqual((repo / 'version.txt').read_text(), 'second')
            self.assertEqual((repo / 'local.txt').read_text(), 'preserve me')
        self.assertFalse((self.coop / 'build').exists())

    def test_missing_explicit_source_is_not_silently_migrated(self):
        result = self.command('migrate', '--robot-id', 'TEST-A', '--agent-data', str(self.root / 'missing'))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('directory does not exist', result.stderr)

    def test_custom_config_root_reaches_installed_condition_before_ros_setup(self):
        services = cfg.read_yaml(self.config / 'services.yaml')
        install = self.root / 'installed'
        services['service'].update(workspace_root=str(self.task), install_dir=str(install))
        services['cooperation']['workspace_root'] = str(self.coop)
        (self.config / 'services.yaml').write_text(yaml.safe_dump(services))
        self.robot['system']['cooperation']['mode'] = 'disabled'
        self.save_robot()
        result = subprocess.run(['bash', str(ROOT / 'ops/manage_inspection_services.sh'), 'render'],
                                env=self.env, text=True, capture_output=True, check=True)
        output = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, output)
        install.mkdir()
        shutil.copytree(ROOT / 'inspection_bringup', install / 'inspection_bringup')
        shutil.copy(output / 'wrappers/check_cooperation.py', install)
        command = ['python3', str(install / 'check_cooperation.py'), '--workspace', str(self.coop),
                   '--task-workspace', str(self.task)]
        check = subprocess.run(command, env=self.env, capture_output=True, text=True)
        self.assertEqual(check.returncode, 1, check.stderr)
        self.assertIn('Cooperation disabled by device configuration.', check.stdout)
        wrapper = (output / 'wrappers/run_inspection_cooperation.sh').read_text()
        self.assertLess(wrapper.index('export INSPECTION_CONFIG_DIR='), wrapper.index('python3 '))
        self.assertLess(wrapper.index('python3 '), wrapper.index('source /opt/ros/'))

    @unittest.skipUnless(importlib.util.find_spec('swarm_mission_coordinator'), 'optional swarm overlay is not installed')
    def test_swarm_launch_uses_exact_runtime_directory(self):
        from swarm_mission_coordinator.launching import device_nodes
        from launch import LaunchContext
        from launch_ros.actions import Node
        from launch_ros.utilities import evaluate_parameters
        root = self.coop / 'src/swarm_mission_coordinator/runtime'
        config = {'robot_id': 'TEST-A', 'data_root': str(root)}
        actions = device_nodes(config)
        nodes = [a for a in actions[0].get_sub_entities() if isinstance(a, Node)]
        self.assertEqual(len(nodes), 5)
        for node in nodes:
            params = evaluate_parameters(LaunchContext(), node._Node__parameters)[0]
            sections = {package: section for package, (stack, section) in workspace.DATA_PACKAGES.items()
                        if stack == 'swarm'}
            if node.node_package in sections:
                self.assertEqual(params['data_root'], str(root / sections[node.node_package]))
            if node.node_package == 'swarm_mission_coordinator':
                self.assertEqual(params['agent_data_root'], str(root / 'agent'))
                self.assertEqual(params['report_root'], str(root.parent / 'reports'))

    def test_swarm_start_checks_unmigrated_state(self):
        from inspection_bringup.cooperation import check_swarm_runtime

        runtime = self.coop / 'src/swarm_mission_coordinator/runtime'
        old = self.coop / 'src/swarm_consensus/runtime'
        old.mkdir(parents=True)
        (old / 'raft.json').write_text('{}')
        settings = {'robot_id': 'TEST-A', 'swarm': {'data_root': str(runtime)}}
        with self.assertRaisesRegex(ValueError, 'swarm_migrate_runtime'):
            check_swarm_runtime(settings, self.coop)
        runtime.mkdir(parents=True)
        (runtime / 'migration.json').write_text('{}')
        check_swarm_runtime(settings, self.coop)

    def test_service_units_ordering_and_separate_overlay(self):
        result = subprocess.run(['bash', str(ROOT / 'ops/manage_inspection_services.sh'), 'render'],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, output)
        unit = (output / 'systemd/inspection-cooperation.service').read_text()
        self.assertIn('BindsTo=inspection-system.service', unit)
        self.assertIn('PartOf=inspection-system.service', unit)
        self.assertIn('ExecCondition=', unit)
        self.assertNotIn('inspection-navigation.service', unit)
        system = (output / 'systemd/inspection-system.service').read_text()
        self.assertIn('inspection-cooperation.service', system)
        content = (output / 'wrappers/run_inspection_cooperation.sh').read_text()
        self.assertIn('cooperation_ws/install/local_setup.bash', content)
        self.assertNotIn('/install/setup.bash', content)
        for wrapper in (output / 'wrappers').glob('*.sh'):
            self.assertEqual(subprocess.run(['bash', '-n', str(wrapper)]).returncode, 0)
        content = (output / 'wrappers/run_inspection_system.sh').read_text()
        self.assertNotIn('cooperation_ws', content)
        self.assertIn('inspection_modules.launch.py', content)

    def test_service_install_uninstall_only_changes_selected_service(self):
        # Real file operations in a private deployment; never call host sudo/systemctl.
        package = self.root / 'bringup'
        for directory in ('ops', 'runtime', 'systemd', 'inspection_bringup'):
            shutil.copytree(ROOT / directory, package / directory)
        unit_dir, install = self.root / 'units', self.root / 'installed'
        unit_dir.mkdir()
        script = package / 'ops/manage_inspection_services.sh'
        script.write_text(script.read_text().replace(
            'SYSTEMD_DIR="/etc/systemd/system"', 'SYSTEMD_DIR=' + shlex.quote(str(unit_dir))))
        services = cfg.read_yaml(self.config / 'services.yaml')
        services['service']['install_dir'] = str(install)
        (self.config / 'services.yaml').write_text(yaml.safe_dump(services))
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        calls = self.root / 'systemctl.jsonl'
        (bin_dir / 'systemctl').write_text(
            '#!/usr/bin/python3\nimport json,sys\n'
            f'with open({str(calls)!r}, "a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n')
        (bin_dir / 'sudo').write_text('#!/bin/bash\nif [[ "$1" == -n ]]; then exit 0; fi\nexec "$@"\n')
        for command in bin_dir.iterdir():
            command.chmod(0o755)
        env = dict(self.env, PATH=str(bin_dir) + ':' + os.environ['PATH'])

        def run(action, *targets, expected=None):
            calls.write_text('')
            result = subprocess.run(['bash', str(script), action, *targets],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            selected = expected or targets or ('navigation', 'hardware', 'system', 'cooperation')
            label = 'installed' if action == 'install' else 'removed'
            self.assertIn(f'[{action}] {label}: ' + ' '.join(selected), result.stdout)
            return [json.loads(row) for row in calls.read_text().splitlines()]

        run('install', 'cooperation')
        check = subprocess.run([sys.executable, '-E', str(install / 'check_cooperation.py'), '--help'],
                               env=env, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        cooperation_unit = unit_dir / 'inspection-cooperation.service'
        cooperation_wrapper = install / 'run_inspection_cooperation.sh'
        original = cooperation_unit.read_bytes(), cooperation_wrapper.read_bytes()
        invoked = run('install', 'system')
        self.assertEqual(invoked, [['daemon-reload']])
        ready = subprocess.run([sys.executable, '-E', str(install / 'wait_for_system_ready.py'),
                                '--task-hub-enabled', 'false'], env=env, capture_output=True, text=True)
        self.assertEqual(ready.returncode, 0, ready.stderr)
        self.assertIn('TaskHub disabled; skipping readiness check', ready.stdout)
        self.assertEqual(original, (cooperation_unit.read_bytes(), cooperation_wrapper.read_bytes()))
        invoked = run('uninstall', 'system')
        self.assertEqual(invoked, [['disable', '--now', 'inspection-system.service'], ['daemon-reload']])
        self.assertFalse((unit_dir / 'inspection-system.service').exists())
        self.assertEqual(original, (cooperation_unit.read_bytes(), cooperation_wrapper.read_bytes()))
        run('install')
        self.assertEqual(len(list(unit_dir.glob('*.service'))), 4)
        invoked = run('uninstall', 'cooperation')
        self.assertEqual(invoked, [['disable', '--now', 'inspection-cooperation.service'], ['daemon-reload']])
        self.assertTrue((unit_dir / 'inspection-system.service').exists())
        self.assertFalse(cooperation_wrapper.exists())
        run('uninstall')
        self.assertFalse(list(unit_dir.glob('*.service')))
        self.assertFalse(list(install.glob('run_*.sh')))

        self.robot['services'] = {'hardware': {'enabled_on_boot': False, 'processes': []}}
        self.save_robot()
        invoked = run('install', expected=('navigation', 'system', 'cooperation'))
        self.assertEqual(invoked, [['daemon-reload']])
        self.assertFalse((unit_dir / 'inspection-hardware.service').exists())
        self.assertFalse((install / 'run_inspection_hardware.sh').exists())

        for action in ('install', 'start', 'restart', 'enable'):
            with self.subTest(action=action):
                calls.write_text('')
                result = subprocess.run(['bash', str(script), action, 'hardware'],
                                        env=env, capture_output=True, text=True, timeout=15)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('hardware.processes must contain at least one enabled process', result.stderr)
                self.assertEqual(calls.read_text(), '')

        calls.write_text('')
        result = subprocess.run(['bash', str(script), 'start'], env=env,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([json.loads(row) for row in calls.read_text().splitlines()],
                         [['start', 'inspection-navigation.service'], ['start', 'inspection-system.service']])

    def test_system_restart_waits_and_stops_on_errors(self):
        # Exercise the management script without touching host services or sudo.
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        calls = self.root / 'calls.jsonl'
        (bin_dir / 'systemctl').write_text(
            '#!/usr/bin/python3\nimport json,os,sys,time\n'
            f'with open({str(calls)!r}, "a") as f: f.write(json.dumps([sys.argv[1:],time.monotonic()])+"\\n")\n'
            'sys.exit(7 if sys.argv[1] == os.environ.get("FAIL_ACTION") else 0)\n')
        (bin_dir / 'sudo').write_text('#!/bin/bash\nif [[ "$1" == -n ]]; then exit 0; fi\nexec "$@"\n')
        for command in bin_dir.iterdir():
            command.chmod(0o755)
        env = dict(self.env, PATH=str(bin_dir) + ':' + os.environ['PATH'])
        for failure, expected in (('', ['stop', 'start']), ('stop', ['stop']),
                                  ('start', ['stop', 'start'])):
            with self.subTest(failure=failure):
                calls.write_text('')
                result = subprocess.run(['bash', str(ROOT / 'ops/manage_inspection_services.sh'),
                    'restart', 'system'], env=dict(env, FAIL_ACTION=failure),
                    capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 7 if failure else 0, result.stdout + result.stderr)
                recorded = [json.loads(row) for row in calls.read_text().splitlines()]
                self.assertEqual([args for args, _ in recorded],
                                 [[action, 'inspection-system.service'] for action in expected])
                if len(recorded) == 2:
                    self.assertGreaterEqual(recorded[1][1] - recorded[0][1], 3.0)

    def test_builder_uses_clean_underlay_and_reuses_install_for_selected_packages(self):
        # Actual ROS underlay and minimal installed interfaces; fake colcon only.
        prefix = self.task / 'install/inspection_interfaces'
        index = prefix / 'share/ament_index/resource_index/packages'
        index.mkdir(parents=True)
        (index / 'inspection_interfaces').touch()
        (self.task / 'install/local_setup.bash').write_text('export AMENT_PREFIX_PATH=' + shlex.quote(str(prefix)) + '\n')
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        log = self.root / 'build.json'
        builder = bin_dir / 'colcon'
        builder.write_text('#!/usr/bin/python3\nimport os, json, sys\nfrom pathlib import Path\n'
                           'if "list" in sys.argv:\n'
                           '    paths = sys.argv[sys.argv.index("--base-paths") + 1:sys.argv.index("--names-only")]\n'
                           '    for path in paths:\n'
                           '        print((Path(path) / "test_package_name").read_text().strip())\n'
                           '    sys.exit(0)\n'
                           f'Path({str(log)!r}).write_text(json.dumps(dict(args=sys.argv[1:], cwd=os.getcwd(), ament=os.environ.get("AMENT_PREFIX_PATH"), py=os.environ.get("PYTHONPATH"))))\n')
        builder.chmod(0o755)
        env = dict(self.env, PATH=str(bin_dir) + ':' + os.environ['PATH'], PYTHONPATH='/stale/cooperation', AMENT_PREFIX_PATH='/stale/task')
        entrypoint = ['bash', str(ROOT / 'tools/build_cooperation.sh'),
                      '--workspace-root', str(self.coop), '--task-workspace', str(self.task), '-j2']
        result = subprocess.run([*entrypoint, '--build-only', '--no-branch-check'], env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        command = json.loads(log.read_text())
        self.assertEqual(command['cwd'], str(self.coop))
        for package in workspace.PACKAGES:
            self.assertIn(package, command['args'])
        self.assertNotIn('/stale', command['ament'])
        self.assertNotIn('/stale', command['py'])
        self.assertIn('-DCMAKE_BUILD_TYPE=Release', command['args'])
        self.assertIn('-DBUILD_TESTING=OFF', command['args'])
        self.assertFalse((self.coop / 'src/build').exists())

        source = self.coop / 'src/swarm_protocol'
        source.mkdir()
        (source / 'test_package_name').write_text('protocol_package\n')
        own_install = self.coop / 'install'
        own_install.mkdir()
        (own_install / 'local_setup.bash').write_text(
            'export AMENT_PREFIX_PATH=' + shlex.quote(str(own_install)) + ':"$AMENT_PREFIX_PATH"\n')
        log.unlink()
        for mode in ('--plan', '--check'):
            with self.subTest(mode=mode):
                result = subprocess.run([*entrypoint, '--select', 'protocol_package', mode], env=env,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('--packages-select protocol_package', result.stdout)
                self.assertFalse(log.exists())
        for options, message in ((['--select', 'swarm_protocol'], 'not found'),
                                 (['--select', 'protocol_package', '--checkout', 'main'], 'cannot fetch or update')):
            with self.subTest(options=options):
                result = subprocess.run([*entrypoint, *options], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
                self.assertFalse(log.exists())

        result = subprocess.run([*entrypoint, '--select', 'protocol_package', '--select=protocol_package'],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        command = json.loads(log.read_text())
        self.assertEqual(command['args'][:5], ['build', '--base-paths', str(source),
                                              '--packages-select', 'protocol_package'])
        self.assertEqual(command['args'].count('protocol_package'), 1)
        self.assertIn('-DBUILD_TESTING=OFF', command['args'])
        self.assertEqual(command['ament'], f'{own_install}:{prefix}')


if __name__ == '__main__':
    unittest.main()
