"""Assemble navigation child launches, supervisor, and startup actions."""

import copy
import os
import time

from launch.actions import (
    EmitEvent,
    ExecuteProcess,
    IncludeLaunchDescription,
    OpaqueFunction,
    RegisterEventHandler,
    TimerAction,
)
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import PathJoinSubstitution
from launch_ros.substitutions import FindPackageShare

from inspection_bringup.config_loader import apply_module_switches, write_snapshot

from .nav_config import (
    as_bool,
    as_bool_text,
    config_sequence,
    config_value,
    default_navigate_config_path,
    optional_module_arguments,
    override_or_config,
    override_or_config_bool,
    override_or_config_typed,
    sequence_module_enabled,
    slam_rtk_enabled,
)
from .nav_readiness import (
    failure_reason_with_detail,
    gnss_readiness_nodes,
    module_readiness_action_with_overrides,
    module_readiness_failure_reason,
    module_readiness_type,
    navigation_state_dir,
    readiness_failure_detail_path,
    runtime_script_path,
    timeout_text_for_reason,
    trigger_action,
    write_yaml_atomic,
)


def supervisor_script_path():
    return runtime_script_path("navigation_supervisor.py")



def supervisor_actions(config, navigate_config_path):
    state_dir = navigation_state_dir(navigate_config_path or default_navigate_config_path())
    snapshot_path = write_snapshot(config)
    supervisor = ExecuteProcess(
        cmd=[
            "python3",
            supervisor_script_path(),
            "node",
            "--config",
            snapshot_path,
            "--service-name",
            str(config_value(config, "bringup", "start_service", "/navigation_bringup/start")),
            "--state-dir",
            state_dir,
            "--result-timeout",
            str(float(config_value(config, "bringup", "result_timeout_seconds", 0.0))),
        ],
        name="navigation_supervisor",
        output="screen",
        sigterm_timeout="22",
        sigkill_timeout="3",
    )

    def cleanup_snapshot(_event, _context):
        try:
            os.unlink(snapshot_path)
        except FileNotFoundError:
            pass

    return [RegisterEventHandler(OnProcessExit(target_action=supervisor, on_exit=cleanup_snapshot)), supervisor]


def include_package_launch(package_name, launch_file, enabled, launch_arguments=None):
    return IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            PathJoinSubstitution([FindPackageShare(package_name), "launch", launch_file])
        ),
        launch_arguments=(launch_arguments or {}).items(),
        condition=IfCondition(enabled),
    )



def delayed_include(delay_seconds, action):
    if delay_seconds <= 0.0:
        return action
    return TimerAction(period=delay_seconds, actions=[action])



def delayed_actions(delay_seconds, actions):
    if delay_seconds <= 0.0:
        return actions
    return [TimerAction(period=delay_seconds, actions=actions)]



def append_navigation_group(
    actions,
    previous_wait,
    previous_failure_reason,
    previous_failure_detail,
    launch_action,
    wait_action,
    delay_seconds,
    shutdown_on_readiness_failure,
    state_dir=None,
    run_id=None,
):
    if previous_wait is None:
        if launch_action is not None:
            actions.append(launch_action)
        actions.append(wait_action)
        return wait_action

    next_actions = ([launch_action] if launch_action is not None else []) + [wait_action]
    if delay_seconds > 0.0:
        next_actions = [TimerAction(period=delay_seconds, actions=next_actions)]

    def on_previous_wait_exit(event, _context):
        if event.returncode != 0:
            reason = failure_reason_with_detail(previous_failure_reason, previous_failure_detail)
            reason = f"{reason}; exit_code={event.returncode}; not starting the next module"
            print(
                f"[navigation] {reason}"
            )
            return report_result_actions(
                state_dir,
                run_id,
                False,
                reason,
                shutdown_after=(state_dir is not None or shutdown_on_readiness_failure),
            )
        return next_actions

    actions.append(
        RegisterEventHandler(
            OnProcessExit(
                target_action=previous_wait,
                on_exit=on_previous_wait_exit,
            )
        )
    )
    return wait_action



