cmake_minimum_required(VERSION 3.8)
project(inspection_bringup)

find_package(ament_cmake REQUIRED)
find_package(ament_cmake_python REQUIRED)
# ament uses the same staging path for copies and symlinks.
set(_python_stage "${CMAKE_CURRENT_BINARY_DIR}/ament_cmake_python/${PROJECT_NAME}/${PROJECT_NAME}")
if(IS_SYMLINK "${_python_stage}")
  if(NOT AMENT_CMAKE_SYMLINK_INSTALL)
    file(REMOVE "${_python_stage}")
  endif()
elseif(AMENT_CMAKE_SYMLINK_INSTALL AND IS_DIRECTORY "${_python_stage}")
  file(REMOVE_RECURSE "${_python_stage}")
endif()
ament_python_install_package(${PROJECT_NAME})

install(DIRECTORY
  config
  launch
  systemd
  DESTINATION share/${PROJECT_NAME}
  PATTERN "__pycache__" EXCLUDE
)

install(PROGRAMS
  runtime/check_cooperation.py
  runtime/navigation_supervisor.py
  runtime/wait_for_ready.py
  runtime/wait_for_system_ready.py
  DESTINATION lib/${PROJECT_NAME}
)
install(FILES
  runtime/cooperation.py
  runtime/localization_health.py
  runtime/process_shutdown.py
  DESTINATION lib/${PROJECT_NAME}
)
configure_file(ops/python_package.sh ops/python_package.sh @ONLY)
install(FILES
  "${CMAKE_CURRENT_BINARY_DIR}/ops/python_package.sh"
  DESTINATION share/${PROJECT_NAME}/ops
)
install(PROGRAMS
  ops/manage_inspection_services.sh
  ops/start_inspection_tmux.sh
  DESTINATION share/${PROJECT_NAME}/ops
)
install(PROGRAMS
  scripts/manage_inspection_services.sh
  scripts/start_inspection_tmux.sh
  DESTINATION share/${PROJECT_NAME}/scripts
)

if(BUILD_TESTING)
  find_package(ament_cmake_test REQUIRED)
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  add_test(NAME cooperation_workspace_test
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test/cooperation_workspace_test.py)
  set_tests_properties(cooperation_workspace_test PROPERTIES TIMEOUT 60)
  add_test(NAME build_scripts_test
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test/build_scripts_test.py)
  set_tests_properties(build_scripts_test PROPERTIES TIMEOUT 120)
  add_test(NAME config_test
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test/config_test.py)
  add_test(NAME local_planner_shared_config_test
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test/local_planner_shared_config_test.py)
  set_tests_properties(local_planner_shared_config_test PROPERTIES TIMEOUT 60)
  add_test(NAME config_launch_test
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test/config_launch_test.py)
  set_tests_properties(config_test config_launch_test PROPERTIES TIMEOUT 60)
  add_test(NAME navigation_charge_handoff_test
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test/navigation_charge_handoff_test.py)
  set_tests_properties(navigation_charge_handoff_test PROPERTIES TIMEOUT 60 RUN_SERIAL TRUE)
  add_test(NAME service_shutdown_test
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test/service_shutdown_test.py)
  set_tests_properties(service_shutdown_test PROPERTIES TIMEOUT 60 RUN_SERIAL TRUE)
endif()

ament_package()
