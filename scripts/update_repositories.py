#!/usr/bin/env python3
"""Switch, prune, or update branches in managed Git repositories."""

import argparse
from pathlib import Path
import shlex
import subprocess
import sys

import yaml


MAIN_BRANCHES = ('main', 'jazzy', 'master')


class MissingRemoteBranch(ValueError):
    """A successful remote query found no requested branch."""


def branch_name(value):
    if value and not value.startswith('-'):
        result = subprocess.run(['git', 'check-ref-format', '--branch', value],
                                capture_output=True, text=True)
        if result.returncode == 0 and result.stdout == value + '\n':
            return value
    raise argparse.ArgumentTypeError(f'invalid --checkout branch name: {value!r}')


def validate_repository(path):
    # Worktrees have a .git file; do not accept an ordinary directory inside
    # a parent repository as a managed Git root.
    if not (path / '.git').exists():
        raise ValueError(f'not a Git repository: {path}')
    if Path(git(path, 'rev-parse', '--show-toplevel')).resolve() != path.resolve():
        raise ValueError(f'not a Git repository root: {path}')


def managed_repositories(repos_file, workspace_root, algor_ws=None, driver_ws=None, task_ws=None,
                         *, require_git=True):
    with Path(repos_file).open(encoding='utf-8') as stream:
        repositories = (yaml.safe_load(stream) or {}).get('repositories', {})
    if not isinstance(repositories, dict) or not repositories:
        raise ValueError(f'no repositories found in {repos_file}')
    seen = set()
    for relative, spec in repositories.items():
        relative_path = Path(relative)
        if relative_path.is_absolute() or '..' in relative_path.parts or len(relative_path.parts) < 2:
            raise ValueError(f'invalid managed repository path: {relative}')
        if not isinstance(spec, dict):
            raise ValueError(f'{relative}: expected a repository mapping')
        if spec.get('type', 'git') != 'git':
            raise ValueError(f'{relative}: unsupported repository type')
        parts = relative.split('/', 1)
        roots = {'algor_ws': algor_ws, 'driver_ws': driver_ws, 'task_ws': task_ws}
        override = roots.get(parts[0]) if len(parts) == 2 else None
        path = Path(override) / parts[1] if override else Path(workspace_root) / relative
        if require_git:
            validate_repository(path)
        if path.resolve() in seen:
            raise ValueError(f'{relative}: duplicate managed repository: {path}')
        seen.add(path.resolve())
        yield relative, spec, path


def select_repository_paths(paths, repos):
    """Resolve all selectors first and return matching paths in manifest order."""
    paths = list(paths)
    if not repos:
        return paths
    selected = set()
    for repo in repos:
        if repo in paths:
            selected.add(repo)
            continue
        matches = [path for path in paths if Path(path).name == repo]
        if not matches:
            raise ValueError(f'unknown --repo {repo!r}; specify a path or directory name from the .repos file')
        if len(matches) > 1:
            raise ValueError(f'ambiguous --repo {repo!r}; use a full manifest path: {", ".join(matches)}')
        selected.add(matches[0])
    return [path for path in paths if path in selected]


def filter_repositories(entries, repos):
    by_path = {entry[0]: entry for entry in entries}
    return [by_path[path] for path in select_repository_paths(by_path, repos)]


def git(path, *args):
    result = subprocess.run(['git', '-C', str(path), *args], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f'{path}: git {" ".join(args)} failed: {result.stderr.strip()}')
    return result.stdout.strip()


