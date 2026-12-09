# 重构基线与外部路径引用

基线提交为 `6b0a6a7`。在 `~/Workspace/task_ws` 使用 ROS Jazzy 和 `/usr/bin/python3` 执行 `colcon build --packages-select inspection_bringup` 和 `colcon test --packages-select inspection_bringup --return-code-on-test-failure`。7 个 CTest 测试组通过，协同测试组内部有 1 个条件跳过。独立执行的 `test/package_navigation_test.py` 共 55 个测试通过。构建前补建了 task_ws 中缺少的 6 个依赖，并在 CMake 中选用 Jazzy 对应的系统 Python。

## 基线扫描时的外部引用

路径以 `~/Workspace` 为起点。搜索覆盖 `task_ws`、`algor_ws`、`cooperation_ws` 和 `driver_ws` 的源码、文档及工作目录，排除了 Git 元数据、标准构建产物、虚拟环境及依赖缓存。

| 位置 | 引用 |
| --- | --- |
| `task_ws/src/inspection_charge_executor/test/test_charge_lifecycle.py:359,388` | 执行 `scripts/wait_for_ready.py`，现已迁移到 `runtime/wait_for_ready.py` |
| `cooperation_ws/src/mission_execution_agent/README.md:35` | 使用 `scripts/manage_inspection_services.sh restart system`，现已迁移到 `ops/` |
| `cooperation_ws/src/swarm_mission_coordinator/README.md:47` | 使用 `scripts/manage_inspection_services.sh restart cooperation`，现已迁移到 `ops/` |
| `algor_ws/analysis/robot_v2_collision_20261116/{REPORT.md,config_provenance.json,write_report.py}` | 引用配置加载器 `scripts/bringup_config.py` |
| `algor_ws/analysis/{voronoi_c10_fix_20261117,voronoi_robot_v2_20261117}/config_provenance.json` | 记录旧配置加载器路径 |
| `algor_ws/src/local_planner/tmp/d1mb-navigation-20261008/board_trace03_snapshot.txt` | 记录板端旧脚本命令 |
| `algor_ws/validation/{blockage_clear/bringup_baseline,event_replanning/bringup_baseline,global_startup_budget/baseline}` | 验证快照中的 README、导航指南及验证文档引用旧脚本 |
| `algor_ws/validation/{event_zenoh/D1M_B_followup,global_startup_budget}` | 历史日志记录 `scripts/wait_for_ready.py` 等旧路径 |
| `task_ws/tmp/inspection_bringup/{README.md,NAV_README.md}` | 仓库快照中的旧脚本命令 |

未发现 `driver_ws` 中的匹配，也未发现这些工作区引用当前包的 `tmp/` 或 `store/`。同名的 `launch/inspection_system.launch.py` 由 `launch/inspection_modules.launch.py` 引用。
