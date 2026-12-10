#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRINGUP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
source "${SCRIPT_DIR}/python_package.sh"
TEMPLATE_DIR="${BRINGUP_DIR}/systemd"
RUNTIME_DIR="${BRINGUP_DIR}/runtime"
if [[ ! -d "${RUNTIME_DIR}" ]]; then
  RUNTIME_DIR="${BRINGUP_DIR}/../../lib/inspection_bringup"
fi
SYSTEMD_DIR="/etc/systemd/system"

CONFIG_PATH=""
DEFAULT_SUDO_PASSWORD="cat"

usage() {
  cat <<'EOF'
Usage: manage_inspection_services.sh [--config PATH] <command> [service]

Commands:
  install [service]   Generate and install all or one: navigation|hardware|system|cooperation.
  uninstall [service] Disable and remove all or one: navigation|hardware|system|cooperation.
  enable [service]    Enable configured services or one: navigation|hardware|system|cooperation.
  disable [service]   Disable all services or one: navigation|hardware|system|cooperation.
  start [service]     Start navigation, configured hardware, and system, or one service.
  stop [service]      Stop all services or one: navigation|hardware|system|cooperation.
  restart [service]   Restart navigation, configured hardware, and system, or one service.
  status [service]    Show systemd status.
  logs <service>      Follow journal logs for navigation|hardware|system|cooperation.
  render              Render files to a temporary directory without installing.

Options:
  --config PATH       Standalone service YAML; bypass robot.yaml. Default: automatic config.
  -h, --help          Show this help.

The script tries sudo with the default endpoint password from services.yaml
first. If that fails, it falls back to the normal sudo prompt.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config)
      if [[ $# -lt 2 ]]; then
        echo "error: --config requires a path" >&2
        exit 2
      fi
      CONFIG_PATH="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --*)
      echo "error: unknown option '$1'" >&2
      usage >&2
      exit 2
      ;;
    *)
      break
      ;;
  esac
done

COMMAND="${1:-}"
TARGET="${2:-}"

if [[ -z "${COMMAND}" ]]; then
  usage >&2
  exit 2
fi

if [[ -n "${CONFIG_PATH}" ]]; then
  CONFIG_PATH="$(realpath -m "${CONFIG_PATH}")"
fi

if [[ -n "${CONFIG_PATH}" && ! -f "${CONFIG_PATH}" ]]; then
  echo "error: config file not found: ${CONFIG_PATH}" >&2
  exit 2
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 is not installed or not in PATH" >&2
  exit 127
fi

CONFIG_ROOT="$(bringup_python -m inspection_bringup.config_loader root)"
export INSPECTION_CONFIG_DIR="${CONFIG_ROOT}"

# One effective snapshot for the entire management command. Generated service
# wrappers continue reading the original configuration root at runtime.
RESOLVED_CONFIG="$(mktemp /tmp/inspection-services.XXXXXX.yaml)"
trap 'rm -f -- "${RESOLVED_CONFIG}"' EXIT
bringup_python -m inspection_bringup.config_loader services --config "${CONFIG_PATH}" --output "${RESOLVED_CONFIG}"
CONFIG_PATH="${RESOLVED_CONFIG}"

CONFIG_VALUE_SCRIPT='
import sys
import yaml

path, dotted, fallback = sys.argv[1:4]
with open(path, "r", encoding="utf-8") as stream:
    config = yaml.safe_load(stream) or {}

value = config
for part in dotted.split("."):
    if not isinstance(value, dict) or part not in value:
        print(fallback)
        raise SystemExit
    value = value[part]

if isinstance(value, bool):
    print("true" if value else "false")
elif value is None:
    print(fallback)
else:
    print(value)
'

config_value() {
  python3 -c "${CONFIG_VALUE_SCRIPT}" "${CONFIG_PATH}" "$1" "$2"
}

DEFAULT_SUDO_PASSWORD="$(config_value service.sudo_default_password "${DEFAULT_SUDO_PASSWORD}")"
INSTALL_DIR="$(config_value service.install_dir /opt/inspection_bringup)"
NAV_SERVICE="$(config_value navigation.service_name inspection-navigation.service)"
HARDWARE_SERVICE="$(config_value hardware.service_name inspection-hardware.service)"
SYSTEM_SERVICE="$(config_value inspection_system.service_name inspection-system.service)"
COOPERATION_SERVICE="$(config_value cooperation.service_name inspection-cooperation.service)"

prepare_hardware() {
  python3 - "$CONFIG_PATH" "$TARGET" <<'PY'
import sys

import yaml

path, target = sys.argv[1:]
with open(path, encoding="utf-8") as stream:
    config = yaml.safe_load(stream)

hardware = config.setdefault("hardware", {})
if not isinstance(hardware, dict):
    raise SystemExit("hardware must be a mapping")
boot = str(hardware.get("enabled_on_boot", False)).strip().lower() in ("1", "true", "yes", "on")
processes = hardware.get("processes", [])
if not isinstance(processes, list):
    raise SystemExit("hardware.processes must be a list")

enabled = []
for process in processes:
    if not isinstance(process, dict):
        raise SystemExit("each hardware.processes entry must be a mapping")
    active = process.get("enabled", True)
    if not isinstance(active, bool):
        raise SystemExit("hardware process enabled must be a boolean")
    if not active:
        continue
    name = process.get("name")
    command = process.get("command")
    if not isinstance(name, str) or not name.strip() or not isinstance(command, str) or not command.strip():
        raise SystemExit("each enabled hardware process requires name and command")
    enabled.append({"name": name.strip(), "command": command.strip()})

if not enabled and (boot or target == "hardware"):
    raise SystemExit("hardware.processes must contain at least one enabled process")

# The renderer and service actions use the same validated process list.
hardware.update(enabled_on_boot=boot, processes=enabled)
with open(path, "w", encoding="utf-8") as stream:
    yaml.safe_dump(config, stream, sort_keys=False)
print("boot" if boot else "manual" if enabled else "absent")
PY
}

HARDWARE_MODE=""
case "$COMMAND" in
  render|install|enable|start|restart)
    if [[ -z "$TARGET" || "$TARGET" == "hardware" || "$COMMAND" == "render" ||
          "$COMMAND" == "install" ]]; then
      HARDWARE_MODE="$(prepare_hardware)"
    fi
    ;;
