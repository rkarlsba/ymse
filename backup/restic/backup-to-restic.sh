#!/usr/bin/env bash
# vim:ts=4:sw=4:sts=4:et:ai:fdm=marker

# Please see the README.md for documentation.

set -Eeuo pipefail

# Configuration {{{

RESTIC_CONFIG="/etc/default/restic"
RESTIC_OVERRIDE="/usr/local/etc/restic-override"

# Defaults; configuration files can override these.
RESTIC_LOG_DIR="/var/log/restic"
RESTIC_SNAPSHOT_JSON="${RESTIC_LOG_DIR}/snapshots.json"
RESTIC_EXCLUDE_FILE=""
RESTIC_BACKUP_DIRS=("/")
RESTIC_VERBOSE=0
RESTIC_ONE_FILESYSTEM=0
RESTIC_PRE_EXEC_JOB=""
RESTIC_POST_EXEC_JOB=""
RESTIC_PASSWORD_FILE=""
RESTIC_REPOSITORY=""
OS="$(uname -s)"
LOCKDIR="/var/lock"
PROGNAME="restic-backup"
LOCKFILE="${LOCKDIR}/${PROGNAME}.lock"

if [[ -f "$RESTIC_CONFIG" ]]; then
    # shellcheck source=/dev/null
    source "$RESTIC_CONFIG"
fi

if [[ -f "$RESTIC_OVERRIDE" ]]; then
    # shellcheck source=/dev/null
    source "$RESTIC_OVERRIDE"
fi

# }}}
# Functions {{{

usage() {
    cat <<EOF
Bruk: $0 [--verbose] [--one-filesystem] [--no-pre-exec] [--no-post-exec]

  -v, --verbose         Vis mer output
  -O, --one-filesystem  Ikke gå over filsystemgrenser
      --no-pre-exec     Ikke kjør pre-jobben
      --no-post-exec    Ikke kjør post-jobben
  -h, --help            Vis denne hjelpen
EOF
}

verbose() {
    if (( VERBOSE )); then
        printf '%s\n' "$*"
    fi
}

cleanup() {
    local status=$?
    local snapshot_tmp=""

    # Ikke la EXIT-trappen kjøre rekursivt.
    trap - EXIT HUP INT TERM
    set +e

    # Skriv snapshot-listen atomisk. Ved feil beholdes eventuell gammel fil.
    if [[ -n "${RESTIC_SNAPSHOT_JSON:-}" ]] &&
       command -v restic >/dev/null 2>&1; then
        snapshot_tmp="$(mktemp "${RESTIC_SNAPSHOT_JSON}.XXXXXX" 2>/dev/null)"

        if [[ -n "$snapshot_tmp" ]]; then
            if restic snapshots --json >"$snapshot_tmp"; then
                mv -f "$snapshot_tmp" "$RESTIC_SNAPSHOT_JSON"
            else
                rm -f "$snapshot_tmp"
            fi
        fi
    fi

    if (( VERBOSE )); then
        printf '%s\n' '-------------------------------------------------------------------------------'
        printf 'Backup av %s avsluttet\n' "$(hostname)"
        if (( status != 0 )); then
            printf 'Returkode %s\n' "$status"
        fi
        date '+%d. %B %Y klokka %H:%M:%S'
        printf '%s\n' '-------------------------------------------------------------------------------'
    fi

    return "$status"
}

# }}}
# Parse command-line options {{{

while (($#)); do
    case "$1" in
        -h|--help)
            usage
            exit 0
            ;;
        -v|--verbose)
            RESTIC_VERBOSE=1
            ;;
        -O|--one-filesystem|--one-file-system)
            RESTIC_ONE_FILESYSTEM=1
            ;;
        --no-pre-exec)
            RESTIC_PRE_EXEC_JOB=""
            ;;
        --no-post-exec)
            RESTIC_POST_EXEC_JOB=""
            ;;
        *)
            printf 'Ukjent argument: %s\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

# }}}
# Validate configuration {{{

if [[ ! "$RESTIC_VERBOSE" =~ ^[0-9]+$ ]]; then
    printf 'RESTIC_VERBOSE må være et tall, fikk: %s\n' "$RESTIC_VERBOSE" >&2
    exit 2
fi

