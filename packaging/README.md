# Control Debian Packages

Run commands from the inspection_bringup repository root. Packaging documentation
belongs here; `NAV_README.md` is not changed. Dockerfile:
[navigation/Dockerfile](navigation/Dockerfile).

Build natively on Ubuntu 24.04 / ROS Jazzy, on amd64 or arm64. Architecture is
detected automatically; run on an ARM board for ARM64 artifacts. Sources come
from remote repositories, not developer workspaces. No remote commits, tags or
branches are modified.

## Package Contents

The authoritative catalog is [packages.yaml](packages.yaml). Package ownership
and repository mappings are read from this file, not duplicated in Python.
Each `components` entry defines:

| Field | Meaning |
| --- | --- |
| `deb_name`, `prefix` | Debian name and isolated installation prefix |
| `packages` | ROS package name to organization Git repository name mapping |
| `embedded_packages` | Driver's UniUbi packages inside nav_bridge's vendored source |
| `native_libraries` | Native dependency URL and fixed ref (organization repos still follow the requested tag policy) |
| `runtime_dependencies` | Explicit apt dependencies, added to ELF-discovered dependencies |
| `architecture_dependencies` | Additional dependencies by architecture, such as arm64 OpenCL |
| `cmake_args` | Component-specific build options |
| `image`, `dockerfile` | Builder image template and Dockerfile relative to `packaging/` |
| `recipe_revision` | Explicit build-rule revision; bump when Python adaptations change |

For example, adding an ordinary task package from the organization requires an
entry under `components.task.packages`:

```yaml
packages:
  inspection_task_hub: inspection_task_hub
  another_task_package: its_repository_name
```

Add required apt runtime dependencies in the same component and build dependencies
in its Dockerfile. Rebuild that component without `--select` after changing its
catalog; object files remain available for incremental compilation. Package names
must match the fetched `package.xml`. Duplicate ownership, duplicate YAML keys,
invalid source paths and overlapping install prefixes are rejected before builds.
The same catalog is mounted read-only inside the container and the selected
component definition is recorded in release manifests.

Existing SDK relocation, backend verification and smoke checks remain explicit
Python adapters. Changing a special SDK layout, install prefix or Debian name
also requires reviewing those adapters and the installation check scripts.
The table below describes the shipped catalog:

| Debian package | Contents | Install prefix |
| --- | --- | --- |
| `control-driver` | `inspection_interfaces`, `robots_dog_msgs`, `control_input_msgs`, `gnss_driver`, `livox_ros_driver2`, `ndt_omp`, `nav_bridge`, embedded `uniubi` and `uniubi_motion_client`, GTSAM and Livox SDK | `/opt/inspection/driver` |
| `control-navigation` | `faster_lio`, `gridmapper`, `local_planner`, `multi_map_nav`, `smac_straight_planner` | `/opt/inspection/navigation` |
| `control-task` | `alarm_manager`, `light_manager`, `acoustic_monitor`, `gas_monitor`, `sensor_rs485`, `sensor_gimbal`, `inspection_charge_executor`, `inspection_platform_bridge`, `inspection_task_hub` | `/opt/inspection/task` |
| `control-cooperation` | `coordination_robot_planner`, `coordination_robot_election`, `coordination_robot_agent`, `coordination_robot_traffic`, `swarm_protocol`, `swarm_consensus`, `swarm_mission_planner`, `swarm_execution_agent`, `swarm_mqtt_transport`, `swarm_mission_coordinator` | `/opt/inspection/cooperation` |

Driver explicitly enables X30, D1 Max, Cyvet, TANK and R750 bridge executables
on both architectures. An unavailable SDK/backend stops the build instead of
silently omitting that model. Cyvet interfaces/client come from the selected
nav_bridge revision. Runtime model selection remains bringup's responsibility;
packaging does not read `robot.yaml`.

`inspection_bringup`, device-specific configuration, maps and system services
are excluded. Generic launch/config resources and ROS package indexes remain
available. Driver headers, static libraries and CMake exports are retained so
consumers can compile against the distributed driver deb. The installation
prefixes have no shared file ownership. Task and cooperation reuse the driver's interfaces;
`inspection_interfaces` and other driver packages are not duplicated. The
cooperation packages belong exclusively to `control-cooperation`.
Keep `system.cooperation.mode: disabled` when cooperation is not installed.

