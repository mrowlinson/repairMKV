#!/usr/bin/env zsh
#####################################################################################
## repairMKV.sh — repair MKV files with header-compression / Matroska-version issues
## Originally by nlopez (https://github.com/nlopez/repairMKV)
## Updated for modern macOS (zsh 5.x, BSD date, mkvtoolnix v50+).
#####################################################################################

emulate -L zsh
setopt pipefail

LOGFILE="${TMPDIR:-/tmp}/repairMKV.log"
MKVWORKS="5.8.0"

usage() {
  cat <<'EOF'
Usage: repairMKV.sh <file or folder> [options]

Options:
  -s    Simulation mode, no files will be altered.
  -f    Forced mode, repair mkv anyway.
  -h    Show this help.
EOF
}

# version_gt A B  -> 0 (true) if A > B as a dotted version, else 1
version_gt() {
  [[ "$1" == "$2" ]] && return 1
  local top
  top=$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n1)
  [[ "$top" == "$1" ]]
}

log() { print -r -- "$@" | tee -a "$LOGFILE"; }
logfile_only() { print -r -- "$@" >> "$LOGFILE"; }

# Parse the "Date" line out of mkvinfo and convert to epoch seconds.
parse_mkv_date() {
  local file="$1" raw stripped epoch
  raw=$(mkvinfo --ui-language en_US "$file" 2>/dev/null \
        | awk -F'Date:[[:space:]]*' '/Date:/ {print $2; exit}')
  [[ -z $raw ]] && { print -- 0; return; }

  # Strip a trailing timezone token (e.g. " UTC") so BSD date can parse it.
  stripped="${raw% [A-Z]##}"

  # Try a few formats — modern mkvinfo: "YYYY-MM-DD HH:MM:SS"; older: ctime-style.
  epoch=$(date -u -j -f '%Y-%m-%d %H:%M:%S' "$stripped" +%s 2>/dev/null) \
    || epoch=$(date -u -j -f '%a %b %d %H:%M:%S %Y' "$stripped" +%s 2>/dev/null) \
    || epoch=0
  print -- "$epoch"
}

checkCompression() {
  local file="$1" hit
  hit=$(mkvinfo --ui-language en_US "$file" 2>/dev/null | grep -i 'content compression')
  if [[ -z $hit ]]; then
    print -- "File is not compressed"
    return 3
  fi
  log "Repair is needed, file is compressed"
  if [[ -z $SIMULATION ]]; then
    repairMKV "$file"
    return $?
  fi
  return 0
}

repairMKV() {
  local file="$1" tmp="${1}_tmp.mkv" rc
  log "Starting repair: $file"

  if version_gt "$MKVMERGEVERSION" "5.8.0"; then
    mkvmerge -o "$tmp" --compression -1:none \
      --engage no_cue_duration,no_cue_relative_position "$file" | tee -a "$LOGFILE"
  else
    mkvmerge -o "$tmp" --compression -1:none "$file" | tee -a "$LOGFILE"
  fi
  rc=${pipestatus[1]}

  # mkvmerge: 0 = clean, 1 = success with warnings, 2+ = real error
  if (( rc <= 1 )) && [[ -s $tmp ]]; then
    (( rc == 1 )) && log "mkvmerge finished with warnings (rc=1); keeping output."
    rm -- "$file"
    mv -- "$tmp" "$file"
    log "Repair successfully completed"
    return 0
  fi

  log "An error occurred (mkvmerge rc=$rc); see $LOGFILE. Removing temp file."
  [[ -f $tmp ]] && rm -- "$tmp"
  return 1
}

checkMKV() {
  local file="$1" mkvVersion createDate modifyDate
  print -- ""
  log "Filename: $file"

  if [[ -n $FORCED ]]; then
    repairMKV "$file"
    return
  fi

  checkCompression "$file"
  (( $? == 3 )) || return

  mkvVersion=$(mkvinfo --ui-language en_US "$file" 2>/dev/null \
               | awk '/Writing application/ {print $NF; exit}')
  mkvVersion="${mkvVersion#v}"
  if [[ -z $mkvVersion ]]; then
    log 'Unable to read mkv version (Writing application) from this file.'
    return
  fi

  if ! version_gt "$mkvVersion" "$MKVWORKS"; then
    log "Repair is not necessary; mkv version $mkvVersion <= $MKVWORKS"
    return
  fi

  if version_gt "$MKVMERGEVERSION" "5.8.0"; then
    createDate=$(parse_mkv_date "$file")
    # 30-min slack so a freshly-merged file doesn't trip a re-repair.
    createDate=$(( createDate + 1800 ))
    modifyDate=$(stat -f %m -- "$file")
    if (( createDate >= modifyDate )); then
      log "Repair is necessary; mkv version is $mkvVersion"
      [[ -z $SIMULATION ]] && repairMKV "$file"
    else
      log "Repair not necessary — already fixed (mtime newer than mkv Date)."
    fi
  else
    log "Repair is necessary; mkv version is $mkvVersion"
    [[ -z $SIMULATION ]] && repairMKV "$file"
  fi
}

#####################################################################################
# Main
#####################################################################################

if (( $# == 0 )); then
  usage; exit 1
fi

SIMULATION=""
FORCED=""
FILEPATH=""

for arg in "$@"; do
  case "$arg" in
    -h|--help) usage; exit 0 ;;
    -s) SIMULATION=1 ;;
    -f) FORCED=1 ;;
    -*) print -u2 -- "Unknown option: $arg"; usage; exit 1 ;;
    *)
      if [[ -z $FILEPATH ]]; then
        FILEPATH="$arg"
      else
        print -u2 -- "Unexpected extra argument: $arg"
        usage; exit 1
      fi
      ;;
  esac
done

if [[ -z $FILEPATH ]]; then
  print -u2 -- "No file or folder passed. See: $0 -h"
  exit 1
fi

# Sickbeard quirk: paths sometimes arrive as "u/foo/bar" — strip the leading u.
if [[ ${FILEPATH[1]} == 'u' && ${FILEPATH[2]} == '/' ]]; then
  FILEPATH="${FILEPATH[2,-1]}"
fi

if ! command -v mkvmerge >/dev/null || ! command -v mkvinfo >/dev/null; then
  print -u2 -- "mkvtoolnix is not installed. Try: brew install mkvtoolnix"
  exit 1
fi

print -- "#####################################################################################" >> "$LOGFILE"
date >> "$LOGFILE"
[[ -n $SIMULATION ]] && log 'Simulation mode — no files will be altered.'
[[ -n $FORCED ]]     && log 'Forced repair mode.'

MKVMERGEVERSION=$(mkvmerge -V | awk '{print $2}')
MKVMERGEVERSION="${MKVMERGEVERSION#v}"
log "Installed mkvtoolnix version: $MKVMERGEVERSION"

if [[ -d $FILEPATH ]]; then
  logfile_only "Input is a folder: $FILEPATH"
  while IFS= read -r -d '' f; do
    checkMKV "$f"
  done < <(find "$FILEPATH" -type f -name '*.mkv' -size +100M -print0)
elif [[ -f $FILEPATH ]]; then
  logfile_only "Input is a file: $FILEPATH"
  checkMKV "$FILEPATH"
else
  print -u2 -- "Wrong input: $FILEPATH (not a file or folder)"
  exit 1
fi
