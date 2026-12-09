#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRINGUP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
DEFAULT_REPOS_FILE="${BRINGUP_DIR}/config/inspection_deps.repos"
WORKSPACE_ROOT="$(cd "${BRINGUP_DIR}/../.." && pwd)"
TARGET_PACKAGE="inspection_bringup"
TARGET_PACKAGE_SET=0
SELECT_PACKAGES=()
REPOSITORY_SELECTORS=()
FETCH_ONLY=0
BUILD_ONLY=0
RUN_ROSDEP=0
REPOS_FILE="${DEFAULT_REPOS_FILE}"
BUILD_JOBS="${BUILD_JOBS:-1}"
CHECK_BRANCHES=1
CHECK_UPDATES=0
UPDATE_CURRENT_BRANCH=0
UPDATE_ONLY=0
CHECKOUT=""
PRUNE_BRANCHES=0
CHECKOUT_REMOTE="origin"
REMOTE_SELECTED=0

usage() {
  cat <<'EOF'
Usage: build_inspection.sh [options] [target_package]

Options:
  -j N, -jN, --jobs N   Build jobs per package (positive integer, default: 1).
  --select PKG [...]    Incrementally build only these ROS packages (--packages-select),
                        reusing installed dependencies and skipping repository fetching.
  --fetch-only          Clone missing repositories and exit.
  --build-only          Skip repository cloning.
  --rosdep             Run rosdep install before building.
  --repos-file PATH    Use an alternate .repos file.
  --no-branch-check    Do not print managed repository branch status.
  --check-updates      Fetch upstream refs and print ahead/behind status.
  --update-current-branch
                      Run git pull in managed repositories, then build.
  --update-only        Update current branches and exit without building.
  --checkout BRANCH    Switch managed repositories to a remote-backed branch and exit.
                      main resolves manifest main_branch/version, then a unique main/jazzy/master.
                      Add an update option for fast-forward synchronization.
  --prune-branches     Clean up branches deleted upstream and exit without building.
  --remote NAME        Remote for checkout/pruning (default: origin).
  --repo NAME_OR_PATH   Limit checkout, pruning or update-only to a manifest path or unique directory name (repeatable).
  -h, --help           Show this help.

Build behavior:
  Uses: colcon build --packages-up-to <target> --symlink-install
  With --select: uses colcon build --packages-select <pkg...> --symlink-install
  It never runs a bare global colcon build.
  Builds all CMake packages in Release mode, one package at a time.
  Uses -j1 by default; -j/--jobs overrides the BUILD_JOBS environment variable.
  Missing repositories use the manifest version or the remote default branch.
  Existing repositories are not updated unless an update option is selected.
  Managed repository branches are printed by default; checkout is opt-in.
  --check-updates adds remote fetch/status checks but never pulls or checks out.
  Without --checkout, updates use plain git pull and respect Git configuration.
  Checkout processes repositories independently and skips missing remote branches.
  Local edits are allowed when Git can preserve them during checkout/update.
  With --checkout, updates only fast-forward; local commits are never reset.
  --checkout always exits without building, including when combined with update options.
  --checkout conflicts with --fetch-only and --build-only.
  Detached checkouts of manifest-pinned tags are kept unchanged.

Default target_package: inspection_bringup
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -j|--jobs)
      if [[ $# -lt 2 ]]; then
        echo "error: $1 requires a positive integer" >&2
        exit 2
      fi
      BUILD_JOBS="$2"
      shift 2
      ;;
    -j*)
      BUILD_JOBS="${1#-j}"
      shift
      ;;
    --jobs=*)
      BUILD_JOBS="${1#--jobs=}"
      shift
      ;;
    --select)
      shift
      if [[ $# -eq 0 || "$1" == -* ]]; then
        echo "error: --select requires at least one ROS package name" >&2
        exit 2
      fi
      while [[ $# -gt 0 && "$1" != -* ]]; do
        SELECT_PACKAGES+=("$1")
        shift
      done
      ;;
    --select=*)
      pkg="${1#--select=}"
      if [[ -z "${pkg}" ]]; then
        echo "error: --select requires at least one ROS package name" >&2
        exit 2
      fi
      SELECT_PACKAGES+=("${pkg}")
      shift
      ;;
    --fetch-only)
      FETCH_ONLY=1
      shift
      ;;
    --build-only)
      BUILD_ONLY=1
      shift
      ;;
    --rosdep)
      RUN_ROSDEP=1
      shift
      ;;
    --no-branch-check)
      CHECK_BRANCHES=0
      shift
      ;;
    --check-updates)
      CHECK_UPDATES=1
      CHECK_BRANCHES=1
      shift
      ;;
    --update-current-branch)
      UPDATE_CURRENT_BRANCH=1
      CHECK_BRANCHES=1
      shift
      ;;
    --update-only)
      UPDATE_CURRENT_BRANCH=1
      UPDATE_ONLY=1
      CHECK_BRANCHES=1
      shift
      ;;
    --checkout|--remote)
      if [[ $# -lt 2 || -z "$2" ]]; then
        echo "error: $1 requires a value" >&2
        exit 2
      fi
      if [[ "$1" == "--checkout" ]]; then
        CHECKOUT="$2"
      else
        CHECKOUT_REMOTE="$2"
        REMOTE_SELECTED=1
      fi
      shift 2
      ;;
    --checkout=*)
      CHECKOUT="${1#--checkout=}"
      if [[ -z "${CHECKOUT}" ]]; then
        echo "error: --checkout requires a branch name" >&2
        exit 2
      fi
      shift
      ;;
    --prune-branches)
      PRUNE_BRANCHES=1
      shift
      ;;
    --remote=*)
      CHECKOUT_REMOTE="${1#--remote=}"
      REMOTE_SELECTED=1
      shift
      ;;
    --repo)
      if [[ $# -lt 2 || -z "$2" || "$2" == -* ]]; then
        echo "error: --repo requires a module name or path" >&2
        exit 2
      fi
      REPOSITORY_SELECTORS+=("$2")
      shift 2
      ;;
    --repo=*)
      REPOSITORY_SELECTORS+=("${1#--repo=}")
      shift
      ;;
    --repos-file)
      if [[ $# -lt 2 ]]; then
        echo "error: --repos-file requires a path" >&2
        exit 2
      fi
      REPOS_FILE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "error: unknown option '$1'" >&2
      usage >&2
      exit 2
      ;;
    *)
      TARGET_PACKAGE="$1"
      TARGET_PACKAGE_SET=1
      shift
      ;;
  esac
done

if [[ ! "${BUILD_JOBS}" =~ ^[1-9][0-9]*$ ]]; then
  echo "error: build jobs must be a positive integer: '${BUILD_JOBS}'" >&2
  exit 2
fi

if [[ "${FETCH_ONLY}" -eq 1 && "${BUILD_ONLY}" -eq 1 ]]; then
  echo "error: --fetch-only and --build-only cannot be used together" >&2
  exit 2
fi

if [[ -n "${CHECKOUT}" ]]; then
  if [[ "${CHECKOUT}" == -* ]] ||
     ! validated_checkout="$(git check-ref-format --branch "${CHECKOUT}" 2>/dev/null)" ||
     [[ "${validated_checkout}" != "${CHECKOUT}" ]]; then
    echo "error: invalid --checkout branch name: '${CHECKOUT}'" >&2
    exit 2
  fi
fi
if [[ -n "${CHECKOUT}" && ( "${FETCH_ONLY}" -eq 1 || "${BUILD_ONLY}" -eq 1 ) ]]; then
  echo "error: --checkout conflicts with --fetch-only/--build-only" >&2
  exit 2
fi
if [[ "${REMOTE_SELECTED}" -eq 1 && -z "${CHECKOUT}" && "${PRUNE_BRANCHES}" -eq 0 ]]; then
  echo "error: --remote requires --checkout or --prune-branches" >&2
  exit 2
fi
if [[ ${#REPOSITORY_SELECTORS[@]} -gt 0 && -z "${CHECKOUT}" && "${PRUNE_BRANCHES}" -eq 0 && "${UPDATE_ONLY}" -eq 0 ]]; then
  echo "error: --repo requires --checkout, --prune-branches or --update-only" >&2
  exit 2
fi
if [[ -z "${CHECKOUT_REMOTE}" || "${CHECKOUT_REMOTE}" == -* ]]; then
  echo "error: invalid --remote" >&2
  exit 2
fi

if [[ ${#SELECT_PACKAGES[@]} -gt 0 ]]; then
  if [[ "${TARGET_PACKAGE_SET}" -eq 1 ]]; then
    echo "error: --select cannot be combined with a positional target_package" >&2
    exit 2
  fi
  if [[ "${FETCH_ONLY}" -eq 1 || "${UPDATE_CURRENT_BRANCH}" -eq 1 || "${UPDATE_ONLY}" -eq 1 || "${CHECK_UPDATES}" -eq 1 || -n "${CHECKOUT}" || "${PRUNE_BRANCHES}" -eq 1 ]]; then
    echo "error: --select cannot fetch or update repositories" >&2
    exit 2
  fi
  deduped_select=()
  for pkg in "${SELECT_PACKAGES[@]}"; do
    if [[ ! "${pkg}" =~ ^[a-zA-Z0-9_]+$ ]]; then
      echo "error: --select expects ROS package names, not repository paths: '${pkg}'" >&2
      exit 2
    fi
    already_selected=0
    for existing in "${deduped_select[@]}"; do
      if [[ "${existing}" == "${pkg}" ]]; then
        already_selected=1
        break
      fi
    done
    if [[ "${already_selected}" -eq 0 ]]; then
      deduped_select+=("${pkg}")
    fi
  done
  SELECT_PACKAGES=("${deduped_select[@]}")
fi

if [[ ! -f "${REPOS_FILE}" ]]; then
  echo "error: repos file not found: ${REPOS_FILE}" >&2
  exit 2
fi

if [[ ! -d "${WORKSPACE_ROOT}/src" ]]; then
  mkdir -p "${WORKSPACE_ROOT}/src"
fi

fetch_missing_repositories() {
  python3 - "$WORKSPACE_ROOT" "$REPOS_FILE" "$CHECKOUT_REMOTE" "$CHECKOUT" "$SCRIPT_DIR" "${REPOSITORY_SELECTORS[@]}" <<'PY'
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, sys.argv[5])
from update_repositories import clone_repository, select_repository_paths

workspace_root = sys.argv[1]
repos_file = sys.argv[2]
remote = sys.argv[3]
checkout = sys.argv[4] or None

with open(repos_file, "r", encoding="utf-8") as stream:
    data = yaml.safe_load(stream) or {}

repositories = data.get("repositories", {})
if not repositories:
    raise SystemExit(f"no repositories found in {repos_file}")

try:
    selected = select_repository_paths(repositories, sys.argv[6:])
except ValueError as exc:
    raise SystemExit(f'[error] {exc}')

for rel_path in selected:
    spec = repositories[rel_path]
    relative_path = Path(rel_path)
    if relative_path.is_absolute() or '..' in relative_path.parts or len(relative_path.parts) < 2:
        raise SystemExit(f'invalid managed repository path: {rel_path}')
    repo_type = spec.get("type", "git")
    url = spec.get("url")
    abs_path = os.path.join(workspace_root, rel_path)

    if repo_type != "git":
        raise SystemExit(f"unsupported repository type for {rel_path}: {repo_type}")
    if not url:
        raise SystemExit(f"missing url for {rel_path}")

    if os.path.exists(abs_path):
        print(f"[fetch] skip existing {rel_path}")
        continue

    print(f"[fetch] clone {url} -> {rel_path}")
    try:
        clone_repository(abs_path, spec, checkout=checkout, remote=remote)
    except (OSError, ValueError) as exc:
        raise SystemExit(f'[error] {rel_path}: {exc}')
PY
}

print_repository_branches() {
  python3 - "$WORKSPACE_ROOT" "$REPOS_FILE" "$CHECK_UPDATES" "$SCRIPT_DIR" "${REPOSITORY_SELECTORS[@]}" <<'PY'
import os
import subprocess
import sys

import yaml

sys.path.insert(0, sys.argv[4])
from update_repositories import select_repository_paths

workspace_root = sys.argv[1]
repos_file = sys.argv[2]
check_updates = sys.argv[3] == "1"

with open(repos_file, "r", encoding="utf-8") as stream:
    data = yaml.safe_load(stream) or {}

repositories = data.get("repositories", {})
if not repositories:
    raise SystemExit(f"no repositories found in {repos_file}")


def git_output(repo_path, args):
    try:
        return subprocess.check_output(
            ["git", "-C", repo_path] + args,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except subprocess.CalledProcessError:
        return ""


def git_ok(repo_path, args):
    try:
        subprocess.run(
            ["git", "-C", repo_path] + args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return True
    except subprocess.CalledProcessError:
        return False


def update_status(repo_path):
    upstream = git_output(repo_path, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"])
    if not upstream:
        return "upstream=none"

    if not git_ok(repo_path, ["fetch", "--quiet"]):
        return f"upstream={upstream} fetch-failed"

    counts = git_output(repo_path, ["rev-list", "--left-right", "--count", f"HEAD...{upstream}"])
    try:
        ahead_text, behind_text = counts.split()
        ahead = int(ahead_text)
        behind = int(behind_text)
    except ValueError:
        return f"upstream={upstream} status-unknown"

    if ahead == 0 and behind == 0:
        state = "up-to-date"
    elif ahead > 0 and behind > 0:
        state = f"ahead={ahead} behind={behind}"
    elif ahead > 0:
        state = f"ahead={ahead}"
    else:
        state = f"behind={behind}"

    return f"upstream={upstream} {state}"


for rel_path in select_repository_paths(repositories, sys.argv[5:]):
    abs_path = os.path.join(workspace_root, rel_path)

    if not os.path.exists(abs_path):
        print(f"[branch] {rel_path}: missing")
        continue
    if not os.path.isdir(os.path.join(abs_path, ".git")) and not git_output(abs_path, ["rev-parse", "--git-dir"]):
        print(f"[branch] {rel_path}: not-git")
        continue

    branch = git_output(abs_path, ["branch", "--show-current"])
    if not branch:
        short_sha = git_output(abs_path, ["rev-parse", "--short", "HEAD"])
        branch = f"detached@{short_sha}" if short_sha else "unknown"

    parts = [branch]
    if git_output(abs_path, ["status", "--porcelain"]):
        parts.append("dirty")
    if check_updates:
        parts.append(update_status(abs_path))
    print(f"[branch] {rel_path}: {' '.join(parts)}")
PY
}

update_current_branches() {
  local options=()
  local repo
  for repo in "${REPOSITORY_SELECTORS[@]}"; do
    options+=("--repo=${repo}")
  done
  if [[ -n "${CHECKOUT}" ]]; then
    options+=(--checkout "${CHECKOUT}")
    if [[ "${UPDATE_CURRENT_BRANCH}" -eq 0 ]]; then
      options+=(--no-update)
    fi
  fi
  if [[ "${PRUNE_BRANCHES}" -eq 1 ]]; then
    options+=(--prune-branches)
  fi
  if [[ "${UPDATE_ONLY}" -eq 1 || ( "${PRUNE_BRANCHES}" -eq 1 && -z "${CHECKOUT}" && "${UPDATE_CURRENT_BRANCH}" -eq 1 ) ]]; then
    options+=(--update-only)
  fi
  if [[ -n "${CHECKOUT}" || "${PRUNE_BRANCHES}" -eq 1 ]]; then
    options+=(--remote "${CHECKOUT_REMOTE}")
  fi
  python3 "${SCRIPT_DIR}/update_repositories.py" \
    --workspace-root "${WORKSPACE_ROOT}" --repos-file "${REPOS_FILE}" "${options[@]}"
}

source_if_exists() {
  local setup_file="$1"
  if [[ -f "${setup_file}" ]]; then
    set +u
    # shellcheck disable=SC1090
    source "${setup_file}"
    set -u
  fi
}

if [[ "${BUILD_ONLY}" -eq 0 && -z "${CHECKOUT}" && "${PRUNE_BRANCHES}" -eq 0 && ${#SELECT_PACKAGES[@]} -eq 0 ]]; then
  fetch_missing_repositories
fi

if [[ "${UPDATE_CURRENT_BRANCH}" -eq 1 || -n "${CHECKOUT}" || "${PRUNE_BRANCHES}" -eq 1 ]]; then
  update_current_branches
fi

if [[ "${CHECK_BRANCHES}" -eq 1 ]]; then
  print_repository_branches
fi

if [[ -n "${CHECKOUT}" ]]; then
  echo "[done] checkout complete; no build performed"
  exit 0
fi

if [[ "${PRUNE_BRANCHES}" -eq 1 ]]; then
  echo "[done] pruning complete; no build performed"
  exit 0
fi

if [[ "${FETCH_ONLY}" -eq 1 ]]; then
  echo "[done] fetch-only complete"
  exit 0
fi

if [[ "${UPDATE_ONLY}" -eq 1 ]]; then
  echo "[done] update-only complete"
  exit 0
fi

source_if_exists /opt/ros/jazzy/setup.bash
source_if_exists "${WORKSPACE_ROOT}/install/setup.bash"

if [[ "${RUN_ROSDEP}" -eq 1 ]]; then
  echo "[rosdep] installing external dependencies"
  rosdep install --from-paths "${WORKSPACE_ROOT}/src" --ignore-src -r -y
fi

if [[ ${#SELECT_PACKAGES[@]} -gt 0 ]]; then
  COLCON_SELECT_ARGS=(--packages-select "${SELECT_PACKAGES[@]}")
  echo "[build] selected packages: ${SELECT_PACKAGES[*]}"
else
  COLCON_SELECT_ARGS=(--packages-up-to "${TARGET_PACKAGE}")
  echo "[build] target package: ${TARGET_PACKAGE}"
fi
echo "[build] mode: Release; packages: sequential; jobs per package: ${BUILD_JOBS}"
cd "${WORKSPACE_ROOT}"
# MAKEFLAGS prevents colcon from adding its own CPU-count-based -j option.
if ! MAKEFLAGS="-j${BUILD_JOBS}" CMAKE_BUILD_PARALLEL_LEVEL="${BUILD_JOBS}" colcon build \
    "${COLCON_SELECT_ARGS[@]}" \
    --symlink-install \
    --executor sequential \
    --cmake-force-configure \
    --cmake-args \
      -Wno-dev \
      -DCMAKE_BUILD_TYPE=Release \
      -DBUILD_TESTING=OFF \
      --no-warn-unused-cli \
      -DPython3_EXECUTABLE=/usr/bin/python3 \
      -DPYTHON_EXECUTABLE=/usr/bin/python3 \
      -DGIMBAL_ENABLE_RKNN=AUTO \
      -DGIMBAL_ENABLE_HKNETSDK=AUTO; then
  cat >&2 <<'EOF'

[error] build failed.

If the failure mentions:
  failed to create symbolic link ... because existing path cannot be removed: Is a directory

then the workspace likely contains stale non-symlink build/install artifacts
from an earlier non --symlink-install build. Clean only the affected package
artifacts, then rerun this script. Example:

  rm -rf build/<package> install/<package>

EOF
  exit 1
fi

if [[ ${#SELECT_PACKAGES[@]} -gt 0 ]]; then
  echo "[done] built selected packages: ${SELECT_PACKAGES[*]}"
else
  echo "[done] built packages up to ${TARGET_PACKAGE}"
fi