esac

require_sudo() {
  if [[ "${EUID}" -eq 0 ]]; then
    return 0
  fi
  if sudo -n true 2>/dev/null; then
    return 0
  fi
  if [[ -n "${DEFAULT_SUDO_PASSWORD}" ]] && printf '%s\n' "${DEFAULT_SUDO_PASSWORD}" | sudo -S -p '' true 2>/dev/null; then
    return 0
  fi
  echo "[sudo] default password failed; please enter sudo password if prompted" >&2
  sudo -v
}

sudo_run() {
  if [[ "${EUID}" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

service_for_target() {
  case "$1" in
    navigation)
      echo "${NAV_SERVICE}"
      ;;
    hardware)
      echo "${HARDWARE_SERVICE}"
      ;;
    cooperation)
      echo "${COOPERATION_SERVICE}"
      ;;
    system|inspection_system)
      echo "${SYSTEM_SERVICE}"
      ;;
    "")
      return 1
      ;;
    *)
      echo "error: unknown service target '$1' (expected navigation, hardware, system, or cooperation)" >&2
      exit 2
      ;;
  esac
}

run_service_action() {
  local action="$1"
  local service="$2"
  if [[ "${action}" == "restart" && "${service}" == "${SYSTEM_SERVICE}" ]]; then
    run_service_action stop "${service}" || return $?
    echo "[service] waiting 3s before starting ${service} ..."
    sleep 3
    run_service_action start "${service}"
    return $?
  fi
  local started="${SECONDS}"
  local result=0
  echo "[service] ${action} ${service} ..."
  sudo_run systemctl "${action}" "${service}" || result=$?
  echo "[service] ${action} ${service}: exit=${result}, elapsed=$((SECONDS - started))s"
  return "${result}"
}

systemctl_for_target() {
  local action="$1"
  local target="${2:-}"

  require_sudo
  if [[ -n "${target}" ]]; then
    run_service_action "${action}" "$(service_for_target "${target}")"
    return
  fi

  if [[ "${action}" == "start" || "${action}" == "restart" ]]; then
    run_service_action "${action}" "${NAV_SERVICE}"
    if [[ "${HARDWARE_MODE}" == "boot" ]]; then
      run_service_action "${action}" "${HARDWARE_SERVICE}"
    fi
    run_service_action "${action}" "${SYSTEM_SERVICE}"
  elif [[ "${action}" == "stop" ]]; then
    run_service_action "${action}" "${COOPERATION_SERVICE}" || true
    run_service_action "${action}" "${SYSTEM_SERVICE}" || true
    run_service_action "${action}" "${HARDWARE_SERVICE}" || true
    run_service_action "${action}" "${NAV_SERVICE}" || true
  else
    sudo_run systemctl "${action}" "${NAV_SERVICE}" "${HARDWARE_SERVICE}" "${SYSTEM_SERVICE}" "${COOPERATION_SERVICE}"
  fi
}

