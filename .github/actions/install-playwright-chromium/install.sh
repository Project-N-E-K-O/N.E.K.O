#!/usr/bin/env bash
# Install Chromium and its system packages for an installed Playwright CLI.
#
# Inputs (environment):
#   PW              shell command that runs the Playwright CLI
#   PW_DEB_DIR      directory holding cached .deb files (restored by the caller)
#   PW_DEBS_CACHED  "true" when PW_DEB_DIR was restored from the cache
#   PW_BROWSER_TIMEOUT / PW_DEPS_TIMEOUT / PW_ATTEMPTS / PW_RETRY_PAUSE /
#   PW_TOTAL_BUDGET optional overrides
#
# Every attempt runs under `timeout`, so a download that trickles instead of
# failing ends after the limit and the next attempt gets its turn. The limits
# are several times the normal duration measured on ubuntu-latest: about 8 s
# for the browser and about 20 s for the system packages.
#
# On top of that the whole script shares one deadline (PW_TOTAL_BUDGET, 6
# minutes): every attempt, repair, pause and cached install is cut to the
# time that is left, so this script ends within the budget plus one kill
# grace period (KILL_GRACE). That covers the script only; the action's cache
# key, restore (up to 2 minutes) and save steps come on top, and the workflow
# step's timeout-minutes covers all of it.
set -uo pipefail

: "${PW:?PW must name the Playwright CLI command}"
: "${PW_DEB_DIR:?PW_DEB_DIR must be set}"
BROWSER_TIMEOUT="${PW_BROWSER_TIMEOUT:-90}"
DEPS_TIMEOUT="${PW_DEPS_TIMEOUT:-150}"
ATTEMPTS="${PW_ATTEMPTS:-3}"
RETRY_PAUSE="${PW_RETRY_PAUSE:-10}"
TOTAL_BUDGET="${PW_TOTAL_BUDGET:-360}"
KILL_GRACE=15
MIN_ATTEMPT=20
DEADLINE=$((SECONDS + TOTAL_BUDGET))

# capped LIMIT: print LIMIT cut to the time left before the deadline, or
# nothing when less than MIN_ATTEMPT seconds are left.
capped() {
  local left=$((DEADLINE - SECONDS))
  [ "$left" -lt "$MIN_ATTEMPT" ] && return 1
  [ "$1" -lt "$left" ] && echo "$1" || echo "$left"
}

# repair_dpkg: a killed dpkg leaves the package database half-configured or
# with unmet dependencies, and the next apt-get refuses to run until it is
# repaired. The repair runs package scripts, so it gets a limit too. If it
# fails or runs out of time we only warn: the next attempt is bounded anyway
# and reports apt's own error if the database is still broken.
repair_dpkg() {
  local limit
  limit="$(capped 60)" || return 0
  if ! sudo timeout --kill-after="$KILL_GRACE" "$limit" \
      bash -c 'dpkg --configure -a; apt-get -y -f install' >/dev/null 2>&1; then
    echo "::warning::repairing the package database did not finish cleanly within ${limit}s"
  fi
}

# run_bounded LABEL LIMIT AS_ROOT COMMAND
# Runs COMMAND (a shell string) up to ATTEMPTS times, each under LIMIT seconds.
# AS_ROOT=1 runs timeout itself as root, so it can also stop the apt/dpkg
# processes that Playwright starts under sudo.
run_bounded() {
  local label="$1" max="$2" as_root="$3" cmd="$4" attempt rc started limit left
  for attempt in $(seq 1 "$ATTEMPTS"); do
    if ! limit="$(capped "$max")"; then
      echo "::error::$label: the ${TOTAL_BUDGET}s install budget is used up"
      return 1
    fi
    started=$SECONDS
    echo "::group::$label (attempt $attempt/$ATTEMPTS, limit ${limit}s)"
    if [ "$as_root" = 1 ]; then
      sudo env "PATH=$PATH" timeout --kill-after="$KILL_GRACE" "$limit" bash -c "$cmd"
    else
      timeout --kill-after="$KILL_GRACE" "$limit" bash -c "$cmd"
    fi
    rc=$?
    echo "::endgroup::"
    if [ "$rc" -eq 0 ]; then
      echo "$label finished in $((SECONDS - started))s on attempt $attempt"
      return 0
    fi
    if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
      echo "::warning::$label exceeded ${limit}s (attempt $attempt/$ATTEMPTS)"
    else
      echo "::warning::$label failed with exit code $rc (attempt $attempt/$ATTEMPTS)"
    fi
    if [ "$attempt" -lt "$ATTEMPTS" ]; then
      [ "$as_root" = 1 ] && repair_dpkg
      # The pause counts against the deadline as well.
      left=$((DEADLINE - SECONDS))
      [ "$left" -gt 0 ] && sleep "$((left < RETRY_PAUSE ? left : RETRY_PAUSE))"
    fi
  done
  echo "::error::$label did not finish after $ATTEMPTS attempts"
  return 1
}

