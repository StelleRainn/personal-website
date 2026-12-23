#!/usr/bin/env bash
# Validate tracked configuration only. No Compose services or external networks are started.
set -euo pipefail
cd "$(dirname "$0")/.."

docker compose config -q
docker compose -f docker-compose.yml -f deploy/certbot/docker-compose.bootstrap.yml config -q
for file in deploy/{certbot,maintenance}/*.sh; do
  [[ -f "$file" ]] || continue
  case "$(head -n 1 "$file")" in
    *bash*) bash -n "$file" ;;
    *) sh -n "$file" ;;
  esac
done

image=$(docker compose config --format json | jq -er '.services["portfolio-gateway"].image')
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=stellerainn.com \
  -keyout "$tmp/privkey.pem" -out "$tmp/fullchain.pem" 2>"$tmp/openssl.log" ||
  { cat "$tmp/openssl.log" >&2; exit 1; }

for conf in edge-nginx.bootstrap.conf edge-nginx.conf; do
  echo "Testing $conf"
  docker run --rm --network none \
    -v "$PWD/deploy/$conf:/etc/nginx/conf.d/default.conf:ro" \
    -v "$PWD/deploy/portfolio-routes.conf:/etc/nginx/snippets/portfolio-routes.conf:ro" \
    -v "$tmp:/etc/letsencrypt/live/stellerainn.com:ro" \
    --entrypoint nginx "$image" -t
done
