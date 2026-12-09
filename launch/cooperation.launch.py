"""Run only cooperation, selected exclusively by the device configuration."""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.substitutions import LaunchConfiguration

from inspection_bringup.config_loader import load_config
from inspection_bringup.cooperation import launch_actions


def launch_setup(context):
    config = load_config("system", LaunchConfiguration("system_config_path").perform(context), resolve=False)
    return launch_actions(config)


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument(
            "system_config_path", default_value="",
            description="Standalone system YAML; empty uses the device configuration.",
        ),
        OpaqueFunction(function=launch_setup),
    ])