if [[ ! "$RESTIC_ONE_FILESYSTEM" =~ ^[0-9]+$ ]]; then
    printf 'RESTIC_ONE_FILESYSTEM må være et tall, fikk: %s\n' \
        "$RESTIC_ONE_FILESYSTEM" >&2
    exit 2
fi

VERBOSE=0
if (( RESTIC_VERBOSE > 0 )); then
    VERBOSE=1
fi

if [[ -z "$RESTIC_REPOSITORY" ]]; then
    printf 'RESTIC_REPOSITORY er ikke satt\n' >&2
    exit 2
fi

if [[ -z "$RESTIC_PASSWORD_FILE" || ! -f "$RESTIC_PASSWORD_FILE" ]]; then
    printf 'Passordfilen RESTIC_PASSWORD_FILE mangler eller finnes ikke\n' >&2
    exit 2
fi

if ! command -v restic >/dev/null 2>&1; then
    printf 'Fant ikke restic i PATH\n' >&2
    exit 127
fi

# RESTIC_BACKUP_DIRS kan være en Bash-array, for eksempel:
#   RESTIC_BACKUP_DIRS=( "/" "/sti med mellomrom" )
#
# En eldre konfigurasjon med en streng, f.eks. RESTIC_BACKUP_DIRS="/",
# støttes også. Strengformatet kan ikke representere stier med mellomrom.
BACKUP_DIRS=()
backup_dirs_decl="$(declare -p RESTIC_BACKUP_DIRS 2>/dev/null || true)"

if [[ "$backup_dirs_decl" == "declare -a"* ]]; then
    BACKUP_DIRS=("${RESTIC_BACKUP_DIRS[@]}")
else
    read -r -a BACKUP_DIRS <<< "${RESTIC_BACKUP_DIRS:-/}"
fi

if ((${#BACKUP_DIRS[@]} == 0)); then
    printf 'Ingen kataloger er oppgitt i RESTIC_BACKUP_DIRS\n' >&2
    exit 2
fi

# Sjekk passordfilens rettigheter på operativsystemer med kjent stat-syntaks.
case "$OS" in
    Linux)
        if mode="$(stat -c '%a' "$RESTIC_PASSWORD_FILE" 2>/dev/null)"; then
            if [[ "$mode" != "600" ]]; then
                printf 'Advarsel: %s har rettigheter %s, anbefalt er 600\n' \
                    "$RESTIC_PASSWORD_FILE" "$mode" >&2
            fi
        fi
        ;;
    Darwin|FreeBSD)
        if mode="$(stat -f '%Lp' "$RESTIC_PASSWORD_FILE" 2>/dev/null)"; then
            if [[ "$mode" != "600" ]]; then
                printf 'Advarsel: %s har rettigheter %s, anbefalt er 600\n' \
                    "$RESTIC_PASSWORD_FILE" "$mode" >&2
            fi
        fi
        ;;
    *)
        printf 'Advarsel: ukjent OS %s; sjekker ikke rettigheter på passordfilen\n' \
            "$OS" >&2
        ;;
esac

# Bygg argumenter som arrays, slik at paths med mellomrom håndteres riktig.
EXCLUDE_ARGS=()
if [[ -n "$RESTIC_EXCLUDE_FILE" ]]; then
    if [[ ! -r "$RESTIC_EXCLUDE_FILE" ]]; then
        printf 'Exclude-filen finnes ikke eller kan ikke leses: %s\n' \
            "$RESTIC_EXCLUDE_FILE" >&2
        exit 2
    fi
    EXCLUDE_ARGS=(--exclude-file "$RESTIC_EXCLUDE_FILE")
fi

ONE_FILESYSTEM_ARGS=()
if (( RESTIC_ONE_FILESYSTEM > 0 )); then
    ONE_FILESYSTEM_ARGS=(--one-file-system)
fi

# Ved backup av hele Linux-roten kreves exclude-fil, med mindre
# --one-filesystem er satt.
if [[ "$OS" == "Linux" && -z "$RESTIC_EXCLUDE_FILE" ]] &&
   (( RESTIC_ONE_FILESYSTEM == 0 )); then
    cat >&2 <<'EOF'