## Cooperation Deployment

Build cooperation alone with the same remote tag selection and incremental cache
behavior as other components (no task/navigation source build is required):

```bash
bash scripts/package.sh --component cooperation --version 0.3.11 --tag v0.3.11 \
  --driver-deb ~/.cache/inspection-navigation-deb/amd64/driver/dist/control-driver_0.3.11_amd64.deb -j2
```

The output is under `~/.cache/inspection-navigation-deb/<architecture>/cooperation/dist/`.
It uses the shared release builder. Install driver and cooperation
with `sudo apt install /absolute/path/control-driver_*.deb /absolute/path/control-cooperation_*.deb`.
Source ROS, driver, then `/opt/inspection/cooperation/local_setup.bash` for manual
`ros2` commands. The driver compatibility dependency uses the existing version
range mechanism. `control-task` is not a compilation dependency; TaskHub services
are still required when executing actual inspection tasks.

Configure `robot.yaml` before regenerating/installing service wrappers:

```yaml
services:
  cooperation:
    install_prefix: /opt/inspection/cooperation
    setup_paths:
      - /opt/inspection/driver/local_setup.bash
      - /opt/inspection/task/local_setup.bash
      - /home/cat/Workspace/task_ws/install/local_setup.bash  # inspection_bringup
system:
  cooperation:
    coordination:
      agent:
        data_root: ~/.ros/cooperation/coordination_robot_agent
      election:
        data_root: ~/.ros/cooperation/coordination_robot_election
    swarm:
      consensus:
        data_root: ~/.ros/cooperation/swarm_consensus
      coordinator:
        data_root: ~/.ros/cooperation/swarm_mission_coordinator
      transport:
        data_root: ~/.ros/cooperation/swarm_mqtt_transport
      agent:
        data_root: ~/.ros/cooperation/swarm_execution_agent
```

Adjust underlay paths to the packages actually installed. The cooperation prefix
is appended automatically, replacing the source-workspace overlay. Omit
`install_prefix` to retain the original `cooperation_ws` startup behavior.
Device settings still select `disabled`, `coordination`, or `swarm`; installing
a deb does not enable a mode or start services. Explicit `data_root` values
override defaults, including existing source-adjacent paths in `system.yaml`.
Migrate existing runtime state before changing those paths. Release copies of
the coordination agent/election defaults use `~/.ros/cooperation/<package>`. Swarm
already defaults to user-writable directories. No original package source,
runtime state, maps, device credentials or bringup code is included in this deb.

After a package is removed or renamed in the catalog, run the affected component
without `--select` or `--package-only`. The build deletes retired source copies
and Git caches and recreates that component's merged build and install directories.
Previously published archives in `dist/` remain available.

## Prerequisites

Install Docker, Git, Python 3, `python3-yaml` and dpkg on the host. `docker version` must show
a working server accessible without sudo. Docker supplies compiler/ROS build
dependencies. Allow sufficient disk space and start with `-j1` on an 8 GiB board.

Set `PACKAGE_TOKEN` to a token with read access to the source
repositories for unattended builds. Without it, the script prompts once without
echo before the first source operation. All selected components share the scoped
Git environment, which is cleared at process completion or failure.
`--package-only` and `--upload-only` skip source repository access.

Remote Git failures report the repository, stage (`query`, `fetch`, or
`checkout`), attempt count and a fixed diagnostic category. Raw Git output,
credential-bearing URL fields and authentication headers are not printed.
Queries time out after 60 seconds and fetches after 300 seconds per attempt.
Temporary DNS, connection, transfer and HTTP 429/500/502/503/504 errors retry
up to three total attempts, waiting 2 then 4 seconds. Authentication/permission,
missing repository/ref, certificate verification and unclassified errors stop
immediately. Failed operations preserve existing source/build caches; rerun
after resolving the reported issue.

## Commands

Build all four components in driver, navigation, task, cooperation order (`--component all`
is the default). The generated driver deb becomes each consumer's build underlay:

```bash
bash scripts/package.sh --version 0.3.5 -j1
```

Build driver only, including every bridge backend:

