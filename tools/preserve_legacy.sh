#!/usr/bin/env bash
# Run in the original Compose directory while both v1.3 services still exist.
set -euo pipefail
umask 077
dest=compose.v130-pinned.yml
if [[ -e "$dest" || -L "$dest" ]]; then
    echo "Keep the existing $dest or move it before taking another snapshot." >&2
    exit 1
fi
stage=$(mktemp .guard-images.XXXXXXXX)
trap 'rm -f -- "$stage"' EXIT
echo 'services:' >"$stage"
for service in docker-backup-guard socket-proxy; do
    container=$(docker compose ps -aq "$service")
    [[ -n "$container" && "$container" != *$'\n'* ]] || { echo "Expected one $service container" >&2; exit 1; }
    id=$(docker inspect --type container --format '{{.Image}}' "$container")
    if [[ "$service" == docker-backup-guard ]]; then
        version=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.version"}}' "$id")
        if [[ "${version#v}" != 1.3.0 ]]; then
            echo "Cannot confirm 1.3.0 on the running image. Save the current deployment separately and locate the verified original image before migrating." >&2
            exit 1
        fi
        files=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$container")
        if [[ "$files" == *"/data/compose/"* ]]; then
            echo "Portainer Stack detected. Export the original Stack and variables before stopping it." >&2
        fi
    fi
    tag="guard-rollback/$service:${container:0:12}-${id#sha256:}"
    docker image tag "$id" "$tag"
    printf '  %s:\n    image: %s\n    pull_policy: never\n' "$service" "$tag" >>"$stage"
    echo "$service $id"
done
ln "$stage" "$dest"