def report_result_actions(state_dir, run_id, success, reason, shutdown_after=False):
    if not state_dir:
        if shutdown_after:
            return [EmitEvent(event=Shutdown(reason=reason))]
        return []

    def write_result(_context):
        result_path = os.path.join(state_dir, "result.yaml")
        write_yaml_atomic(
            result_path,
            {
                "run_id": str(run_id or ""),
                "success": bool(success),
                "reason": reason,
                "reported_at": time.time(),
            },
        )
        print(f"[navigation] reported result: success={bool(success)} reason={reason}")
        if shutdown_after:
            return [TimerAction(period=0.5, actions=[EmitEvent(event=Shutdown(reason=reason))])]
        return []

    return [OpaqueFunction(function=write_result)]



def append_final_result_handler(
    actions,
    previous_wait,
    previous_failure_reason,
    previous_failure_detail,
    state_dir,
    run_id,
    shutdown_on_readiness_failure,
):
    if previous_wait is None:
        actions.extend(report_result_actions(state_dir, run_id, True, "navigation startup complete"))
        return

    def on_final_wait_exit(event, _context):
        if event.returncode != 0:
            reason = failure_reason_with_detail(previous_failure_reason, previous_failure_detail)
            reason = f"{reason}; exit_code={event.returncode}"
            print(f"[navigation] {reason}")
            return report_result_actions(
                state_dir,
                run_id,
                False,
                reason,
                shutdown_after=(state_dir is not None or shutdown_on_readiness_failure),
            )
        return report_result_actions(state_dir, run_id, True, "navigation startup complete")

    actions.append(
        RegisterEventHandler(
            OnProcessExit(
                target_action=previous_wait,
                on_exit=on_final_wait_exit,
            )
        )
    )



