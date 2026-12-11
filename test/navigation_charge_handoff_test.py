"""Read-only local ROS mocks; never start navigation or connect to a robot."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import threading
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import yaml

os.environ['ROS_DOMAIN_ID'] = '197'
os.environ['ROS_AUTOMATIC_DISCOVERY_RANGE'] = 'LOCALHOST'
os.environ['RMW_IMPLEMENTATION'] = 'rmw_fastrtps_cpp'

import rclpy
from diagnostic_msgs.msg import DiagnosticArray, DiagnosticStatus, KeyValue
from rcl_interfaces.srv import SetParameters
from rcl_interfaces.msg import Parameter, ParameterValue
from rclpy.executors import MultiThreadedExecutor
from std_msgs.msg import Int32
from std_srvs.srv import Trigger

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('navigation_supervisor', ROOT / 'runtime/navigation_supervisor.py')
supervisor = importlib.util.module_from_spec(spec)
with patch.object(sys, 'path', [str(ROOT / 'runtime'), *sys.path]):
    spec.loader.exec_module(supervisor)
from localization_health import HealthSample


class InitialPose(unittest.TestCase):
    def test_padding_and_validation(self):
        for value, expected in (([1, 2], [1., 2., 0., 0.]),
                                ([1, 2, 3], [1., 2., 3., 0.]),
                                ([1, 2, 3, 90], [1., 2., 3., 90.])):
            self.assertEqual(supervisor.normalize_initial_pose(value), expected)
        for value in ([], [1], [1, 2, 3, 4, 5], [True, 2], ['1', 2],
                      [float('nan'), 2], [1, float('inf')], '1,2'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                supervisor.normalize_initial_pose(value)

    def test_request_is_not_a_transition_parameter(self):
        node = SimpleNamespace(active_config={'mode': 'nav'}, base_config={},
                               current_state='nav', allowed_paths={}, result=supervisor.NavigationSupervisor.result)
        request = SetParameters.Request(parameters=[Parameter(name='slam.initial_pose',
            value=ParameterValue(type=8, double_array_value=[1., 2.]))])
        with patch.object(supervisor, 'resolve_files', side_effect=lambda config, *_: config):
            config, paths, results = supervisor.NavigationSupervisor.resolve_request(node, request)
        self.assertTrue(all(result.successful for result in results))
        self.assertEqual(paths, set())
        self.assertEqual(supervisor.NavigationSupervisor.select_transition(node, config, 'nav', paths), 'noop')
        request.parameters[0].value.double_array_value = [1.]
        with patch.object(supervisor, 'resolve_files', side_effect=lambda config, *_: config):
            _, _, results = supervisor.NavigationSupervisor.resolve_request(node, request)
        self.assertFalse(results[0].successful)

    def test_snapshot_override_does_not_leak_to_next_start(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'slam.yaml'
            original = {'laser_mapping': {'ros__parameters': {'initial_alignment': {
                'position': [9., 8., 7.], 'yaw': 45., 'score_threshold': .5}}}}
            source.write_text(yaml.safe_dump(original))
            config = {'slam': {'config': str(source)}, supervisor.REQUEST_INITIAL_POSE: [1., 2., 0., 0.]}
            runtime = supervisor.NavigationSupervisor.layer_config(None, config, ('slam',))
            alignment = yaml.safe_load(Path(runtime['slam']['config']).read_text())['laser_mapping']['ros__parameters']['initial_alignment']
            self.assertEqual(alignment, {'position': [1., 2., 0.], 'yaw': 0., 'score_threshold': .5})
            self.assertEqual(yaml.safe_load(source.read_text()), original)
            node = SimpleNamespace(map_context={})
            supervisor.NavigationSupervisor.commit_success(node, config, 'nav', 'localized')
            self.assertNotIn(supervisor.REQUEST_INITIAL_POSE, node.active_config)
            next_runtime = supervisor.NavigationSupervisor.layer_config(None, node.active_config, ('slam',))
            self.assertEqual(next_runtime['slam']['config'], str(source))
            bridge = supervisor.NavigationSupervisor.layer_config(None, config, ('nav_bridge',))
            self.assertEqual(bridge['slam']['config'], str(source))
            self.assertNotIn(supervisor.REQUEST_INITIAL_POSE, bridge)


class RestartRequest(unittest.TestCase):
    def test_request_restart_is_optional_and_not_cached(self):
        for restart in (True, False):
            node = SimpleNamespace(active_config={'mode': 'nav'}, base_config={},
                current_state='nav', allowed_paths={}, map_context={},
                result=supervisor.NavigationSupervisor.result)
            request = SetParameters.Request(parameters=[Parameter(name='restart',
                value=ParameterValue(type=1, bool_value=restart))])
            with patch.object(supervisor, 'resolve_files', side_effect=lambda config, *_: config):
                config, paths, results = supervisor.NavigationSupervisor.resolve_request(node, request)
            self.assertTrue(all(result.successful for result in results))
            self.assertEqual(paths, set())
            self.assertEqual(supervisor.NavigationSupervisor.select_transition(node, config, 'nav', paths),
                             'full_restart' if restart else 'noop')
            node.current_state = supervisor.STOPPED
            self.assertEqual(supervisor.NavigationSupervisor.select_transition(node, config, 'nav', paths),
                             'full_restart' if restart else 'full_start')
            runtime = supervisor.NavigationSupervisor.layer_config(node, config, ('nav_bridge',))
            self.assertNotIn(supervisor.REQUEST_RESTART, runtime)
            supervisor.NavigationSupervisor.commit_success(node, config, 'nav', 'localized')
            self.assertNotIn(supervisor.REQUEST_RESTART, node.active_config)
            self.assertEqual(supervisor.NavigationSupervisor.select_transition(
                node, node.active_config, 'nav', set()), 'noop')

    def test_restart_rejects_non_bool_without_transition(self):
        node = SimpleNamespace(active_config={'mode': 'nav'}, base_config={},
            current_state='nav', allowed_paths={}, result=supervisor.NavigationSupervisor.result)
        request = SetParameters.Request(parameters=[Parameter(name='restart',
            value=ParameterValue(type=4, string_value='true'))])
        with patch.object(supervisor, 'resolve_files', side_effect=lambda config, *_: config):
            config, paths, results = supervisor.NavigationSupervisor.resolve_request(node, request)
        self.assertFalse(results[0].successful)
        self.assertNotIn(supervisor.REQUEST_RESTART, config)


class StartupOrdering(unittest.TestCase):
    def test_restart_request_is_strict_and_not_cached(self):
        node = SimpleNamespace(active_config={'mode': 'nav'}, base_config={},
                               current_state='nav', allowed_paths={}, map_context={},
                               result=supervisor.NavigationSupervisor.result)
        for value, accepted in ((ParameterValue(type=1, bool_value=True), True),
                                (ParameterValue(type=1, bool_value=False), True),
                                (ParameterValue(type=4, string_value='true'), False)):
            request = SetParameters.Request(parameters=[Parameter(name='restart', value=value)])
            with patch.object(supervisor, 'resolve_files', side_effect=lambda config, *_: config):
                config, paths, results = supervisor.NavigationSupervisor.resolve_request(node, request)
            self.assertEqual(results[0].successful, accepted)
            if not accepted:
                continue
            expected = 'full_restart' if value.bool_value else 'noop'
            self.assertEqual(supervisor.NavigationSupervisor.select_transition(node, config, 'nav', paths), expected)
            runtime = supervisor.NavigationSupervisor.layer_config(None, config, ('nav_bridge',))
            self.assertNotIn(supervisor.REQUEST_RESTART, runtime)
            supervisor.NavigationSupervisor.commit_success(node, config, 'nav', 'localized')
            self.assertNotIn(supervisor.REQUEST_RESTART, node.active_config)

    def test_restart_waits_for_shutdown_before_start(self):
        order = []
        node = SimpleNamespace(
            stop_all_workers=Mock(side_effect=lambda: order.append('stopped')),
            layer_sequence=Mock(side_effect=[('nav_bridge', 'slam'), ()]),
            start_layer=Mock(side_effect=lambda *_: (order.append('started') or True, 'ready')),
            localization_health=Mock(wait=Mock(return_value=('usable', 'lidar_ok'))),
            commit_success=Mock(), stop_worker=Mock())
        self.assertTrue(supervisor.NavigationSupervisor.execute_transition(node, {}, 'nav', 'full_restart', None)[0])
        self.assertEqual(order, ['stopped', 'started'])

    def test_shutdown_failure_blocks_start_and_keeps_workers_tracked(self):
        process = Mock()
        worker = {'process': process}
        node = SimpleNamespace(
            shutdown_event=threading.Event(), worker_lock=threading.Lock(),
            workers={'base': worker}, helpers={}, get_logger=Mock(return_value=Mock()))
        with patch.object(supervisor, 'stop_processes', side_effect=RuntimeError('still alive')):
            with self.assertRaisesRegex(RuntimeError, 'still alive'):
                supervisor.NavigationSupervisor.stop_workers(node, ('base',))
        self.assertIs(node.workers['base'], worker)
        node.stop_all_workers = Mock(side_effect=RuntimeError('still alive'))
        node.start_layer = Mock()
        with self.assertRaisesRegex(RuntimeError, 'still alive'):
            supervisor.NavigationSupervisor.execute_transition(node, {}, 'nav', 'full_restart', None)
        node.start_layer.assert_not_called()

    def test_service_reports_validation_and_shutdown_errors(self):
        for failure_stage in ('validation', 'shutdown'):
            with self.subTest(stage=failure_stage):
                node = SimpleNamespace(
                    shutdown_event=threading.Event(), request_lock=threading.Lock(),
                    state_lock=threading.Lock(), in_progress=False, busy_reason='',
                    refresh_state=Mock(), result=supervisor.NavigationSupervisor.result,
                    resolve_request=Mock(return_value=({supervisor.REQUEST_RESTART: True}, set(), [])),
                    target_state=Mock(return_value='nav'), validate_mode_sequences=Mock(),
                    mode_sequence=Mock(return_value=('slam',)),
                    validate_map_requirements=Mock(return_value='localized'),
                    normalize_map_config=Mock(), select_transition=Mock(return_value='full_restart'),
                    current_state='nav', get_logger=Mock(return_value=Mock()),
                    execute_transition=Mock(side_effect=RuntimeError('workers did not exit')))
                if failure_stage == 'validation':
                    node.validate_map_requirements.side_effect = ValueError('missing map')
                response = supervisor.NavigationSupervisor.on_start_request(
                    node, SetParameters.Request(), SetParameters.Response())
                self.assertFalse(response.results[-1].successful)
                self.assertIn('missing map' if failure_stage == 'validation' else 'workers did not exit',
                              response.results[-1].reason)
                if failure_stage == 'validation':
                    node.execute_transition.assert_not_called()
                self.assertFalse(node.in_progress)

    def test_same_nav_start_does_not_take_control_or_exit_again(self):
        node = SimpleNamespace(run_control_action=Mock(side_effect=AssertionError('unexpected stand')))
        self.assertTrue(supervisor.NavigationSupervisor.execute_transition(
            node, {}, 'nav', 'noop', None)[0])
        node.run_control_action.assert_not_called()

    def test_failed_base_handoff_does_not_start_navigation_extensions(self):
        node = SimpleNamespace(
            layer_sequence=Mock(return_value=('nav_bridge', 'acquire_control', 'livox', 'slam')),
            localization_health=Mock(),
            start_layer=Mock(return_value=(False, 'undock failed')),
            stop_worker=Mock(), start_extensions=Mock(), commit_success=Mock())
        result = supervisor.NavigationSupervisor.execute_transition(node, {}, 'nav', 'full_start', None)
        self.assertFalse(result[0])
        node.start_extensions.assert_not_called()
        node.commit_success.assert_not_called()

    def test_failed_warm_handoff_does_not_start_new_planners(self):
        node = SimpleNamespace(
            current_state='manual', manual_profile='localized', active_config={},
            active_extension_sequence=Mock(return_value=()),
            layer_sequence=Mock(return_value=('terrain', 'local_planner', 'global_planner')),
            run_control_action=Mock(return_value=(False, 'undock unconfirmed')),
            restore_previous_mode=Mock(return_value=(True, 'restored')),
            start_extensions=Mock(), commit_success=Mock())
        result = supervisor.NavigationSupervisor.execute_transition(node, {}, 'nav', 'switch_mode', None)
        self.assertFalse(result[0])
        node.start_extensions.assert_not_called()
        node.commit_success.assert_not_called()


class LocalizationRecovery(unittest.TestCase):
    def test_monitor_stops_workers_only_after_fresh_sustained_slam_loss(self):
        for sequence, received_at, loss_since, stop in (
                (('slam',), 99.75, 75.0, True),
                (('slam',), 99.0, 75.0, False),
                (('slam',), 99.75, 75.1, False),
                (('slam',), 99.75, None, False),
                (('nav_bridge',), 99.75, 75.0, False)):
            with self.subTest(sequence=sequence, received_at=received_at, loss_since=loss_since):
                state_lock = threading.Lock()
                shutdown_event = threading.Event()
                health = supervisor.LocalizationHealth(None, shutdown_event)
                health.sample = HealthSample('slam', 1, 3, 'tracking_imu_speed_exceeded',
                                             received_at, loss_since)
                node = SimpleNamespace(
                    shutdown_event=shutdown_event, request_lock=threading.Lock(),
                    state_lock=state_lock, in_progress=False, busy_reason='',
                    current_state='nav', manual_profile='localized', active_config={},
                    layer_sequence=Mock(return_value=()), mode_sequence=Mock(return_value=sequence),
                    worker_alive=Mock(return_value=True), localization_health=health,
                    stop_all_workers=Mock(side_effect=lambda: self.assertTrue(state_lock.locked())),
                    refresh_state=Mock(), get_logger=Mock(return_value=Mock()))

                with patch('localization_health.time.monotonic', return_value=100.0):
                    supervisor.NavigationSupervisor.monitor_workers(node)
                    if stop:
                        supervisor.NavigationSupervisor.monitor_workers(node)
                self.assertEqual(node.stop_all_workers.call_count, int(stop))
                self.assertEqual(node.current_state, supervisor.STOPPED if stop else 'nav')
                self.assertEqual(node.manual_profile, None if stop else 'localized')
                self.assertEqual(node.active_config, None if stop else {})
                self.assertFalse(node.in_progress)
                self.assertEqual(node.busy_reason, '')
                node.refresh_state.assert_not_called()

    def test_startup_checks_health_only_when_starting_slam(self):
        for sequence, health, expected in (
                (('nav_bridge',), 'unconfirmed', True),
                (('slam',), 'usable', True),
                (('slam',), 'unconfirmed', False)):
            with self.subTest(sequence=sequence, health=health):
                node = SimpleNamespace(
                    layer_sequence=Mock(side_effect=[sequence, ()]),
                    localization_health=Mock(wait=Mock(return_value=(health, 'health status'))),
                    start_layer=Mock(return_value=(True, 'started')),
                    stop_all_workers=Mock(), commit_success=Mock())
                result = supervisor.NavigationSupervisor.execute_transition(
                    node, {}, 'manual', 'full_start', supervisor.MANUAL_BRIDGE_ONLY)
                self.assertEqual(result[0], expected)
                if 'slam' in sequence:
                    node.localization_health.wait.assert_called_once_with(
                        start=node.localization_health.before_start.return_value)
                else:
                    node.localization_health.before_start.assert_not_called()
                    node.localization_health.wait.assert_not_called()
                self.assertEqual(node.commit_success.called, expected)
                self.assertEqual(node.stop_all_workers.called, not expected)

    def test_bridge_only_request_skips_health_check(self):
        node = SimpleNamespace(
            shutdown_event=threading.Event(), request_lock=threading.Lock(),
            state_lock=threading.Lock(), in_progress=False, busy_reason='',
            refresh_state=Mock(), result=supervisor.NavigationSupervisor.result,
            resolve_request=Mock(return_value=({}, set(), [])),
            target_state=Mock(return_value='manual'), validate_mode_sequences=Mock(),
            validate_map_requirements=Mock(return_value=supervisor.MANUAL_BRIDGE_ONLY),
            normalize_map_config=Mock(), select_transition=Mock(return_value='noop'),
            mode_sequence=Mock(return_value=('nav_bridge',)), localization_health=Mock(),
            current_state='manual', get_logger=Mock(return_value=Mock()),
            execute_transition=Mock(return_value=(True, 'unchanged')))
        response = supervisor.NavigationSupervisor.on_start_request(
            node, SetParameters.Request(), SetParameters.Response())
        self.assertTrue(response.results[-1].successful)
        node.localization_health.wait.assert_not_called()
        node.execute_transition.assert_called_once()

    def test_same_map_reuses_healthy_slam_and_requires_a_new_instance_after_restart(self):
        rclpy.init()
        self.addCleanup(rclpy.shutdown)
        directory = self.enterContext(tempfile.TemporaryDirectory())
        config = {
            'mode': 'nav',
            'bringup': {
                'actions': {'stand': {'type': 'trigger_service', 'service': '/unused'}},
                'modes': {'nav': {'sequence': ['slam']}},
            },
            'slam': {'prior_dir': directory},
            'global_planner': {'initial_map': 'map_000', 'multi_map_dir': directory},
        }
        self.enterContext(patch.object(supervisor, 'load_yaml', return_value=config))
        self.enterContext(patch.object(supervisor, 'resolve_files', side_effect=lambda config, *_: config))
        self.enterContext(patch('localization_health.LOSS_CONFIRMATION', 0.2))
        self.enterContext(patch('localization_health.WAIT_TIMEOUT', 0.6))
        service = '/test_localization/start'
        nav = supervisor.NavigationSupervisor('unused', service, directory, 0.0)
        self.addCleanup(nav.destroy_node)
        nav.monitor_timer.cancel()
        nav.current_state, nav.active_config = 'nav', config
        nav.refresh_state = Mock()
        nav.stop_all_workers = Mock()
        node = rclpy.create_node('localization_recovery_mock')
        self.addCleanup(node.destroy_node)
        publisher = node.create_publisher(DiagnosticArray, '/localization_health', 1)
        client = node.create_client(SetParameters, service)
        status = ('old', 2, 'rtk_takeover', '')
        sequence = 0

        def publish():
            nonlocal sequence
            sequence += 1
            source, mode, reason, watchdog = status
            msg = DiagnosticArray(status=[DiagnosticStatus(
                name='localization/navigation_health',
                values=[KeyValue(key=key, value=value) for key, value in {
                    'schema_version': '1', 'mode': str(mode), 'sequence': str(sequence),
                    'state_id': '1', 'source_instance': source, 'reason': reason,
                    'watchdog_reasons': watchdog,
                }.items()],
            )])
            msg.header.stamp = node.get_clock().now().to_msg()
            publisher.publish(msg)

        def start_layer(*_):
            nonlocal status
            status = ('new', 1, 'lidar_ok', '')
            return True, 'initialized'

        nav.start_layer = Mock(side_effect=start_layer)
        node.create_timer(0.03, publish)
        executor = MultiThreadedExecutor(num_threads=2)
        self.addCleanup(executor.shutdown)
        executor.add_node(nav)
        executor.add_node(node)
        self.assertTrue(client.wait_for_service(timeout_sec=3))

        def await_health(reason):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.03)
                if nav.localization_health.sample and nav.localization_health.sample.reason == reason:
                    return
            self.fail(f'no localization health received for {reason}')

        def request(*, restart=False):
            params = [
                Parameter(name='slam.prior_dir', value=ParameterValue(type=4, string_value=directory)),
                Parameter(name='global_planner.initial_map', value=ParameterValue(type=4, string_value='map_000')),
            ]
            if restart:
                params.append(Parameter(name='restart', value=ParameterValue(type=1, bool_value=True)))
            future = client.call_async(SetParameters.Request(parameters=params))
            executor.spin_until_future_complete(future, timeout_sec=3)
            self.assertTrue(future.done())
            return future.result().results[-1]

        await_health('rtk_takeover')
        self.assertTrue(request().successful)
        nav.start_layer.assert_not_called()

        status = ('old', 3, 'processing_timeout', 'processing_timeout')
        await_health('processing_timeout')
        result = request()
        self.assertFalse(result.successful)
        self.assertIn('processing_timeout', result.reason)
        nav.start_layer.assert_not_called()

        status = ('old', 3, 'position_correction_exceeded', '')
        await_health('position_correction_exceeded')
        self.assertTrue(request().successful)
        nav.start_layer.assert_called_once()
        self.assertEqual(nav.localization_health.sample.source, 'new')

        # The running instance keeps publishing LIDAR_OK, but the worker just
        # started did not produce a health sample of its own.
        nav.start_layer.side_effect = None
        nav.start_layer.return_value = (True, 'initialized')
        result = request(restart=True)
        self.assertFalse(result.successful)
        self.assertIn('waiting for a new SLAM instance', result.reason)


class ChargePrecheck(unittest.TestCase):
    def setUp(self):
        rclpy.init()
        self.node = rclpy.create_node('navigation_handoff_mock')
        self.direct_commands = []
        self.node.create_service(SetParameters, '/nav_bridge_node/charge_command', self.direct)
        publisher = self.node.create_publisher(Int32, '/charge_manager_state', 10)
        self.node.create_timer(.05, lambda: publisher.publish(Int32(data=0)))
        self.executor = MultiThreadedExecutor(num_threads=2)
        self.executor.add_node(self.node)
        self.thread = threading.Thread(target=self.executor.spin)
        self.thread.start()

    def tearDown(self):
        self.executor.shutdown(timeout_sec=5)
        self.thread.join(timeout=5)
        self.node.destroy_node()
        rclpy.shutdown()

    def direct(self, request, response):
        self.direct_commands.append(request)
        return response

    def run_check(self, service='/inspection_charge_executor/undock'):
        return subprocess.run([
            sys.executable, str(ROOT / 'runtime/wait_for_ready.py'), 'charge_precheck',
            '--charge-executor-exit-service', service,
            # Allow DDS discovery on embedded boards before checking the handoff result.
            '--charge-check-timeout', '3', '--charge-exit-timeout', '3'],
            capture_output=True, text=True, timeout=12)

    def test_idle_with_missing_executor_cannot_fall_back_to_stop(self):
        result = self.run_check('/missing_undock')
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.direct_commands, [])

    def test_rejected_handoff_cannot_fall_back_to_stop(self):
        def reject(_, response):
            response.success = False
            response.message = 'SDK undock failed'
            return response
        self.node.create_service(Trigger, '/inspection_charge_executor/undock', reject)
        result = self.run_check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SDK undock failed', result.stderr)
        self.assertEqual(self.direct_commands, [])

    def test_completed_handoff_allows_start(self):
        def complete(_, response):
            response.success = True
            response.message = 'Undock and ready complete'
            return response
        self.node.create_service(Trigger, '/inspection_charge_executor/undock', complete)
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.direct_commands, [])


if __name__ == '__main__':
    unittest.main()
