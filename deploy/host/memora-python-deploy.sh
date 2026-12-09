#!/usr/bin/env bash
# memora-python-deploy: root-owned helper that the GitHub self-hosted runner calls through sudo
# (deploy job of .github/workflows/personalization-worker.yml and lightrag.yml).
# Installed by deploy/host/install-python-deploy-helper.sh as /opt/memora/bin/memora-python-deploy.
#
# It only pulls ghcr.io/mainhankiet/memora-{personalization-worker,lightrag}:<tag> and recreates
# that one container of the Compose project memora-python-services. It never builds source, never
# reads the workflow's files and never touches volumes. Never enable `set -x` (.env holds secrets).
set -euo pipefail
umask 077

MEMORA_ROOT=/opt/memora
STACK_DIR="${MEMORA_ROOT}/python-services"
COMPOSE_FILE="${STACK_DIR}/compose.yaml"
SECRETS_ENV="${MEMORA_ROOT}/secrets/python-services.env"
RELEASE_ENV="${STACK_DIR}/release.env"
STATE_DIR="${MEMORA_ROOT}/state"
LOCK_FILE="${STATE_DIR}/python-services-deploy.lock"
RELEASE_LOG="${MEMORA_ROOT}/releases/python-services.log"
GHCR_ENV="${MEMORA_ROOT}/secrets/ghcr.env"
PROJECT=memora-python-services
STACK_LABEL=python-services
NETWORK=memora-network
REGISTRY=ghcr.io/mainhankiet
SERVICES=(personalization-worker lightrag)
TAG_VARS=(PERSONALIZATION_WORKER_TAG LIGHTRAG_TAG)

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
err() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { err "FAIL: $*"; exit 1; }

usage() {
  cat <<'EOF'
Usage: memora-python-deploy <command> [options]

  deploy --service <personalization-worker|lightrag> --tag <40-hex git sha | X.Y.Z>
      Pull the image, recreate only that container, wait until it is healthy.
      On failure the previous tag is put back.
  status
      Running image, health and recorded tag of each service.

Rollback = deploy again with an older tag.
EOF
}

require_root() {
  [[ "${EUID}" -eq 0 ]] || die "run as root (sudo -n /opt/memora/bin/memora-python-deploy ...)"
}

# Sets CONTAINER, IMAGE, TAG_VAR for one service.
service_info() {
  case "$1" in
    personalization-worker)
      CONTAINER=memora-personalization-worker
      IMAGE="${REGISTRY}/memora-personalization-worker"
      TAG_VAR=PERSONALIZATION_WORKER_TAG
      ;;
    lightrag)
      CONTAINER=memora-lightrag
      IMAGE="${REGISTRY}/memora-lightrag"
      TAG_VAR=LIGHTRAG_TAG
      ;;
    *) die "unknown service '$1' (personalization-worker | lightrag)" ;;
  esac
}