def build_navigation_actions(context, config, state_dir=None, run_id=None, use_launch_overrides=True):
    # Readiness is derived per worker; preserve the requested settings in snapshots.
    config = copy.deepcopy(config)
    sequence = apply_module_switches(config_sequence(config), config.get("launch_module_switches", {}))
    delay = override_or_config_typed(
        context,
        "navigation_start_delay_seconds",
        config,
        "bringup",
        "start_delay_seconds",
        1.0,
        float,
        use_launch_overrides,
    )
    should_wait_for_readiness = as_bool(
        config_value(
            config,
            "bringup",
            "wait_for_readiness",
            config_value(config, "bringup", "wait_for_nodes", True),
        )
    )
    shutdown_on_readiness_failure = as_bool(
        config_value(config, "bringup", "shutdown_on_readiness_failure", True)
    )
    wait_timeout = float(config_value(config, "bringup", "wait_timeout_seconds", 10.0))

    nav_bridge_launch = include_package_launch(
        "nav_bridge",
        "nav_bridge.launch.py",
        "true",
        optional_module_arguments(context, config, "nav_bridge", use_launch_overrides),
    )
    nav_bridge_enabled = sequence_module_enabled(
        context, "enable_nav_bridge", sequence, "nav_bridge", use_launch_overrides
    )

    livox_launch = include_package_launch(
        "livox_ros_driver2",
        str(config_value(config, "livox", "launch_file", "msg_multi_MID360_launch.py")),
        "true",
        optional_module_arguments(context, config, "livox", use_launch_overrides),
    )
    livox_enabled = sequence_module_enabled(
        context, "enable_livox", sequence, "livox", use_launch_overrides
    )
    slam_arguments = optional_module_arguments(context, config, "slam", use_launch_overrides)
    slam_launch = include_package_launch(
        "faster_lio",
        "slam.launch.py",
        "true",
        {
            **slam_arguments,
            "relocal": as_bool_text(
                override_or_config_bool(
                    context, "slam_relocal", config, "slam", "relocal", True, use_launch_overrides
                )
            ),
            "prior_dir": override_or_config(
                context, "slam_prior_dir", config, "slam", "prior_dir", "", use_launch_overrides
            ),
            "rviz": as_bool_text(
                override_or_config_bool(
                    context, "slam_rviz", config, "slam", "rviz", False, use_launch_overrides
                )
            ),
            "pgo": as_bool_text(
                override_or_config_bool(
                    context, "slam_pgo", config, "slam", "pgo", False, use_launch_overrides
                )
            ),
            "odom_imu": as_bool_text(
                override_or_config_bool(
                    context, "slam_odom_imu", config, "slam", "odom_imu", True, use_launch_overrides
                )
            ),
            "use_sim_time": as_bool_text(
                override_or_config_bool(
                    context, "slam_use_sim_time", config, "slam", "use_sim_time", False, use_launch_overrides
                )
            ),
        },
    )
    slam_enabled = sequence_module_enabled(
        context, "enable_slam", sequence, "slam", use_launch_overrides
    )
    terrain_launch = include_package_launch(
        "gridmapper",
        "local.launch.py",
        "true",
        {
            **optional_module_arguments(context, config, "terrain", use_launch_overrides),
            "rviz": as_bool_text(
                override_or_config_bool(
                    context, "terrain_rviz", config, "terrain", "rviz", False, use_launch_overrides
                )
            ),
            "use_gpu": as_bool_text(
                override_or_config_bool(
                    context, "terrain_use_gpu", config, "terrain", "use_gpu", True, use_launch_overrides
                )
            ),
        },
    )
    terrain_enabled = sequence_module_enabled(
        context, "enable_terrain", sequence, "terrain", use_launch_overrides
    )
    local_planner_launch = include_package_launch(
        "local_planner",
        "local_planner.launch.py",
        "true",
        {
            **optional_module_arguments(context, config, "local_planner", use_launch_overrides),
            "obstacle_snapshot_enabled": as_bool_text(
                config_value(config, "local_planner", "obstacle_snapshot_enabled", False)),
            "use_sim_time": as_bool_text(
                override_or_config_bool(
                    context,
                    "local_planner_use_sim_time",
                    config,
                    "local_planner",
                    "use_sim_time",
                    False,
                    use_launch_overrides,
                )
            ),
            "start_rviz": as_bool_text(
                override_or_config_bool(
                    context,
                    "local_planner_start_rviz",
                    config,
                    "local_planner",
                    "start_rviz",
                    False,
                    use_launch_overrides,
                )
            ),
        },
    )
    local_planner_enabled = sequence_module_enabled(
        context, "enable_local_planner", sequence, "local_planner", use_launch_overrides
    )
    global_planner_launch = include_package_launch(
        "multi_map_nav",
        "multi_map_nav.launch.py",
        "true",
        {
            **optional_module_arguments(context, config, "global_planner", use_launch_overrides),
            "use_sim_time": as_bool_text(
                config_value(config, "global_planner", "use_sim_time", False)
            ),
            "multi_map_dir": os.path.expanduser(
                os.path.expandvars(
                    override_or_config(
                        context,
                        "global_multi_map_dir",
                        config,
                        "global_planner",
                        "multi_map_dir",
                        override_or_config(
                            context,
                            "slam_prior_dir",
                            config,
                            "slam",
                            "prior_dir",
                            "",
                            use_launch_overrides,
                        ),
                        use_launch_overrides,
                    )
                )
            ),
            "initial_map": override_or_config(
                context,
                "global_initial_map",
                config,
                "global_planner",
                "initial_map",
                "map_000",
                use_launch_overrides,
            ),
            "use_fake_cmdvel": as_bool_text(
                override_or_config_bool(
                    context,
                    "global_use_fake_cmdvel",
                    config,
                    "global_planner",
                    "use_fake_cmdvel",
                    True,
                    use_launch_overrides,
                )
            ),
            "patrol_loops": str(
                override_or_config_typed(
                    context,
                    "global_patrol_loops",
                    config,
                    "global_planner",
                    "patrol_loops",
                    1,
                    int,
                    use_launch_overrides,
                )
            ),
            "waypoint_dwell_time": str(
                override_or_config_typed(
                    context,
                    "global_waypoint_dwell_time",
                    config,
                    "global_planner",
                    "waypoint_dwell_time",
                    2.0,
                    float,
                    use_launch_overrides,
                )
            ),
        },
    )
    global_planner_enabled = sequence_module_enabled(
        context, "enable_global_planner", sequence, "global_planner", use_launch_overrides
    )

    gnss_enabled = sequence_module_enabled(
        context, "enable_gnss", sequence, "gnss", use_launch_overrides
    )
    gnss_device = str(config.get("gnss", {}).get("device", "g90"))
    ntrip_requested = as_bool(config.get("gnss", {}).get("ntrip", False))
    ntrip_enabled = (
        gnss_enabled and gnss_device == "g90" and ntrip_requested and
        slam_rtk_enabled(context, slam_arguments)
    )
    if gnss_enabled:
        print(f"[navigation] GNSS receiver enabled; local NTRIP account client "
              f"{'enabled' if ntrip_enabled else 'disabled'} "
              "(requires rtk.enable=true, gnss.ntrip=true and device=g90)")
    if module_readiness_type(config, "gnss") == "nodes":
        config.setdefault("gnss", {}).setdefault("readiness", {})["nodes"] = \
            gnss_readiness_nodes(config, ntrip_enabled)
    gnss_launch = include_package_launch(
        "gnss_driver", "driver.launch.py", "true",
        launch_arguments={
            **optional_module_arguments(context, config, "gnss", use_launch_overrides),
            "device": gnss_device,
            "ntrip": as_bool_text(ntrip_enabled),
            "export_polyline": as_bool_text(as_bool(config.get("gnss", {}).get("export_polyline", False))),
        },
    )

    def detail_path(section):
        if state_dir and run_id:
            return readiness_failure_detail_path(state_dir, run_id, section)
        return None

    navigation_groups = {
        "nav_bridge": (
            nav_bridge_enabled,
            nav_bridge_launch,
            module_readiness_action_with_overrides(
                context, config, "nav_bridge", [], wait_timeout, use_launch_overrides, detail_path("nav_bridge")
            ),
            module_readiness_failure_reason(config, "nav_bridge", [], wait_timeout, detail_path("nav_bridge")),
            detail_path("nav_bridge"),
        ),
        "livox": (
            livox_enabled,
            livox_launch,
            module_readiness_action_with_overrides(
                context,
                config,
                "livox",
                ["/livox_lidar_publisher"],
                wait_timeout,
                use_launch_overrides,
                detail_path("livox"),
            ),
            module_readiness_failure_reason(config, "livox", ["/livox_lidar_publisher"], wait_timeout, detail_path("livox")),
            detail_path("livox"),
        ),
        "slam": (
            slam_enabled,
            slam_launch,
            module_readiness_action_with_overrides(
                context, config, "slam", ["/laser_mapping"], wait_timeout, use_launch_overrides, detail_path("slam")
            ),
            module_readiness_failure_reason(config, "slam", ["/laser_mapping"], wait_timeout, detail_path("slam")),
            detail_path("slam"),
        ),
        "gnss": (
            gnss_enabled,
            gnss_launch,
            module_readiness_action_with_overrides(
                context, config, "gnss", ["/gnss_device"], wait_timeout, use_launch_overrides, detail_path("gnss")
            ),
            module_readiness_failure_reason(config, "gnss", ["/gnss_device"], wait_timeout, detail_path("gnss")),
            detail_path("gnss"),
        ),
        "terrain": (
            terrain_enabled,
            terrain_launch,
            module_readiness_action_with_overrides(
                context,
                config,
                "terrain",
                ["/gridmapper_node"],
                wait_timeout,
                use_launch_overrides,
                detail_path("terrain"),
            ),
            module_readiness_failure_reason(config, "terrain", ["/gridmapper_node"], wait_timeout, detail_path("terrain")),
            detail_path("terrain"),
        ),
        "local_planner": (
            local_planner_enabled,
            local_planner_launch,
            module_readiness_action_with_overrides(
                context,
                config,
                "local_planner",
                ["/localPlanner", "/pathFollower"],
                wait_timeout,
                use_launch_overrides,
                detail_path("local_planner"),
            ),
            module_readiness_failure_reason(
                config,
                "local_planner",
                ["/localPlanner", "/pathFollower"],
                wait_timeout,
                detail_path("local_planner"),
            ),
            detail_path("local_planner"),
        ),
        "global_planner": (
            global_planner_enabled,
            global_planner_launch,
            module_readiness_action_with_overrides(
                context,
                config,
                "global_planner",
                ["/multi_map_nav_node", "/planner_server", "/controller_server"],
                wait_timeout,
                use_launch_overrides,
                detail_path("global_planner"),
            ),
            module_readiness_failure_reason(
                config,
                "global_planner",
                ["/multi_map_nav_node", "/planner_server", "/controller_server"],
                wait_timeout,
                detail_path("global_planner"),
            ),
            detail_path("global_planner"),
        ),
    }

    actions_config = config.get("bringup", {}).get("actions", {})
    if isinstance(actions_config, dict):
        for action_name, action in actions_config.items():
            if not isinstance(action, dict):
                continue
            action_type = str(action.get("type", "trigger_service")).strip().lower()
            service = str(action.get("service", "")).strip()
            timeout = float(action.get("timeout_seconds", 5.0))
            failure_detail = detail_path(f"action_{action_name}")
            if action_type != "trigger_service" or not service:
                continue
            navigation_groups[str(action_name)] = (
                True,
                None,
                trigger_action(str(action_name), service, timeout, failure_detail),
                f"action {action_name} failed: trigger service {service} did not return success {timeout_text_for_reason(timeout)}",
                failure_detail,
            )

    ordered_navigation_groups = []
    seen_group_names = set()
    for name in sequence:
        if name in seen_group_names:
            print(f"[navigation] duplicate sequence entry skipped: {name}")
            continue
        seen_group_names.add(name)

        group = navigation_groups.get(name)
        if group is None:
            print(f"[navigation] unknown sequence entry skipped: {name}")
            continue

        enabled, launch_action, ready_action, failure_reason, failure_detail = group
        ordered_navigation_groups.append((enabled, launch_action, name, ready_action, failure_reason, failure_detail))

    if not should_wait_for_readiness:
        actions = []
        launch_index = 0
        for enabled, launch_action, name, ready_action, _failure_reason, _failure_detail in ordered_navigation_groups:
            if enabled:
                start_delay = delay * launch_index
                if launch_action is None:
                    actions.extend(delayed_actions(start_delay, [ready_action]))
                elif name == "nav_bridge" and module_readiness_type(config, name) == "nav_bridge":
                    actions.extend(delayed_actions(start_delay, [launch_action, ready_action]))
                else:
                    actions.append(delayed_include(start_delay, launch_action))
                launch_index += 1
        if state_dir:
            actions.extend(
                delayed_actions(
                    delay * launch_index,
                    report_result_actions(
                        state_dir,
                        run_id,
                        True,
                        "navigation startup launched without readiness waiting",
                    ),
                )
            )
        return actions

    actions = []
    previous_wait = None
    previous_failure_reason = None
    previous_failure_detail = None
    for enabled, launch_action, _name, ready_action, failure_reason, failure_detail in ordered_navigation_groups:
        if not enabled:
            continue
        previous_wait = append_navigation_group(
            actions,
            previous_wait,
            previous_failure_reason,
            previous_failure_detail,
            launch_action,
            ready_action,
            delay,
            shutdown_on_readiness_failure,
            state_dir=state_dir,
            run_id=run_id,
        )
        previous_failure_reason = failure_reason
        previous_failure_detail = failure_detail

    if state_dir:
        append_final_result_handler(
            actions,
            previous_wait,
            previous_failure_reason,
            previous_failure_detail,
            state_dir,
            run_id,
            shutdown_on_readiness_failure,
        )

    return actions