```bash
bash scripts/package.sh --component driver \
  --version 0.3.5 --tag v0.3.5 -j2
```

Build navigation alone against an existing driver deb. Driver sources are not
fetched or compiled, and the host need not have that deb installed:

```bash
bash scripts/package.sh --component navigation \
  --version 0.4.2 --tag v0.4.2 \
  --driver-deb ~/.cache/inspection-navigation-deb/amd64/driver/dist/control-driver_0.3.5_amd64.deb \
  --driver-min-version 0.3.5 --driver-max-version 0.4.0 -j2
```

Give the four components independent versions and source tags:

```bash
bash scripts/package.sh --component all \
  --driver-version 0.3.5 --driver-tag v0.3.5 \
  --navigation-version 0.4.2 --navigation-tag v0.4.2 \
  --task-version 0.2.0 --task-tag v0.2.0 \
  --cooperation-version 0.1.0 --cooperation-tag v0.1.0 -j1
```

Build task independently, without fetching or compiling driver/navigation:

```bash
bash scripts/package.sh --component task --version 0.3.11 --tag v0.3.11 \
  --driver-deb ~/.cache/inspection-navigation-deb/amd64/driver/dist/control-driver_0.3.11_amd64.deb \
  --driver-min-version 0.3.11 --driver-max-version 0.4.0 -j2
```

For later task-only updates, add `--select inspection_task_hub` (or another task
package). Use `--component task --version 0.3.11-1 --package-only` to repackage a
successful task cache without source access or compilation.

After an initial complete component build, rebuild selected ROS packages and
their consumers within that component:

```bash
bash scripts/package.sh --component navigation \
  --version 0.4.2-1 --tag v0.4.2 --select local_planner \
  --driver-deb ~/.cache/inspection-navigation-deb/amd64/driver/dist/control-driver_0.3.5_amd64.deb -j2

bash scripts/package.sh --component driver \
  --version 0.3.5-1 --tag v0.3.5 --select nav_bridge -j2
```

Repackage a successful build without fetching or compiling:

```bash
bash scripts/package.sh --component navigation \
  --version 0.4.2-2 --package-only
```

## Inputs

| Option | Meaning |
| --- | --- |
| `--component driver\|navigation\|task\|cooperation\|all` | Components to build/package; default `all` |
| `--version` | Default Debian version for requested components |
| `--tag` | Source tag override. Each component with an `X.Y.Z` version defaults to `vX.Y.Z`. Set a tag explicitly for Debian revisions such as `0.3.5-1`. |
| `--driver-version`, `--navigation-version` | Override the corresponding Debian version |
| `--driver-tag`, `--navigation-tag` | Override the corresponding source tag |
| `--task-version`, `--task-tag` | Task Debian version and source tag overrides |
| `--cooperation-version`, `--cooperation-tag` | Cooperation Debian version and source tag overrides |
| `--driver-deb` | Required for navigation/task/cooperation-only source builds; must match host architecture |
| `--driver-min-version` | Inclusive lower bound; default build driver version |
| `--driver-max-version` | Exclusive upper bound; default next major, or next minor for `0.x` |
| `--work-dir` | Cache root; component subdirectories are appended automatically |
| `-j`, `--jobs` | Compiler parallelism; default `1` |
| `--select PKG ...` | Rebuild selected packages and consumers; requires complete component cache |
| `--package-only` | Repackage complete cache; incompatible with tags and `--select` |
| `--upload` | Upload the selected build artifacts after packaging succeeds |
| `--upload-only` | Upload existing artifacts from the selected components' `dist` directories |
| `--release-tag` | GitHub Release tag; defaults to `v<Debian version>` for a single version |
| `--rebuild-image` | Rerun Docker build, allowing Docker layer caching |

`--component` selects which debs to produce. `--select` limits which ROS
packages and their consumers to rebuild inside those components. It checks all
source repositories within the chosen component. Changes
outside its consumer closure are rejected. In `all` mode a selection confined to
one consumer repackages the other cached components; selecting driver packages
also rebuilds all navigation/task/cooperation consumers. To avoid publishing unrelated
components, select a single consumer component with `--driver-deb`.

## GitHub Release Upload

