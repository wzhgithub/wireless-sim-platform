# wsim_gateway — the Remote Job Gateway, the Web Console and the Simulation Engine, in one image.
#
# linux/amd64, the x64 compute server. A deployment names no engine setting: the gateway in this
# image finds the engine it carries (see ENV below) and runs every scenario on the C++ engine with
# ns-3 linked, so a scenario the engine cannot run is refused when it is submitted.
#
#   docker build -f deploy/Dockerfile -t wsim-gateway:local .
#
# Build from the repository's root: the build context is the whole repository, because the image
# carries the engine's sources (to compile them), the Python packages, and the console's pages.
# Building it compiles ns-3, which takes about ten minutes on a four-CPU builder.
#
# Build arguments
#   WSIM_WITH_NS3       ON (default): link the pinned ns-3 baseline. OFF builds the engine without
#                       it, in a few minutes; its physics is then a placeholder and every result it
#                       writes says so — for a try-out of the image, never for a real run.
#   PYTHON_IMAGE        The image the gateway runs on; pinned by digest so that a build is the same
#                       on another day. It must share the engine image's Debian release, or the
#                       libraries copied from the engine's build stage will not match the runtime's.
#   BASE_IMAGE          The Debian image the engine is built in; pinned by digest in the same way.
#   TARGETARCH          amd64; recorded as a label and reported by the engine's manifest. BuildKit
#                       supplies it; with the legacy builder pass it: --build-arg TARGETARCH=amd64

ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ARG BASE_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c

# ---------------------------------------------------------------------------
# engine: the Simulation Engine, built once from the sources and tested as engine/Dockerfile
# builds it
# ---------------------------------------------------------------------------
FROM ${BASE_IMAGE} AS engine