valid_tag() {
  [[ "$1" =~ ^[0-9a-f]{40}$ || "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
}

container_exists() { docker inspect "$1" >/dev/null 2>&1; }

label_of() {
  docker inspect -f "{{index .Config.Labels \"$2\"}}" "$1" 2>/dev/null || true
}

# Tag of the image the container runs now ("" when there is no container).
running_tag() {
  local image
  image="$(docker inspect -f '{{.Config.Image}}' "$1" 2>/dev/null || true)"
  [[ -n "$image" && "$image" == *:* ]] || return 0
  printf '%s\n' "${image##*:}"
}

# Reads one tag from release.env without sourcing it.
recorded_tag() {
  [[ -f "$RELEASE_ENV" ]] || return 0
  local line
  line="$(grep -E "^$1=" "$RELEASE_ENV" | tail -n 1 || true)"
  printf '%s\n' "${line#*=}"
}

write_recorded_tag() {
  local var="$1" tag="$2" tmp
  valid_tag "$tag" || die "refusing to record invalid tag for ${var}"
  tmp="$(mktemp "${STACK_DIR}/.release.env.XXXXXX")"
  if [[ -f "$RELEASE_ENV" ]]; then
    grep -vE "^${var}=" "$RELEASE_ENV" >"$tmp" || true
  fi
  printf '%s=%s\n' "$var" "$tag" >>"$tmp"
  chmod 0600 "$tmp"
  mv -f "$tmp" "$RELEASE_ENV"
}

# Tags in the process environment override .env during Compose interpolation.
export_tags() {
  local var tag
  for var in "${TAG_VARS[@]}"; do
    tag="$(recorded_tag "$var")"
    if [[ -n "$tag" ]]; then
      valid_tag "$tag" || die "release.env holds an invalid ${var}"
      export "${var}=${tag}"
    fi
  done
}

compose() {
  docker compose -p "$PROJECT" -f "$COMPOSE_FILE" --env-file "$SECRETS_ENV" "$@"
}

preflight() {
  command -v docker >/dev/null || die "docker not found"
  docker compose version >/dev/null 2>&1 || die "docker compose v2 not found"
  [[ -f "$COMPOSE_FILE" ]] || die "missing ${COMPOSE_FILE} (run install-python-deploy-helper.sh)"
  [[ -f "$SECRETS_ENV" ]] || die "missing ${SECRETS_ENV} (copy the Arcane project .env there, root:root 0600)"
  docker network inspect "$NETWORK" >/dev/null 2>&1 || die "network ${NETWORK} missing (memora-infra down?)"
  install -d -m 0755 "$STATE_DIR" "$(dirname "$RELEASE_LOG")"
}

# A container with this name must belong to this Compose project, or Compose would fail or
# replace something it does not own.
assert_adoptable() {
  container_exists "$CONTAINER" || return 0
  local project managed stack
  project="$(label_of "$CONTAINER" com.docker.compose.project)"
  managed="$(label_of "$CONTAINER" com.memora.managed)"
  stack="$(label_of "$CONTAINER" com.memora.stack)"
  if [[ "$project" != "$PROJECT" || "$managed" != "true" || "$stack" != "$STACK_LABEL" ]]; then
    die "container ${CONTAINER} is not part of ${PROJECT} (project=${project:-none}); refusing to replace it"
  fi
}

# First run after Arcane: record what is running now so a later deploy of the other service keeps it.
seed_release_env() {
  local i svc var tag
  for i in "${!SERVICES[@]}"; do
    svc="${SERVICES[$i]}"
    var="${TAG_VARS[$i]}"
    [[ -z "$(recorded_tag "$var")" ]] || continue
    service_info "$svc"
    tag="$(running_tag "$CONTAINER")"
    if [[ -n "$tag" ]] && valid_tag "$tag"; then
      write_recorded_tag "$var" "$tag"
      log "recorded running ${var}=${tag}"
    fi
  done
}

ghcr_login() {
  if [[ ! -f "$GHCR_ENV" ]]; then
    log "no ${GHCR_ENV}; using the existing docker login of root"
    return 0
  fi
  local user token
  user="$(grep -E '^GHCR_USERNAME=' "$GHCR_ENV" | tail -n 1 | cut -d= -f2- | tr -d '\r\n"' || true)"
  token="$(grep -E '^GHCR_TOKEN=' "$GHCR_ENV" | tail -n 1 | cut -d= -f2- | tr -d '\r\n"' || true)"
  [[ -n "$user" && -n "$token" ]] || die "GHCR_USERNAME / GHCR_TOKEN missing in ${GHCR_ENV}"
  printf '%s' "$token" | docker login ghcr.io -u "$user" --password-stdin >/dev/null \
    || die "docker login ghcr.io failed for ${user}"
}

wait_healthy() {
  local i status
  for i in $(seq 1 36); do
    status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$CONTAINER" 2>/dev/null || true)"
    if [[ "$status" == "healthy" ]]; then
      log "${CONTAINER} healthy"
      return 0
    fi
    sleep 5
  done
  err "${CONTAINER} not healthy after 180 s (last status: ${status:-none})"
  docker logs --tail 60 "$CONTAINER" >&2 2>&1 || true
  return 1
}

# The worker answers 200 even when a tool or Garage is missing; check its flags too.
deep_check() {
  [[ "$CONTAINER" == memora-personalization-worker ]] || return 0
  docker exec "$CONTAINER" python -c "
import json, sys, urllib.request
d = json.load(urllib.request.urlopen('http://127.0.0.1:8010/health', timeout=5))['data']
bad = [k for k in ('potrace', 'ffmpeg', 'storage') if not d.get(k)]
print('health', d)
sys.exit(1 if bad else 0)
" || { err "worker /health reports a missing dependency"; return 1; }
}

# One attempt: recreate the container with $1 and verify it. Returns non-zero instead of exiting.
attempt() {
  local tag="$1" svc="$2" image
  write_recorded_tag "$TAG_VAR" "$tag"
  export_tags
  compose up -d --no-deps "$svc" || return 1
  image="$(docker inspect -f '{{.Config.Image}}' "$CONTAINER" 2>/dev/null || true)"
  [[ "$image" == "${IMAGE}:${tag}" ]] || { err "container runs ${image:-nothing}, expected ${IMAGE}:${tag}"; return 1; }
  wait_healthy || return 1
  deep_check || return 1
}

record() {
  local svc="$1" tag="$2" result="$3" digest
  digest="$(docker image inspect --format '{{index .RepoDigests 0}}' "${IMAGE}:${tag}" 2>/dev/null || true)"
  printf '%s %s %s %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$svc" "$tag" "${digest##*@}" "$result" >>"$RELEASE_LOG"
}

cmd_deploy() {
  local svc="" tag=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --service) svc="${2:-}"; shift 2 ;;
      --tag) tag="${2:-}"; shift 2 ;;
      *) usage; die "unknown option $1" ;;
    esac
  done
  [[ -n "$svc" && -n "$tag" ]] || { usage; die "--service and --tag are required"; }
  service_info "$svc"
  valid_tag "$tag" || die "tag must be a 40-char lowercase git sha or X.Y.Z"

  preflight
  exec 9>"$LOCK_FILE"
  flock -w 900 9 || die "another python-services deploy is still running"

  assert_adoptable
  seed_release_env
  service_info "$svc"
  local previous
  previous="$(recorded_tag "$TAG_VAR")"
  [[ -n "$previous" ]] || previous="$(running_tag "$CONTAINER")"

  ghcr_login
  log "pull ${IMAGE}:${tag}"
  docker pull "${IMAGE}:${tag}" >/dev/null || die "docker pull ${IMAGE}:${tag} failed (not published yet?)"

  log "deploy ${svc} ${previous:-none} -> ${tag}"
  if attempt "$tag" "$svc"; then
    record "$svc" "$tag" DEPLOYED
    log "OK ${svc} runs ${tag}"
    return 0
  fi
  record "$svc" "$tag" FAILED
  if [[ -n "$previous" && "$previous" != "$tag" ]] && valid_tag "$previous"; then
    err "deploy of ${tag} failed; restoring ${previous}"
    if attempt "$previous" "$svc"; then
      record "$svc" "$previous" ROLLED_BACK
      die "${svc} ${tag} failed; rolled back to ${previous}"
    fi
    die "${svc} ${tag} failed and rollback to ${previous} failed too"
  fi
  die "${svc} ${tag} failed (no previous tag to restore)"
}

cmd_status() {
  local i svc
  for i in "${!SERVICES[@]}"; do
    svc="${SERVICES[$i]}"
    service_info "$svc"
    printf '%-24s recorded=%-40s running=%s health=%s\n' "$svc" \
      "$(recorded_tag "$TAG_VAR")" \
      "$(docker inspect -f '{{.Config.Image}}' "$CONTAINER" 2>/dev/null || echo none)" \
      "$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$CONTAINER" 2>/dev/null || echo none)"
  done
  if [[ -f "$RELEASE_LOG" ]]; then
    echo "--- last releases"
    tail -n 10 "$RELEASE_LOG"
  fi
}

main() {
  require_root
  local cmd="${1:-}"
  shift || true
  case "$cmd" in
    deploy) cmd_deploy "$@" ;;
    status) cmd_status ;;
    -h|--help|help|"") usage ;;
    *) usage; die "unknown command ${cmd}" ;;
  esac
}

main "$@"
