#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
unset PYTHONPATH PYTHONHOME
fail() {
  echo "$1" >&2
  exit 1
}

[[ $# -ge 2 && $# -le 3 && $1 = /* && $2 =~ ^[0-9a-f]{64}$ ]] ||
  fail 'Usage: sudo bash crimson-upgrade.sh /absolute/release.tar.gz TRUSTED_SHA256 [--apply]'
action=${3:---preview}
[[ $action == --preview || $action == --apply ]] || fail 'Use --preview or --apply.'
[[ $EUID == 0 && $(uname -m) == x86_64 && $(cat /etc/debian_version) == 13.* ]] ||
  fail 'Requires root on Debian 13 amd64.'
cd /
root=/opt/signal-news-bot
exec 9>/run/lock/signal-news-bot.lock
flock -n 9 || fail 'Another administration operation is running.'
[[ ! -L $root && ! -L $root/releases && ! -L $root/.newsbot-install &&
   $(cat "$root/.newsbot-install") == signal-news-bot-v1 && -L $root/current ]] ||
  fail 'Requires an existing managed installation.'
previous=$(readlink -e "$root/current")
[[ $(dirname "$previous") == "$root/releases" && $(cat "$previous/VERSION") =~ ^1\.(1\.[67]|2\.0)$ ]] ||
  fail 'Expected an installed 1.1.6, 1.1.7 or 1.2.0 release.'
[[ -f $previous/runtime.env && ! -L $previous/runtime.env ]] || fail 'Missing or linked runtime metadata.'
mapfile -t metadata < "$previous/runtime.env"
[[ ${#metadata[@]} == 2 && ${metadata[0]} == SIGNAL_RUNTIME=jvm &&
   ${metadata[1]} =~ ^SIGNAL_BIN=/opt/signal-news-bot/vendor/jvm-[0-9.-]+/signal-cli-[0-9.]+/bin/signal-cli$ &&
   -x ${metadata[1]#SIGNAL_BIN=} && -x $root/vendor/java/bin/java ]] ||
  fail 'Expected an intact JVM installation and signal-cli launcher.'
printf '%s\n' "${metadata[@]}" | cmp -s - "$previous/runtime.env" || fail 'Malformed runtime metadata.'
release=$(mktemp -d "$root/releases/1.2.1-XXXXXXXX")
keep=false
stopped=false
snapshot=''
cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if [[ $status != 0 && -n $snapshot ]]; then
    echo "Upgrade failed. Restoring $snapshot in paused preview." >&2
    bash -euo pipefail -c '
      source "$1/scripts/admin-lib.sh"
      stop_services
      restore_snapshot "$2"
      start_services
      ready_check
    ' bash "$release" "$snapshot" || echo 'Automatic rollback needs attention. Inspect newsbotctl status and logs before proceeding.' >&2
  elif [[ $stopped == true ]]; then
    start_services || echo 'Could not restart the previous services.' >&2
  fi
  if [[ $keep == false ]]; then rm -rf -- "$release"; fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
python3 -I - "$1" "$2" "$release" <<'PY'
import hashlib
import io
import sys
import tarfile
from pathlib import Path

source, expected, destination = sys.argv[1:]
with open(source, "rb") as stream:
    data = stream.read(16 * 1024**2 + 1)
if len(data) > 16 * 1024**2 or hashlib.sha256(data).hexdigest() != expected:
    raise SystemExit("Wrong archive size or SHA256, refusing upgrade.")
total = 0
with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
    for member in archive:
        prefix = "signal-news-bot/"
        name = member.name.removeprefix(prefix)
        total += member.size
        if (not member.isfile() or member.name != prefix + name or total > 64 * 1024**2
                or not name.isascii() or not name.isprintable() or "\\" in name
                or any(not p or p.startswith(".") for p in name.split("/"))
                or name.split("/")[0] not in {"newsbot", "scripts", "tests", "docs", "deploy", "blood",
                    "README.md", "VERSION", "install.sh", "requirements.txt", "pyproject.toml", "SECURITY.md",
                    "CONTRIBUTING.md"}):
            raise SystemExit("Unexpected archive member.")
        path = Path(destination) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(archive.extractfile(member).read())
PY
[[ $(cat "$release/VERSION") == 1.2.1 ]] || fail 'Expected Crimson 1.2.1.'
cmp -s "$previous/requirements.txt" "$release/requirements.txt" || fail 'Offline dependency pins differ.'
source "$release/scripts/admin-lib.sh"
check_data() {
  local unsafe
  [[ ! -L $DATA && -f $DATA/config.json && -f $DATA/news.db && -d $DATA/signal && ! -e $DATA/maintenance ]] ||
    fail 'Missing application state or maintenance already active.'
  unsafe=$(find -P "$DATA" ! -type d ! \( -type f -links 1 \) -print -quit)
  [[ -z $unsafe ]] || fail 'Linked files and special files in the data directory are not supported.'
  runuser -u newsbot -- python3 -I - "$DATA" <<'PY'
import json
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
config = json.loads((root / "config.json").read_text())
profiles = config.get("profiles", {})
if not isinstance(profiles, dict) or any(
    not re.fullmatch(r"G(?:[2-9]|[1-9][0-9]+)", gid) or not isinstance(value, dict)
    for gid, value in profiles.items()
):
    raise SystemExit("Invalid group profiles.")
for gid in ["news", *profiles]:
    path = root / (gid + ".db")
    if path.is_symlink() or not path.is_file():
        raise SystemExit("Missing or linked group database.")
    with path.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\x00":
            raise SystemExit("Invalid SQLite database header.")
PY
}
check_data
for unit in "${UNITS[@]}"; do
  systemctl is-active --quiet "$unit" || fail "Expected an active $unit."
done
install -m 644 "$previous/runtime.env" "$release/runtime.env"
[[ -d $previous/.venv/lib/python3.13/site-packages/pip ]] || fail 'Expected a Debian 13 Python 3.13 virtual environment with pip.'
python3 -I -m venv --without-pip "$release/.venv"
packages=.venv/lib/python3.13/site-packages
cp -a "$previous/$packages/." "$release/$packages/"
chmod -R a+rX "$release"
chmod 755 "$release/install.sh" "$release/scripts/"*.sh "$release/scripts/newsbotctl" \
  "$release/scripts/signal-cli-run" "$release/newsbot/crimson-rank" "$release/newsbot/crimson-service"
as_bot() {
  runuser -u newsbot -- env -i PATH="$PATH" PYTHONPATH="$release" PYTHONDONTWRITEBYTECODE=1 "$@"
}
as_bot timeout 30 "$root/vendor/java/bin/java" --version >/dev/null
as_bot timeout 30 "$release/scripts/signal-cli-run" --version >/dev/null
python=$release/.venv/bin/python
as_bot "$python" -I -c '
import importlib.metadata as metadata, pathlib, sys
for pin in pathlib.Path(sys.argv[1]).read_text().splitlines():
    package, version = pin.split("==")
    if metadata.version(package) != version:
        raise SystemExit("Installed package does not match " + package)
' "$release/requirements.txt"
as_bot "$python" -I -m pip check
[[ $(as_bot "$release/newsbot/crimson-rank" <<< '{"history":[],"articles":[]}') == '[]' ]] ||
  fail 'Native ranker failed.'
[[ $(as_bot timeout 5 "$release/newsbot/crimson-service" <<< 'P{}') == 'true' ]] || fail 'Native worker failed.'
as_bot "$python" -W error::RuntimeWarning -m unittest discover -s "$release/tests" -q
if [[ $action == --preview ]]; then
  echo 'Preview passed. Services and application data unchanged. Use --apply to upgrade.'
  exit 0
fi
stopped=true
stop_services
check_data
snapshot_data before-crimson
(cd "$SNAPSHOT" && sha256sum -c SHA256SUMS && tar -tzf data.tar.gz >/dev/null)
snapshot=$SNAPSHOT
echo "Private pre-upgrade backup: $snapshot"
as_bot "$python" - "$DATA" <<'PY'
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from newsbot.config import Config
from newsbot.store import Store

root = Path(sys.argv[1])
config = Config(root / "config.json")
profiles = config.data.get("profiles", {})
for gid in ["news", *profiles]:
    path = root / (gid + ".db")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as old:
        tables = {row[0] for row in old.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        required = {"feeds", "items", "usage", "model_state", "post_slots", "topic_votes"}
        if old.execute("PRAGMA user_version").fetchone()[0] != 1 or not required <= tables:
            raise SystemExit("Unexpected database schema.")
    store = Store(path, recover=True)
    try:
        if store.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit("Database integrity failure.")
    finally:
        store.close()
config.update(paused=True, mode="preview",
              profiles={gid: dict(values, paused=True, mode="preview") for gid, values in profiles.items()})
PY
as_bot touch "$DATA/maintenance"
keep=true
activate_release "$release"
start_services
ready_check
as_bot rm "$DATA/maintenance"
stopped=false
snapshot=''
echo "Crimson 1.2.1 ready. All groups paused in preview. Keep backup ID ${SNAPSHOT##*/}."
