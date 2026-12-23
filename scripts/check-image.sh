#!/usr/bin/env bash
# Build once and exercise the same image, without logging into a registry.
set -euo pipefail
cd "$(dirname "$0")/.."

revision=$(git rev-parse HEAD)
image="personal-website:ci-$revision"
docker build --platform linux/amd64 --label "org.opencontainers.image.revision=$revision" -t "$image" .
container=$(docker run --platform linux/amd64 -d -p 127.0.0.1::80 "$image")
trap 'docker rm -f "$container" >/dev/null' EXIT
url="http://$(docker port "$container" 80/tcp)"
curl --fail --silent --show-error --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 "$url/" >/dev/null
docker exec "$container" nginx -t
pnpm smoke "$url"
