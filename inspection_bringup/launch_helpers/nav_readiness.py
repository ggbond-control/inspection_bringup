"""Construct navigation readiness checks and manage their state files."""

import hashlib
import os
from pathlib import Path

import yaml
from ament_index_python.packages import get_package_prefix
from launch.actions import ExecuteProcess

from .nav_config import (
    as_bool,
    load_yaml_file,
    override_or_config,
    override_or_config_list,
    override_or_config_typed,
    readiness_config,
    readiness_list,
    readiness_value,
)


def runtime_script_path(name):
    source = Path(__file__).absolute().parents[2] / "runtime" / name
    if source.is_file():
        return str(source)
    return str(Path(get_package_prefix("inspection_bringup")) / "lib" / "inspection_bringup" / name)



def readiness_script_path():
    return runtime_script_path("wait_for_ready.py")



def navigation_state_dir(config_path):
    expanded_path = os.path.abspath(os.path.expanduser(os.path.expandvars(config_path)))
    basename = os.path.splitext(os.path.basename(expanded_path))[0] or "navigate"
    path_hash = hashlib.sha1(expanded_path.encode("utf-8")).hexdigest()[:12]
    return os.path.join("/tmp", "inspection_bringup", "navigation", f"{basename}-{path_hash}")



def write_yaml_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as output_file:
        yaml.safe_dump(data, output_file, sort_keys=False)
    os.replace(tmp_path, path)



def readiness_failure_detail_path(state_dir, run_id, section):
    return os.path.join(state_dir, f"{run_id}_{section}_failure.yaml")



def gnss_readiness_nodes(config, ntrip_enabled):
    """Keep custom checks, but derive managed nodes from what will actually start."""
    nodes = readiness_list(config, "gnss", "nodes", [])
    nodes = [node for node in nodes if node.lstrip("/") not in ("gnss_device", "ntrip_client")]
    return ["/gnss_device", *(["/ntrip_client"] if ntrip_enabled else []), *nodes]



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
