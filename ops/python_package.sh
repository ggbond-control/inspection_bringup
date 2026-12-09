# Sourced by the ops entry points. CMake sets the site-packages path for installs.
if [[ -d "${BRINGUP_DIR}/runtime" ]]; then
  BRINGUP_PYTHON_ROOT="${BRINGUP_DIR}"
else
  BRINGUP_PYTHON_ROOT="${BRINGUP_DIR}/../../@PYTHON_INSTALL_DIR@"
fi

bringup_python() {
  PYTHONPATH="${BRINGUP_PYTHON_ROOT}${PYTHONPATH:+:${PYTHONPATH}}" python3 "$@"
}
