# wsim_engine — the Simulation Engine image of the wireless simulation platform.
#
# Multi-arch: linux/arm64 (NVIDIA DGX Spark) and linux/amd64 (the x64 compute server), from one
# Dockerfile. The core is dependency-free C++20; the stages below add the two optional backends.
#
#   docker buildx build engine/ \
#     --build-arg BUILDARCH="$(docker info --format '{{.Architecture}}')" \
#     --platform linux/amd64 -t wsim-engine:ns-3.43-amd64 --load
#
# Without the buildx component, the legacy builder needs both architectures named:
#   docker build --build-arg TARGETARCH=amd64 --build-arg BUILDARCH=amd64 \
#     -t wsim-engine:ns-3.43-amd64 engine/
#
# Build arguments
#   WSIM_WITH_NS3       ON (default): build the pinned ns-3 baseline and link it — the engine's
#                       event clock, mobility, antenna models and propagation loss come from ns-3.
#                       OFF: the dependency-free scaffold runtime alone, which skips compiling
#                       ns-3 (about ten minutes on a four-CPU builder, toolchain download included).
#   WSIM_WITH_PARQUET   OFF (default): read Materialized IR through the JSON-lines mirror the
#                       adapter writes. ON: link Apache Arrow/Parquet and read the canonical
#                       Parquet files natively (linux/amd64 only; see README.md).
#   BUILDARCH          Architecture of the host building the image, recorded as a label.
#   TARGETARCH         Architecture of the image (arm64 or amd64), recorded as a label and
#                      reported by the engine's manifest. BuildKit supplies it; with the legacy
#                      builder pass it explicitly: --build-arg TARGETARCH=amd64
ARG BASE_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c

# ---------------------------------------------------------------------------
# build: toolchain, the optional backends, the engine and its self-tests
# ---------------------------------------------------------------------------
FROM ${BASE_IMAGE} AS build

