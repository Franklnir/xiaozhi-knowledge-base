#!/usr/bin/env bash
set -Eeuo pipefail

# Called only after the workflow has checked out the exact commit being deployed.
if [ "$#" -ne 3 ] || [[ ! "$1" =~ ^[0-9a-f]{40}$ ]] || [[ ! "$2" =~ ^[0-9a-f]{40}$ ]] || [[ ! "$3" =~ ^[0-9]+-[0-9]+$ ]]; then
  echo "Usage: deploy_vps.sh NEW_COMMIT PREVIOUS_COMMIT RUN_ID-RUN_ATTEMPT" >&2
  exit 2
fi

new_commit="$1"
previous_commit="$2"
run_key="$3"
cd "$(dirname "$0")/.."
test "$(git rev-parse HEAD)" = "$new_commit"
git cat-file -e "${previous_commit}^{commit}"

python_latest="ghcr.io/franklnir/xiaozhi:latest"
gateway_latest="ghcr.io/franklnir/xiaozhi-gateway:latest"
previous_python_image="$(docker inspect --format '{{.Image}}' xiaozhi)"
previous_gateway_image="$(docker inspect --format '{{.Image}}' xiaozhi-gateway)"
docker image tag "$previous_python_image" ghcr.io/franklnir/xiaozhi:rollback-previous
docker image tag "$previous_gateway_image" ghcr.io/franklnir/xiaozhi-gateway:rollback-previous

rollback_ready=1
backup_file=""
on_exit() {
  status=$?
  trap - EXIT
  if [ "$status" -ne 0 ] && [ "$rollback_ready" -eq 1 ]; then
    echo "Deploy failed; restoring previous code and application images." >&2
    git reset --hard "$previous_commit" || true
    docker image tag "$previous_python_image" "$python_latest" || true
    docker image tag "$previous_gateway_image" "$gateway_latest" || true
    unset XIAOZHI_IMAGE GATEWAY_IMAGE
    docker compose up -d --wait xiaozhi gateway || true
    if [ -n "$backup_file" ]; then
      echo "Database backup, if completed: $backup_file" >&2
    fi
    echo "Database was NOT restored automatically; inspect migrations and live writes before any restore." >&2
  fi
  exit "$status"
}
trap on_exit EXIT

umask 077
backup_dir="${DEPLOY_BACKUP_DIR:-$PWD/.deploy-backups}"
mkdir -p "$backup_dir"
chmod 700 "$backup_dir"

# A failed or invalid dump stops the deploy before any database migration.
docker compose up -d --wait postgres
temporary_backup="$(mktemp "$backup_dir/predeploy_${run_key}_${new_commit}_XXXXXXXX.dump.partial")"
docker compose exec -T postgres sh -ec 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$temporary_backup"
test -s "$temporary_backup"
docker compose exec -T postgres pg_restore --list < "$temporary_backup" > /dev/null
backup_file="${temporary_backup%.partial}"
mv "$temporary_backup" "$backup_file"
sha256sum "$backup_file" > "$backup_file.sha256"
printf 'previous_commit=%s\nnew_commit=%s\nrun=%s\nprevious_python_image=%s\nprevious_gateway_image=%s\n' \
  "$previous_commit" "$new_commit" "$run_key" "$previous_python_image" "$previous_gateway_image" > "$backup_file.meta"
echo "Validated pre-deploy PostgreSQL backup: $backup_file"

export XIAOZHI_IMAGE="ghcr.io/franklnir/xiaozhi:$new_commit"
export GATEWAY_IMAGE="ghcr.io/franklnir/xiaozhi-gateway:$new_commit"
docker compose pull xiaozhi gateway
docker compose run --rm --no-deps xiaozhi alembic upgrade head

# Older deployments may have a standalone container with the same gateway name.
docker rm -f xiaozhi-gateway 2>/dev/null || true
docker compose up -d --wait xiaozhi gateway

healthy=0
for _ in {1..10}; do
  if curl --fail --silent --show-error --max-time 10 http://127.0.0.1:8080/login > /dev/null && \
     curl --fail --silent --show-error --max-time 10 http://127.0.0.1:8085/health > /dev/null; then
    healthy=1
    break
  fi
  sleep 3
done
if [ "$healthy" -ne 1 ]; then
  echo "Application health checks failed." >&2
  exit 1
fi

# Application is healthy; disable rollback before non-fatal post-deploy cleanup.
rollback_ready=0

cleanup_post_deploy() {
  local keep_backups="${DEPLOY_BACKUP_KEEP:-7}"
  local active_images
  active_images="$(docker ps -a --format '{{.Image}}' 2>/dev/null | sort -u || true)"

  for repo in ghcr.io/franklnir/xiaozhi ghcr.io/franklnir/xiaozhi-gateway; do
    while IFS= read -r tag; do
      [ -z "$tag" ] && continue
      if [ "$tag" = "rollback-previous" ] || [ "$tag" = "<none>" ] || [ "$tag" = "$new_commit" ]; then
        continue
      fi
      local full="${repo}:${tag}"
      if printf '%s\n' "$active_images" | grep -Fqx "$full"; then
        continue
      fi
      docker rmi "$full" >/dev/null 2>&1 || true
    done < <(docker images "$repo" --format '{{.Tag}}' 2>/dev/null | sort -u || true)
  done

  docker image prune -f >/dev/null 2>&1 || true
  docker builder prune -f >/dev/null 2>&1 || true

  if [ -d "$backup_dir" ] && [[ "$keep_backups" =~ ^[0-9]+$ ]] && [ "$keep_backups" -ge 1 ]; then
    find "$backup_dir" -maxdepth 1 -type f -name '*.dump.partial' -mmin +60 -delete 2>/dev/null || true
    local idx=0
    while IFS= read -r dump_file; do
      [ -z "$dump_file" ] && continue
      idx=$((idx + 1))
      if [ "$idx" -gt "$keep_backups" ]; then
        rm -f "$dump_file" "$dump_file.sha256" "$dump_file.meta" 2>/dev/null || true
      fi
    done < <(ls -1t "$backup_dir"/*.dump 2>/dev/null || true)
  fi
}

cleanup_post_deploy || true

echo "Deployed $new_commit with validated PostgreSQL backup $backup_file"
