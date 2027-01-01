# Upgrade a running JVM installation to Crimson 1.2.1

Use this procedure for a managed 1.1.6, 1.1.7 or 1.2.0 installation on Debian 13 amd64 with both services active. It reuses your installed JVM, signal-cli, account and Python 3.13 packages. The previous virtual environment must still include pip. The updater rejects linked files and special files in the data directory, linked runtime metadata and missing or empty group databases. No apt, wheel, compiler or vendor downloads are needed. The running services still need their normal network access. Schedule a quiet window and allow space for another release, a complete private data backup and a restore copy.

## Verify and preview

Put the versioned archive and its SHA-256 sidecar in a private directory on the VPS. Work there in Bash. Obtain the expected 64 lowercase hex digits independently from a trusted release record. A sidecar downloaded with an archive only detects accidental corruption. The following block checks both values before writing the bundled helper. Keep the same shell open for the apply command.

```bash
archive="$PWD/signal-news-bot-1.2.1.tar.gz"
read -rp 'Trusted SHA-256 > ' SHA
umask 077
[[ $SHA =~ ^[0-9a-f]{64}$ && $(cat "$archive.sha256") == "$SHA  ${archive##*/}" ]] &&
  printf '%s  %s\n' "$SHA" "$archive" | sha256sum -c - &&
  tar -xOzf "$archive" signal-news-bot/scripts/crimson-upgrade.sh > crimson-upgrade.sh &&
  sudo bash ./crimson-upgrade.sh "$archive" "$SHA"
```

Preview checks the installed version, JVM and signal-cli launchers, dependency pins and database headers. It verifies the archive in memory, builds a disposable environment and runs `pip check`, both native binaries and the packaged tests as the service user. It leaves the running release and data unchanged. Resolve any failure before proceeding.

## Apply in one command

```bash
sudo bash ./crimson-upgrade.sh "$archive" "$SHA" --apply
```

The command repeats preflight, stops both units under the administration lock and makes a checksum-verified private backup. Record its ID. It checks the predecessor schema before opening each SQLite database for migration, checks integrity, switches releases, starts the units and runs readiness checks. Every group starts paused in preview. Existing watched feeds keep their priority. Older releases start with watching off.

```bash
sudo newsbotctl status
sudo newsbotctl doctor
cat /opt/signal-news-bot/current/VERSION
```

Confirm 1.2.1, both services active and the Signal event stream connected. Check destinations, subscriptions, provider settings, group budgets and history in the private dashboard. Compare uncertain deliveries against actual group receipts before considering any retry. Unpause a single group in preview first. Review results and pending items before explicitly enabling live mode for each intended destination. Readiness cannot verify delivery, model access or media playback.

## Restore code and data together

A failure after the verified snapshot triggers automatic restore into paused preview. If recovery needs attention, inspect `sudo newsbotctl status` and `sudo newsbotctl logs` first. Keep the old release, vendor directories and backup. Treat the archive under `/var/backups/signal-news-bot` as sensitive because it contains Signal keys and provider settings.

```bash
sudo newsbotctl backups
sudo newsbotctl rollback BACKUP_ID --confirm
sudo newsbotctl doctor
```

If a manual restore fails after the safety snapshot, services stay stopped. Check the backup, available disk space and the error before attempting recovery. Never start a partially restored installation. Use only the recorded pre-upgrade ID. Rollback moves later data aside and restores the matching code and data. It cannot undo Signal sends or merge newer history. Check each destination before resuming. Never register the account again as part of this procedure.
