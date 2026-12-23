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
# Docker may accept the connection before Nginx can return an HTTP response.
if ! curl --fail --silent --retry 10 --retry-all-errors --retry-delay 1 --max-time 5 "$url/" >/dev/null; then
  echo "Website container did not become ready" >&2
  docker logs --tail 50 "$container" >&2
  exit 1
fi
docker exec "$container" nginx -t
pnpm smoke "$url"
