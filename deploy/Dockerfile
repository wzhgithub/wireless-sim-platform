# wsim_gateway — the Remote Job Gateway and the Web Console, in one image.
#
# linux/amd64, the x64 compute server. The gateway runs every scenario on the platform's Python
# reference engine, which is one of the Python packages the image installs: nothing is compiled, and
# the image needs no engine setting.
#
#   docker build -f deploy/Dockerfile -t wsim-gateway:local .
#
# Build from the repository's root: the build context is the whole repository, because the image
# carries the Python packages and the console's pages. A build takes a few minutes, most of it the
# download of the packages.
#
# Build arguments
#   PYTHON_IMAGE        The image the gateway runs on; pinned by digest so that a build is the same
#                       on another day.
#   TARGETARCH          amd64; recorded as a label. BuildKit supplies it; with the legacy builder
#                       pass it: --build-arg TARGETARCH=amd64

ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

FROM ${PYTHON_IMAGE} AS gateway

ARG TARGETARCH
ARG BUILDARCH

LABEL org.opencontainers.image.title="wsim_gateway" \
      org.opencontainers.image.description="Remote Job Gateway and Web Console of the wireless simulation platform" \
      org.opencontainers.image.base.name="python:3.12-slim-bookworm" \
      io.wsim.gateway="wsim_gateway" \
      io.wsim.engine="python-reference" \
      io.wsim.buildarch="${BUILDARCH}" \
      io.wsim.targetarch="${TARGETARCH}"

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
#
# The wheel the repository builds holds the two packages its build names, wsim and
# plugins_examples, and not the examples of the Scenario Presets. The gateway reads the venues the
# Digital Twin ships from those examples when it starts (presets_examples.venues), and starts with
# none of them where they cannot be imported. They are therefore copied in before the installation
# and put beside the installed packages in this same layer, as a package is, so that the image
# carries them and carries no copy of the sources.
COPY pyproject.toml uv.lock README.md ./
COPY wsim ./wsim
COPY plugins_examples ./plugins_examples
COPY presets_examples ./presets_examples
RUN uv export --format requirements-txt --no-emit-project --all-groups > /tmp/requirements.txt \
 && uv pip install --system --no-cache -r /tmp/requirements.txt \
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