render_files() {
  local output_dir="$1"
  mkdir -p "${output_dir}/wrappers" "${output_dir}/systemd"
  python3 - "${CONFIG_PATH}" "${TEMPLATE_DIR}" "${output_dir}" "${RUNTIME_DIR}" <<'PY'
import json
import os
import shlex
import stat
import sys

import yaml

config_path, template_dir, output_dir, runtime_dir = sys.argv[1:]

with open(config_path, "r", encoding="utf-8") as stream:
    config = yaml.safe_load(stream) or {}

service = config.get("service", {})
user = str(service.get("user", "cat"))
home_dir = str(service.get("home_dir", f"/home/{user}"))
workspace_root = str(service.get("workspace_root", f"{home_dir}/task_ws"))
setup_paths = service.get("setup_paths")
if not isinstance(setup_paths, list) or not setup_paths:
    setup_paths = [os.path.join(workspace_root, "install", "setup.bash")]
setup_paths = [str(path) for path in setup_paths]
library_paths = service.get("library_paths", [])
if not isinstance(library_paths, list):
    raise SystemExit("service.library_paths must be a list")
library_paths = [str(path).strip() for path in library_paths if str(path).strip()]
environment = service.get("environment", {})
if not isinstance(environment, dict):
    environment = {}
ros_distro = str(service.get("ros_distro", "jazzy"))
ros_log_dir = str(service.get("ros_log_dir", f"{home_dir}/inspection_logs"))
install_dir = str(service.get("install_dir", "/opt/inspection_bringup"))
restart = str(service.get("restart", "on-failure"))
restart_sec = str(service.get("restart_sec", 5))
timeout_stop_sec = str(service.get("timeout_stop_sec", 30))


def as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def launch_args_text(args):
    if not isinstance(args, dict):
        return ""
    parts = []
    for key, value in args.items():
        if isinstance(value, bool):
            value_text = "true" if value else "false"
        else:
            value_text = str(value)
        parts.append(shlex.quote(f"{key}:={value_text}"))
    return " ".join(parts)


def systemd_options_text(options):
    if not isinstance(options, dict):
        return ""

    mapping = (
        ("nice", "Nice"),
        ("cpu_weight", "CPUWeight"),
        ("io_weight", "IOWeight"),
        ("oom_score_adjust", "OOMScoreAdjust"),
        ("cpu_scheduling_policy", "CPUSchedulingPolicy"),
        ("cpu_scheduling_priority", "CPUSchedulingPriority"),
    )
    lines = []
    for key, directive in mapping:
        value = options.get(key)
        if value is None or value == "":
            continue
        lines.append(f"{directive}={value}")
    return "\n".join(lines)


def write_executable(path, content):
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(content)
    mode = os.stat(path).st_mode
    os.chmod(path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def library_path_export():
    if not library_paths:
        return ""
    prefix = shlex.quote(":".join(library_paths))
    return f'export LD_LIBRARY_PATH={prefix}"${{LD_LIBRARY_PATH:+:${{LD_LIBRARY_PATH}}}}"'


def workspace_setup_block(paths=None):
    setup_lines = []
    for setup_path in (setup_paths if paths is None else paths):
        quoted_path = shlex.quote(setup_path)
        setup_lines.append(
            f"""if [[ ! -f {quoted_path} ]]; then
  echo "error: workspace setup not found: {setup_path}" >&2
  exit 1
fi
source {quoted_path}
"""
        )
    return "\n".join(setup_lines)


def wrapper_content(kind, launch_file, args, paths=None, prelude="", before_launch=""):
    environment_lines = []
    for key, value in environment.items():
        if not key:
            continue
        environment_lines.append(f"export {key}={shlex.quote(str(value))}")
    environment_block = "\n".join(environment_lines)
    return f"""#!/usr/bin/env bash
set -eo pipefail

{prelude}
source /opt/ros/{shlex.quote(ros_distro)}/setup.bash

{workspace_setup_block(paths)}

set -u

{library_path_export()}
{environment_block}

mkdir -p {shlex.quote(ros_log_dir)}
export ROS_LOG_DIR={shlex.quote(ros_log_dir)}
export RCUTILS_CONSOLE_OUTPUT_FORMAT='[{{time}}] [{{severity}}] [{{name}}]: {{message}}'
export RCUTILS_COLORIZED_OUTPUT=0
export RCUTILS_LOGGING_BUFFERED_STREAM=0
{before_launch}

cd {shlex.quote(workspace_root)}
exec ros2 launch inspection_bringup {shlex.quote(launch_file)} {args}
"""


def hardware_wrapper_content(processes):
    start_lines = []
    for process in processes:
        name = process["name"]
        command = process["command"]
        start_lines.append(f"start_process {shlex.quote(name)} {shlex.quote(command)}")

    environment_lines = []
    for key, value in environment.items():
        if not key:
            continue
        environment_lines.append(f"export {key}={shlex.quote(str(value))}")

    return f"""#!/usr/bin/env bash
set -eo pipefail

source /opt/ros/{shlex.quote(ros_distro)}/setup.bash
{workspace_setup_block()}

set -u

export WORKSPACE_ROOT={shlex.quote(workspace_root)}
export ROS_SETUP=/opt/ros/{shlex.quote(ros_distro)}/setup.bash
{library_path_export()}
{os.linesep.join(environment_lines)}

pids=()
names=()
stopping=0

stop_children() {{
  if [[ "${{stopping}}" -eq 1 ]]; then
    return
  fi
  stopping=1
  trap '' SIGINT SIGTERM
  for pid in "${{pids[@]}}"; do
    kill -TERM "${{pid}}" 2>/dev/null || true
  done
  local deadline=$((SECONDS + 10))
  local running=1
  while [[ "${{running}}" -eq 1 && "${{SECONDS}}" -lt "${{deadline}}" ]]; do
    running=0
    for pid in "${{pids[@]}}"; do
      if kill -0 "${{pid}}" 2>/dev/null; then
        running=1
      fi
    done
    [[ "${{running}}" -eq 0 ]] || sleep 0.1
  done
  for pid in "${{pids[@]}}"; do
    if kill -0 "${{pid}}" 2>/dev/null; then
      echo "[hardware] process pid=${{pid}} did not exit; sending SIGKILL" >&2
      kill -KILL "${{pid}}" 2>/dev/null || true
    fi
    wait "${{pid}}" 2>/dev/null || true
  done
}}

handle_signal() {{
  stop_children
  exit 0
}}

start_process() {{
  local name="$1"
  local command="$2"
  if [[ ! -x "${{command}}" ]]; then
    echo "error: hardware process runner not executable: ${{command}}" >&2
    stop_children
    exit 1
  fi
  "${{command}}" &
  names+=("${{name}}")
  pids+=("$!")
  echo "[hardware] started ${{name}} pid=$!"
}}

trap handle_signal SIGINT SIGTERM

{os.linesep.join(start_lines)}

set +e
exited_pid=""
wait -n -p exited_pid "${{pids[@]}}"
exit_code=$?
set -e

exited_name="unknown"
for index in "${{!pids[@]}}"; do
  if [[ "${{pids[$index]}}" == "${{exited_pid}}" ]]; then
    exited_name="${{names[$index]}}"
    break
  fi
done

echo "error: hardware process ${{exited_name}} exited with code ${{exit_code}}" >&2
stop_children
if [[ "${{exit_code}}" -eq 0 ]]; then
  exit 1
fi
exit "${{exit_code}}"
"""


navigation = config.get("navigation", {})
hardware = config.get("hardware", {})
inspection_system = config.get("inspection_system", {})
cooperation = config.get("cooperation", {})
cooperation_workspace = str(cooperation.get("workspace_root", os.path.join(os.path.dirname(workspace_root), "cooperation_ws")))
# local_setup avoids following stale parent workspace chains generated by colcon.
cooperation_paths = cooperation.get("setup_paths", [path.replace("/setup.bash", "/local_setup.bash") for path in setup_paths])
if not isinstance(cooperation_paths, list) or not all(isinstance(path, str) and path for path in cooperation_paths):
    raise SystemExit("cooperation.setup_paths must be a list of underlay paths")
cooperation_paths = list(cooperation_paths)
cooperation_prefix = cooperation.get("install_prefix", "")
if not isinstance(cooperation_prefix, str) or (cooperation_prefix and not os.path.isabs(cooperation_prefix)):
    raise SystemExit("cooperation.install_prefix must be an absolute path")
cooperation_paths.append(os.path.join(cooperation_prefix, "local_setup.bash") if cooperation_prefix
                         else os.path.join(cooperation_workspace, "install", "local_setup.bash"))
cooperation_args = launch_args_text(cooperation.get("launch_args", {}))
check_script = os.path.join(install_dir, "check_cooperation.py")
check_arguments = ["--workspace", cooperation_workspace, "--task-workspace", workspace_root]
if cooperation_prefix:
    check_arguments += ["--install-prefix", cooperation_prefix]
config_arg = cooperation.get("launch_args", {}).get("system_config_path", "")
if config_arg:
    check_arguments += ["--config", str(config_arg)]
check_args = " ".join(shlex.quote(x) for x in check_arguments)
# ExecCondition runs before workspace sourcing, so disabled devices need no overlay.
write_executable(os.path.join(output_dir, "wrappers", "check_cooperation.py"),
                 open(os.path.join(runtime_dir, "check_cooperation.py"), encoding="utf-8").read())
write_executable(
    os.path.join(output_dir, "wrappers", "run_inspection_cooperation.sh"),
    wrapper_content("cooperation", "cooperation.launch.py", cooperation_args,
                    paths=cooperation_paths,
                    prelude="unset AMENT_PREFIX_PATH COLCON_PREFIX_PATH CMAKE_PREFIX_PATH PYTHONPATH LD_LIBRARY_PATH\nexport INSPECTION_CONFIG_DIR=" + shlex.quote(str(environment.get("INSPECTION_CONFIG_DIR", os.environ["INSPECTION_CONFIG_DIR"]))) + "\npython3 " + shlex.quote(check_script) + " " + check_args,
                    before_launch="SWARM_LOG_DIR=$(python3 " + shlex.quote(check_script) + " " + check_args
                    + " --swarm-log-dir)\nif [[ -n \"$SWARM_LOG_DIR\" ]]; then\n"
                    + "  mkdir -p \"$SWARM_LOG_DIR\"\n  export ROS_LOG_DIR=\"$SWARM_LOG_DIR\"\nfi"),
)

write_executable(
    os.path.join(output_dir, "wrappers", "run_navigation.sh"),
    wrapper_content(
        "navigation",
        "navigation.launch.py",
        launch_args_text(navigation.get("launch_args", {})),
    ),
)
hardware_processes = hardware["processes"]
if hardware_processes:
    write_executable(
        os.path.join(output_dir, "wrappers", "run_inspection_hardware.sh"),
        hardware_wrapper_content(hardware_processes),
    )
write_executable(
    os.path.join(output_dir, "wrappers", "run_inspection_system.sh"),
    wrapper_content(
        "inspection_system",
        "inspection_modules.launch.py",
        launch_args_text(inspection_system.get("launch_args", {})),
        before_launch='if [[ "${1:-}" == "--wait-ready" ]]; then\n  exec python3 '
        + shlex.quote(os.path.join(install_dir, "wait_for_system_ready.py"))
        + ' --config ' + shlex.quote(str(inspection_system.get("launch_args", {}).get("system_config_path", "")))
        + ' --task-hub-enabled ' + shlex.quote(str(inspection_system.get("launch_args", {}).get("enable_task_hub", "")))
        + '\nfi',
    ),
)
write_executable(os.path.join(output_dir, "wrappers", "wait_for_system_ready.py"),
                 open(os.path.join(runtime_dir, "wait_for_system_ready.py"), encoding="utf-8").read())

replacements = {
    "@USER@": user,
    "@HOME_DIR@": home_dir,
    "@WORKSPACE_ROOT@": workspace_root,
    "@INSTALL_DIR@": install_dir,
    "@SYSTEM_SERVICE@": str(inspection_system.get("service_name", "inspection-system.service")),
    "@COOPERATION_SERVICE@": str(cooperation.get("service_name", "inspection-cooperation.service")),
    "@COOPERATION_CHECK@": " ".join(json.dumps(word.replace("%", "%%").replace("$", "$$"))
                                     for word in ["/usr/bin/python3", check_script, *check_arguments]),
    "@COOPERATION_START@": json.dumps(os.path.join(install_dir, "run_inspection_cooperation.sh").replace("%", "%%")),
    "@CONFIG_ENVIRONMENT@": json.dumps("INSPECTION_CONFIG_DIR=" + str(environment.get(
        "INSPECTION_CONFIG_DIR", os.environ["INSPECTION_CONFIG_DIR"])).replace("%", "%%")),
    "@HARDWARE_SERVICE@": str(hardware.get("service_name", "inspection-hardware.service")),
    "@RESTART@": restart,
    "@RESTART_SEC@": restart_sec,
    "@TIMEOUT_STOP_SEC@": timeout_stop_sec,
}

for template_name, section, default_service in (
    ("inspection-navigation.service.in", navigation, "inspection-navigation.service"),
    ("inspection-hardware.service.in", hardware, "inspection-hardware.service"),
    ("inspection-system.service.in", inspection_system, "inspection-system.service"),
    ("inspection-cooperation.service.in", cooperation, "inspection-cooperation.service"),
):
    if template_name == "inspection-hardware.service.in" and not hardware_processes:
        continue
    with open(os.path.join(template_dir, template_name), "r", encoding="utf-8") as stream:
        content = stream.read()
    for placeholder, value in replacements.items():
        content = content.replace(placeholder, str(value))
    content = content.replace("@HARDWARE_RESTART@", str(hardware.get("restart", "always")))
    content = content.replace("@HARDWARE_RESTART_SEC@", str(hardware.get("restart_sec", 2)))
    content = content.replace("@SYSTEMD_OPTIONS@", systemd_options_text(section.get("systemd", {})))

    service_name = str(section.get("service_name", default_service))
    with open(os.path.join(output_dir, "systemd", service_name), "w", encoding="utf-8") as stream:
        stream.write(content)

with open(os.path.join(output_dir, "enabled_services"), "w", encoding="utf-8") as stream:
    if as_bool(navigation.get("enabled_on_boot"), True):
        stream.write(str(navigation.get("service_name", "inspection-navigation.service")) + "\n")
    if hardware["enabled_on_boot"]:
        stream.write(str(hardware.get("service_name", "inspection-hardware.service")) + "\n")
    if as_bool(inspection_system.get("enabled_on_boot"), True):
        stream.write(str(inspection_system.get("service_name", "inspection-system.service")) + "\n")
PY
}

install_services() {
  local tmp_dir
  local target
  local helper
  local -a target_list

  if [[ -n "${TARGET}" ]]; then
    service_for_target "${TARGET}" >/dev/null
    target_list=("${TARGET}")
  else
    target_list=(navigation)
    if [[ "${HARDWARE_MODE}" != "absent" ]]; then
      target_list+=(hardware)
    fi
    target_list+=(system cooperation)
  fi

  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN

  render_files "${tmp_dir}"
  require_sudo
  sudo_run install -d -m 0755 "${INSTALL_DIR}"
  # ExecCondition imports these modules before sourcing ROS or a workspace.
  sudo_run install -d -m 0755 "${INSTALL_DIR}/inspection_bringup"
  sudo_run install -m 0644 "${BRINGUP_PYTHON_ROOT}"/inspection_bringup/*.py "${INSTALL_DIR}/inspection_bringup/"
  for target in "${target_list[@]}"; do
    case "${target}" in
      navigation)
        sudo_run install -m 0755 "${tmp_dir}/wrappers/run_navigation.sh" "${INSTALL_DIR}/run_navigation.sh"
        sudo_run install -m 0644 "${tmp_dir}/systemd/${NAV_SERVICE}" "${SYSTEMD_DIR}/${NAV_SERVICE}"
        ;;
      hardware)
        sudo_run install -m 0755 "${tmp_dir}/wrappers/run_inspection_hardware.sh" "${INSTALL_DIR}/run_inspection_hardware.sh"
        sudo_run install -m 0644 "${tmp_dir}/systemd/${HARDWARE_SERVICE}" "${SYSTEMD_DIR}/${HARDWARE_SERVICE}"
        sudo_run systemctl disable --now \
          acoustic_monitor_agent.service \
          light_manager_agent.service \
          gas_monitor_pump_agent.service >/dev/null 2>&1 || true
        ;;
      cooperation)
        sudo_run install -m 0755 "${tmp_dir}/wrappers/run_inspection_cooperation.sh" "${INSTALL_DIR}/run_inspection_cooperation.sh"
        sudo_run install -m 0755 "${tmp_dir}/wrappers/check_cooperation.py" "${INSTALL_DIR}/check_cooperation.py"
        sudo_run install -m 0644 "${tmp_dir}/systemd/${COOPERATION_SERVICE}" "${SYSTEMD_DIR}/${COOPERATION_SERVICE}"
        ;;
      system)
        sudo_run install -m 0755 "${tmp_dir}/wrappers/run_inspection_system.sh" "${INSTALL_DIR}/run_inspection_system.sh"
        sudo_run install -m 0755 "${tmp_dir}/wrappers/wait_for_system_ready.py" "${INSTALL_DIR}/wait_for_system_ready.py"
        sudo_run install -m 0644 "${tmp_dir}/systemd/${SYSTEM_SERVICE}" "${SYSTEMD_DIR}/${SYSTEM_SERVICE}"
        ;;
    esac
  done
  sudo_run systemctl daemon-reload
  echo "[install] installed: ${target_list[*]}"
}

uninstall_services() {
  local target
  local -a target_list

  if [[ -n "${TARGET}" ]]; then
    service_for_target "${TARGET}" >/dev/null
    target_list=("${TARGET}")
  else
    target_list=(navigation hardware system cooperation)
  fi

  require_sudo
  for target in "${target_list[@]}"; do
    case "${target}" in
      navigation)
        sudo_run systemctl disable --now "${NAV_SERVICE}" >/dev/null 2>&1 || true
        sudo_run rm -f "${SYSTEMD_DIR}/${NAV_SERVICE}" "${INSTALL_DIR}/run_navigation.sh"
        ;;
      hardware)
        sudo_run systemctl disable --now "${HARDWARE_SERVICE}" >/dev/null 2>&1 || true
        sudo_run rm -f "${SYSTEMD_DIR}/${HARDWARE_SERVICE}" "${INSTALL_DIR}/run_inspection_hardware.sh"
        ;;
      cooperation)
        sudo_run systemctl disable --now "${COOPERATION_SERVICE}" >/dev/null 2>&1 || true
        sudo_run rm -f "${SYSTEMD_DIR}/${COOPERATION_SERVICE}" "${INSTALL_DIR}/run_inspection_cooperation.sh" "${INSTALL_DIR}/check_cooperation.py"
        ;;
      system)
        sudo_run systemctl disable --now "${SYSTEM_SERVICE}" >/dev/null 2>&1 || true
        sudo_run rm -f "${SYSTEMD_DIR}/${SYSTEM_SERVICE}" "${INSTALL_DIR}/run_inspection_system.sh" "${INSTALL_DIR}/wait_for_system_ready.py"
        ;;
    esac
  done
  sudo_run systemctl daemon-reload
  echo "[uninstall] removed: ${target_list[*]}"
}

enable_services() {
  local target="${1:-}"
  local tmp_dir

  if [[ -n "${target}" ]]; then
    local service_name
    service_name="$(service_for_target "${target}")"
    require_sudo
    sudo_run systemctl enable "${service_name}"
    return
  fi

  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN

  render_files "${tmp_dir}"
  require_sudo
  if [[ -s "${tmp_dir}/enabled_services" ]]; then
    while IFS= read -r service_name; do
      [[ -n "${service_name}" ]] || continue
      sudo_run systemctl enable "${service_name}"
    done < "${tmp_dir}/enabled_services"
  fi
}

case "${COMMAND}" in
  install)
    install_services
    ;;
  uninstall)
    uninstall_services
    ;;
  enable)
    enable_services "${TARGET}"
    ;;
  disable)
    systemctl_for_target disable "${TARGET}"
    ;;
  start|stop|restart|status)
    systemctl_for_target "${COMMAND}" "${TARGET}"
    ;;
  logs)
    if [[ -z "${TARGET}" ]]; then
      echo "error: logs requires service target: navigation, hardware, system, or cooperation" >&2
      exit 2
    fi
    journalctl -u "$(service_for_target "${TARGET}")" -f
    ;;
  render)
    tmp_dir="$(mktemp -d)"
    render_files "${tmp_dir}"
    echo "${tmp_dir}"
    ;;
  *)
    echo "error: unknown command '${COMMAND}'" >&2
    usage >&2
    exit 2
    ;;
esac
