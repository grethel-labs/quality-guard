#!/bin/sh
# Build the tools image, or run the tests that need it.
#   scripts/tools_image.sh build
#   scripts/tools_image.sh test [pytest arguments]
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
engine=${CONTAINER_ENGINE:-podman}
image=${TOOLS_IMAGE:-localhost/quality-guard-tools:dev}

case ${1:-} in
    build)
        if [ "$engine" = podman ]; then
            exec podman --cgroup-manager=cgroupfs build -t "$image" \
                -f "$root/container/tools/Containerfile" "$root"
        fi
        exec "$engine" build -t "$image" -f "$root/container/tools/Containerfile" "$root"
        ;;
    test)
        shift
        # The checkout is read-only; the environment for the tests is built inside.
        limits=
        [ "$engine" = podman ] && limits=--cgroups=disabled
        exec "$engine" run --rm $limits \
            -v "$root:/src:ro" -w /src \
            -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_CACHE_DIR=/tmp/uv-cache \
            -e PYTHONDONTWRITEBYTECODE=1 \
            "$image" sh -c '
                python -m venv /tmp/uv && /tmp/uv/bin/pip install -q uv==0.13.10 &&
                /tmp/uv/bin/uv sync --locked -q &&
                exec /tmp/venv/bin/pytest -p no:cacheprovider -m tools "$@"' sh "$@"
        ;;
    *)
        echo "usage: $0 build|test" >&2
        exit 2
        ;;
esac
