import copy
import hashlib
import os
from pathlib import Path
import time

import yaml

from ament_index_python.packages import get_package_prefix

from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    EmitEvent,
    ExecuteProcess,
    IncludeLaunchDescription,
    OpaqueFunction,
    RegisterEventHandler,
    SetEnvironmentVariable,
    TimerAction,
)
from launch.events import Shutdown
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.substitutions import FindPackageShare
from launch_ros.utilities.to_parameters_list import is_node_name_matched

from inspection_bringup.config_loader import (
    apply_module_switches, default_config_dir,
    load_config as load_bringup_config, resolve_files, write_snapshot,
)


# Optional child-launch inputs. Unset values are not forwarded, preserving
# each child package's existing defaults and old deployments.
MODULE_ARGUMENTS = (
    ("nav_bridge_robot_type", "nav_bridge", "robot_type", "robot_type"),
    ("nav_bridge_config", "nav_bridge", "config", "params_file"),
    ("nav_bridge_cyclonedds_config", "nav_bridge", "cyclonedds_config", "cyclonedds_config"),
    ("livox_config", "livox", "config", "user_config_path"),
    ("slam_config", "slam", "config", "config"),
    ("gnss_config", "gnss", "config", "config"),
    ("gnss_ntrip_config", "gnss", "ntrip_config", "ntrip_config"),
    ("terrain_config", "terrain", "config", "params_file"),
    ("local_planner_config", "local_planner", "config", "config"),
    ("global_config", "global_planner", "config", "params_path"),
)


def optional_module_arguments(context, config, section, use_launch_overrides):
    arguments = {}
    for name, module, key, child_name in MODULE_ARGUMENTS:
        if module != section:
            continue
        value = override_or_config(context, name, config, module, key, "", use_launch_overrides)
        if value:
            arguments[child_name] = value
    return arguments


def slam_rtk_enabled(context, slam_arguments):
    """Read the same parameter file and node selectors as the SLAM child launch."""
    path = Path(slam_arguments.get("config", "mid360.yaml"))
    if not path.is_absolute():
        path = Path(FindPackageShare("faster_lio").perform(context)) / "config" / path

    def node_parameters(mapping, namespace=()):
        for name, value in mapping.items():
            if name == "ros__parameters":
                if is_node_name_matched("/" + "/".join(namespace), "/laser_mapping"):
                    yield value
            elif isinstance(value, dict):
                yield from node_parameters(value, (*namespace, name.strip("/")))

    # rcl/rclcpp apply matching entries in file order, including wildcards.
    # Keep that order when nested and dotted parameter spellings are mixed.
    enabled = False  # faster_lio's declared default.
    for parameters in node_parameters(load_yaml_file(path)):
        for name, value in parameters.items():
            if name == "rtk" and isinstance(value, dict) and "enable" in value:
                value = value["enable"]
            elif name != "rtk.enable":
                continue
            if not isinstance(value, bool):
                raise ValueError(f"{path}: laser_mapping rtk.enable must be a boolean")
            enabled = value
    return enabled


def gnss_readiness_nodes(config, ntrip_enabled):
    """Keep custom checks, but derive managed nodes from what will actually start."""
    nodes = readiness_list(config, "gnss", "nodes", [])
    nodes = [node for node in nodes if node.lstrip("/") not in ("gnss_device", "ntrip_client")]
    return ["/gnss_device", *(["/ntrip_client"] if ntrip_enabled else []), *nodes]