def ref_exists(path, ref):
    return subprocess.run(['git', '-C', str(path), 'show-ref', '--verify', '--quiet', ref],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def remote_refs(path, remote):
    refs = {}
    for line in git(path, 'ls-remote', '--heads', '--tags', '--', remote).splitlines():
        sha, ref = line.split('\t', 1)
        refs[ref] = sha
    return refs


def checkout_target(spec, refs, mode, remote):
    """None denotes a manifest-pinned tag; branches must exist on the server."""
    version = str(spec.get('version') or '')
    if version and f'refs/heads/{version}' not in refs and f'refs/tags/{version}' in refs:
        return None
    heads = {ref.removeprefix('refs/heads/') for ref in refs if ref.startswith('refs/heads/')}
    if mode != 'main':
        if mode not in heads:
            raise MissingRemoteBranch(f'remote branch {remote}/{mode} does not exist')
        return mode
    preferred = str(spec.get('main_branch') or version)
    if spec.get('main_branch') and preferred not in MAIN_BRANCHES:
        raise ValueError('main_branch must be main, jazzy or master')
    candidates = [branch for branch in MAIN_BRANCHES if branch in heads]
    if preferred in MAIN_BRANCHES and preferred in heads:
        return preferred
    if spec.get('main_branch'):
        raise ValueError(f'remote branch {remote}/{preferred} does not exist')
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(f'no main branch on {remote}: expected main, jazzy or master')
    raise ValueError(f'ambiguous main branches: {", ".join(candidates)}; '
                     'set main_branch in the .repos entry')


def clone_repository(path, spec, *, checkout=None, remote='origin', depth=None, require_target=False):
    """Clone the resolved branch directly; a stale manifest branch cannot block checkout."""
    path = Path(path)
    version = spec.get('version')
    if checkout:
        refs = remote_refs(Path.cwd(), spec['url'])
        try:
            target = checkout_target(spec, refs, checkout, remote)
            version = target if target is not None else version
        except MissingRemoteBranch:
            if require_target:
                raise
            # Fall back to an existing manifest version or the remote default.
            if f'refs/heads/{version}' not in refs and f'refs/tags/{version}' not in refs:
                version = None
    path.parent.mkdir(parents=True, exist_ok=True)
    command = ['git', 'clone', '--origin', remote]
    if depth:
        command += ['--depth', str(depth)]
    if version:
        command += ['--branch', str(version)]
    result = subprocess.run([*command, '--', spec['url'], str(path)])
    if result.returncode:
        raise ValueError(f'clone failed: {path}')


def config_values(path, key):
    result = subprocess.run(['git', '-C', str(path), 'config', '--null', '--get-all', key],
                            capture_output=True, text=True)
    if result.returncode == 1:
        return []
    if result.returncode:
        raise ValueError(f'{path}: cannot read {key}: {result.stderr.strip()}')
    return result.stdout.split('\0')[:-1]


def checked_out_branches(path):
    branches = {}
    worktree = None
    for field in git(path, 'worktree', 'list', '--porcelain', '-z').split('\0'):
        if field.startswith('worktree '):
            worktree = field.removeprefix('worktree ')
        elif field.startswith('branch '):
            branches[field.removeprefix('branch ')] = worktree
    return branches


def checkout_repository(relative, spec, path, mode, remote, refs, update):
    for marker in ('MERGE_HEAD', 'rebase-merge', 'rebase-apply', 'CHERRY_PICK_HEAD',
                   'REVERT_HEAD', 'sequencer', 'BISECT_START'):
        marker_path = Path(git(path, 'rev-parse', '--git-path', marker))
        if not marker_path.is_absolute():
            marker_path = path / marker_path
        if marker_path.exists():
            raise ValueError(f'unfinished Git operation ({marker})')
    version = str(spec.get('version') or '')
    current = git(path, 'branch', '--show-current')
    if (version and f'refs/heads/{version}' not in refs
            and ref_exists(path, f'refs/tags/{version}')
            and f'refs/tags/{version}' not in refs):
        raise ValueError(f'manifest-pinned tag {version} is missing on {remote}; '
                         'refusing to switch the pinned dependency')
    target = checkout_target(spec, refs, mode, remote)
    # A manifest tag is immutable input, not a branch-mode candidate.
    # Validate the actual commit as well, rather than silently skipping
    # a repository that has drifted away from its pinned dependency.
    if target is None:
        pinned = refs.get(f'refs/tags/{version}^{{}}', refs[f'refs/tags/{version}'])
        if current or git(path, 'rev-parse', 'HEAD') != pinned:
            raise ValueError(f'expected detached pinned tag {version}; restore it before checkout')
        print(f'[checkout] {relative}: keep pinned tag {version}', flush=True)
        return None
    remote_ref = f'refs/remotes/{remote}/{target}'
    # An explicit refspec works for --depth 1 / single-branch clones,
    # whose configured fetch refspec may not include the target at all.
    git(path, 'fetch', '--no-tags', '--no-prune', '--refmap=', remote, f'+refs/heads/{target}:{remote_ref}')
    local_ref = f'refs/heads/{target}'
    exists = ref_exists(path, local_ref)
    worktree = checked_out_branches(path).get(local_ref)
    if worktree and Path(worktree).resolve() != path.resolve():
        raise ValueError(f'{target} is checked out in another worktree: {worktree}')
    counts = ('0', '0')
    if exists:
        counts = tuple(git(path, 'rev-list', '--left-right', '--count',
                           f'{local_ref}...{remote_ref}').split())
        if update and all(int(count) > 0 for count in counts):
            raise ValueError(f'{target} diverged from {remote}/{target}; fast-forward required')
    action = 'switch' if exists else 'create tracking branch'
    print(f'[checkout] {relative}: {current or "detached"} -> {target}; '
          f'{action}; upstream={remote}/{target}; ahead={counts[0]} behind={counts[1]}', flush=True)
    # An explicit fetch does not extend a single-branch clone's fetch
    # configuration. Add the target so future ordinary pull works too.
    refspec = f'+refs/heads/{target}:{remote_ref}'
    mapped = config_values(path, f'remote.{remote}.fetch')
    if refspec not in mapped and f'+refs/heads/*:refs/remotes/{remote}/*' not in mapped:
        git(path, 'config', '--add', f'remote.{remote}.fetch', refspec)
    # Let Git preserve compatible index/worktree edits and reject only
    # overwrites. A dirty worktree alone is not a checkout conflict.
    if ref_exists(path, f'refs/heads/{target}'):
        git(path, 'switch', '--no-guess', '--no-overwrite-ignore', target)
    else:
        git(path, 'switch', '--no-overwrite-ignore', '--track=direct', '-c', target, remote_ref)
    git(path, 'branch', f'--set-upstream-to={remote}/{target}', target)
    if update:
        git(path, 'merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', remote_ref)
    counts = git(path, 'rev-list', '--left-right', '--count', f'HEAD...{remote_ref}').split()
    print(f'[checkout] {relative}: {target} upstream={remote}/{target} '
          f'ahead={counts[0]} behind={counts[1]}', flush=True)
    return target


def prune_repository(relative, path, remote, refs):
    prefix = f'[prune] {relative}:'
    fetch_key = f'remote.{remote}.fetch'
    tracking_prefix = f'refs/remotes/{remote}/'
    refspecs = config_values(path, fetch_key)
    destinations = [refspec.partition(':')[2] for refspec in refspecs]
    if any(dest and not dest.startswith(tracking_prefix) for dest in destinations):
        # Configured fetch mappings can point at local branches or tags.
        # Restrict Git's pruning to the selected remote's tracking namespace.
        output = git(path, 'fetch', '--prune', '--no-tags', '--no-prune-tags', '--no-write-fetch-head', '--refmap=',
                     remote, f'+refs/heads/*:{tracking_prefix}*')
    else:
        output = git(path, '-c', 'fetch.pruneTags=false', '-c', f'remote.{remote}.pruneTags=false',
                     'remote', 'prune', remote)
    if output:
        print(f'{prefix} {output}', flush=True)

    for refspec in dict.fromkeys(refspecs):
        source, _, destination = refspec.removeprefix('+').partition(':')
        if source.startswith('refs/heads/') and '*' not in source and source not in refs:
            if destination == tracking_prefix + source.removeprefix('refs/heads/'):
                git(path, 'config', '--local', '--fixed-value', '--unset-all', fetch_key, refspec)
                print(f'{prefix} removed fetch refspec {refspec}', flush=True)

    current = 'refs/heads/' + git(path, 'branch', '--show-current')
    occupied = checked_out_branches(path)
    for ref in git(path, 'for-each-ref', '--format=%(refname)', 'refs/heads/').splitlines():
        name = ref.removeprefix('refs/heads/')
        if config_values(path, f'branch.{name}.remote') != [remote]:
            continue
        upstreams = config_values(path, f'branch.{name}.merge')
        if not upstreams or not all(up.startswith('refs/heads/') and up not in refs for up in upstreams):
            continue
        if ref == current:
            print(f'{prefix} keep current branch {name}; switch first with --checkout main',
                  file=sys.stderr, flush=True)
            continue
        if ref in occupied:
            print(f'{prefix} keep {name}; checked out in worktree {occupied[ref]}',
                  file=sys.stderr, flush=True)
            continue

        # Check HEAD explicitly so a stale tracking ref cannot make -d accept unmerged commits.
        merged = subprocess.run(['git', '-C', str(path), 'merge-base', '--is-ancestor', ref, 'HEAD'],
                                capture_output=True, text=True)
        if merged.returncode == 1:
            print(f'{prefix} keep {name}; commits are not merged into HEAD', file=sys.stderr, flush=True)
            continue
        if merged.returncode:
            raise ValueError(f'cannot check whether {name} is merged: {merged.stderr.strip()}')
        print(f'{prefix} {git(path, "branch", "-d", "--", name)}', flush=True)


def manage_branches(entries, checkout, remote, update, prune_branches, clone_depth, *, selected=False):
    """Process each repository independently, then report actual failures."""
    operation = 'checkout' if checkout else 'prune'
    targets = {}
    completed = []
    skipped = []
    errors = []
    for relative, spec, path in entries:
        try:
            print(f'[{operation}] {relative}: checking {remote}', flush=True)
            if not path.exists():
                if not checkout:
                    print(f'[prune] {relative}: skip; repository is missing', flush=True)
                    continue
                clone_repository(path, spec, checkout=checkout, remote=remote, depth=clone_depth,
                                 require_target=selected)
            validate_repository(path)
            if remote not in git(path, 'remote').splitlines():
                if not (selected and checkout and remote == 'origin'):
                    raise ValueError(f'remote {remote!r} does not exist')
                refs = remote_refs(path, spec['url'])
                if checkout_target(spec, refs, checkout, remote) is not None or prune_branches:
                    git(path, 'remote', 'add', '--', remote, spec['url'])
            else:
                refs = remote_refs(path, remote)
            if checkout:
                try:
                    target = checkout_repository(relative, spec, path, checkout, remote, refs, update)
                except MissingRemoteBranch as exc:
                    current = git(path, 'branch', '--show-current') or 'detached'
                    print(f'[checkout] {relative}: skip; {exc}; keep {current}', flush=True)
                    targets[relative] = current
                    target = None
                if target is None:
                    skipped.append(relative)
                else:
                    targets[relative] = target
            if prune_branches:
                prune_repository(relative, path, remote, refs)
            if not checkout or target is not None:
                completed.append(relative)
        except MissingRemoteBranch as exc:
            print(f'[{operation}] {relative}: skip; {exc}', flush=True)
            skipped.append(relative)
        except (OSError, ValueError) as exc:
            errors.append(f'{relative}: {exc}')
            print(f'[{operation}] {relative}: failed; {exc}', file=sys.stderr, flush=True)
    if checkout:
        print(f'[checkout-summary] switched={len(completed)} skipped={len(skipped)} failed={len(errors)}',
              flush=True)
    if errors:
        raise ValueError(f'{operation.capitalize()} failed; build will not start.\n  ' + '\n  '.join(errors)
                         + f'\nCompleted repositories: {", ".join(completed) or "none"}. '
                         'Failed repositories may also have changed; no automatic rollback.')
    if checkout:
        print('[done] managed repository checkout complete', flush=True)
    if prune_branches:
        print('[done] managed repository pruning complete', flush=True)
    return targets


def stale_upstream(path):
    try:
        branch = git(path, 'branch', '--show-current')
        if branch:
            remotes = config_values(path, f'branch.{branch}.remote')
            upstreams = config_values(path, f'branch.{branch}.merge')
            if len(remotes) == 1 and remotes[0] in git(path, 'remote').splitlines() and upstreams:
                remote = remotes[0]
                refs = remote_refs(path, remote)
                if any(up.startswith('refs/heads/') and up not in refs for up in upstreams):
                    return remote
    except (OSError, ValueError):
        # Keep the original pull error when the upstream cannot be verified.
        pass
    return None


def update_repositories(repos_file, workspace_root, algor_ws=None, driver_ws=None, task_ws=None,
                        *, checkout=None, remote='origin', update=None, prune_branches=False,
                        clone_depth=None, repos=()):
    if repos and not (checkout or prune_branches or update):
        raise ValueError('--repo requires --checkout, --prune-branches or --update-only')
    if checkout is not None:
        try:
            branch_name(checkout)
        except argparse.ArgumentTypeError as exc:
            raise ValueError(str(exc)) from exc
    if not remote or remote.startswith('-'):
        raise ValueError('invalid --remote')
    if update is None:
        update = bool(checkout) or not prune_branches
    entries = managed_repositories(repos_file, workspace_root, algor_ws, driver_ws, task_ws,
                                   require_git=not (checkout or prune_branches or repos))
    if repos or checkout or prune_branches:
        entries = filter_repositories(entries, repos)
    if checkout or prune_branches:
        targets = manage_branches(entries, checkout, remote, update, prune_branches, clone_depth,
                                  selected=bool(repos))
        if checkout or not update:
            return targets

    for relative, spec, path in entries:
        if prune_branches and not path.exists():
            continue
        if prune_branches or repos:
            validate_repository(path)
        branch = subprocess.run(
            ['git', '-C', str(path), 'symbolic-ref', '--quiet', 'HEAD'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        version = spec.get('version')
        if branch.returncode and version:
            tag = subprocess.run(
                ['git', '-C', str(path), 'rev-parse', '--verify', f'refs/tags/{version}^{{commit}}'],
                capture_output=True, text=True)
            head = subprocess.run(
                ['git', '-C', str(path), 'rev-parse', 'HEAD'], capture_output=True, text=True)
            if tag.returncode == 0 and head.returncode == 0 and tag.stdout == head.stdout:
                print(f'[update] {relative}: keep pinned tag {version}', flush=True)
                continue

        print(f'[update] {relative}: git pull', flush=True)
        # No cleanliness/ahead/behind gate and no forced pull strategy: Git
        # decides whether and how this repository can be pulled.
        result = subprocess.run(['git', '-C', str(path), 'pull'])
        if result.returncode:
            remote = stale_upstream(path)
            hint = ''
            if remote:
                option = f' --remote {shlex.quote(remote)}' if remote != 'origin' else ''
                hint = f' The upstream branch was deleted. Run --checkout main --prune-branches{option}.'
            raise ValueError(
                f'{relative}: git pull failed; build will not start. '
                'Earlier repositories may already have been updated.' + hint)
    print('[done] managed repository pull complete', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repos-file', required=True)
    parser.add_argument('--workspace-root', required=True)
    parser.add_argument('--algor-ws')
    parser.add_argument('--driver-ws')
    parser.add_argument('--task-ws')
    parser.add_argument('--checkout', type=branch_name)
    parser.add_argument('--prune-branches', action='store_true', help='clean up branches deleted upstream')
    parser.add_argument('--remote', help='remote for checkout/pruning (default: origin)')
    parser.add_argument('--repo', action='append', default=[], metavar='NAME_OR_PATH',
                        help='limit checkout, pruning or update-only to a manifest path or unique directory name (repeatable)')
    update = parser.add_mutually_exclusive_group()
    update.add_argument('--no-update', action='store_true', help='checkout without merging remote updates')
    update.add_argument('--update-only', action='store_true', help='update current branches, including after pruning')
    args = parser.parse_args()
    if args.no_update and not args.checkout:
        parser.error('--no-update requires --checkout')
    if args.repo and not (args.checkout or args.prune_branches or args.update_only):
        parser.error('--repo requires --checkout, --prune-branches or --update-only')
    if args.remote not in (None, 'origin') and not (args.checkout or args.prune_branches):
        parser.error('--remote requires --checkout or --prune-branches')
    if args.remote is not None and (not args.remote or args.remote.startswith('-')):
        parser.error('invalid --remote')
    should_update = not args.no_update if args.checkout else args.update_only or not args.prune_branches
    try:
        update_repositories(args.repos_file, args.workspace_root, args.algor_ws, args.driver_ws, args.task_ws,
                            checkout=args.checkout, remote=args.remote or 'origin',
                            prune_branches=args.prune_branches, update=should_update, repos=args.repo)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.exit(1, f'[error] {exc}\n')


if __name__ == '__main__':
    main()