ARG NS3_VERSION=ns-3.43
ARG NS3_SHA256=45c33fddf95195a51a5929341fa3e1ff0f1e6f01e7049a06216ced509256c7f3
ARG NS3_SOURCE_URL=https://gitlab.com/nsnam/ns-3-dev/-/archive/${NS3_VERSION}/ns-3-dev-${NS3_VERSION}.tar.gz
# The ns-3 modules the engine uses; spectrum pulls in antenna and propagation.
ARG NS3_MODULES=core,network,propagation,antenna,mobility,spectrum
ARG WSIM_WITH_NS3=ON
ARG WSIM_WITH_PARQUET=OFF
ARG ARROW_VERSION=16.1.0
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive
# python3: the CMake scripts of the ns-3 baseline need a Python 3 interpreter, bindings or not.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl g++ cmake ninja-build python3 \
 && rm -rf /var/lib/apt/lists/*

# Optional: Apache Arrow / Parquet C++ for reading canonical Materialized IR Parquet files.
# Apache Arrow ships its own Debian repository, for linux/amd64 only.
RUN if [ "$WSIM_WITH_PARQUET" = "ON" ]; then \
      [ "$TARGETARCH" = "amd64" ] \
        || { echo "WSIM_WITH_PARQUET=ON is supported for linux/amd64 only" >&2; exit 1; }; \
      apt-get update \
      && apt-get install -y --no-install-recommends gnupg lsb-release wget \
      && wget -q "https://packages.apache.org/artifactory/arrow/debian/apache-arrow-apt-source-latest-bookworm.deb" -O /tmp/apache-arrow-apt-source.deb \
      && dpkg -i /tmp/apache-arrow-apt-source.deb \
      && apt-get update \
      && apt-get install -y --no-install-recommends -V "libarrow-dev=${ARROW_VERSION}-1" "libparquet-dev=${ARROW_VERSION}-1" \
      && rm -rf /var/lib/apt/lists/* /tmp/apache-arrow-apt-source.deb; \
    fi

# Optional: the ns-3 baseline, built once from a checksum-verified release archive and installed
# under /opt/ns3 as a CMake package (ns3::core, ns3::spectrum, ...).
# Native optimizations stay off so one image gives the same floating-point results on every
# machine of its architecture (ADR-0009, Level 1 reproduction).
RUN if [ "$WSIM_WITH_NS3" = "ON" ]; then \
      mkdir -p /opt/src/ns3 \
      && curl -fsSL -o /opt/src/ns3.tar.gz "${NS3_SOURCE_URL}" \
      && echo "${NS3_SHA256}  /opt/src/ns3.tar.gz" | sha256sum -c - \
      && tar -xzf /opt/src/ns3.tar.gz -C /opt/src/ns3 --strip-components=1 \
      && cmake -S /opt/src/ns3 -B /opt/src/ns3/build -G Ninja \
           -DCMAKE_BUILD_TYPE=Release \
           -DCMAKE_INSTALL_PREFIX=/opt/ns3 \
           -DNS3_ENABLED_MODULES="${NS3_MODULES}" \
           -DNS3_TESTS=OFF -DNS3_EXAMPLES=OFF -DNS3_PYTHON_BINDINGS=OFF \
           -DNS3_CCACHE=OFF -DNS3_PRECOMPILE_HEADERS=OFF \
           -DNS3_SQLITE=OFF -DNS3_EIGEN=OFF -DNS3_GSL=OFF -DNS3_GTK3=OFF \
           -DNS3_VISUALIZER=OFF -DNS3_NETANIM=OFF -DNS3_MPI=OFF \
           -DNS3_NATIVE_OPTIMIZATIONS=OFF \
      && cmake --build /opt/src/ns3/build --target install -j"$(nproc)" \
      && rm -rf /opt/src/ns3/build; \
    fi

# The engine itself. Its self-tests run here, so an image is only produced when they pass.
WORKDIR /opt/wsim
COPY CMakeLists.txt capability_manifest.json ./
COPY src ./src
COPY tests ./tests
RUN cmake -S . -B build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release \
      -DWSIM_WITH_NS3="${WSIM_WITH_NS3}" \
      -DWSIM_WITH_PARQUET="${WSIM_WITH_PARQUET}" \
      -DNS3_DIR=/opt/ns3/lib/cmake/ns3 \
 && cmake --build build \
 && ctest --test-dir build --output-on-failure

# The manifest of this very build must be the one the platform bundles: a change to the engine's
# capabilities that is not mirrored in engine/capability_manifest.json stops the image build.
RUN mkdir -p /opt/wsim/share/wsim_engine \
 && ./build/wsim_engine --export-manifest --cpu-arch "linux/${TARGETARCH}" \
      --out /opt/wsim/share/wsim_engine/capability_manifest.json \
 && diff /opt/wsim/share/wsim_engine/capability_manifest.json capability_manifest.json

# The shared libraries the engine loads, flat in one private directory. The runtime image takes
# them from there, and finds them through LD_LIBRARY_PATH; nothing is laid over its own /lib.
RUN mkdir -p /opt/wsim/bin /opt/wsim/lib \
 && cp build/wsim_engine /opt/wsim/bin/wsim_engine \
 && LD_LIBRARY_PATH=/opt/ns3/lib ldd /opt/wsim/bin/wsim_engine | awk '/=> \//{print $3}' | sort -u \
      | xargs -I{} cp -L {} /opt/wsim/lib

# ---------------------------------------------------------------------------
# runtime: the engine, its libraries and its manifest, and nothing else — as a non-root user
# ---------------------------------------------------------------------------
FROM ${BASE_IMAGE} AS runtime

# Defaults repeated: a stage only sees a build argument's default, not the value another stage used.
ARG NS3_VERSION=ns-3.43
ARG TARGETARCH
ARG BUILDARCH
ARG WSIM_WITH_NS3=ON
ARG WSIM_WITH_PARQUET=OFF

LABEL org.opencontainers.image.title="wsim_engine" \
      org.opencontainers.image.description="Simulation Engine (ns-3 ${NS3_VERSION} baseline) of the wireless simulation platform" \
      org.opencontainers.image.base.name="debian:bookworm-slim" \
      io.wsim.engine="wsim_engine" \
      io.wsim.ns3-baseline="${NS3_VERSION}" \
      io.wsim.buildarch="${BUILDARCH}" \
      io.wsim.targetarch="${TARGETARCH}" \
      io.wsim.with-ns3="${WSIM_WITH_NS3}" \
      io.wsim.with-parquet="${WSIM_WITH_PARQUET}"

# No package manager state, no shell profile and no home: the engine needs none of them.
RUN groupadd --system --gid 10001 wsim \
 && useradd --system --uid 10001 --gid wsim --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin wsim \
 && mkdir -p /opt/wsim/share/wsim_engine /work \
 && chown wsim:wsim /work

COPY --from=build /opt/wsim/bin/ /opt/wsim/bin/
COPY --from=build /opt/wsim/lib/ /opt/wsim/lib/
COPY --from=build /opt/wsim/share/wsim_engine/ /opt/wsim/share/wsim_engine/

# The engine is given its plan, Materialized IR and output directory through bind mounts; this
# working directory is the only place it may write inside the container.
# The engine finds its libraries (and, in an ns-3 image, the ns-3 libraries) in its own directory.
ENV LD_LIBRARY_PATH=/opt/wsim/lib \
    WSIM_ENGINE_MANIFEST=/opt/wsim/share/wsim_engine/capability_manifest.json
USER wsim
WORKDIR /work
ENTRYPOINT ["/opt/wsim/bin/wsim_engine"]