ERROR: Ingen exclude-fil er konfigurert, og --one-filesystem er ikke satt.
Backup av / kan da forsøke å ta med blant annet /proc og /sys.
Sett RESTIC_EXCLUDE_FILE eller bruk --one-filesystem.
EOF
    exit 2
fi

mkdir -p "$RESTIC_LOG_DIR"

# }}}
# Configure cache and locking {{{

# Hvis rotfilsystemet er skrivebeskyttet, bruk cache i /tmp.
if [[ "$OS" == "Linux" ]] && command -v findmnt >/dev/null 2>&1; then
    mount_options="$(findmnt -n -o OPTIONS --target / 2>/dev/null || true)"
    if [[ ",$mount_options," == *,ro,* ]]; then
        export RESTIC_CACHE_DIR="${RESTIC_CACHE_DIR:-/tmp/restic-cache}"
    fi
fi

if [[ ! -d "$LOCKDIR" || ! -w "$LOCKDIR" ]]; then
    printf 'Låsekatalogen mangler eller er ikke skrivbar: %s\n' "$LOCKDIR" >&2
    exit 1
fi

if ! command -v flock >/dev/null 2>&1; then
    printf 'Fant ikke flock; kan ikke sikre mot parallelle backup-jobber.\n' >&2
    printf 'Er du på en mac, kjør "brew install flock"\n' >&2
    exit 127
fi

# flock låser filbeskrivelsen. Ikke slett låsefilen etter kjøring:
# sletting kan føre til at prosesser låser ulike inoder.
exec {LOCK_FD}>"$LOCKFILE"
if ! flock -n "$LOCK_FD"; then
    printf 'En annen backup-jobb ser ut til å kjøre allerede\n' >&2
    exit 1
fi

trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# }}}
# Check repository {{{

# Ikke kjør init automatisk: en nettverksfeil eller feil repo-konfigurasjon
# skal ikke utløse et uventet init-forsøk.
if ! restic cat config >/dev/null 2>&1; then
    printf 'Kunne ikke lese Restic-repoet. Kontroller repo, nettverk og passord.\n' >&2
    printf 'Hvis dette er et nytt repo, initialiser det manuelt med: restic init\n' >&2
    exit 1
fi

# }}}
# Run backup {{{

verbose '-------------------------------------------------------------------------------'
verbose "Starter backup av ${BACKUP_DIRS[*]} på $(hostname)"
verbose "$(date '+%d. %B %Y klokka %H:%M:%S')"
verbose '-------------------------------------------------------------------------------'

if [[ -n "$RESTIC_PRE_EXEC_JOB" ]]; then
    if [[ -x "$RESTIC_PRE_EXEC_JOB" ]]; then
        verbose "Kjører pre-jobb: $RESTIC_PRE_EXEC_JOB"
        if ! "$RESTIC_PRE_EXEC_JOB"; then
            printf 'Pre-jobben feilet; avbryter backup\n' >&2
            exit 3
        fi
    else
        printf 'Pre-jobben er konfigurert, men mangler eller er ikke kjørbar: %s\n' \
            "$RESTIC_PRE_EXEC_JOB" >&2
        exit 3
    fi
fi

RESTIC_LOG_ARGS=(--quiet)
if (( VERBOSE )); then
    RESTIC_LOG_ARGS=(--verbose)
fi

restic "${RESTIC_LOG_ARGS[@]}" backup \
    "${ONE_FILESYSTEM_ARGS[@]}" \
    "${EXCLUDE_ARGS[@]}" \
    "${BACKUP_DIRS[@]}"

# Post-jobben kjøres bare hvis backupen lykkes. Den arver miljøvariablene
# fra konfigurasjonen, men får ikke RESTIC_VERBOSE som utilsiktet argument.
if [[ -n "$RESTIC_POST_EXEC_JOB" ]]; then
    if [[ -x "$RESTIC_POST_EXEC_JOB" ]]; then
        verbose "Kjører post-jobb: $RESTIC_POST_EXEC_JOB"
        "$RESTIC_POST_EXEC_JOB"
    else
        printf 'Post-jobben er konfigurert, men mangler eller er ikke kjørbar: %s\n' \
            "$RESTIC_POST_EXEC_JOB" >&2
        exit 4
    fi
fi

# }}}

