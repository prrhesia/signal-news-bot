# Nexus 1.1.7 operator guide

## Upgrade Swift on an existing Debian JVM host

Leave the existing Signal registration in place. In G1 send `/pause`, then `/mode preview`. Check the replies. Keep the pre-update backup and its matching installed release. From the checkout on the laptop, replace VPS_HOST and transfer both files together.

```bash
scp dist/signal-news-bot-1.1.7.tar.gz{,.sha256} root@VPS_HOST:/root/
```

On the VPS as root, use a fresh staging directory.

```bash
cd /root &&
sha256sum -c signal-news-bot-1.1.7.tar.gz.sha256 &&
stage=$(mktemp -d /root/nexus-1.1.7.XXXXXXXX) &&
tar -xzf signal-news-bot-1.1.7.tar.gz -C "$stage" &&
env SIGNAL_RUNTIME=jvm newsbotctl update "$stage/signal-news-bot" &&
cat /opt/signal-news-bot/current/VERSION &&
grep '^SIGNAL_RUNTIME=' /opt/signal-news-bot/current/runtime.env &&
systemctl is-active signal-news-bot.service signal-news-signal.service &&
newsbotctl doctor
```

Expect 1.1.7, jvm, both active, database, dashboard and Signal ready. Recheck the event stream after connection. Stop on errors and inspect `newsbotctl logs` locally. The updater attempts restore on activation failure. For a manual rollback, use `newsbotctl backups` and the verified matching pre-update ID with `newsbotctl rollback BACKUP_ID --confirm`. This restores code and the old snapshot in paused preview. Later changes are lost. Signal messages cannot be undone by rollback.

## Dashboard on your laptop

Keep this laptop terminal open. Substitute your SSH user and host.

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8787:127.0.0.1:8787 USER@VPS_HOST
```

Open [the private dashboard](http://127.0.0.1:8787) as **admin** with the existing dashboard password. Retrieve it privately with `newsbotctl password` on the VPS if needed. Keep ports 8787 and 7583 private.

## Existing and additional groups

1. Check G1 with `/version`, `/status`, `/queue` and `/queueage`. Check saved feeds, provider preferences, prior votes and limits. Resume in preview first. Old queued news can expire while paused. Verify selections before choosing live.
2. Invite the same account to another group. Complete membership on Signal. Under **Groups & admin**, confirm membership and register the exact base64 ID. Joining alone grants no access. Choose which settings or subscriptions to copy. History, votes, mutes and credentials do not copy. Feed copies start with a fresh baseline.
3. Open G2 Settings, select a focus and review exclusions, posting limit, preferred model and fallback. Import feeds or export OPML per profile. G2 starts paused in preview. Leave member commands off unless every member should be able to change settings. Reactions still follow profile settings. Use the dashboard to resume in preview, compare both histories and choose live only when ready.
4. Disable stops processing and sends. Removing by typing the stable ID archives the profile and reserves that ID and destination. No local history is erased. G1 remains the storage location for global settings. Use the root dashboard for global provider and backup settings. Backups cover the entire data directory, including G2.db and later profiles.

## Private administration

Under **Groups & admin**, choose **Pair**. Send the displayed command privately from your own Signal account. Refresh the dashboard and approve only your attempt. The challenge expires after five minutes or eight unsuccessful guesses. Pairing requires the incoming Signal sender UUID and matching bot account. The [signal-cli 0.14.10 JSON-RPC reference](https://github.com/AsamK/signal-cli/blob/v0.14.10/man/signal-cli-jsonrpc.5.adoc) documents the envelope. Verify the real sender and reply on your installation. Revoke or replace access from the dashboard. Keep the challenge private.

Send `/admin`, `/groups`, `/usage all`, `/usage G2`, `/providers` or `/queue all` privately. Allow a second between commands. `/pause all` and `/resume all` toggle the global pause independently. Target a profile explicitly, for example `/group G2 limit 5`, `/group G2 focus Software and hardware`, `/group G2 feed add URL`, `/group G2 summary 24` or `/group G2 storymute list`. For live mode and feed removal confirmation, follow the private two-minute `/confirm CODE` prompt or use `/cancel`. Never send credentials through Signal.

## Provider sharing

Use `/priority equal`, `/priority rank G1 G2`, `/priority weights G1=3 G2=1` or `/priority borrowing off`. The dashboard accepts the text after /priority. Enabled profiles share each provider. Paused profiles retain a share. Ranked weights descend from the number of groups to one. Extra calls rotate on UTC dates for equal remainders. Changing weights preserves spent calls and cooldowns. One bounded inference pass runs at a time. A slow call can delay other groups.

The provider ceiling is the largest enabled alias daily cap for that provider. Alias caps also apply. The bot reserves attempts before requests, including failures, fallbacks, recaps and expansions. Recap and expansion together can use up to one fifth of a share rounded down, with a minimum of one within available budget. Borrowing defaults on. The borrowable part grows by 1/48 of a share per UTC hour. Unused protected capacity remains available to returning groups. Search has separate shared counters. Treat reported provider limits and local budgets separately.

## First observations

- Compare /queue feed lag and time after intake against actual sends and /usage cooldowns. Feed timestamps can be missing or wrong. The hourly cap still applies except in emergency mode.
- Use /storymute on and ❌ on a new post. Verify /storymute list, a paraphrase of the same event, and an unrelated event. The default is 24 hours. Use /storymute edit ID 2h or /storymute remove ID. Matching uses feed evidence and can miss paraphrases. Corrections, recoveries and changed counts can remain eligible.
- Enable /videos on and /images on for the intended group. Compare /videos and dashboard media counts with actual playback. MP4 limit is 10,000,000 bytes and images retain the 1,000,000-byte limit. Declared oversize candidates are skipped. Unknown lengths require a bounded read. Private, HLS-only and unrelated quoted media are unsupported. Never retry uncertain delivery solely to test it.