def apply_launch_overrides(context, config):
    """Resolve CLI values before the service-mode supervisor receives a snapshot."""
    config = copy.deepcopy(config)
    old_robot_type = config.get('nav_bridge', {}).get('robot_type', 'x30')
    specs = [(name, section + "." + key, str) for name, section, key, _ in MODULE_ARGUMENTS]
    specs += [
        ("livox_launch_file", "livox.launch_file", str),
        ("navigation_start_delay_seconds", "bringup.start_delay_seconds", float),
        ("nav_bridge_wait_topics", "nav_bridge.readiness.topics", split_list_text),
        ("nav_bridge_stand_service", "nav_bridge.readiness.stand_service", str),
        ("nav_bridge_topic_timeout_seconds", "nav_bridge.readiness.topic_timeout_seconds", float),
        ("nav_bridge_stand_timeout_seconds", "nav_bridge.readiness.stand_timeout_seconds", float),
        ("slam_relocal", "slam.relocal", as_bool),
        ("slam_prior_dir", "slam.prior_dir", str),
        ("slam_rviz", "slam.rviz", as_bool),
        ("slam_pgo", "slam.pgo", as_bool),
        ("slam_odom_imu", "slam.odom_imu", as_bool),
        ("slam_use_sim_time", "slam.use_sim_time", as_bool),
        ("terrain_rviz", "terrain.rviz", as_bool),
        ("terrain_use_gpu", "terrain.use_gpu", as_bool),
        ("local_planner_use_sim_time", "local_planner.use_sim_time", as_bool),
        ("local_planner_start_rviz", "local_planner.start_rviz", as_bool),
        ("global_initial_map", "global_planner.initial_map", str),
        ("global_multi_map_dir", "global_planner.multi_map_dir", str),
        ("global_use_fake_cmdvel", "global_planner.use_fake_cmdvel", as_bool),
        ("global_waypoint_dwell_time", "global_planner.waypoint_dwell_time", float),
        ("global_patrol_loops", "global_planner.patrol_loops", int),
    ]
    for name, dotted, cast in specs:
        value = LaunchConfiguration(name).perform(context)
        if value == "":
            continue
        parts = dotted.split(".")
        cursor = config
        for key in parts[:-1]:
            cursor = cursor.setdefault(key, {})
        cursor[parts[-1]] = cast(value)
    switches = {}
    for module in ("nav_bridge", "livox", "slam", "gnss", "terrain", "local_planner", "global_planner"):
        value = LaunchConfiguration("enable_" + module).perform(context)
        if value != "":
            switches[module] = as_bool(value)
    if switches:
        config["launch_module_switches"] = switches
    requested_robot_type = LaunchConfiguration('nav_bridge_robot_type').perform(context)
    if (requested_robot_type and requested_robot_type != old_robot_type and
            not LaunchConfiguration('nav_bridge_config').perform(context)):
        config.get('nav_bridge', {}).pop('config', None)
    return resolve_files(config, "navigation", "navigation launch arguments")


def default_navigate_config_path():
    return str(default_config_dir() / "navigate.yaml")


def runtime_script_path(name):
    source = Path(__file__).absolute().parents[1] / "runtime" / name
    if source.is_file():
        return str(source)
    return str(Path(get_package_prefix("inspection_bringup")) / "lib" / "inspection_bringup" / name)


def readiness_script_path():
    return runtime_script_path("wait_for_ready.py")


def supervisor_script_path():
    return runtime_script_path("navigation_supervisor.py")


def navigation_state_dir(config_path):
    expanded_path = os.path.abspath(os.path.expanduser(os.path.expandvars(config_path)))
    basename = os.path.splitext(os.path.basename(expanded_path))[0] or "navigate"
    path_hash = hashlib.sha1(expanded_path.encode("utf-8")).hexdigest()[:12]
    return os.path.join("/tmp", "inspection_bringup", "navigation", f"{basename}-{path_hash}")


def load_config(path):
    return load_bringup_config("navigation", path)


def write_yaml_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as output_file:
        yaml.safe_dump(data, output_file, sort_keys=False)
    os.replace(tmp_path, path)


def load_yaml_file(path):
    expanded_path = os.path.expanduser(os.path.expandvars(path))
    with open(expanded_path, "r", encoding="utf-8") as input_file:
        return yaml.safe_load(input_file) or {}


def readiness_failure_detail_path(state_dir, run_id, section):
    return os.path.join(state_dir, f"{run_id}_{section}_failure.yaml")


def config_value(config, section, key, fallback):
    value = config.get(section, {}).get(key, fallback)
    if value is None or value == "":
        return fallback
    return value


def as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def as_bool_text(value):
    return "true" if as_bool(value) else "false"