# 1. Browser, from cdn.playwright.dev.
run_bounded "Chromium download" "$BROWSER_TIMEOUT" 0 "$PW install chromium" || exit 1

# 2. System packages. A cache hit installs the exact .deb files an earlier run
#    downloaded for this runner image and this package list, without touching
#    the apt mirror at all (not even apt-get update). apt-get, not dpkg -i:
#    the set holds upgrades that must be unpacked together (libasound2-data
#    Breaks the installed libasound2t64), which dpkg -i does not order and
#    leaves half-installed. apt-get orders them, and refuses before changing
#    anything if the set cannot be installed.
#    The files are first copied into apt's own archive directory (they were
#    saved from there, so their names are the ones apt expects): with
#    --no-download apt only uses .debs that are already in that directory,
#    and without --no-download it fetches the same version from the mirror
#    instead of using a local file.
archives=/var/cache/apt/archives
if [ "${PW_DEBS_CACHED:-}" = "true" ] && compgen -G "$PW_DEB_DIR/*.deb" >/dev/null; then
  echo "Installing $(ls "$PW_DEB_DIR"/*.deb | wc -l) cached system packages"
  limit="$(capped 120)" || { echo "::error::the ${TOTAL_BUDGET}s install budget is used up"; exit 1; }
  staged=() copied=()
  for deb in "$PW_DEB_DIR"/*.deb; do
    target="$archives/$(basename "$deb")"
    staged+=("$target")
    [ -e "$target" ] || { sudo cp "$deb" "$target"; copied+=("$target"); }
  done
  if sudo DEBIAN_FRONTEND=noninteractive timeout --kill-after="$KILL_GRACE" "$limit" \
      apt-get install -y --no-install-recommends --no-download "${staged[@]}" >/dev/null; then
    # The cache holds only what apt downloaded last time; make sure nothing
    # Playwright needs is still missing before skipping apt. `--dry-run`
    # exits 1 when something is missing; only a clean 0 within the time left
    # counts as ready.
    check_rc=1 check_out=""
    if limit="$(capped 60)"; then
      check_out="$(timeout --kill-after="$KILL_GRACE" "$limit" \
        bash -c "$PW install-deps --dry-run chromium" 2>&1)"
      check_rc=$?
    fi
    if [ "$check_rc" -eq 0 ] && ! grep -q "Missing system dependencies" <<<"$check_out"; then
      echo "Cached system packages installed"
      exit 0
    fi
    # The cached packages are installed and good, just not enough. Keep them
    # in PW_DEB_DIR: apt adds what is missing below, and the caller saves the
    # union, so the next run gets a complete set.
    echo "::warning::system packages are not confirmed complete after the cached install (exit $check_rc); falling back to apt for the rest"
    [ -n "$check_out" ] && echo "$check_out"
  else
    # The cached set itself cannot be installed: drop it (and the copies made
    # above, so they are not mistaken for fresh downloads) and let apt build
    # a new set from scratch.
    echo "::warning::installing the cached system packages failed; falling back to apt"
    repair_dpkg
    [ "${#copied[@]}" -gt 0 ] && sudo rm -f "${copied[@]}"
    rm -f "$PW_DEB_DIR"/*.deb
  fi
fi

# Keep what apt downloads, both so the caller can cache it and so a retry after
# a timeout reuses the files the killed attempt had already finished. Only
# files that were not in the archive directory before this step are saved.
echo 'APT::Keep-Downloaded-Packages "true";' | sudo tee /etc/apt/apt.conf.d/99-playwright-keep-debs >/dev/null
before="$(mktemp)"
ls "$archives"/*.deb 2>/dev/null | sort >"$before"

run_bounded "Chromium system packages" "$DEPS_TIMEOUT" 1 "$PW install-deps chromium" || exit 1

mkdir -p "$PW_DEB_DIR"
comm -13 "$before" <(ls "$archives"/*.deb 2>/dev/null | sort) | while read -r deb; do
  cp "$deb" "$PW_DEB_DIR/"
done
saved=$(ls "$PW_DEB_DIR"/*.deb 2>/dev/null | wc -l)
echo "Kept $saved downloaded system packages for the cache"
if [ "$saved" -gt 0 ] && [ -n "${GITHUB_OUTPUT:-}" ]; then
  echo "debs-saved=true" >>"$GITHUB_OUTPUT"
fi
exit 0