Install GitHub CLI on the build host and authenticate it with `gh auth login` or
`GH_TOKEN` with write access to `ggbond-control/inspection_bringup`. The upload
uses this authentication independently of the read-only source token. Create the
Release tag in that repository before uploading. `--tag` selects source refs;
`--release-tag` selects the destination and is required when uploading multiple
Debian versions in the same invocation.

```bash
bash scripts/package.sh --version 0.3.17 -j4 --upload
bash scripts/package.sh --version 0.3.17 --upload-only
```

Run the command on each architecture's build host. The script creates a draft if
needed, reuses an existing release, and uploads only the debs. It verifies each
deb against its local SHA256 file before uploading. Both metadata files remain in
`dist/`, and each deb includes its source manifest. GitHub displays a SHA256
digest for the uploaded deb.

The script skips an uploaded deb when its name and GitHub SHA256 digest both
match the local file. It uploads new files and replaces same-name assets with
a different or unavailable digest. Afterward it reads the current Release notes
and merges a Build Summary from the local manifests. Each deb filename identifies
one entry with source refs and short commits. Existing notes outside the generated
section and entries for other debs are preserved. Rerunning `--upload-only` can
update the notes even when the debs already match. Run separate architecture
uploads in sequence because GitHub updates the Release notes as a single body.
Publish the draft after the expected debs
are present. Download the debs from the published Release. GitHub can reject
replacement on an immutable release. After a partial failure, retry with
`--upload-only` using the same component, version, cache and Release tag options.

## Versions and Dependencies

Debian versions are independent of source tags and independent between components.
Navigation `0.4.2` can depend on driver `>= 0.3.5` and `<< 0.4.0`, for example.
The build driver must fall inside the requested range. Defaults are a convenience
policy, not an ABI test: maintainers must update bounds and rebuild consumers
when interfaces or native-library ABI change.

The actual build driver version/SHA-256, build identity, dependency bounds, source revisions,
Docker image ID and recipe hash are recorded in the navigation manifest. Changing
the driver build identity requires building navigation without `--select`; navigation
object files are then rebuilt. `--package-only` preserves the previous build
driver and compatibility bounds. Repackaging unchanged driver inputs does not
invalidate navigation objects merely because the deb archive checksum changed.

For organization repositories, select the exact requested stable tag first,
otherwise the highest stable tag not greater than it. Compare numerically.
Only repositories with no tags fall back to their latest advertised default
branch. If tags exist but none qualify, fail instead of selecting a newer version.
Livox SDK follows this policy; upstream GTSAM stays pinned to `4.2.0`.
`control_input_msgs` maps to repository `control_intput_msgs`.

## Cache and Artifacts

Default layout (replace `amd64` with `arm64` on the board):

```text
~/.cache/inspection-navigation-deb/amd64/
  driver/dist/control-driver_<version>_amd64.deb
  navigation/dist/control-navigation_<version>_amd64.deb
  task/dist/control-task_<version>_amd64.deb
```

Each component retains `repositories/`, adjusted `sources/`, `build/`, `install/`
and `dist/`. Driver also retains native source/build caches; navigation retains
the extracted driver underlay. Each deb has a checksum and source manifest.
Installed manifests are at `<prefix>/share/control_release/manifest.json`.

New component caches do not reuse the old monolithic build directories.
Normal invocations first query remote tags/default HEAD using `git ls-remote`.
Only the selected ref is shallow-fetched, and only if its full commit is absent
from the local repository cache. Cached commits skip fetch even when switching
back to an older tag. Remote ref queries still require network access and a token.

Unchanged source contents/commits, compiler rules, architecture, build environment
and driver build identity skip colcon entirely when the installed outputs also
match their saved content/permission/symlink fingerprint. Incomplete builds and
missing or changed installation files cannot take this shortcut. The first build
with an older cache establishes these fingerprints using its existing objects.
Changing only the Debian version or runtime dependency declarations does not
require recompilation. Source reference changes pointing to the same commit also
reuse compilation; provenance changes may still require repackaging.
Driver underlay identity uses the extracted files, file modes and symlink targets,
excluding requested tags, ref names and Debian archive versions. Releasing an
identical driver under a new version therefore preserves consumer compile caches.
Older identities are migrated from the cached underlay manifest only when they
match the completed build record; interrupted builds are not migrated.

