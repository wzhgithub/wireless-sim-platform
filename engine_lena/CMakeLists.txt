# wsim-lena-runner: the engine of ns-3 with the 5G-LENA module, built inside the tree of ns-3.
#
# The runner links the libraries of ns-3 and 5G-LENA, so the build system of ns-3 builds it, with
# the compiler and the C++ standard that ns-3 itself is built with. deploy/Dockerfile.ns3-lena
# puts this directory at scratch/wsim-lena-runner/ of the ns-3 source tree and runs:
#
#     ./ns3 configure --disable-examples --disable-tests \
#         --enable-modules="core;network;internet;applications;point-to-point;mobility;antenna;spectrum;buildings;propagation;config-store;flow-monitor;nr" \
#         -- -DWSIM_NS3_VERSION=ns-3.49 -DWSIM_LENA_VERSION=v5.4 -DWSIM_CPU_ARCH=linux/amd64
#     ./ns3 build scratch_wsim-lena-runner_wsim-lena-runner
#
# (The definitions follow a "--", because that is where the script of ns-3 takes them.)
#
# src/protocol.hpp, sha256.hpp, parquet_writer.hpp, canonical_traces.hpp, manifest.hpp,
# run_parameters.hpp and sinr.hpp include nothing of ns-3 and are written in C++17. nr_bridge.hpp,
# runner.hpp and the two source files
# include ns-3, and are compiled in the C++ standard that release of ns-3 requires.

set(wsim_lena_src ${CMAKE_CURRENT_SOURCE_DIR}/src)

# What the engine says about itself in its greeting and in its Engine Capability Manifest: the
# releases it was built from, and the architecture of the image. The build passes them
# (-DWSIM_NS3_VERSION=..., -DWSIM_LENA_VERSION=..., -DWSIM_CPU_ARCH=...). Without them the engine
# reports that it does not know, and the platform can see that it does not.
set(WSIM_NS3_VERSION
    "unknown"
    CACHE STRING "The release of ns-3 the engine is built from, as ns-3.49")
set(WSIM_LENA_VERSION
    "unknown"
    CACHE STRING "The release of 5G-LENA the engine is built from, as v5.4")
set(WSIM_CPU_ARCH
    "unknown"
    CACHE STRING "The architecture the engine is built for, as linux/amd64 or linux/arm64")

build_exec(
  # Two source files of its own: the precompiled header of ns-3's standard library
  # would cost more to build than it saves on them.
  IGNORE_PCH
  EXECNAME
  wsim-lena-runner
  SOURCE_FILES
  ${wsim_lena_src}/wsim_lena_runner.cpp
  ${wsim_lena_src}/nr_bridge.cpp
  HEADER_FILES
  ${wsim_lena_src}/protocol.hpp
  ${wsim_lena_src}/sha256.hpp
  ${wsim_lena_src}/parquet_writer.hpp
  ${wsim_lena_src}/canonical_traces.hpp
  ${wsim_lena_src}/manifest.hpp
  ${wsim_lena_src}/run_parameters.hpp
  ${wsim_lena_src}/sinr.hpp
  ${wsim_lena_src}/nr_bridge.hpp
  ${wsim_lena_src}/runner.hpp
  LIBRARIES_TO_LINK
  ${libnr}
  ${libcore}
  ${libnetwork}
  ${libinternet}
  ${libapplications}
  ${libpoint-to-point}
  ${libmobility}
  ${libantenna}
  DEFINITIONS
  WSIM_NS3_VERSION="${WSIM_NS3_VERSION}"
  WSIM_LENA_VERSION="${WSIM_LENA_VERSION}"
  WSIM_CPU_ARCH="${WSIM_CPU_ARCH}"
  EXECUTABLE_DIRECTORY_PATH
  ${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/wsim-lena-runner
)