def override_or_config(context, name, config, section, key, fallback, use_launch_overrides=True):
    if not use_launch_overrides:
        return str(config_value(config, section, key, fallback))
    override = LaunchConfiguration(name).perform(context)
    if override != "":
        return override
    return str(config_value(config, section, key, fallback))


def override_or_config_bool(context, name, config, section, key, fallback, use_launch_overrides=True):
    if not use_launch_overrides:
        return as_bool(config_value(config, section, key, fallback))
    override = LaunchConfiguration(name).perform(context)
    if override != "":
        return as_bool(override)
    return as_bool(config_value(config, section, key, fallback))


def override_or_config_typed(
    context,
    name,
    config,
    section,
    key,
    fallback,
    value_type,
    use_launch_overrides=True,
):
    if not use_launch_overrides:
        return value_type(config_value(config, section, key, fallback))
    override = LaunchConfiguration(name).perform(context)
    value = override if override != "" else config_value(config, section, key, fallback)
    return value_type(value)


def split_list_text(value):
    if isinstance(value, list):
        return [str(item) for item in value]
    return [item.strip() for item in str(value).split(",") if item.strip()]


def override_or_config_list(context, name, config, section, key, fallback, use_launch_overrides=True):
    if not use_launch_overrides:
        return config_list(config, section, key, fallback)
    override = LaunchConfiguration(name).perform(context)
    if override != "":
        return split_list_text(override)
    return config_list(config, section, key, fallback)


def config_list(config, section, key, fallback):
    value = config.get(section, {}).get(key, fallback)
    if value is None or value == "":
        return fallback
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def config_sequence(config):
    bringup = config.get("bringup", {})
    if not isinstance(bringup, dict):
        bringup = {}
    if bringup.get("sequence") not in (None, ""):
        return config_list(config, "bringup", "sequence", [])

    modes = bringup.get("modes", {})
    mode = str(config.get("mode", "nav")).strip().lower()
    if isinstance(modes, dict) and isinstance(modes.get(mode), dict):
        mode_config = modes[mode]
        if mode == "manual" and not str(config.get("slam", {}).get("prior_dir", "")).strip():
            sequence = mode_config.get("bridge_only_sequence", [])
        else:
            sequence = mode_config.get("sequence", [])
        if isinstance(sequence, list) and sequence:
            return [str(item) for item in sequence]

    manual_sequence = config_list(config, "bringup", "manual_sequence", [])
    nav_extension_sequence = config_list(config, "bringup", "nav_extension_sequence", [])
    if manual_sequence or nav_extension_sequence:
        return manual_sequence + nav_extension_sequence
    return ["nav_bridge", "livox", "slam", "terrain", "local_planner", "global_planner"]


def action_config(config, action_name):
    actions = config.get("bringup", {}).get("actions", {})
    if not isinstance(actions, dict):
        return {}
    value = actions.get(action_name, {})
    return value if isinstance(value, dict) else {}


def sequence_module_enabled(context, override_name, sequence, module_name, use_launch_overrides=True):
    if use_launch_overrides:
        override = LaunchConfiguration(override_name).perform(context)
        if override != "":
            return as_bool(override)
    return module_name in sequence


def module_config(config, section):
    value = config.get(section, {})
    return value if isinstance(value, dict) else {}


def readiness_config(config, section):
    value = module_config(config, section).get("readiness", {})
    return value if isinstance(value, dict) else {}


def readiness_value(config, section, key, fallback):
    value = readiness_config(config, section).get(key, fallback)
    if value is None or value == "":
        return fallback
    return value


def readiness_list(config, section, key, fallback):
    value = readiness_value(config, section, key, fallback)
    return split_list_text(value)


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


def wait_for_nodes_action(name, nodes, timeout, failure_detail=None):
    return ExecuteProcess(
        cmd=[
            "python3",
            readiness_script_path(),
            "nodes",
            "--name",
            name,
            "--timeout",
            str(timeout),
            *( ["--failure-detail", failure_detail] if failure_detail else [] ),
            *nodes,
        ],
        name=f"wait_for_{name}_nodes",
        output="screen",
    )


