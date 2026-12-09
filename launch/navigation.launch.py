from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction, SetEnvironmentVariable
from launch.substitutions import LaunchConfiguration

# Keep helpers importable from the launch entry point for existing callers.
from inspection_bringup.launch_helpers.nav_builder import (
    append_final_result_handler as append_final_result_handler,
    append_navigation_group as append_navigation_group,
    build_navigation_actions,
    delayed_actions as delayed_actions,
    delayed_include as delayed_include,
    include_package_launch as include_package_launch,
    report_result_actions as report_result_actions,
    supervisor_actions,
    supervisor_script_path as supervisor_script_path,
)
from inspection_bringup.launch_helpers.nav_config import (
    MODULE_ARGUMENTS,
    action_config as action_config,
    apply_launch_overrides as apply_launch_overrides,
    as_bool as as_bool,
    as_bool_text as as_bool_text,
    config_list as config_list,
    config_sequence as config_sequence,
    config_value,
    default_navigate_config_path as default_navigate_config_path,
    load_config as load_config,
    load_navigation_config,
    load_yaml_file as load_yaml_file,
    module_config as module_config,
    optional_module_arguments as optional_module_arguments,
    override_or_config as override_or_config,
    override_or_config_bool as override_or_config_bool,
    override_or_config_list as override_or_config_list,
    override_or_config_typed as override_or_config_typed,
    readiness_config as readiness_config,
    readiness_list as readiness_list,
    readiness_value as readiness_value,
    sequence_module_enabled as sequence_module_enabled,
    slam_rtk_enabled as slam_rtk_enabled,
    split_list_text as split_list_text,
)
from inspection_bringup.launch_helpers.nav_readiness import (
    failure_reason_with_detail as failure_reason_with_detail,
    gnss_readiness_nodes as gnss_readiness_nodes,
    load_failure_reason as load_failure_reason,
    localization_init_ready_action as localization_init_ready_action,
    module_readiness_action as module_readiness_action,
    module_readiness_action_with_overrides as module_readiness_action_with_overrides,
    module_readiness_failure_reason as module_readiness_failure_reason,
    module_readiness_type as module_readiness_type,
    nav_bridge_ready_action as nav_bridge_ready_action,
    navigation_state_dir as navigation_state_dir,
    read_failure_detail as read_failure_detail,
    readiness_failure_detail_path as readiness_failure_detail_path,
    readiness_script_path as readiness_script_path,
    runtime_script_path as runtime_script_path,
    timeout_text_for_reason as timeout_text_for_reason,
    trigger_action as trigger_action,
    wait_for_health_action as wait_for_health_action,
    wait_for_nodes_action as wait_for_nodes_action,
    write_yaml_atomic as write_yaml_atomic,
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
    config = load_navigation_config(context, navigate_config_path)
    start_mode = str(config_value(config, "bringup", "start_mode", "immediate")).strip().lower()
    if start_mode == "service":
        return supervisor_actions(config, navigate_config_path)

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
