#!/usr/bin/env python3
"""Build cooperation_ws using inspection_interfaces from task_ws."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

from cooperation_workspace import PACKAGES, check
from update_repositories import (branch_name, clone_repository, filter_repositories, git,
                                 managed_repositories, update_repositories)

SCRIPTS = Path(__file__).resolve().parent

# Fixed shell text. Paths and commands are passed as positional arguments.
ROS_SETUP = r'''
set -eo pipefail
unset AMENT_PREFIX_PATH COLCON_PREFIX_PATH CMAKE_PREFIX_PATH PYTHONPATH LD_LIBRARY_PATH
source /opt/ros/jazzy/setup.bash
'''

BUILD_SETUP = ROS_SETUP + r'''
if [[ ! -f "$1/install/local_setup.bash" ]]; then
  echo "error: build task_ws first: missing $1/install/local_setup.bash" >&2
  exit 2
fi
source "$1/install/local_setup.bash"
if [[ "$3" == select && -f "$2/install/local_setup.bash" ]]; then
  source "$2/install/local_setup.bash"
fi
python3 - "$1" <<'CHECK'
from pathlib import Path
import sys
from ament_index_python.packages import get_package_prefix
if not Path(get_package_prefix('inspection_interfaces')).resolve().is_relative_to(Path(sys.argv[1]) / 'install'):
    raise SystemExit('error: inspection_interfaces must come from the selected task_ws')
CHECK
if [[ "$4" == rosdep ]]; then
  rosdep install --from-paths "$2/src" "$1/src/inspection_interfaces" --ignore-src -r -y
fi
cd "$2"
shift 4
exec "$@"
'''


def arguments():
    task = SCRIPTS.parent.parent.parent
    parser = argparse.ArgumentParser(prog='build_cooperation.sh', description=__doc__)
    parser.add_argument('target_package', nargs='?',
                        help='build this package and its workspace dependencies (default: all managed packages)')
    parser.add_argument('--select', nargs='+', action='extend', default=[], metavar='PACKAGE',
                        help='incrementally build only these managed ROS packages; reuse installed dependencies')
    parser.add_argument('--workspace-root', type=Path, default=task.parent / 'cooperation_ws')
    parser.add_argument('--task-workspace', '--task-ws', type=Path, default=task)
    parser.add_argument('--repos-file', type=Path, default=SCRIPTS.parent / 'config/cooperation_deps.repos')
    parser.add_argument('-j', '--jobs', type=int, default=os.environ.get('BUILD_JOBS', '1'))
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--fetch-only', action='store_true')
    group.add_argument('--build-only', action='store_true')
    inspect = parser.add_mutually_exclusive_group()
    inspect.add_argument('--plan', action='store_true', help='print resolved plan without fetching/building')
    inspect.add_argument('--check', action='store_true', help='check inputs/environment without building')
    parser.add_argument('--rosdep', action='store_true')
    parser.add_argument('--no-branch-check', action='store_true')
    parser.add_argument('--check-updates', action='store_true')
    parser.add_argument('--update-current-branch', action='store_true')
    parser.add_argument('--update-only', action='store_true')
    parser.add_argument('--checkout', type=branch_name,
                        help='switch remote-backed branches and exit without building; '
                             'main uses manifest preference or unique main/jazzy/master; '
                             'add an update option to fast-forward')
    parser.add_argument('--prune-branches', action='store_true',
                        help='clean up branches deleted upstream and exit without building')
    parser.add_argument('--remote', help='remote for checkout/pruning (default: origin)')
    parser.add_argument('--repo', action='append', default=[], metavar='NAME_OR_PATH',
                        help='limit checkout, pruning or update-only to a manifest path or unique directory name (repeatable)')
    args = parser.parse_args()
    branch_operation = args.checkout or args.prune_branches
    repository_changes = (args.fetch_only or args.update_only or args.update_current_branch or
                          args.check_updates or branch_operation)
    if args.jobs < 1:
        parser.error('build jobs must be a positive integer')
    if (args.plan or args.check) and (repository_changes or args.rosdep):
        parser.error('--plan/--check cannot fetch/update repositories or install dependencies')
    if args.checkout and (args.fetch_only or args.build_only):
        parser.error('--checkout conflicts with --fetch-only/--build-only')
    if args.repo and not (branch_operation or args.update_only):
        parser.error('--repo requires --checkout, --prune-branches or --update-only')
    if args.remote is not None and not branch_operation:
        parser.error('--remote requires --checkout or --prune-branches')
    if args.remote is not None and (not args.remote or args.remote.startswith('-')):
        parser.error('invalid --remote')
    if args.select:
        if args.target_package:
            parser.error('--select cannot be combined with a positional target_package')
        if any(not re.fullmatch(r'[a-zA-Z0-9_]+', name) for name in args.select):
            parser.error('--select expects ROS package names, not repository paths')
        if repository_changes:
            parser.error('--select cannot fetch or update repositories')
        args.select = list(dict.fromkeys(args.select))
    for name in ('workspace_root', 'task_workspace', 'repos_file'):
        setattr(args, name, getattr(args, name).expanduser().resolve())
    return args


def repository_status(entries, fetch):
    for relative, _spec, path in entries:
        if not path.exists():
            print(f'[branch] {relative}: missing', flush=True)
            continue
        try:
            branch = git(path, 'branch', '--show-current') or 'detached@' + git(path, 'rev-parse', '--short', 'HEAD')
            if git(path, 'status', '--porcelain'):
                branch += ' dirty'
            if fetch:
                try:
                    upstream = git(path, 'rev-parse', '--abbrev-ref', '@{upstream}')
                except ValueError:
                    branch += ' upstream=none'
                else:
                    git(path, 'fetch', '--quiet')
                    ahead, behind = git(path, 'rev-list', '--left-right', '--count', 'HEAD...' + upstream).split()
                    branch += f' upstream={upstream} ahead={ahead} behind={behind}'
            print(f'[branch] {relative}: {branch}', flush=True)
        except ValueError as exc:
            raise ValueError(f'{relative}: {exc}') from exc


def check_packages(args, sources, packages):
    discovered = Counter()
    if sources:
        with tempfile.TemporaryDirectory(prefix='cooperation-discovery-') as logs:
            result = subprocess.run(
                ['bash', '-c', ROS_SETUP + '\nexec "$@"', 'cooperation-discovery',
                 'colcon', '--log-base', logs, 'list', '--base-paths', *sources, '--names-only'],
                cwd=args.workspace_root, text=True, stdout=subprocess.PIPE, check=True)
        discovered.update(result.stdout.splitlines())
    missing = sorted(set(packages) - discovered.keys())
    if missing:
        raise ValueError('packages not found in cooperation sources (or COLCON_IGNORE): '
                         + ', '.join(missing) + '; available: ' + (', '.join(sorted(discovered)) or 'none'))
    ambiguous = sorted(name for name in packages if discovered[name] > 1)
    if ambiguous:
        raise ValueError('ambiguous cooperation packages: ' + ', '.join(ambiguous))


def build(args, entries):
    packages = args.select or ([args.target_package] if args.target_package else PACKAGES)
    source_root = args.workspace_root / 'src'
    sources = [path for _, _, path in entries if path.is_dir()] if args.select else [source_root]
    selection = '--packages-select' if args.select else '--packages-up-to'
    if args.select or args.check:
        check_packages(args, [path for path in sources if path.is_dir()], packages)
    command = ['colcon', 'build', '--base-paths', *map(str, sources), selection, *packages,
               '--symlink-install', '--executor', 'sequential', '--cmake-force-configure',
               '--cmake-args', '-Wno-dev', '-DCMAKE_BUILD_TYPE=Release',
               '-DBUILD_TESTING=OFF', '--no-warn-unused-cli',
               '-DPython3_EXECUTABLE=/usr/bin/python3', '-DPYTHON_EXECUTABLE=/usr/bin/python3']
    if args.plan or args.check:
        print(f'[plan] cooperation_ws: {args.workspace_root}', flush=True)
        print(f'[plan] task_ws underlay: {args.task_workspace / "install/local_setup.bash"}', flush=True)
        print(f'[plan] jobs per package: {args.jobs}', flush=True)
        print(f'[plan] {shlex.join(command)}', flush=True)
    if args.plan:
        return 0
    if args.check:
        command = ['bash', '-c', 'command -v cmake >/dev/null || { echo "error: cmake not found" >&2; exit 2; }']
    else:
        source_root.mkdir(parents=True, exist_ok=True)
        if args.select:
            print(f'[select] cooperation_ws: {" ".join(packages)}', flush=True)
    environment = dict(os.environ, MAKEFLAGS=f'-j{args.jobs}', CMAKE_BUILD_PARALLEL_LEVEL=str(args.jobs))
    result = subprocess.run(['bash', '-c', BUILD_SETUP, 'cooperation-build', str(args.task_workspace),
                             str(args.workspace_root), 'select' if args.select else 'build',
                             'rosdep' if args.rosdep else 'skip-rosdep', *command], env=environment)
    if args.check and result.returncode == 0:
        print('[done] cooperation sources, build tools, and interface underlay checked', flush=True)
    return result.returncode


def main():
    args = arguments()
    try:
        check(args.workspace_root, args.task_workspace)
        entries = filter_repositories(
            managed_repositories(args.repos_file, args.workspace_root, require_git=False), args.repo)
        if args.select or args.plan or args.check:
            return build(args, entries)
        branch_operation = args.checkout or args.prune_branches
        if not args.build_only and not branch_operation:
            for relative, spec, path in entries:
                if not path.exists():
                    print(f'[fetch] clone {relative}', flush=True)
                    clone_repository(path, spec)
        update = args.update_current_branch or args.update_only
        if update or branch_operation:
            update_repositories(args.repos_file, args.workspace_root,
                                checkout=args.checkout, remote=args.remote or 'origin',
                                update=update, prune_branches=args.prune_branches, repos=args.repo)
        if not args.no_branch_check or args.check_updates or update or branch_operation:
            repository_status(entries, args.check_updates)
        if args.fetch_only or args.update_only or branch_operation:
            print('[done] repository operation complete; no build performed', flush=True)
            return 0
        return build(args, entries)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f'cooperation build error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