If packaging inputs, version and installation fingerprint match, and the existing
deb passes its saved SHA256, the existing artifact is reused without staging,
dependency scanning or compression. Missing/corrupt artifacts are repackaged.
Packaging-script changes invalidate artifact reuse; changes to build functions
or build-rule configuration also invalidate the compile shortcut.
`--package-only` remains offline for source repositories, and can reuse an
already verified artifact or package a new Debian version without compiling.
The final summary reports `Source`, `Build`, and `Artifact` actions separately.

When a build is needed, unchanged objects and native-library commits are reused. Failures
block `--package-only` until compilation succeeds. Stale files recorded by install
manifests are removed. Image filesystem layers, architecture and process environment
form a build-environment fingerprint. Metadata-only image ID changes reuse objects.
Actual environment changes automatically rebuild only the affected component's
ROS/native objects while retaining repositories, source snapshots and other
component caches. Unknown legacy environments are rebuilt conservatively; a
recorded object-environment stamp allows interrupted rebuilds to resume.
All components use `inspection-release-builder:jazzy-<architecture>`, built from
`navigation/Dockerfile`. Each component runs in its own container with its own
cache and install prefix. `--rebuild-image` rebuilds the shared image once per
invocation. The first build with the shared image refreshes compiled objects
when the cached toolchain environment differs.

Successful packaging removes the component's temporary `stage/` directory.
Failed packaging leaves the stage available for inspection. Keep `build/`,
`install/`, source caches and build manifests for incremental builds. After
verifying the shared image, the old `inspection-control-builder`,
`inspection-task-builder`, and `inspection-cooperation-builder` tags can be
removed with `docker image rm` for the architectures being migrated.
When introducing these revision identifiers into an older cache, omit `--select`
once; existing build objects remain reusable. Future changes must bump only the
affected component's `recipe_revision` in `packages.yaml`. Component configuration
is also hashed automatically; changing task configuration does not alter the
driver/navigation configuration hashes. The first build after this catalog
migration should omit `--select`; existing objects need not be deleted. The images use the
official multi-architecture `ros:jazzy-ros-base`. Docker's storage is separate;
inspect it with `docker info --format '{{.DockerRootDir}}'`.

The build image uses SYSU apt mirrors over HTTPS. Ubuntu noble, noble-updates,
noble-backports and noble-security retain the base image's suites/components:
amd64 uses `https://mirror.sysu.edu.cn/ubuntu/`, arm64 uses
`https://mirror.sysu.edu.cn/ubuntu-ports/`. ROS 2 uses
`https://mirror.sysu.edu.cn/ros2/ubuntu/`. Signing keys and signature verification
are preserved. This does not change host apt sources or the Docker registry.
ROS `deb-src` entries are disabled because this mirror does not publish the ROS
source index; project sources are still fetched from Git.
Existing images are reused until explicitly rebuilt. To apply the mirror change
using the existing cache root:

```bash
bash scripts/package.sh --version 0.3.5 --tag v0.3.5 \
  --rebuild-image -j1
```

If the filesystem or toolchain changes, objects are rebuilt automatically in the
same cache; there is no need to move repositories to a new `--work-dir`.

## Installation and Checks

```bash
sudo apt install ./control-driver_0.3.5_amd64.deb ./control-navigation_0.4.2_amd64.deb
source /opt/ros/jazzy/setup.bash
source /opt/inspection/driver/local_setup.bash
source /opt/inspection/navigation/local_setup.bash
source /opt/inspection/task/local_setup.bash  # If control-task is installed
source /opt/inspection/cooperation/local_setup.bash  # If control-cooperation is installed
ros2 pkg executables nav_bridge
ros2 pkg executables local_planner
```

The component debs replace/conflict with the former `navigation` and `fhzn-navigation`
monolithic packages. Supply both new debs in one apt command when migrating.
Configure bringup separately to source driver then navigation instead of developer
overlays. No services are installed, started or restarted automatically.

On arm64, `control-navigation` also depends on `opencl-headers`,
`ocl-icd-opencl-dev`, `mesa-opencl-icd` and `clinfo`; apt installs them automatically.
GPU group permissions and `RUSTICL_ENABLE` remain deployment configuration.

