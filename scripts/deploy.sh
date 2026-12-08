#!/usr/bin/env bash
#
# Repeatable deployment of ponyeb-char to the production server.
# See scripts/DEPLOY.md for usage.
set -euo pipefail

DEPLOY_HOST="${DEPLOY_HOST:-kunetska@192.168.1.106}"
DEPLOY_SSH="${DEPLOY_SSH:-ssh}"
DEPLOY_PATH="${DEPLOY_PATH:-/home/kunetska/sanya-bot}"
DEPLOY_SERVICE="${DEPLOY_SERVICE:-sanya-bot.service}"
DEPLOY_KEEP_BACKUPS="${DEPLOY_KEEP_BACKUPS:-5}"

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Normalize the remote path so the backup directory is always its parent.
while [[ "$DEPLOY_PATH" == */ && "$DEPLOY_PATH" != "/" ]]; do
	DEPLOY_PATH="${DEPLOY_PATH%/}"
done

if [[ -z "${PYTHON:-}" ]]; then
	if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
		PYTHON="$ROOT_DIR/.venv/bin/python"
	else
		PYTHON=python3
	fi
fi

DRY_RUN=0
SKIP_TESTS=0
INSTALL_DEPS=0
ROLLBACK=0

# Parent directory of DEPLOY_PATH; backups live next to the install dir.
BACKUP_DIR="${DEPLOY_PATH%/*}"
[[ "$BACKUP_DIR" == "$DEPLOY_PATH" ]] && BACKUP_DIR="."
BACKUP_NAME=""

log() {
	printf '==> %s\n' "$*"
}

die() {
	printf 'error: %s\n' "$*" >&2
	exit 1
}

usage() {
	cat <<'USAGE'
Usage: scripts/deploy.sh [OPTIONS]

Deploy the current git HEAD to the production server, run the test suite
first, back up the remote install, restart sanya-bot.service and verify it.

Options:
  --help         Show this help and exit.
  --dry-run      Print every local and remote command without changing
                 anything. Does not contact the server.
  --skip-tests   Skip pytest and ruff checks.
  --install-deps Install server dependencies from requirements.txt before
                 checking them. Off by default.
  --rollback     Restore the newest server-side backup and restart the
                 service. Skips tests and the working-tree checks.

Environment:
  DEPLOY_HOST          SSH destination (default: kunetska@192.168.1.106)
  DEPLOY_SSH           SSH client binary (default: ssh; use Windows ssh.exe
                       from WSL if the Linux client has no keys)
  DEPLOY_PATH          Remote install path (default: /home/kunetska/sanya-bot)
  DEPLOY_SERVICE       systemd --user unit (default: sanya-bot.service)
  DEPLOY_KEEP_BACKUPS  Number of backups to keep on the server (default: 5)
  PYTHON               Local interpreter for tests (default: .venv/bin/python
                       if present, else python3)
  ALLOW_DIRTY=1        Deploy even if the git working tree is dirty
USAGE
}

