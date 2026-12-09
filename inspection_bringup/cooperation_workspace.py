"""Workspace ownership checks shared by deployment and build tools."""

PACKAGES = (
    'coordination_robot_planner', 'coordination_robot_election',
    'coordination_robot_agent', 'coordination_robot_traffic',
    'swarm_protocol', 'swarm_consensus', 'swarm_mission_planner',
    'swarm_execution_agent', 'swarm_mqtt_transport', 'swarm_mission_coordinator',
)


def legacy_paths(task):
    return [task / area / name for area in ('src', 'build', 'install')
            for name in PACKAGES if (task / area / name).exists() or (task / area / name).is_symlink()]


def check(workspace, task):
    if workspace == task or task in workspace.parents or workspace in task.parents:
        raise ValueError('task_ws and cooperation_ws must be separate workspaces')
    old = legacy_paths(task)
    old.extend(task / 'install/share/ament_index/resource_index/packages' / name for name in PACKAGES
               if (task / 'install/share/ament_index/resource_index/packages' / name).exists())
    if old:
        raise ValueError('legacy cooperation packages still exist in task_ws: '
                         + ', '.join(map(str, old)) + '; migrate them before building cooperation_ws')
