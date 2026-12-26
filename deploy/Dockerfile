# wsim_gateway — the Remote Job Gateway and the Web Console, in one image, in two variants.
#
# linux/amd64, the x64 compute server. The gateway runs every scenario on the platform's Python
# reference engine, which is one of the Python packages the image installs: nothing is compiled
# in either variant, and neither needs an engine setting.
#
# One Dockerfile builds the two variants of the image (ADR-0016). The build argument WSIM_VARIANT
# selects one, and the image records it in its label io.wsim.variant:
#
#   cpu   The variant without the GPU stack, and the one built when the argument is not given.
#         Only what the platform needs: the packages the lock file pins, without the group of
#         the development tools. Sionna RT is not in it, and the traces of a scenario are made
#         there by the built-in ray caster.
#
#     docker build -f deploy/Dockerfile -t wsim-gateway:local .
#
#   gpu   The variant with the GPU stack: the same packages, the sionna extra of the lock file
#         (Sionna RT, Mitsuba, Dr.Jit, PyTorch and their CUDA libraries) and two libraries of
#         Debian that Dr.Jit needs: the LLVM library it traces on a CPU with, and libatomic1.
#         It is about 3.3 GB more to download than the other variant.
#
#     docker build -f deploy/Dockerfile --build-arg WSIM_VARIANT=gpu -t wsim-gateway:gpu .
#
# The installer chooses the variant by whether the server has an NVIDIA GPU: the gpu variant
# asks for one, and a server without one is installed with the cpu variant by the same command.
#
# Build from the repository's root: the build context is the whole repository, because the image
# carries the Python packages and the console's pages. A build takes a few minutes, most of it the
# download of the packages. Every build reaches ghcr.io for the tool below and the Python package
# index; the gpu variant reaches the package server of Debian as well.
#
# Build arguments
#   WSIM_VARIANT        cpu or gpu; cpu when the argument is not given. Any other value stops
#                       the build.
#   PYTHON_IMAGE        The image the gateway runs on; pinned by digest so that a build is the same
#                       on another day.
#   TARGETARCH          amd64; recorded as a label. BuildKit supplies it; with the legacy builder
#                       pass it: --build-arg TARGETARCH=amd64

ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

FROM ${PYTHON_IMAGE} AS gateway

ARG TARGETARCH
ARG BUILDARCH
ARG WSIM_VARIANT=cpu

LABEL org.opencontainers.image.title="wsim_gateway" \
      org.opencontainers.image.description="Remote Job Gateway and Web Console of the wireless simulation platform" \
      org.opencontainers.image.base.name="python:3.12-slim-bookworm" \
      io.wsim.gateway="wsim_gateway" \
      io.wsim.engine="python-reference" \
      io.wsim.variant="${WSIM_VARIANT}" \
      io.wsim.buildarch="${BUILDARCH}" \
      io.wsim.targetarch="${TARGETARCH}"

# uv, the tool the repository manages its dependencies with: it is taken from the image its
# makers publish, and it is kept only for the one installation below, in the same layer, so
# that the image the gateway runs in does not carry it. (The image's address is written out
# here: the legacy builder takes no build argument in a COPY.)
COPY --from=ghcr.io/astral-sh/uv:python3.12-bookworm-slim /usr/local/bin/uv /usr/local/bin/uv

# The packages are installed exactly as the lock file pins them, so that the image holds the
# versions the repository was tested with and not the ones an index offers on the day of the
# build: the export reads the lock file as it is (--frozen) and names each package with its
# hash, which the installation checks. The repository itself is installed from its sources.
# Nothing of the installation is left in the image: neither the sources and the lock file that
# were copied in for it, nor the tool that installed them, nor what it left behind.
#
# The wheel the repository builds holds the two packages its build names, wsim and
# plugins_examples, and not the examples of the Scenario Presets. The gateway reads the venues the
# Digital Twin ships from those examples when it starts (presets_examples.venues), and starts with
# none of them where they cannot be imported. They are therefore copied in before the installation
# and put beside the installed packages in this same layer, as a package is, so that the image
# carries them and carries no copy of the sources.
#
# What the variant adds is chosen first, so that the rest is one installation for both. The gpu
# variant adds two things. Two libraries of Debian bookworm that Dr.Jit needs and the image of
# Python does not hold: the LLVM library, version 15, which Dr.Jit loads to trace on a CPU where
# no GPU does it (Sionna RT works through Dr.Jit); and libatomic1, which Dr.Jit's thread library
# is linked to, and without which Dr.Jit does not import at all. And the sionna extra, which
# brings Sionna RT, Mitsuba, Dr.Jit, PyTorch and their CUDA libraries. The cpu variant adds
# nothing.
#
# The gpu variant downloads single wheels of several hundred megabytes. On a slow network a
# stall of 30 seconds, the time uv waits by default, stops the build; it waits longer here.
COPY pyproject.toml uv.lock README.md ./
COPY wsim ./wsim
COPY plugins_examples ./plugins_examples
COPY presets_examples ./presets_examples
RUN variant="${WSIM_VARIANT}" \
 && case "${variant}" in \
      cpu) system_packages="" extra="" ;; \
      gpu) system_packages="libllvm15 libatomic1" extra="--extra sionna" ;; \
      *) echo "WSIM_VARIANT must be cpu or gpu, not '${variant}'." >&2; exit 1 ;; \
    esac \
 && if [ -n "${system_packages}" ]; then \
      apt-get update \
      && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ${system_packages} \
      && rm -rf /var/lib/apt/lists/*; \
    fi \
 && uv export --frozen --format requirements-txt --no-emit-project --no-dev ${extra} > /tmp/requirements.txt \
 && UV_HTTP_TIMEOUT=300 uv pip install --system --no-cache -r /tmp/requirements.txt \
 && uv pip install --system --no-cache --no-deps . \
 && python -c "import pathlib, shutil, sysconfig; shutil.copytree('presets_examples', pathlib.Path(sysconfig.get_paths()['purelib']) / 'presets_examples')" \
 && rm -rf /tmp/requirements.txt /tmp/uv-*.lock \
 && rm -rf wsim plugins_examples presets_examples pyproject.toml uv.lock README.md \
 && rm -f /usr/local/bin/uv \
 && rm -rf /root/.cache/uv

# The user the gateway runs as: a named account of its own, which owns the store and nothing
# else. A deployment that has the container run as a non-root user then finds the store writable.
RUN groupadd --gid 10001 wsim \
 && useradd --uid 10001 --gid wsim --no-create-home --home-dir /nonexistent wsim

# The console's pages: the gateway serves them from the directory named below.
COPY web/static /srv/console
# The example scenarios and the Scenario Preset bundles, for a user of the host who wants them.
COPY scenarios_examples /srv/examples/scenarios
COPY presets_examples /srv/examples/presets

# The gateway finds the console's pages, and keeps its store, without being told.
ENV WSIM_CONSOLE_DIR=/srv/console \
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