def wait_for_health_action(name, topic, timeout, failure_detail=None):
    return ExecuteProcess(
        cmd=[
            "python3",
            readiness_script_path(),
            "health",
            "--name",
            name,
            "--topic",
            topic,
            "--timeout",
            str(timeout),
            *( ["--failure-detail", failure_detail] if failure_detail else [] ),
        ],
        name=f"wait_for_{name}_health",
        output="screen",
    )


def nav_bridge_ready_action(
    topics,
    stand_service,
    topic_timeout,
    stand_timeout,
    charge_precheck,
    charge_state_topic,
    charge_command_service,
    charge_executor_exit_service,
    charge_check_timeout,
    charge_exit_timeout,
    charge_poll_interval,
    failure_detail=None,
):
    topic_args = []
    for topic in topics:
        topic_args.extend(["--topic", topic])

    return ExecuteProcess(
        cmd=[
            "python3",
            readiness_script_path(),
            "nav_bridge",
            "--stand-service",
            stand_service,
            "--topic-timeout",
            str(topic_timeout),
            "--stand-timeout",
            str(stand_timeout),
            "--charge-state-topic",
            charge_state_topic,
            "--charge-command-service",
            charge_command_service,
            "--charge-executor-exit-service",
            charge_executor_exit_service,
            "--charge-check-timeout",
            str(charge_check_timeout),
            "--charge-exit-timeout",
            str(charge_exit_timeout),
            "--charge-poll-interval",
            str(charge_poll_interval),
            *( ["--charge-precheck"] if charge_precheck else [] ),
            "--skip-stand",
            *( ["--failure-detail", failure_detail] if failure_detail else [] ),
            *topic_args,
        ],
        name="wait_for_nav_bridge_ready",
        output="screen",
    )


def trigger_action(name, service, timeout, failure_detail=None):
    cmd = [
        "python3",
        readiness_script_path(),
        "trigger",
        "--name",
        name,
        "--service",
        service,
        "--timeout",
        str(timeout),
    ]
    if failure_detail:
        cmd.extend(["--failure-detail", failure_detail])
    return ExecuteProcess(cmd=cmd, name=f"wait_for_{name}", output="screen")


def localization_init_ready_action(
    status_topic,
    timeout,
    blocked_is_failure,
    release_control_on_blocked,
    release_control_service,
    release_control_timeout,
    failure_detail=None,
):
    cmd = [
        "python3",
        readiness_script_path(),
        "localization-init",
        "--status-topic",
        status_topic,
        "--timeout",
        str(timeout),
    ]
    if blocked_is_failure:
        cmd.append("--blocked-is-failure")
    if release_control_on_blocked:
        cmd.extend(
            [
                "--release-control-on-blocked",
                "--release-control-service",
                release_control_service,
                "--release-control-timeout",
                str(release_control_timeout),
            ]
        )
    if failure_detail:
        cmd.extend(["--failure-detail", failure_detail])

    return ExecuteProcess(
        cmd=cmd,
        name="wait_for_slam_localization_init",
        output="screen",
    )


def module_readiness_action(context, config, section, fallback_nodes, fallback_timeout, failure_detail=None):
    return module_readiness_action_with_overrides(
        context,
        config,
        section,
        fallback_nodes,
        fallback_timeout,
        True,
        failure_detail,
    )


