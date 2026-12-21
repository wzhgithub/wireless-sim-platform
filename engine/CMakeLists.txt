cmake_minimum_required(VERSION 3.16)

project(wsim_engine VERSION 0.1.0 LANGUAGES CXX)

# ---------------------------------------------------------------------------
# Options
#
# The core is dependency-free: with both backend options off, a host C++20 compiler is all that
# is needed to build the engine and run its self-tests. The Docker image turns both on.
# ---------------------------------------------------------------------------
option(WSIM_WITH_NS3 "Link the pinned ns-3 baseline: it supplies the event clock, mobility, antenna models and propagation loss" OFF)
option(WSIM_WITH_PARQUET "Read canonical Materialized IR Parquet files natively through Apache Arrow / Parquet C++" OFF)
option(WSIM_BUILD_TESTS "Build the engine's self-tests and register them with CTest" ON)
option(WSIM_WERROR "Treat compiler warnings as errors" ON)
option(WSIM_SANITIZE "Build everything with AddressSanitizer and UndefinedBehaviorSanitizer" OFF)

# Sanitizers must cover the whole program: a partly instrumented build mixes annotated and
# unannotated instances of the standard library's containers and reports false overflows.
if(WSIM_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer)
  add_link_options(-fsanitize=address,undefined)
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type (default: Release)" FORCE)
endif()

# ---------------------------------------------------------------------------
# The dependency-free core
#
# Every translation unit directly under src/ and under src/primitives/ belongs to it. The optional
# backends live in their own subdirectories (src/ns3, src/parquet) and are added below.
# ---------------------------------------------------------------------------
file(GLOB WSIM_CORE_SOURCES CONFIGURE_DEPENDS
  "${CMAKE_CURRENT_SOURCE_DIR}/src/*.cpp"
  "${CMAKE_CURRENT_SOURCE_DIR}/src/primitives/*.cpp")
list(FILTER WSIM_CORE_SOURCES EXCLUDE REGEX ".*/src/main\\.cpp$")

# An OBJECT library, deliberately. The primitives register themselves through static
# initializers and export no symbol anyone references, so inside a static archive the linker
# would drop their object files and the engine would come up with an empty registry. Linking
# the object files straight into each executable keeps every registration.
add_library(wsim_engine_core OBJECT ${WSIM_CORE_SOURCES})
target_include_directories(wsim_engine_core PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/src")
# The core reads these definitions to know which backends the build carries.
target_compile_definitions(wsim_engine_core PUBLIC
  WSIM_HAS_NS3=$<BOOL:${WSIM_WITH_NS3}>
  WSIM_HAS_PARQUET=$<BOOL:${WSIM_WITH_PARQUET}>)

function(wsim_engine_warnings target)
  if(CMAKE_CXX_COMPILER_ID MATCHES "MSVC")
    target_compile_options(${target} PRIVATE /W4 /permissive-)
    if(WSIM_WERROR)
      target_compile_options(${target} PRIVATE /WX)
    endif()
  else()
    target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic)
    if(WSIM_WERROR)
      target_compile_options(${target} PRIVATE -Werror)
    endif()
  endif()
endfunction()

wsim_engine_warnings(wsim_engine_core)

# ---------------------------------------------------------------------------
# Optional backend: the ns-3 baseline
#
# ns-3.43 installs a CMake package (lib/cmake/ns3/ns3Config.cmake) whose targets live in the
# ns3:: namespace. Point CMake at it with -Dns3_DIR=<prefix>/lib/cmake/ns3 or
# -DCMAKE_PREFIX_PATH=<prefix>.
# ---------------------------------------------------------------------------
if(WSIM_WITH_NS3)
  find_package(ns3 3.43 CONFIG REQUIRED)
  target_sources(wsim_engine_core PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/src/ns3/ns3_runtime.cpp")
  target_link_libraries(wsim_engine_core PUBLIC
    ns3::core
    ns3::network
    ns3::propagation
    ns3::antenna
    ns3::mobility
    ns3::spectrum)
endif()

# ---------------------------------------------------------------------------
# Optional backend: native Parquet Materialized IR
# ---------------------------------------------------------------------------
if(WSIM_WITH_PARQUET)
  find_package(Arrow REQUIRED)
  find_package(Parquet REQUIRED)
  target_sources(wsim_engine_core PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/src/parquet/ir_parquet.cpp")
  target_link_libraries(wsim_engine_core PRIVATE Arrow::arrow_shared Parquet::parquet_shared)
endif()

# ---------------------------------------------------------------------------
# The engine binary
# ---------------------------------------------------------------------------
add_executable(wsim_engine src/main.cpp)
wsim_engine_warnings(wsim_engine)
target_link_libraries(wsim_engine PRIVATE wsim_engine_core)
set_target_properties(wsim_engine PROPERTIES OUTPUT_NAME wsim_engine)

# Run from the build tree with the bundled backends' shared libraries.
if(NOT CMAKE_SKIP_BUILD_RPATH)
  set_target_properties(wsim_engine PROPERTIES BUILD_RPATH_USE_ORIGIN TRUE)
endif()
if(UNIX AND NOT APPLE)
  set_target_properties(wsim_engine PROPERTIES INSTALL_RPATH "$ORIGIN/../lib/ns3;/opt/ns3/lib")
endif()

install(TARGETS wsim_engine RUNTIME DESTINATION bin)
install(FILES capability_manifest.json DESTINATION share/wsim_engine)

# ---------------------------------------------------------------------------
# Self-tests
#
# `ctest --test-dir build` runs the engine's dependency-free self-tests.
# ---------------------------------------------------------------------------
if(WSIM_BUILD_TESTS)
  enable_testing()
  file(GLOB WSIM_TEST_SOURCES CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/tests/*_test.cpp")
  add_executable(wsim_engine_tests tests/main.cpp ${WSIM_TEST_SOURCES})
  wsim_engine_warnings(wsim_engine_tests)
  target_include_directories(wsim_engine_tests PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/tests")
  target_link_libraries(wsim_engine_tests PRIVATE wsim_engine_core)
  add_test(NAME wsim_engine.self_tests COMMAND wsim_engine_tests)
endif()