ARG NS3_VERSION=ns-3.43
ARG NS3_SHA256=45c33fddf95195a51a5929341fa3e1ff0f1e6f01e7049a06216ced509256c7f3
ARG NS3_SOURCE_URL=https://gitlab.com/nsnam/ns-3-dev/-/archive/${NS3_VERSION}/ns-3-dev-${NS3_VERSION}.tar.gz
ARG NS3_MODULES=core,network,propagation,antenna,mobility,spectrum
ARG WSIM_WITH_NS3=ON
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive
# python3: the CMake scripts of the ns-3 baseline need a Python 3 interpreter, bindings or not.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl g++ cmake ninja-build python3 \
 && rm -rf /var/lib/apt/lists/*

# The switch is ON or OFF, and nothing else. Any other value would build the engine without
# ns-3 — a placeholder-physics engine that a real deployment must not run — and say nothing, so
# it is refused before the long build begins.
RUN if [ "$WSIM_WITH_NS3" != "ON" ] && [ "$WSIM_WITH_NS3" != "OFF" ]; then \
      echo "WSIM_WITH_NS3 must be ON or OFF, not '$WSIM_WITH_NS3'" >&2; exit 1; \
    fi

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

WORKDIR /opt/wsim
COPY engine/CMakeLists.txt engine/capability_manifest.json ./
COPY engine/src ./src
COPY engine/tests ./tests
RUN cmake -S . -B build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release \
      -DWSIM_WITH_NS3="${WSIM_WITH_NS3}" \
      -DWSIM_WITH_PARQUET=OFF \
      -DNS3_DIR=/opt/ns3/lib/cmake/ns3 \
 && cmake --build build \
 && ctest --test-dir build --output-on-failure

# The manifest of this very build must be the one the platform bundles (engine/Dockerfile makes
# the same check): the gateway compiles every scenario against it.
RUN mkdir -p /opt/wsim/share/wsim_engine \
 && ./build/wsim_engine --export-manifest --cpu-arch "linux/${TARGETARCH}" \
      --out /opt/wsim/share/wsim_engine/capability_manifest.json \
 && diff /opt/wsim/share/wsim_engine/capability_manifest.json capability_manifest.json

RUN mkdir -p /opt/wsim/bin /opt/wsim/lib \
 && cp build/wsim_engine /opt/wsim/bin/wsim_engine \
 && LD_LIBRARY_PATH=/opt/ns3/lib ldd /opt/wsim/bin/wsim_engine | awk '/=> \//{print $3}' | sort -u \
      | xargs -I{} cp -L {} /opt/wsim/lib

# ---------------------------------------------------------------------------
# gateway: the Python packages, the console's pages and the engine, and nothing else
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS gateway

ARG NS3_VERSION=ns-3.43
ARG TARGETARCH
ARG BUILDARCH
ARG WSIM_WITH_NS3=ON

LABEL org.opencontainers.image.title="wsim_gateway" \
      org.opencontainers.image.description="Remote Job Gateway and Web Console of the wireless simulation platform, with its Simulation Engine" \
      org.opencontainers.image.base.name="python:3.12-slim-bookworm" \
      io.wsim.gateway="wsim_gateway" \
      io.wsim.engine="wsim_engine" \
      io.wsim.ns3-baseline="${NS3_VERSION}" \
      io.wsim.buildarch="${BUILDARCH}" \
      io.wsim.targetarch="${TARGETARCH}" \
      io.wsim.with-ns3="${WSIM_WITH_NS3}"

# The engine's shared libraries need libstdc++ and its companions, which the Python image does
# not carry; the rest of the image needs no other package.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libstdc++6 \
 && rm -rf /var/lib/apt/lists/*

# uv, the tool the repository manages its dependencies with: it is taken from the image its
# makers publish, and it is kept only for the one installation below, in the same layer, so
# that the image the gateway runs in does not carry it. (The image's address is written out
# here: the legacy builder takes no build argument in a COPY.)
COPY --from=ghcr.io/astral-sh/uv:python3.12-bookworm-slim /usr/local/bin/uv /usr/local/bin/uv

# The packages are installed exactly as the lock file pins them, so that the image holds the
# versions the repository was tested with and not the ones an index offers on the day of the
# build. The repository itself is installed from its sources. Nothing of the installation is
# left in the image: neither the sources and the lock file that were copied in for it, nor the
# tool that installed them, nor what it left behind.
COPY pyproject.toml uv.lock README.md ./
COPY wsim ./wsim
COPY plugins_examples ./plugins_examples
RUN uv export --format requirements-txt --no-emit-project --all-groups > /tmp/requirements.txt \
 && uv pip install --system --no-cache -r /tmp/requirements.txt \
 && uv pip install --system --no-cache --no-deps . \
 && rm -rf /tmp/requirements.txt /tmp/uv-*.lock \
 && rm -rf wsim plugins_examples pyproject.toml uv.lock README.md \
 && rm -f /usr/local/bin/uv \
 && rm -rf /root/.cache/uv

# The user the gateway runs as: a named account of its own, which owns the store and nothing
# else. A deployment that has the container run as a non-root user then finds the store writable.
RUN groupadd --gid 10001 wsim \
 && useradd --uid 10001 --gid wsim --no-create-home --home-dir /nonexistent wsim

# The console's pages: the gateway serves them from the directory named below.
COPY web/static /srv/console
# The example scenarios and the Scenario Preset bundles the console offers to start from.
COPY scenarios_examples /srv/examples/scenarios
COPY presets_examples /srv/examples/presets

# The engine, its libraries and its manifest, from the stage that built and tested them.
COPY --from=engine /opt/wsim/bin/ /opt/wsim/bin/
COPY --from=engine /opt/wsim/lib/ /opt/wsim/lib/
COPY --from=engine /opt/wsim/share/wsim_engine/ /opt/wsim/share/wsim_engine/

# The gateway finds the engine it carries, and the console's pages, without being told.
ENV LD_LIBRARY_PATH=/opt/wsim/lib \
    WSIM_ENGINE_MANIFEST=/opt/wsim/share/wsim_engine/capability_manifest.json \
    WSIM_ENGINE_BINARY=/opt/wsim/bin/wsim_engine \
    WSIM_CONSOLE_DIR=/srv/console \
    WSIM_STORE_ROOT=/var/lib/wsim \
    PYTHONUNBUFFERED=1

# The store, with the certificate the gateway generates for itself, lives in a volume. The
# directory is the gateway user's own, so that a volume mounted over it starts out writable: a
# new volume takes the ownership of the directory it is mounted over.
RUN mkdir -p /var/lib/wsim && chown wsim:wsim /var/lib/wsim && chmod 0770 /var/lib/wsim
VOLUME ["/var/lib/wsim"]
EXPOSE 8000

WORKDIR /srv
USER wsim
ENTRYPOINT ["wsim"]
CMD ["gateway", "serve", "--host", "0.0.0.0", "--port", "8000"]