def module_readiness_action_with_overrides(
    context,
    config,
    section,
    fallback_nodes,
    fallback_timeout,
    use_launch_overrides,
    failure_detail=None,
):
    ready_type = str(readiness_value(config, section, "type", "nodes"))

    if ready_type == "nodes":
        return wait_for_nodes_action(
            section,
            readiness_list(config, section, "nodes", fallback_nodes),
            float(readiness_value(config, section, "timeout_seconds", fallback_timeout)),
            failure_detail,
        )

    if ready_type == "topics":
        cmd = [
                "python3",
                readiness_script_path(),
                "topics",
                "--name",
                section,
                "--timeout",
                str(float(readiness_value(config, section, "timeout_seconds", fallback_timeout))),
            ]
        if failure_detail:
            cmd.extend(["--failure-detail", failure_detail])
        cmd.extend(readiness_list(config, section, "topics", []))
        return ExecuteProcess(
            cmd=cmd,
            name=f"wait_for_{section}_topics",
            output="screen",
        )

    if ready_type == "health":
        return wait_for_health_action(
            section,
            str(readiness_value(config, section, "topic", f"/{section}/health")),
            float(readiness_value(config, section, "timeout_seconds", fallback_timeout)),
            failure_detail,
        )

    if ready_type == "nav_bridge":
        return nav_bridge_ready_action(
            override_or_config_list(
                context,
                "nav_bridge_wait_topics",
                {"nav_bridge": readiness_config(config, "nav_bridge")},
                "nav_bridge",
                "topics",
                readiness_list(config, section, "topics", ["/battery/level"]),
                use_launch_overrides,
            ),
            override_or_config(
                context,
                "nav_bridge_stand_service",
                {"nav_bridge": readiness_config(config, "nav_bridge")},
                "nav_bridge",
                "stand_service",
                "/nav_bridge_node/stand",
                use_launch_overrides,
            ),
            override_or_config_typed(
                context,
                "nav_bridge_topic_timeout_seconds",
                {"nav_bridge": readiness_config(config, "nav_bridge")},
                "nav_bridge",
                "topic_timeout_seconds",
                fallback_timeout,
                float,
                use_launch_overrides,
            ),
            override_or_config_typed(
                context,
                "nav_bridge_stand_timeout_seconds",
                {"nav_bridge": readiness_config(config, "nav_bridge")},
                "nav_bridge",
                "stand_timeout_seconds",
                fallback_timeout,
                float,
                use_launch_overrides,
            ),
            as_bool(readiness_value(config, section, "charge_precheck", True)),
            str(readiness_value(config, section, "charge_state_topic", "/charge_manager_state")),
            str(readiness_value(config, section, "charge_command_service", "/nav_bridge_node/charge_command")),
            str(
                readiness_value(
                    config,
                    section,
                    "charge_executor_exit_service",
                    "/inspection_charge_executor/undock",
                )
            ),
            float(readiness_value(config, section, "charge_check_timeout_seconds", 10.0)),
            float(readiness_value(config, section, "charge_exit_timeout_seconds", 300.0)),
            float(readiness_value(config, section, "charge_poll_interval_seconds", 0.5)),
            failure_detail,
        )

    if ready_type == "localization_init":
        return localization_init_ready_action(
            str(readiness_value(config, section, "status_topic", "/localization_init_status")),
            float(readiness_value(config, section, "timeout_seconds", 120.0)),
            as_bool(readiness_value(config, section, "blocked_is_failure", False)),
            as_bool(readiness_value(config, section, "release_control_on_blocked", False)),
            str(readiness_value(config, section, "release_control_service", "/nav_bridge_node/release_control")),
            float(readiness_value(config, section, "release_control_timeout_seconds", 5.0)),
            failure_detail,
        )

    print(f"[navigation] unknown readiness type for {section}: {ready_type}; falling back to nodes")
    return wait_for_nodes_action(section, fallback_nodes, fallback_timeout, failure_detail)


def module_readiness_type(config, section):
    return str(readiness_value(config, section, "type", "nodes"))


