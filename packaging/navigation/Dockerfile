FROM ros:jazzy-ros-base

ENV DEBIAN_FRONTEND=noninteractive
COPY configure_apt_mirrors.py /tmp/configure_apt_mirrors.py
RUN python3 /tmp/configure_apt_mirrors.py \
    && rm /tmp/configure_apt_mirrors.py \
    && apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git pkg-config patchelf dpkg-dev python3-colcon-common-extensions \
    python3-yaml python3-numpy python3-serial python3-requests python3-scipy \
    python3-paho-mqtt python3-boto3 python3-pil \
    libgoogle-glog-dev libgflags-dev libyaml-cpp-dev libeigen3-dev libpcl-dev \
    libopencv-dev libtbb-dev libgeographiclib-dev libzstd-dev libapr1-dev \
    libcurl4-openssl-dev libjsoncpp-dev cyclonedds-dev cyclonedds-tools \
    nlohmann-json3-dev libtinyxml2-dev libgif-dev libboost-dev \
    opencl-headers ocl-icd-opencl-dev \
    ros-jazzy-navigation2 ros-jazzy-grid-map ros-jazzy-pcl-ros \
    ros-jazzy-tf-transformations ros-jazzy-rmw-cyclonedds-cpp \
    ros-jazzy-example-interfaces ros-jazzy-ament-cmake-auto ros-jazzy-rviz-2d-overlay-msgs \
    ros-jazzy-rosidl-default-generators ros-jazzy-cv-bridge ros-jazzy-control-msgs ros-jazzy-nav2-msgs \
    ffmpeg alsa-utils \
    && rm -rf /var/lib/apt/lists/*

ENV ROS_DISTRO=jazzy
ENTRYPOINT []