Task depends on a compatible driver range, not on control-navigation. It uses
system ROS messages for navigation/charging actions; navigation can be provided
separately. Task adds Python MQTT/HTTP/S3 libraries, ffmpeg, ALSA utilities and
ROS control/camera messages. RKNN and HCNetSDK follow `build_inspection.sh`'s
`AUTO` behavior: enable only when compatible SDK files exist in the selected
sensor_gimbal source. Enabled features are recorded in the artifact manifest.
Matching SDK runtime libraries are bundled; the acoustic SDK is also bundled for
the target architecture. User/device configuration and service activation remain
external. Packaged systemd templates are resources, not enabled system services.
The shared image includes `nlohmann-json3-dev` for `find_package(nlohmann_json)`.
This is a header-only build dependency, so the runtime deb does not require its
development package. After updating the Dockerfile, use `--rebuild-image` to
install new build dependencies; an existing cached image is not rebuilt automatically.
Choose compatible task and driver source releases. For example, task_hub code
that accesses `SetGPSGoal.skip_yaw_alignment` cannot compile against a driver
interface that has replaced that field with `arrival_mode`. Dependency bounds
do not translate protocols; such mismatches stop the build and must be resolved
by selecting compatible releases or updating the business package separately.

Run isolated installation/runtime/removal checks on a matching-architecture host:

```bash
bash scripts/test_navigation_deb.sh DRIVER_DEB
bash scripts/test_navigation_deb.sh DRIVER_DEB NAVIGATION_DEB
bash scripts/test_navigation_deb.sh DRIVER_DEB NAVIGATION_DEB NEWER_NAVIGATION_DEB
bash scripts/test_navigation_deb.sh DRIVER_DEB TASK_DEB
bash scripts/test_navigation_deb.sh DRIVER_DEB NAVIGATION_DEB TASK_DEB
```

Arguments after DRIVER_DEB are installed and checked sequentially, allowing
component upgrades to be checked without replacing the other components.

Checks cover ROS interfaces, all bridge executable files, ELF architecture and
dynamic dependencies. Pair checks also cover navigation plugins/resources and
isolated follower startup. Real sensors, chassis movement and OpenCL hardware are
not exercised. Bridge executables are never started by these checks.

Release adaptations apply only to copied inputs: writable runtime data uses
`${ROS_HOME:-$HOME/.ros}/navigation/<package>`, GNSS launch files are installed,
and CPU flags target baseline x86-64 or ARMv8-A. Driver build exports are retained;
navigation remains a runtime payload. RPATHs reference the release prefixes and
system ROS, not developer workspaces.

`DEBIAN/` is created before dependency scanning so dpkg can resolve `$ORIGIN`
and identify the package root. The known Ubuntu `libsndio.so.7.0` versus
`libsndio.so.7` SONAME warning is omitted from terminal output on successful
scans only. Full scanner diagnostics are saved in each component's
`shlibdeps.log`; unknown warnings and every diagnostic on scan failure remain
visible. Unversioned-library name/version extraction warnings are summarized
on successful scans, with every occurrence retained in the log. Per-file
strip/patchelf echoes are replaced by one ELF count; errors and nonzero exits
remain visible. RPATH entries are deduplicated.

At the end of an invocation, the terminal summary lists every completed deb's
absolute output path, version, architecture, source tag/branch and six-character
commit, including third-party libraries. English ASCII tables use automatic
column widths; artifact paths are printed outside the tables. The `Cache` column
shows `New`, `Unchanged`, `Updated (old -> new)`, or `Ref changed (same commit)`.
Source changes are compared with the
checkout cached before this invocation: first fetch, unchanged, updated (old to
new commit), or reference changed with the same commit. Comparisons use full
commits; only the display is shortened. `--package-only` reports cached sources
without claiming to have checked the remote. Full source provenance remains in
each deb's adjacent `.manifest.json`, with a `.sha256` checksum file. If a later
component fails, the summary still lists artifacts completed by this invocation.

Warnings alone do not prove missing libraries; inspect actual scan errors and
run installation checks. Review redistribution licenses
and vendor SDK terms before distributing artifacts.
