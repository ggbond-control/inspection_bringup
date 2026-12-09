#!/usr/bin/env python3
"""systemd ExecCondition: disabled is skipped; configuration errors are failures."""
import argparse
from pathlib import Path
import sys

# Direct source entry points also work without a sourced ROS overlay.
_source_root = Path(__file__).resolve().parents[1]
if (_source_root / "inspection_bringup" / "__init__.py").is_file():
    sys.path.insert(0, str(_source_root))

from inspection_bringup.config_loader import load_config
from inspection_bringup.cooperation import check_swarm_runtime, swarm_runtime_root, validate
from inspection_bringup.cooperation_workspace import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--task-workspace', type=Path, required=True)
    parser.add_argument('--install-prefix', type=Path,
                        help='deb install prefix; omit for source workspace deployment')
    parser.add_argument('--config', default='')
    parser.add_argument('--swarm-log-dir', action='store_true')
    args = parser.parse_args()
    try:
        config = load_config('system', args.config, resolve=False)
        mode = validate(config)
        if args.swarm_log_dir:
            if mode == 'swarm':
                print(swarm_runtime_root(config['cooperation']) / 'ros_logs')
            return 0
        if mode == 'disabled':
            print('Cooperation disabled by device configuration.')
            return 1  # ExecCondition 1..254 skips; does not trigger Restart.
        check(args.workspace.resolve(), args.task_workspace.resolve())
        if args.install_prefix:
            if not args.install_prefix.is_absolute():
                raise ValueError('cooperation install prefix must be absolute')
            if not (args.install_prefix / 'local_setup.bash').is_file():
                raise ValueError(f'missing cooperation installation: {args.install_prefix}/local_setup.bash')
        elif not (args.workspace / 'install/local_setup.bash').is_file():
            raise ValueError(f'build cooperation_ws first: {args.workspace}/install/local_setup.bash')
        if mode == 'swarm':
            check_swarm_runtime(config['cooperation'], args.workspace.resolve())
    except Exception as exc:
        print(f'Cooperation startup error: {exc}', file=sys.stderr)
        return 255  # ExecCondition failure; no silent disabled fallback.
    return 0


if __name__ == '__main__':
    sys.exit(main())
