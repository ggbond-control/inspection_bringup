"""Resolve navigation configuration and launch argument overrides."""

import copy
import os
from pathlib import Path

import yaml
from launch.substitutions import LaunchConfiguration
from launch_ros.substitutions import FindPackageShare
from launch_ros.utilities.to_parameters_list import is_node_name_matched

from inspection_bringup.config_loader import (
    default_config_dir,
    load_config as load_bringup_config,
    resolve_files,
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


def load_config(path):
    return load_bringup_config("navigation", path)


def load_yaml_file(path):
    expanded_path = os.path.expanduser(os.path.expandvars(path))
    with open(expanded_path, "r", encoding="utf-8") as input_file:
        return yaml.safe_load(input_file) or {}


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


def load_navigation_config(context, path):
    config = apply_launch_overrides(context, load_config(path))
    # Resolve the shared switch once, before service-mode snapshots are created.
    # Workers reuse the captured value rather than rereading a changed robot.yaml.
    planner_config = config.setdefault("local_planner", {})
    if "obstacle_snapshot_enabled" not in planner_config:
        system_config = load_bringup_config("system")
        planner_config["obstacle_snapshot_enabled"] = as_bool(
            system_config.get("task_hub", {}).get("obstacle_snapshot_enabled", False))
    return config