# Quote a string for safe embedding in a POSIX shell command.
quote() {
	printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

# Run a shell snippet on the server (fed through stdin to bash -s).
run_remote() {
	local script="$1"
	if ((DRY_RUN)); then
		printf '[dry-run] %s %s bash -s <<'\''REMOTE'\''\n' "$DEPLOY_SSH" "$DEPLOY_HOST"
		printf '%s\n' "$script" | sed 's/^/[dry-run]   /'
		printf '[dry-run] REMOTE\n'
		return 0
	fi
	printf '%s\n' 'set -euo pipefail' "$script" |
		"$DEPLOY_SSH" -o BatchMode=yes -- "$DEPLOY_HOST" bash -s
}

# Like run_remote, but capture stdout (used for state checks).
remote_output() {
	local script="$1"
	if ((DRY_RUN)); then
		return 0
	fi
	printf '%s\n' 'set -euo pipefail' "$script" |
		"$DEPLOY_SSH" -o BatchMode=yes -- "$DEPLOY_HOST" bash -s | tr -d '\r'
}

run_local() {
	if ((DRY_RUN)); then
		printf '[dry-run] %s\n' "$*"
		return 0
	fi
	"$@"
}

check_worktree() {
	if [[ -n "$(git -C "$ROOT_DIR" status --porcelain)" ]]; then
		if [[ "${ALLOW_DIRTY:-0}" == "1" ]]; then
			log "Working tree is dirty; continuing because ALLOW_DIRTY=1"
		else
			die "git working tree is dirty (commit or set ALLOW_DIRTY=1)"
		fi
	fi
	if ! git -C "$ROOT_DIR" symbolic-ref --quiet --short HEAD >/dev/null; then
		if [[ "${ALLOW_DIRTY:-0}" == "1" ]]; then
			log "HEAD is detached; continuing because ALLOW_DIRTY=1"
		else
			die "HEAD is not on a branch (detached HEAD); check out a branch first"
		fi
	fi
}

run_checks() {
	local ruff_targets=(sanya tests scripts update_kents_db.py)
	log "Running tests with $PYTHON"
	run_local "$PYTHON" -m pytest -q
	log "Running ruff"
	run_local "$PYTHON" -m ruff check "${ruff_targets[@]}"
}

create_backup() {
	local backup="$BACKUP_DIR/$BACKUP_NAME"
	log "Creating server backup $backup"
	run_remote "test -d $(quote "$DEPLOY_PATH") || { echo $(quote "missing deploy path: $DEPLOY_PATH") >&2; exit 1; }
mkdir -p $(quote "$BACKUP_DIR")
tar -czf $(quote "$backup") -C $(quote "$DEPLOY_PATH") --exclude='./venv' --exclude='./.venv' --exclude='./.env' --exclude='*.db*' --exclude='./data' --exclude='__pycache__' ."
}

prune_backups() {
	log "Pruning old backups (keeping $DEPLOY_KEEP_BACKUPS)"
	run_remote "cd $(quote "$BACKUP_DIR")
mapfile -t backups < <(ls -1t -- sanya-bot-backup-*.tgz 2>/dev/null || true)
if (( \${#backups[@]} > $DEPLOY_KEEP_BACKUPS )); then
	for old in \"\${backups[@]:$DEPLOY_KEEP_BACKUPS}\"; do
		rm -f -- \"\$old\"
		echo \"removed old backup: \$old\"
	done
fi"
}

archive_and_extract() {
	local remote_tar="tar -xf - -C $(quote "$DEPLOY_PATH")"
	log "Streaming git archive to $DEPLOY_HOST:$DEPLOY_PATH"
	if ((DRY_RUN)); then
		printf '[dry-run] git archive --format=tar HEAD | %s %s %s\n' \
			"$DEPLOY_SSH" "$DEPLOY_HOST" "$(quote "$remote_tar")"
		return 0
	fi
	git -C "$ROOT_DIR" archive --format=tar HEAD |
		"$DEPLOY_SSH" -o BatchMode=yes -- "$DEPLOY_HOST" "$remote_tar"
}

write_revision() {
	local revision="$1"
	log "Writing REVISION ($revision) to $DEPLOY_PATH"
	run_remote "printf '%s\\n' $(quote "$revision") > $(quote "$DEPLOY_PATH/REVISION")"
}

remove_legacy_files() {
	log "Removing legacy files on the server"
	run_remote "cd $(quote "$DEPLOY_PATH")
rm -f -- scripts/eval/cases.jsonl pytest.ini"
}

install_dependencies() {
	log "Installing server dependencies from requirements.txt"
	run_remote "cd $(quote "$DEPLOY_PATH")
venv/bin/python -m pip install --disable-pip-version-check --quiet -r requirements.txt"
}

check_dependencies() {
	log "Checking server dependencies in $DEPLOY_PATH/venv"
	run_remote "cd $(quote "$DEPLOY_PATH")
venv/bin/python -c 'import httpx, aiogram, aiohttp_socks'"
}

restart_service() {
	log "Restarting $DEPLOY_SERVICE"
	run_remote "systemctl --user restart $(quote "$DEPLOY_SERVICE")"
}

wait_until_active() {
	local cmd state=""
	cmd="systemctl --user is-active $(quote "$DEPLOY_SERVICE")"
	if ((DRY_RUN)); then
		run_remote "$cmd"
		log "[dry-run] would poll is-active for up to 15s"
		return 0
	fi
	for _ in $(seq 1 15); do
		state="$(remote_output "$cmd || true")"
		if [[ "$state" == "active" ]]; then
			log "Service is active"
			return 0
		fi
		sleep 1
	done
	log "Service did not become active within 15s (last state: ${state:-unknown})"
	return 1
}

check_journal() {
	local cmd journal
	cmd="journalctl --user -u $(quote "$DEPLOY_SERVICE") --since '2 min ago' --no-pager -n 100"
	if ((DRY_RUN)); then
		run_remote "$cmd"
		log "[dry-run] would fail if the journal contains a traceback"
		return 0
	fi
	journal="$(remote_output "$cmd || true")"
	printf '%s\n' "$journal"
	if grep -q 'Traceback (most recent call last)' <<<"$journal"; then
		log "Journal contains a traceback"
		return 1
	fi
	return 0
}

restore_backup() {
	local backup="$1"
	log "Restoring backup $backup"
	run_remote "test -f $(quote "$backup") || { echo $(quote "backup not found: $backup") >&2; exit 1; }
tar -xzf $(quote "$backup") -C $(quote "$DEPLOY_PATH")"
}

newest_backup() {
	remote_output "cd $(quote "$BACKUP_DIR")
ls -1t -- sanya-bot-backup-*.tgz 2>/dev/null | head -n 1 || true"
}

do_rollback() {
	if ((DRY_RUN)); then
		log "[dry-run] would restore the newest backup from $DEPLOY_HOST:$BACKUP_DIR"
		restore_backup "$BACKUP_DIR/<newest sanya-bot-backup-*.tgz>"
		restart_service
		wait_until_active
		check_journal
		return 0
	fi
	local backup
	backup="$(newest_backup)"
	[[ -n "$backup" ]] || die "no backups found in $DEPLOY_HOST:$BACKUP_DIR"
	log "Newest backup: $backup"
	restore_backup "$BACKUP_DIR/$backup"
	restart_service
	wait_until_active || die "rollback restored $backup but the service is not active"
	check_journal || die "rollback restored $backup but the journal shows a traceback"
	log "Rollback complete"
}

dry_run_worktree_notice() {
	if [[ -n "$(git -C "$ROOT_DIR" status --porcelain)" ]]; then
		log "[dry-run] working tree is dirty; a real deploy would refuse without ALLOW_DIRTY=1"
	fi
	if ! git -C "$ROOT_DIR" symbolic-ref --quiet --short HEAD >/dev/null; then
		log "[dry-run] detached HEAD; a real deploy would refuse without ALLOW_DIRTY=1"
	fi
}

fail_and_restore() {
	log "$1; rolling back to $BACKUP_NAME"
	restore_backup "$BACKUP_DIR/$BACKUP_NAME" || true
	restart_service || true
	wait_until_active || true
	die "deploy failed; restored $BACKUP_NAME"
}

deploy() {
	if ((DRY_RUN)); then
		dry_run_worktree_notice
	else
		check_worktree
	fi

	REVISION_SHA="$(git -C "$ROOT_DIR" rev-parse HEAD)"
	log "Deploying revision $REVISION_SHA"

	if ((SKIP_TESTS)); then
		log "Skipping tests (--skip-tests)"
	else
		run_checks
	fi

	BACKUP_NAME="sanya-bot-backup-$(date -u +%Y%m%d-%H%M%S).tgz"
	create_backup
	prune_backups

	if ! archive_and_extract; then
		fail_and_restore "Deploy failed while extracting the archive"
	fi
	if ! write_revision "$REVISION_SHA"; then
		fail_and_restore "Deploy failed while writing REVISION"
	fi
	if ! remove_legacy_files; then
		fail_and_restore "Deploy failed while removing legacy files"
	fi

	if ((INSTALL_DEPS)); then
		if ! install_dependencies; then
			fail_and_restore "Deploy failed while installing server dependencies"
		fi
	else
		log "Skipping dependency installation (pass --install-deps to run pip)"
	fi
	if ! check_dependencies; then
		fail_and_restore "Server venv cannot import httpx, aiogram or aiohttp_socks"
	fi

	if ! restart_service || ! wait_until_active || ! check_journal; then
		fail_and_restore "Deploy health check failed after restart"
	fi
	log "Deploy complete"
}

while (($#)); do
	case "$1" in
	-h | --help)
		usage
		exit 0
		;;
	--dry-run)
		DRY_RUN=1
		;;
	--skip-tests)
		SKIP_TESTS=1
		;;
	--install-deps)
		INSTALL_DEPS=1
		;;
	--rollback)
		ROLLBACK=1
		;;
	*)
		printf 'error: unknown option: %s\n\n' "$1" >&2
		usage >&2
		exit 2
		;;
	esac
	shift
done

[[ "$DEPLOY_KEEP_BACKUPS" =~ ^[0-9]+$ ]] ||
	die "DEPLOY_KEEP_BACKUPS must be a non-negative integer"
((DEPLOY_KEEP_BACKUPS > 0)) || die "DEPLOY_KEEP_BACKUPS must be at least 1"
[[ -n "$DEPLOY_PATH" && "$DEPLOY_PATH" != "/" ]] ||
	die "DEPLOY_PATH must be a non-root path"

cd "$ROOT_DIR"

if ((ROLLBACK)); then
	do_rollback
else
	deploy
fi
