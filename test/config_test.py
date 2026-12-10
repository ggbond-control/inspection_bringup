"""Configuration and deployment rendering tests; no ROS processes or hardware."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
from config_fixtures import package_environment, package_prefix

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from inspection_bringup import config_loader as cfg

GUARD_DEFAULTS = {
    'frequency': 50.0, 'health_timeout': 0.2, 'data_timeout': 0.3,
    'command_timeout': 0.2, 'rtk_max_speed': 0.4, 'rtk_max_yaw_rate': 0.4,
}
D1M_TRACKING_SHARED = {
    'tracking_mode': 'turn_feasible',
    'turn_forward_speed_samples': [0.0], 'turn_lateral_speed_samples': [0.5],
    'turn_lateral_zero_above_speed': 1.0,
    'turn_yaw_forward_speed_samples': [0.0, 1.0, 2.0],
    'turn_yaw_rate_samples': [1.5, 1.0, 0.5],
}
HEALTH_DEFAULTS = {
    'data_timeout': 0.3, 'rtk_max_age': 0.3,
    'max_position_sigma': 1.0, 'max_attitude_sigma_deg': 10.0,
    'max_position_speed_mps': 20.0,
    'lidar': {
        'min_points': 400, 'min_effective_points': 200,
        'min_inlier_ratio': 0.15, 'max_residual_rms': 0.25,
        'max_position_correction': 0.5, 'max_rotation_correction_deg': 5.0,
        'recovery_frames': 5,
    },
}


class Configuration(unittest.TestCase):
    def test_d1m_stair_capability_is_shared_and_configurable(self):
        self.robot(model='d1m')
        actual = cfg.read_yaml(cfg.load_config('navigation')['local_planner']['config'])
        shared = actual['/**']['ros__parameters']
        expected = {key: value for key, value in D1M_TRACKING_SHARED.items()
                    if key.startswith('turn_stair_')}
        self.assertEqual({key: shared[key] for key in expected}, expected)
        for name in ('localPlanner', 'pathFollower'):
            self.assertFalse(any(key.startswith('turn_stair_')
                                 for key in actual[name]['ros__parameters']))
        overrides = {'turn_stair_max_forward_speed': 0.6,
                     'turn_stair_max_lateral_speed': 0.2,
                     'turn_stair_max_yaw_rate': 0.35,
                     'turn_stair_gaits': [42]}
        self.robot(model='d1m', navigation={'local_planner': {'parameters': {
            '/**': {'ros__parameters': overrides}}}})
        actual = cfg.read_yaml(cfg.load_config('navigation')['local_planner']['config'])
        self.assertEqual({key: actual['/**']['ros__parameters'][key] for key in overrides}, overrides)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='inspection config ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'config'
        shutil.copytree(ROOT / 'config', self.root, ignore=shutil.ignore_patterns('robot.yaml'))
        self.prefix = package_prefix(self.temp.name)
        self.env = patch.dict(os.environ, package_environment(self.prefix),
                              INSPECTION_CONFIG_DIR=str(self.root))
        self.env.start()
        self.addCleanup(self.env.stop)

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return path

    def package_file(self, package, name, directory='config'):
        return str(self.prefix / 'share' / package / directory / name)

    def robot(self, **overrides):
        data = {'model': 'd1m', 'robot_id': 'D1M-001'}
        data.update(overrides)
        return self.write('robot.yaml', data)

    def run_script(self, name, *args):
        return subprocess.run(['bash', str(ROOT / 'ops' / name), *args],
                              text=True, capture_output=True, timeout=15)

    def test_no_robot_preserves_all_legacy_defaults(self):
        for module, filename in cfg.FILENAMES.items():
            with self.subTest(module=module):
                raw = cfg.read_yaml(self.root / filename)
                resolved = cfg.load_config(module)
                if module == 'system':
                    device = raw['sensor_gimbal'].pop('device')
                    streams = raw['live_stream'].pop('streams')
                    device_path = resolved['sensor_gimbal']['device_config_file']
                    streams_path = resolved['live_stream']['config_path']
                    self.assertEqual(cfg.read_yaml(device_path), {'/**': {'ros__parameters': device}})
                    self.assertEqual(cfg.read_yaml(streams_path), {'streams': streams})
                    raw['sensor_gimbal']['device_config_file'] = device_path
                    raw['live_stream']['config_path'] = streams_path
                if module == 'navigation':
                    for section, field, profile in [
                        ('slam', 'config', 'param_default_faster_lio.yaml'),
                        ('terrain', 'config', 'param_default_gridmapper_local.yaml'),
                        ('local_planner', 'config', 'param_default_local_planner.yaml'),
                        ('global_planner', 'config', 'param_default_multi_map_nav.yaml')]:
                        self.assertEqual(cfg.read_yaml(resolved[section][field]),
                                         cfg.read_yaml(self.root / 'navigation' / profile))
                        raw[section][field] = resolved[section][field]
                    self.assertEqual(resolved['nav_bridge']['config'], '')
                    self.assertEqual(resolved['livox']['config'], '')
                self.assertEqual(resolved, raw)

    def test_sensor_configs_merge_and_freeze_with_private_snapshots(self):
        self.write('models/d1m/system.yaml', {'sensor_gimbal': {'device': {
            'device_ip': '192.0.2.1', 'device_port': 9000}}})
        streams = [{'identifier': 'gimbal/vis', 'rtsp_url': 'rtsp://192.0.2.2/visible',
                    'enabled': False}]
        self.robot(system={'sensor_gimbal': {'device': {'device_ip': '192.0.2.2',
                                                        'password': 'local-secret'}},
                           'live_stream': {'streams': streams}})
        config = cfg.load_config('system')
        device_path = Path(config['sensor_gimbal']['device_config_file'])
        streams_path = Path(config['live_stream']['config_path'])
        device = cfg.read_yaml(device_path)['/**']['ros__parameters']
        self.assertEqual(device['device_ip'], '192.0.2.2')
        self.assertEqual(device['device_port'], 9000)
        self.assertEqual(device['password'], 'local-secret')
        self.assertEqual(device['hk_isapi_port'], 80)
        self.assertEqual(cfg.read_yaml(streams_path), {'streams': streams})
        for path in (device_path, streams_path):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        snapshot = cfg.write_snapshot(config, self.temp.name)
        self.robot(system={'sensor_gimbal': {'device': {'device_ip': '192.0.2.3'}},
                           'live_stream': {'streams': []}})
        self.assertEqual(cfg.load_config('system', snapshot), config)
        changed = cfg.load_config('system')
        self.assertEqual(cfg.read_yaml(changed['live_stream']['config_path']), {'streams': []})
        self.assertNotEqual(changed['sensor_gimbal']['device_config_file'], str(device_path))

    def test_sensor_explicit_files_override_inherited_inline_defaults(self):
        device = self.write('external-device.yaml', {'/**': {'ros__parameters': {'device_ip': 'external'}}})
        streams = self.write('external-streams.yaml', {'streams': []})
        self.robot(system={'sensor_gimbal': {'device_config_file': str(device)},
                           'live_stream': {'config_path': str(streams)}})
        config = cfg.load_config('system')
        self.assertEqual(config['sensor_gimbal']['device_config_file'], str(device))
        self.assertEqual(config['live_stream']['config_path'], str(streams))
        self.assertNotIn('device', config['sensor_gimbal'])
        self.assertNotIn('streams', config['live_stream'])

    def test_legacy_sensor_config_still_uses_module_defaults(self):
        path = self.write('legacy.yaml', {'sensor_gimbal': {'enable_gimbal': True},
                                          'live_stream': {'config_path': ''}})
        self.assertEqual(cfg.load_config('system', str(path)), cfg.read_yaml(path))

    def test_invalid_sensor_inline_config_fails_before_launch(self):
        for override, message in [
                ({'sensor_gimbal': {'device': None}}, 'sensor_gimbal.device'),
                ({'sensor_gimbal': {'device': {'device_port': True}}}, 'device_port'),
                ({'live_stream': {'streams': None}}, 'live_stream.streams'),
                ({'live_stream': {'streams': [{'identifier': 'vis'}]}}, 'rtsp_url'),
                ({'live_stream': {'streams': [{'identifier': 'vis', 'rtsp_url': 'rtsp://a',
                                               'enabled': 'false'}]}}, 'enabled')]:
            with self.subTest(override=override):
                self.robot(system=override)
                with self.assertRaisesRegex(ValueError, message):
                    cfg.load_config('system')

    def test_arrival_profiles_are_explicit_and_relaxed_for_every_model(self):
        for model in ('x30', 'd1m', 'cyvet', 'tank'):
            with self.subTest(model=model):
                self.robot(model=model)
                config = cfg.load_config('navigation')
                params = cfg.read_yaml(config['global_planner']['config'])['multi_map_nav_node']['ros__parameters']
                self.assertEqual(params['default_arrival_mode'], 'precise')
                self.assertNotIn('default_align_final_yaw', params)
                self.assertGreaterEqual(params['coarse_xy_tolerance'], params['normal_xy_tolerance'])
                self.assertGreaterEqual(params['coarse_yaw_tolerance'], params['normal_yaw_tolerance'])
                self.assertGreaterEqual(params['position_only_xy_tolerance'], params['normal_xy_tolerance'])

    def test_multi_map_nav_inline_overrides_keep_selected_plugin_and_shared_settings(self):
        self.robot(navigation={'global_planner': {'parameters': {'planner_server': {'ros__parameters': {
            'GridBased': {'cost_travel_multiplier': 4.0}}}}}})
        config = cfg.load_config('navigation')
        actual = cfg.read_yaml(config['global_planner']['config'])
        planner = actual['planner_server']['ros__parameters']['GridBased']
        self.assertEqual(planner['plugin'], 'smac_straight_planner::SmacStraightPlanner')
        self.assertEqual(planner['cost_travel_multiplier'], 4.0)
        self.assertEqual(planner['tolerance'], 0.1)
        self.assertIn('straightening', planner)

    def test_event_replanning_is_opt_in_and_uses_one_global_mode_field(self):
        for model in ('x30', 'd1m', 'cyvet', 'tank'):
            self.robot(model=model)
            config = cfg.load_config('navigation')
            params = cfg.read_yaml(config['global_planner']['config'])
            self.assertEqual(params['multi_map_nav_node']['ros__parameters']['global_replanning_mode'], 'periodic')
            self.assertEqual(params['multi_map_nav_node']['ros__parameters']['event_replan_server_timeout_ms'], 1000)
            self.robot(model=model, navigation={'global_planner': {'parameters': {
                'multi_map_nav_node': {'ros__parameters': {'global_replanning_mode': 'event_driven',
                                                         'event_replan_max_replans': 1,
                                                         'event_replan_server_timeout_ms': 1500}}}}})
            event = cfg.read_yaml(cfg.load_config('navigation')['global_planner']['config'])
            self.assertEqual(event['multi_map_nav_node']['ros__parameters']['global_replanning_mode'], 'event_driven')
            self.assertEqual(event['multi_map_nav_node']['ros__parameters']['event_replan_max_replans'], 1)
            self.assertEqual(event['multi_map_nav_node']['ros__parameters']['event_replan_server_timeout_ms'], 1500)
            self.assertEqual(event['bt_navigator'], params['bt_navigator'])
            self.assertEqual(event['planner_server'], params['planner_server'])
            self.assertEqual(event['global_costmap'], params['global_costmap'])

    def test_global_blockage_defaults_and_robot_overrides(self):
        for model_dir in sorted((self.root / 'models').iterdir()):
            if model_dir.is_dir():
                with self.subTest(model=model_dir.name):
                    self.robot(model=model_dir.name)
                    config = cfg.load_config('navigation')
                    params = cfg.read_yaml(config['global_planner']['config'])
                    policy = params['multi_map_nav_node']['ros__parameters']
                    self.assertIs(policy['global_blockage_replan'], False)
                    self.assertEqual(policy['global_blockage_confirm_sec'], 20.0)
                    self.assertEqual(policy['global_blockage_max_wait_sec'], 60.0)
                    self.assertEqual(policy['global_blockage_clear_mode'], 1)
                    self.assertEqual(policy['global_blockage_clear_sec'], 60.0)

        self.robot(model='d1m')
        config = cfg.load_config('navigation')
        expected = cfg.read_yaml(config['global_planner']['config'])
        overrides = {'global_blockage_replan': True, 'global_blockage_confirm_sec': 12.5,
                     'global_blockage_clear_mode': 2, 'global_blockage_clear_sec': 45.0}
        self.robot(model='d1m', navigation={'global_planner': {'parameters': {
            'multi_map_nav_node': {'ros__parameters': overrides}}}})
        config = cfg.load_config('navigation')
        actual = cfg.read_yaml(config['global_planner']['config'])
        expected['multi_map_nav_node']['ros__parameters'].update(overrides)
        self.assertEqual(actual, expected)
        self.assertEqual(actual['multi_map_nav_node']['ros__parameters']['global_replanning_mode'], 'periodic')

    def test_defaults_model_robot_merge_and_identity(self):
        self.write('models/d1m/system.yaml', {'mqtt': {'port': 2345}, 'modules': {'gas': False}})
        self.robot(system={'mqtt': {'host': 'unit-test.invalid'}})
        value = cfg.load_config('system')
        self.assertEqual(value['mqtt']['host'], 'unit-test.invalid')
        self.assertEqual(value['mqtt']['port'], 2345)
        self.assertEqual(value['mqtt']['sn'], 'D1M-001')
        self.assertEqual(value['cooperation']['robot_id'], 'D1M-001')
        self.assertFalse(value['modules']['gas'])
        self.assertTrue(value['modules']['charge'])

    def test_independent_identity_override(self):
        self.robot(system={'mqtt': {'sn': 'platform-device'}})
        value = cfg.load_config('system')
        self.assertEqual(value['mqtt']['sn'], 'platform-device')
        self.assertEqual(value['cooperation']['robot_id'], 'D1M-001')

    def test_device_description_merges_layers_replaces_lists_and_derives_identity(self):
        from inspection_bringup.device_description import device_status, device_status_snapshot
        import json
        self.write('models/d1m/system.yaml', {'device_status': {
            'Battery_RC': 500, 'Battery_RC_unit': 'Wh', 'nominal_speed_mps': 2.0,
            'capabilities': ['device', 'gas_sensor'],
            'subDevices': [{'identifier': 'gas_sensor', 'name': '气体传感器'}],
            'vendor': {'model_value': 1, 'override': 'model'}}})
        self.robot(system={'mqtt': {'sn': 'platform-device'}, 'device_status': {
            'capabilities': ['gimbal.vis'], 'subDevices': [],
            'vendor': {'override': 'robot'}}})
        config = cfg.load_config('system')
        status = device_status(config)
        self.assertEqual(status['version'], '0.1')
        self.assertEqual((status['Battery_RC'], status['Battery_RC_unit']), (500, 'Wh'))
        self.assertEqual(status['nominal_speed_mps'], 2.0)
        self.assertEqual(status['capabilities'], ['gimbal.vis'])
        self.assertEqual(status['subDevices'], [])
        self.assertEqual(status['vendor'], {'model_value': 1, 'override': 'robot'})
        self.assertEqual(status['sn'], 'platform-device')
        self.assertEqual(config['cooperation']['robot_id'], 'D1M-001')
        first = Path(device_status_snapshot(config))
        self.assertEqual(json.loads(first.read_text()), status)
        self.assertEqual(first.stat().st_mode & 0o777, 0o600)
        self.assertEqual(str(first), device_status_snapshot(config))
        config['device_status']['capabilities'] = []
        second = Path(device_status_snapshot(config))
        self.assertNotEqual(first, second)
        self.assertEqual(json.loads(first.read_text()), status)  # Old launch keeps its own snapshot.
        self.assertEqual(json.loads(second.read_text())['capabilities'], [])
        self.assertNotIn('sn', config['device_status'])

    def test_device_description_validates_even_without_cooperation(self):
        invalid = [None, [], {'body_size': 'M'}, {'climb_stairs': 'true'}, {'climb_stairs': 1}, {'capabilities': 'gas'}, {'capabilities': [' gas']},
                   {'nominal_speed_mps': False}, {'nominal_speed_mps': float('inf')},
                   {'Battery_RC': 0}, {'Battery_RC_unit': 'watts'},
                   {'Battery_RC': True}, {'sn': 'duplicate'},
                   {'subDevices': {}}, {'subDevices': [None]},
                   {'subDevices': [{'identifier': 'gimbal', 'supportStream': 'false'}]},
                   {'subDevices': [{'identifier': 'gimbal', 'subDevices': {}}]},
                   {'subDevices': [{'identifier': 'a'}, {'identifier': 'a'}]}]
        for value in invalid:
            with self.subTest(value=value):
                self.robot(system={'cooperation': {'mode': 'disabled'}, 'device_status': value})
                with self.assertRaises(ValueError):
                    cfg.load_config('system')

    def test_explicit_system_and_supervisor_snapshot_preserve_description(self):
        from inspection_bringup.device_description import device_status, device_status_snapshot
        import json
        standalone = self.write('custom.yaml', {'mqtt': {'sn': 'STANDALONE'}, 'device_status': {
            'capabilities': [], 'subDevices': [], 'nominal_speed_mps': 0.5,
            'Battery_RC': None, 'Battery_RC_unit': None}})
        config = cfg.load_config('system', str(standalone))
        snapshot = cfg.write_snapshot(config, self.temp.name)
        reloaded = cfg.load_config('system', snapshot)
        self.assertEqual(device_status(reloaded), device_status(config))
        self.assertEqual(device_status(reloaded)['sn'], 'STANDALONE')
        self.assertNotIn('Battery_RC', device_status(reloaded))
        path = device_status_snapshot(reloaded)
        self.assertEqual(json.loads(Path(path).read_text()), device_status(reloaded))

    def test_false_zero_empty_list_and_empty_string_are_preserved(self):
        self.robot(system={'modules': {'gas': False}, 'mqtt': {'port': 0, 'password': ''},
                           'cooperation': {'swarm': {'coordinator': {'media_roots': []}}}})
        value = cfg.load_config('system')
        self.assertIs(value['modules']['gas'], False)
        self.assertEqual(value['mqtt']['port'], 0)
        self.assertEqual(value['mqtt']['password'], '')
        self.assertEqual(value['cooperation']['swarm']['coordinator']['media_roots'], [])

    def test_lists_replace_instead_of_append(self):
        self.robot(navigation={'bringup': {'modes': {'nav': {'sequence': ['nav_bridge']}}}})
        self.assertEqual(cfg.load_config('navigation')['bringup']['modes']['nav']['sequence'], ['nav_bridge'])

    def test_nav_bridge_uses_complete_model_file_and_robot_overrides(self):
        for model in ('x30', 'd1m', 'cyvet'):
            with self.subTest(model=model):
                self.robot(model=model, navigation={'nav_bridge': {'parameters': {
                    'nav_bridge_node': {'ros__parameters': {'cmd_vel_timeout_ms': 777}}}}})
                value = cfg.load_config('navigation')['nav_bridge']
                self.assertEqual(value['robot_type'], model)
                expected = cfg.read_yaml(self.root / 'models' / model / 'navigation' /
                                         f'param_{model}_nav_bridge.yaml')
                expected['nav_bridge_node']['ros__parameters']['cmd_vel_timeout_ms'] = 777
                self.assertEqual(cfg.read_yaml(value['config']), expected)
                rate = expected['nav_bridge_node']['ros__parameters']['cmd_vel_rate_hz']
                self.assertIs(type(rate), float if model == 'cyvet' else int)
                snapshot = cfg.write_snapshot({'nav_bridge': value}, self.temp.name)
                self.assertEqual(cfg.load_config('navigation', snapshot)['nav_bridge'], value)

    def test_navigation_health_defaults_for_all_models(self):
        for model in ('d1m', 'x30', 'cyvet'):
            with self.subTest(model=model):
                self.robot(model=model)
                value = cfg.load_config('navigation')
                params = cfg.read_yaml(value['slam']['config'])['laser_mapping']['ros__parameters']
                self.assertEqual(params['navigation_health'], HEALTH_DEFAULTS)

    def test_navigation_health_defaults_match_relocalization_baseline(self):
        params = cfg.read_yaml(ROOT / 'config/navigation/param_default_faster_lio.yaml')['laser_mapping']['ros__parameters']
        health = params['navigation_health']
        recovery = params['rtk']['lidar_recovery']
        self.assertEqual(health, HEALTH_DEFAULTS)
        self.assertEqual(health['lidar'], {
            'min_points': recovery['min_downsampled_points'],
            'min_effective_points': recovery['min_effective_points'],
            'min_inlier_ratio': recovery['min_inlier_ratio'],
            'max_residual_rms': recovery['max_residual_rms'],
            'max_position_correction': recovery['tracking']['max_position_correction'],
            'max_rotation_correction_deg': recovery['tracking']['max_rotation_correction_deg'],
            'recovery_frames': recovery['recovery']['required_consecutive_frames'],
        })

    def test_navigation_health_parameters_are_independent_of_rtk(self):
        health_override = {'max_position_speed_mps': 15.0,
                           'lidar': {'min_inlier_ratio': 0.12, 'recovery_frames': 7}}
        rtk_override = {'min_downsampled_points': 900, 'min_inlier_ratio': 0.4,
                        'recovery': {'required_consecutive_frames': 9}}
        self.robot(navigation={'slam': {'parameters': {'laser_mapping': {'ros__parameters': {
            'navigation_health': health_override, 'rtk': {'lidar_recovery': rtk_override}}}}}})
        value = cfg.load_config('navigation')
        params = cfg.read_yaml(value['slam']['config'])['laser_mapping']['ros__parameters']
        self.assertEqual(params['navigation_health'], cfg.merge(HEALTH_DEFAULTS, health_override))
        self.assertEqual(params['rtk']['lidar_recovery']['min_downsampled_points'], 900)
        self.assertEqual(params['rtk']['lidar_recovery']['min_inlier_ratio'], 0.4)
        self.assertEqual(params['rtk']['lidar_recovery']['recovery']['required_consecutive_frames'], 9)
        snapshot = cfg.write_snapshot(value, self.temp.name)
        restored = cfg.load_config('navigation', snapshot)
        self.assertEqual(cfg.read_yaml(restored['slam']['config']), cfg.read_yaml(value['slam']['config']))

    def test_safety_parameters_layer_model_robot_and_snapshot(self):
        model_file = 'models/d1m/navigation/param_d1m_local_planner.yaml'
        model = cfg.read_yaml(self.root / model_file)
        model['cmd_vel_guard'] = {'ros__parameters': {'data_timeout': 0.45}}
        model['localPlanner']['ros__parameters']['terrainTimeout'] = 0.45
        self.write(model_file, model)
        self.robot(navigation={
            'local_planner': {'parameters': {
                'cmd_vel_guard': {'ros__parameters': {'command_timeout': 0.35}},
                'localPlanner': {'ros__parameters': {'terrainTimeout': 0.5}}}},
            'slam': {'parameters': {'laser_mapping': {'ros__parameters': {
                'navigation_health': {'data_timeout': 0.6}}}}}})
        value = cfg.load_config('navigation')
        planner = cfg.read_yaml(value['local_planner']['config'])
        self.assertEqual(planner['cmd_vel_guard']['ros__parameters'],
                         dict(GUARD_DEFAULTS, data_timeout=0.45, command_timeout=0.35))
        self.assertEqual(planner['localPlanner']['ros__parameters']['terrainTimeout'], 0.5)
        self.assertEqual(planner['localPlanner']['ros__parameters']['localizationHealthTimeout'], 0.2)
        health = cfg.read_yaml(value['slam']['config'])['laser_mapping']['ros__parameters']['navigation_health']
        self.assertEqual(health, dict(HEALTH_DEFAULTS, data_timeout=0.6))
        snapshot = cfg.write_snapshot(value, self.temp.name)
        restored = cfg.load_config('navigation', snapshot)
        for module in ('local_planner', 'slam'):
            self.assertEqual(cfg.read_yaml(restored[module]['config']), cfg.read_yaml(value[module]['config']))

    def test_faster_lio_inline_overrides_model_without_losing_rtk_fields(self):
        self.robot(navigation={'slam': {'parameters': {'laser_mapping': {'ros__parameters': {
            'rtk': {'enable': False}, 'initial_alignment': {'score_threshold': 0.0}}}}}})
        actual = cfg.read_yaml(cfg.load_config('navigation')['slam']['config'])['laser_mapping']['ros__parameters']
        self.assertFalse(actual['rtk']['enable'])
        self.assertEqual(actual['rtk']['topic'], '/rtk_pvh_g90')
        self.assertEqual(actual['initial_alignment']['score_threshold'], 0.0)
        self.assertEqual(actual['common']['lid_topic'], '/lidar/airy')

    def test_faster_lio_missing_optional_model_file_inherits_default(self):
        self.robot()
        (self.root / 'models/d1m/navigation/param_d1m_faster_lio.yaml').unlink()
        actual = cfg.read_yaml(cfg.load_config('navigation')['slam']['config'])
        self.assertEqual(actual, cfg.read_yaml(self.root / 'navigation/param_default_faster_lio.yaml'))

    def test_relative_file_paths_are_independent_of_layer_and_dot_prefix(self):
        for name in ('gridmapper_local.yaml', './gridmapper_local.yaml'):
            for layer in ('navigate.yaml', 'models/d1m/navigate.yaml', 'robot.yaml'):
                with self.subTest(name=name, layer=layer):
                    override = {'terrain': {'config': name}}
                    if layer == 'robot.yaml':
                        self.robot(navigation=override)
                    else:
                        self.write(layer, override)
                        self.robot()
                    # A same-named file beside the YAML must never win.
                    self.write('models/d1m/gridmapper_local.yaml', {'wrong': True})
                    self.assertEqual(cfg.load_config('navigation')['terrain']['config'],
                                     self.package_file('gridmapper', 'gridmapper_local.yaml'))

    def test_relative_subdirectories_use_package_config_directory(self):
        path = Path(self.package_file('gridmapper', 'models/gridmapper_local.yaml'))
        path.parent.mkdir()
        path.write_text('{}\n')
        value = cfg.resolve_files({'terrain': {'config': 'models/gridmapper_local.yaml'}},
                                  'navigation', 'test YAML')
        self.assertEqual(value['terrain']['config'], str(path))

    def test_absolute_external_file_does_not_require_its_package(self):
        path = self.write('calibration/planner.yaml', {})
        with patch('ament_index_python.packages.get_package_share_directory',
                   side_effect=AssertionError('absolute paths must not look up packages')):
            value = cfg.resolve_files({'local_planner': {'config': str(path)}}, 'navigation', 'test YAML')
        self.assertEqual(value['local_planner']['config'], str(path))

    def test_missing_package_reports_actionable_error(self):
        from ament_index_python.packages import PackageNotFoundError
        with patch('ament_index_python.packages.get_package_share_directory',
                   side_effect=PackageNotFoundError('gridmapper')):
            with self.assertRaisesRegex(ValueError, 'gridmapper; source its workspace'):
                cfg.resolve_files({'terrain': {'config': 'gridmapper_local.yaml'}},
                                  'navigation', 'test YAML')

    def test_file_paths_survive_runtime_snapshot(self):
        path = self.write('calibration/planner.yaml', {})
        self.robot(navigation={'local_planner': {'config': str(path)}})
        value = cfg.load_config('navigation')
        snapshot = cfg.write_snapshot(value, self.temp.name)
        self.assertEqual(cfg.load_config('navigation', snapshot), value)
        self.assertNotIn('model', value)
        self.assertNotIn('robot_id', value)

    def test_file_names_resolve_to_parameter_files(self):
        self.robot()
        value = cfg.load_config('navigation')
        self.assertEqual(cfg.read_yaml(value['slam']['config'])['laser_mapping']['ros__parameters']
                         ['initial_alignment']['position'], [0.0, 0.0, 0.0])
        self.assertTrue(Path(value['global_planner']['config']).is_file())
        self.assertNotIn('params_file', value['global_planner'])

    def test_explicit_file_bypasses_robot_even_if_it_is_the_default_path(self):
        self.robot(model='does-not-exist')
        path = self.root / 'system.yaml'
        expected = cfg.resolve_files(cfg.read_yaml(path), 'system', path, config_dir=self.root, model='')
        self.assertEqual(cfg.load_config('system', str(path)), expected)

    def test_missing_explicit_file_fails(self):
        with self.assertRaises(FileNotFoundError):
            cfg.load_config('system', str(self.root / 'missing.yaml'))

    def test_unknown_model_and_path_traversal_fail(self):
        for model in ('absent', '../x30', '', 42):
            self.robot(model=model)
            with self.subTest(model=model), self.assertRaises(ValueError):
                cfg.load_config('navigation')

    def test_unknown_robot_key_and_wrong_module_type_fail(self):
        for extra in ({'navigaton': {}}, {'system': []}, {'services': None}, {'robot_id': ''}):
            self.robot(**extra)
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                cfg.load_config('system')

    def test_non_mapping_yaml_fails(self):
        path = self.root / 'robot.yaml'
        path.write_text('false\n')
        with self.assertRaisesRegex(ValueError, 'mapping'):
            cfg.load_config('system')

    def test_missing_referenced_file_fails(self):
        self.robot(navigation={'terrain': {'config': './absent.yaml'}})
        with self.assertRaisesRegex(ValueError, 'referenced file does not exist'):
            cfg.load_config('navigation')

    def test_base_configuration_changes_are_inherited_without_copying(self):
        self.robot()
        base = cfg.read_yaml(self.root / 'system.yaml')
        base['mqtt']['port'] = 4567
        self.write('system.yaml', base)
        self.assertEqual(cfg.load_config('system')['mqtt']['port'], 4567)
        self.assertNotIn('port', cfg.read_yaml(self.root / 'robot.yaml'))

    def test_services_robot_mode_preserves_the_root_in_workers(self):
        self.robot(services={'service': {'environment': {'ROS_DOMAIN_ID': '198'}}})
        value = cfg.load_config('services')
        self.assertEqual(value['service']['environment']['INSPECTION_CONFIG_DIR'], str(self.root))
        self.assertEqual(value['service']['environment']['ROS_DOMAIN_ID'], '198')
        self.assertNotIn('navigate_config_path', value['navigation']['launch_args'])
        self.assertNotIn('system_config_path', value['inspection_system']['launch_args'])

    def test_submodule_public_model_robot_fields_merge_without_copying(self):
        self.robot(navigation={'local_planner': {'parameters': {
            'localPlanner': {'ros__parameters': {'motionBlockNoPathTimeout': 9.0}}}}})
        value = cfg.load_config('navigation')
        data = cfg.read_yaml(value['local_planner']['config'])
        public = cfg.read_yaml(self.root / 'navigation/param_default_local_planner.yaml')
        self.assertEqual(public['localPlanner']['ros__parameters']['motionBlockNoPathTimeout'], 3.0)
        inline = {'localPlanner': {'ros__parameters': {'motionBlockNoPathTimeout': 9.0}}}
        model = cfg.read_yaml(self.root / 'models/d1m/navigation/param_d1m_local_planner.yaml')
        self.assertEqual(data, cfg.merge_local_planner_parameters(cfg.merge_local_planner_parameters(public, model), inline))
        self.assertNotIn('parameters', value['local_planner'])
        # Editing an inherited field must appear without refreshing model/robot files.
        public['pathFollower']['ros__parameters']['yawRateGain'] = 0.42
        self.write('navigation/param_default_local_planner.yaml', public)
        again = cfg.load_config('navigation')
        self.assertEqual(cfg.read_yaml(again['local_planner']['config']),
                         cfg.merge_local_planner_parameters(cfg.merge_local_planner_parameters(public, model), inline))

    def test_submodule_lists_false_zero_empty_and_null_are_preserved(self):
        self.write('navigation/param_default_gridmapper_local.yaml',
                   {'node': {'ros__parameters': {'enabled': True, 'limit': 3,
                      'names': ['a', 'b'], 'text': 'default', 'optional': 'value'}}})
        expected = {'node': {'ros__parameters': {'enabled': False, 'limit': 0,
                     'names': [], 'text': '', 'optional': None}}}
        self.robot(navigation={'terrain': {'parameters': expected}})
        value = cfg.load_config('navigation')
        self.assertEqual(cfg.read_yaml(value['terrain']['config']), expected)

    def test_explicit_root_beats_stale_environment_and_needs_no_packages(self):
        self.robot()
        with patch.dict(os.environ, INSPECTION_CONFIG_DIR='/nonexistent/stale-root'), \
                patch('ament_index_python.packages.get_package_share_directory',
                      side_effect=AssertionError('managed files must not look up child packages')):
            value = cfg.load_config('navigation', config_dir=self.root)
        self.assertEqual(cfg.read_yaml(value['slam']['config'])['laser_mapping']['ros__parameters']
                         ['initial_alignment']['position'], [0.0, 0.0, 0.0])

    def test_standalone_child_file_bypasses_model_and_robot_parameter_layers(self):
        complete = self.write('calibration/local_planner.yaml', {'only_external': True})
        self.robot(navigation={'local_planner': {'config': str(complete)}})
        value = cfg.load_config('navigation')
        self.assertEqual(value['local_planner']['config'], str(complete))
        self.assertEqual(cfg.read_yaml(value['local_planner']['config']), {'only_external': True})
        self.robot(navigation={'local_planner': {'config': str(complete), 'parameters': {'x': 1}}})
        with self.assertRaisesRegex(ValueError, 'standalone paths use complete files'):
            cfg.load_config('navigation')

    def test_explicit_bringup_file_bypasses_model_parameter_layers(self):
        self.robot()
        standalone = self.write('standalone.yaml', {'slam': {'config':
            '${INSPECTION_CONFIG_DIR}/navigation/param_default_faster_lio.yaml'}})
        value = cfg.load_config('navigation', str(standalone))
        self.assertEqual(cfg.read_yaml(value['slam']['config']),
                         cfg.read_yaml(self.root / 'navigation/param_default_faster_lio.yaml'))

    def test_managed_json_keeps_driver_format_and_replaces_device_lists(self):
        # Livox accepts JSON rather than a ROS parameter YAML.
        self.robot(model='cyvet', navigation={'livox': {'parameters': {'lidar_configs': []}}})
        value = cfg.load_config('navigation')
        path = value['livox']['config']
        self.assertTrue(path.endswith('.json'))
        expected = cfg.read_parameter_file(self.root / 'models/cyvet/navigation/param_cyvet_livox_ros_driver2_mid360s.json')
        expected['lidar_configs'] = []
        self.assertEqual(cfg.read_parameter_file(path), expected)

    def test_livox_profiles_select_complete_json_without_model_selector(self):
        for model, block, host, ips in [
                ('x30', 'MID360', '192.168.2.99', [f'192.168.2.{i}' for i in range(202, 206)]),
                ('cyvet', 'Mid360s', '169.254.216.1', ['169.254.216.169'])]:
            with self.subTest(model=model):
                self.robot(model=model)
                value = cfg.load_config('navigation')
                self.assertNotIn('model', value['livox'])
                data = cfg.read_parameter_file(value['livox']['config'])
                self.assertEqual(data[block]['host_net_info']['host_ip'], host)
                self.assertEqual([item['ip'] for item in data['lidar_configs']], ips)
                snapshot = cfg.write_snapshot(value, self.temp.name)
                self.assertEqual(cfg.load_config('navigation', snapshot), value)
        self.robot(model='cyvet', navigation={'livox': {'config':
            '${INSPECTION_CONFIG_DIR}/models/cyvet/navigation/param_cyvet_livox_ros_driver2_mid360.json'}})
        data = cfg.read_parameter_file(cfg.load_config('navigation')['livox']['config'])
        self.assertNotIn('Mid360s', data)
        self.assertEqual(data['MID360']['host_net_info']['host_ip'], '169.254.181.1')
        self.robot(model='d1m')
        value = cfg.load_config('navigation')
        self.assertEqual(value['livox']['config'], '')
        for settings in value['bringup']['modes'].values():
            self.assertNotIn('livox', settings['sequence'])

    def test_snapshots_freeze_parameters_and_repeated_loads_reuse_files(self):
        self.robot()
        value = cfg.load_config('navigation')
        self.assertEqual(cfg.load_config('navigation'), value)
        snapshot = cfg.write_snapshot(value, self.temp.name)
        before = cfg.read_yaml(value['slam']['config'])
        self.write('models/d1m/navigation/param_d1m_faster_lio.yaml',
                   {'laser_mapping': {'ros__parameters': {'initial_alignment': {'position': [1, 2, 3]}}}})
        self.assertEqual(cfg.load_config('navigation', snapshot), value)
        self.assertEqual(cfg.read_yaml(value['slam']['config']), before)
        self.assertNotEqual(cfg.load_config('navigation')['slam']['config'], value['slam']['config'])

    def test_gridmapper_global_diff_is_available_without_changing_local_navigation(self):
        self.robot()
        local = cfg.read_yaml(cfg.load_config('navigation')['terrain']['config'])
        self.assertEqual(local, cfg.read_yaml(self.root / 'navigation/param_default_gridmapper_local.yaml'))
        self.robot(navigation={'terrain': {'config':
            '${INSPECTION_CONFIG_DIR}/navigation/param_default_gridmapper_global.yaml'}})
        global_params = cfg.read_yaml(cfg.load_config('navigation')['terrain']['config'])
        self.assertEqual(global_params['gridmapper_node']['ros__parameters']['global_map_width'], 500.0)
        self.assertEqual(global_params['gridmapper_node']['ros__parameters']['global_map_height'], 500.0)

    def test_managed_missing_files_traversal_and_bad_parameter_types_fail(self):
        for name in ['missing.yaml', '../system.yaml', '/tmp/file.yaml']:
            self.robot(navigation={'slam': {'config': '${INSPECTION_CONFIG_DIR}/navigation/' + name}})
            with self.subTest(name=name), self.assertRaises((ValueError, FileNotFoundError)):
                cfg.load_config('navigation')
        self.robot(navigation={'slam': {'parameters': []}})
        with self.assertRaisesRegex(ValueError, 'parameters must be a mapping'):
            cfg.load_config('navigation')

    def test_robot_global_config_overrides_managed_default(self):
        self.robot(navigation={'global_planner': {'config': 'straight_local.yaml'}})
        value = cfg.load_config('navigation')
        self.assertNotIn('params_path', value['global_planner'])
        self.assertNotIn('params_file', value['global_planner'])
        self.assertEqual(value['global_planner']['config'],
                         str(self.prefix / 'share/multi_map_nav/params/straight_local.yaml'))

    def test_robot_bridge_type_switch_does_not_inherit_other_robot_parameters(self):
        self.robot(navigation={'nav_bridge': {'robot_type': 'cyvet'}})
        value = cfg.load_config('navigation')
        self.assertNotIn('config', value['nav_bridge'])

    def test_parameter_snapshot_recovers_from_a_truncated_runtime_file(self):
        self.robot(navigation={'local_planner': {'parameters': {
            'pathFollower': {'ros__parameters': {'lookAheadDis': 0.314159265}}}}})
        value = cfg.load_config('navigation')
        path = Path(value['local_planner']['config'])
        content = path.read_text()
        try:
            path.write_text('')
            self.assertEqual(cfg.load_config('navigation'), value)
            self.assertEqual(path.read_text(), content)
        finally:
            path.write_text(content)

    def test_d1m_services_matches_stored_deployment_without_editing_defaults(self):
        self.robot()
        expected = cfg.read_yaml(ROOT / 'store/d1m_zenoh/services.yaml')
        expected['navigation']['launch_args'].pop('navigate_config_path')
        expected['inspection_system']['launch_args'].pop('system_config_path')
        expected['service']['environment']['CYCLONEDDS_URI'] = ''
        expected['service']['environment']['ZENOH_CONFIG_OVERRIDE'] = 'queries_default_timeout=600000'
        expected['service']['environment']['INSPECTION_CONFIG_DIR'] = str(self.root)
        expected['cooperation'] = cfg.read_yaml(self.root / 'services.yaml')['cooperation']
        expected['cooperation']['launch_args'].pop('system_config_path')
        self.assertEqual(cfg.load_config('services'), expected)

    def test_services_explicit_launch_paths_use_bringup_config_directory(self):
        self.write('models/d1m/services.yaml',
                   {'navigation': {'launch_args': {'navigate_config_path': './navigate.yaml'}}})
        self.robot()
        value = cfg.load_config('services')
        self.assertEqual(value['navigation']['launch_args']['navigate_config_path'],
                         str(self.root / 'navigate.yaml'))

    def test_service_wrapper_forwards_render(self):
        result = subprocess.run(
            [ROOT / 'scripts/manage_inspection_services.sh',
             '--config', 'config/services.yaml', 'render'],
            cwd=self.temp.name, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(result.stdout.strip())
        self.assertTrue(output.is_dir(), result.stdout)
        self.addCleanup(shutil.rmtree, output)
        self.assertTrue((output / 'wrappers/run_navigation.sh').is_file())
        self.assertTrue(any((output / 'systemd').glob('*.service')))

    def test_rendered_wrappers_use_robot_mode_and_valid_shell(self):
        self.robot()
        result = self.run_script('manage_inspection_services.sh', 'render')
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, output)
        for unit in (output / 'systemd').glob('*.service'):
            self.assertIn('KillMode=mixed\n', unit.read_text())
        for name in ('run_navigation.sh', 'run_inspection_system.sh',
                     'run_inspection_hardware.sh'):
            path = output / 'wrappers' / name
            content = path.read_text()
            self.assertIn('export INSPECTION_CONFIG_DIR=', content)
            self.assertIn(str(self.root), content)
            self.assertNotIn('_config_path:=', content)
            self.assertIn('source /home/cat/Workspace/zenoh_ws/install/setup.bash', content)
            self.assertIn('export RMW_IMPLEMENTATION=rmw_zenoh_cpp', content)
            self.assertIn('export ROS_DOMAIN_ID=24', content)
            self.assertIn('export ZENOH_CONFIG_OVERRIDE=queries_default_timeout=600000', content)
            self.assertIn("export CYCLONEDDS_URI=''", content)
            check = subprocess.run(['bash', '-n', str(path)], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_render_explicit_services_bypasses_robot(self):
        self.robot(model='absent')
        result = self.run_script('manage_inspection_services.sh', '--config',
                                 str(self.root / 'services.yaml'), 'render')
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, output)
        content = (output / 'wrappers/run_navigation.sh').read_text()
        self.assertIn('navigate_config_path:=', content)
        self.assertNotIn('export INSPECTION_CONFIG_DIR=', content)
        self.assertNotIn('inspection-hardware.service', (output / 'enabled_services').read_text())

    def test_hardware_process_switches_filter_inherited_runners(self):
        self.robot(model='x30', services={'hardware': {
            'processes': [{'name': 'acoustic_monitor', 'enabled': False}],
        }})
        result = self.run_script('manage_inspection_services.sh', 'render')
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, output)
        wrapper = (output / 'wrappers/run_inspection_hardware.sh').read_text()
        self.assertNotIn('start_process acoustic_monitor ', wrapper)
        self.assertIn('start_process light_manager ', wrapper)
        self.assertIn('inspection-hardware.service', (output / 'enabled_services').read_text())

    def test_x30_hardware_includes_gas_monitor_pump_agent(self):
        self.robot(model='x30')
        result = self.run_script('manage_inspection_services.sh', 'render')
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, output)
        wrapper = (output / 'wrappers/run_inspection_hardware.sh').read_text()
        self.assertIn('start_process acoustic_monitor ', wrapper)
        self.assertIn('start_process light_manager ', wrapper)
        self.assertIn('start_process gas_monitor ', wrapper)
        self.assertIn('run_gas_monitor_pump_agent.sh', wrapper)
        unit = (output / 'systemd/inspection-hardware.service').read_text()
        self.assertIn('gas_monitor_pump_agent.service', unit)
        self.assertIn('RuntimeDirectory=acoustic_monitor light_manager gas_monitor', unit)

    def test_hardware_empty_or_all_disabled_requires_opt_in_to_report_error(self):
        for processes in ([], [{'enabled': False}]):
            with self.subTest(processes=processes):
                path = self.write('standalone.yaml', {'hardware': {'processes': processes}})
                args = ('manage_inspection_services.sh', '--config', str(path))
                result = self.run_script(*args, 'render')
                self.assertEqual(result.returncode, 0, result.stderr)
                output = Path(result.stdout.strip())
                self.addCleanup(shutil.rmtree, output)
                self.assertFalse((output / 'wrappers/run_inspection_hardware.sh').exists())
                self.assertFalse((output / 'systemd/inspection-hardware.service').exists())
                self.write('standalone.yaml', {'hardware': {
                    'enabled_on_boot': True, 'processes': processes,
                }})
                result = self.run_script(*args, 'render')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('hardware.processes must contain at least one enabled process', result.stderr)

    def test_tmux_uses_merged_switches_and_shared_root(self):
        self.robot(system={'modules': {'gas': False, 'sensor_gimbal': False}})
        result = self.run_script('start_inspection_tmux.sh', '--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('[window] gas\n', result.stdout)
        self.assertNotIn('[window] sensor_gimbal\n', result.stdout)
        for name in ('task_hub', 'charge', 'platform'):
            self.assertIn(f'[window] {name}\n', result.stdout)
        self.assertNotIn('[window] system\n', result.stdout)
        self.assertIn('export INSPECTION_CONFIG_DIR=', result.stdout)
        self.assertNotIn('system_config_path:=', result.stdout)
        self.assertNotIn('enable_gimbal:=', result.stdout)

    def test_tmux_preserves_module_windows_for_every_cooperation_mode(self):
        for mode in ('disabled', 'coordination', 'swarm'):
            with self.subTest(mode=mode):
                self.robot(system={'modules': {'sensor_gimbal': True},
                                   'cooperation': {'mode': mode}})
                result = self.run_script('start_inspection_tmux.sh', '--dry-run')
                self.assertEqual(result.returncode, 0, result.stderr)
                windows = [line.split(' ', 1)[1] for line in result.stdout.splitlines()
                           if line.startswith('[window] ')]
                expected = ['task_hub', 'sensor_gimbal', 'charge',
                            'alarm', 'light', 'gas', 'sensor_rs485', 'acoustic', 'platform']
                if mode != 'disabled':
                    expected.insert(3, 'cooperation')
                self.assertEqual(windows, expected)
                self.assertNotIn('cooperation_mode:=', result.stdout)
                self.assertNotIn('enable_mission_execution_agent:=', result.stdout)

    def test_tmux_cooperation_only_does_not_start_single_device_modules(self):
        switches = {name: False for name in ('task_hub', 'sensor_gimbal', 'charge',
                    'sensors', 'mqtt', 'algorithm_transport')}
        for mode in ('disabled', 'coordination', 'swarm'):
            with self.subTest(mode=mode):
                self.robot(system={'modules': switches, 'cooperation': {'mode': mode}})
                result = self.run_script('start_inspection_tmux.sh', '--dry-run')
                if mode == 'disabled':
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('no modules are enabled', result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.count('[window] '), 1)
                    self.assertIn('[window] cooperation\n', result.stdout)
                    self.assertIn('cooperation.launch.py', result.stdout)

    def test_tmux_explicit_config_bypasses_robot(self):
        self.robot(model='absent')
        result = self.run_script('start_inspection_tmux.sh', '--config',
                                 str(self.root / 'system.yaml'), '--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('system_config_path:=', result.stdout)

    def test_bad_robot_config_stops_both_shell_helpers(self):
        self.robot(model='absent')
        for script, args in [('start_inspection_tmux.sh', ['--dry-run']),
                             ('manage_inspection_services.sh', ['render'])]:
            result = self.run_script(script, *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('unknown model', result.stderr)


if __name__ == '__main__':
    unittest.main()