def read_failure_detail(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        return load_yaml_file(path)
    except Exception as exc:
        return {"reason": f"failed to read failure detail: {exc}"}


def failure_reason_with_detail(base_reason, failure_detail):
    detail = read_failure_detail(failure_detail)
    detail_reason = str(detail.get("reason", "")).strip()
    if detail_reason:
        return f"{base_reason}; detail={detail_reason}"
    return base_reason


def module_readiness_failure_reason(config, section, fallback_nodes, fallback_timeout, failure_detail=None):
    ready_type = module_readiness_type(config, section)

    if ready_type == "nav_bridge":
        topics = readiness_list(config, section, "topics", ["/battery/level"])
        topic_timeout = float(readiness_value(config, section, "topic_timeout_seconds", fallback_timeout))
        stand_service = str(readiness_value(config, section, "stand_service", "/nav_bridge_node/stand"))
        stand_timeout = float(readiness_value(config, section, "stand_timeout_seconds", fallback_timeout))
        base_reason = (
            f"{section} readiness failed: no message on topics {topics} within "
            f"{topic_timeout:.1f}s or {stand_service} did not return success within {stand_timeout:.1f}s"
        )
        return base_reason

    if ready_type == "localization_init":
        status_topic = str(readiness_value(config, section, "status_topic", "/localization_init_status"))
        timeout = float(readiness_value(config, section, "timeout_seconds", 120.0))
        blocked_is_failure = as_bool(readiness_value(config, section, "blocked_is_failure", False))
        blocked_text = "entered INITIAL_REGISTRATION_BLOCKED or " if blocked_is_failure else ""
        base_reason = (
            f"{section} readiness failed: localization init {blocked_text}"
            f"did not reach TRACKING on {status_topic} {timeout_text_for_reason(timeout)}"
        )
        return base_reason

    if ready_type == "health":
        topic = str(readiness_value(config, section, "topic", f"/{section}/health"))
        timeout = float(readiness_value(config, section, "timeout_seconds", fallback_timeout))
        return f"{section} readiness failed: health topic {topic} did not report OK {timeout_text_for_reason(timeout)}"

    if ready_type == "topics":
        topics = readiness_list(config, section, "topics", [])
        timeout = float(readiness_value(config, section, "timeout_seconds", fallback_timeout))
        base_reason = f"{section} readiness failed: no message on topics {topics} {timeout_text_for_reason(timeout)}"
        return base_reason

    nodes = readiness_list(config, section, "nodes", fallback_nodes)
    timeout = float(readiness_value(config, section, "timeout_seconds", fallback_timeout))
    base_reason = f"{section} readiness failed: nodes {nodes} not ready {timeout_text_for_reason(timeout)}"
    return base_reason


def timeout_text_for_reason(timeout):
    if timeout <= 0.0:
        return "before shutdown"
    return f"within {timeout:.1f}s"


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


def generate_launch_description():
    declared_arguments = [
        *(DeclareLaunchArgument(name, default_value="", description=f"Optional {section}.{key} override.")
          for name, section, key, _ in MODULE_ARGUMENTS),
        DeclareLaunchArgument("livox_launch_file", default_value="", description="Livox launch filename."),
        DeclareLaunchArgument(
            "navigate_config_path",
            default_value="",
            description="Standalone navigation YAML; empty selects defaults + model + robot.yaml.",
        ),
        DeclareLaunchArgument(
            "navigation_state_dir",
            default_value="",
            description="Internal per-request directory used to report startup results.",
        ),
        DeclareLaunchArgument(
            "navigation_run_id",
            default_value="",
            description="Internal per-request identifier used to report startup results.",
        ),
        DeclareLaunchArgument("enable_nav_bridge", default_value="", description="Start nav_bridge."),
        DeclareLaunchArgument(
            "nav_bridge_wait_topics",
            default_value="",
            description="Comma-separated topics used to verify nav_bridge readiness.",
        ),
        DeclareLaunchArgument(
            "nav_bridge_stand_service",
            default_value="",
            description="Trigger service called after nav_bridge topic data is available.",
        ),
        DeclareLaunchArgument(
            "nav_bridge_topic_timeout_seconds",
            default_value="",
            description="Timeout for waiting for nav_bridge topic data.",
        ),
        DeclareLaunchArgument(
            "nav_bridge_stand_timeout_seconds",
            default_value="",
            description="Timeout for the nav_bridge stand service call.",
        ),
        DeclareLaunchArgument("enable_livox", default_value="", description="Start MID360 Livox driver."),
        DeclareLaunchArgument("enable_slam", default_value="", description="Start faster_lio localization."),
        DeclareLaunchArgument("enable_gnss", default_value="", description="Start GNSS receiver and optional NTRIP."),
        DeclareLaunchArgument("enable_terrain", default_value="", description="Start gridmapper local terrain."),
        DeclareLaunchArgument("enable_local_planner", default_value="", description="Start local planner."),
        DeclareLaunchArgument("enable_global_planner", default_value="", description="Start multi-map navigation."),
        DeclareLaunchArgument(
            "navigation_start_delay_seconds",
            default_value="",
            description="Delay between navigation launch groups.",
        ),
        DeclareLaunchArgument("slam_relocal", default_value="", description="Enable faster_lio relocal mode."),
        DeclareLaunchArgument("slam_prior_dir", default_value="", description="faster_lio prior directory."),
        DeclareLaunchArgument("slam_rviz", default_value="", description="Start faster_lio RViz."),
        DeclareLaunchArgument("slam_pgo", default_value="", description="Start faster_lio PGO."),
        DeclareLaunchArgument("slam_odom_imu", default_value="", description="Enable faster_lio IMU odometry."),
        DeclareLaunchArgument("slam_use_sim_time", default_value="", description="Use sim time for faster_lio."),
        DeclareLaunchArgument("terrain_rviz", default_value="", description="Start gridmapper RViz."),
        DeclareLaunchArgument("terrain_use_gpu", default_value="", description="Enable gridmapper GPU acceleration."),
        DeclareLaunchArgument(
            "local_planner_use_sim_time",
            default_value="",
            description="Use sim time for local planner.",
        ),
        DeclareLaunchArgument(
            "local_planner_start_rviz",
            default_value="",
            description="Start local planner RViz.",
        ),
        DeclareLaunchArgument("global_initial_map", default_value="", description="Initial multi-map map name."),
        DeclareLaunchArgument(
            "global_multi_map_dir",
            default_value="",
            description="Path to gridmapper data/Output/multi_maps directory.",
        ),
        DeclareLaunchArgument(
            "global_use_fake_cmdvel",
            default_value="",
            description="Use cmd_vel_fake in multi-map navigation.",
        ),
        DeclareLaunchArgument(
            "global_waypoint_dwell_time",
            default_value="",
            description="Dwell time at through-poses waypoints.",
        ),
        DeclareLaunchArgument("global_patrol_loops", default_value="", description="Patrol loop count."),
    ]

    return LaunchDescription(
        [
            SetEnvironmentVariable(
                "RCUTILS_CONSOLE_OUTPUT_FORMAT",
                "[{time}] [{severity}] [{name}]: {message}",
            ),
            SetEnvironmentVariable("RCUTILS_COLORIZED_OUTPUT", "1"),
            SetEnvironmentVariable("RCUTILS_LOGGING_BUFFERED_STREAM", "0"),
        ]
        + declared_arguments
        + [OpaqueFunction(function=launch_setup)]
    )


def launch_setup(context):
    navigate_config_path = LaunchConfiguration("navigate_config_path").perform(context)
    config = apply_launch_overrides(context, load_config(navigate_config_path))
    # Resolve the shared switch once, before service-mode snapshots are created.
    # Workers reuse the captured value rather than rereading a changed robot.yaml.
    planner_config = config.setdefault("local_planner", {})
    if "obstacle_snapshot_enabled" not in planner_config:
        system_config = load_bringup_config("system")
        planner_config["obstacle_snapshot_enabled"] = as_bool(
            system_config.get("task_hub", {}).get("obstacle_snapshot_enabled", False))
    start_mode = str(config_value(config, "bringup", "start_mode", "immediate")).strip().lower()
    if start_mode == "service":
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

    state_dir = LaunchConfiguration("navigation_state_dir").perform(context).strip()
    run_id = LaunchConfiguration("navigation_run_id").perform(context).strip()
    if bool(state_dir) != bool(run_id):
        raise RuntimeError("navigation_state_dir and navigation_run_id must be provided together")
    return build_navigation_actions(
        context,
        config,
        state_dir=state_dir or None,
        run_id=run_id or None,
        # CLI values (including file origins) are already resolved above.
        use_launch_overrides=False,
    )




def load_failure_reason(state_dir, run_id, section):
    if not state_dir or not run_id:
        return ""
    path = readiness_failure_detail_path(state_dir, run_id, section)
    if not os.path.exists(path):
        return ""
    try:
        detail = load_yaml_file(path)
    except Exception as exc:
        return f"failed to read readiness detail: {exc}"
    reason = str(detail.get("reason", "")).strip()
    return reason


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
