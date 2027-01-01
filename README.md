![Signal News Bot — Crimson, version 1.2.1](docs/swift.svg)

[🔵 **Python** 60.1%](newsbot/) · [🩸 **Blood** 34.9%](blood/) · [🟠 **HTML** 2.9%](newsbot/templates/) · [🟢 **Shell** 2.1%](scripts/)

<details>
<summary>How the v1.2.1 language breakdown was counted</summary>

GitHub’s [language registry](https://github.com/github-linguist/linguist/blob/main/lib/linguist/languages.yml) doesn’t yet include Blood. This breakdown counts bytes in the [v1.2.1 source](https://github.com/prrhesia/signal-news-bot/tree/v1.2.1) across `.py`, `.blood`, `.html` and `.sh` files plus the two shell launchers, including tests and excluding compiled binaries.

The 36 Blood files include the [story ranker](blood/crimson/) and the [native service](blood/service/) that helps parse feeds, select queued stories and check editorial decisions. The [Python host](newsbot/) handles networking, storage and the dashboard.

</details>

[**Download installer**](https://github.com/prrhesia/signal-news-bot/releases) ·
[Fresh install](docs/INSTALL.md) · [Upgrade](docs/OPERATIONS.md#update-procedure) ·
[Commands](docs/OPERATIONS.md#signal-commands) · [Release notes](docs/CHANGELOG.md)

Turn public feeds into short briefings for **multiple Signal groups**.
Set the topics that matter, preview what the editor selects, and get a new
message when the story changes. Run it yourself on a Debian VPS.

> 🌊 🚢 — Westport reopened the ferry terminal after crews cleared the channel.
>
> 📰 4/10 · 🎯 88
>
> 🕒 3 min ago

*Example with the optional rolling count, relevance score and article age.*

## Crimson at a glance

[Crimson 1.2.1](docs/CRIMSON.md) adds [custom OpenAI-compatible providers](docs/PROVIDERS.md#custom-providers), a synthetic connection test and adjustable fallback priority alongside watched feeds and native Blood ranking. [Existing Debian 13 JVM installations](docs/CRIMSON-UPGRADE.md) have a separate upgrade path.

[Set up groups, AI priority and private administration](docs/NEXUS.md).
One Signal account serves separate newsrooms. The existing destination stays
G1. Each new profile starts paused in preview with member commands disabled.

| In the group | What you get |
| --- | --- |
| `/queue` · `/queueage 30m` | See when the next slot opens and retire stale items before spending AI calls. |
| `/summary 12` | Catch up on 12 hours of news, even when some sends have mixed receipts. |
| `/videos` | See how many clips made it from feed discovery to Signal. |
| 🔍 or 🔎 · `/expand` | Get unused feed details, or opt in to web searches with source links. |
| ❌ · `/storymute list` | Mute rewrites of one event and keep genuine follow-ups eligible. |

Runs on Debian 12+ x86_64 (including Debian 13) with Python 3.11+, SQLite,
systemd, and `signal-cli` (native or Java). No Docker, local model, or
frontend build is required.

## Get started

1. Download the versioned **installer** and its `.sha256` file from
   [Releases](https://github.com/prrhesia/signal-news-bot/releases). Follow the
   guide for that version. Don't use GitHub's generated source archive.
2. Follow the [installation guide](docs/INSTALL.md) to verify the checksum,
   register a dedicated Signal account, and open the dashboard over SSH.
3. Add [eligible AI providers](docs/PROVIDERS.md), a focus, and public feeds
   or an OPML import. Start in **preview** with a test group.

Already running the bot? Follow the [update and rollback guide](docs/OPERATIONS.md#update-procedure).
Do **not** register the Signal account again. Updates preserve private settings,
subscriptions, history, keys, and account state.

## What it does

- **Selection:** Configurable focus and exclusions, a relevance threshold,
  and repeat checks before analysis and delivery. Keeps material follow-ups.
- **Media:** Up to four distinct photos from the same feed entry and one
  eligible MP4, including supported public Nitter feeds. Use `/images on`
  or `/videos on`, and `/videos min 75` to set the original AI score cutoff.
- **Direct feeds:** `/feed instant ID on` skips AI for that feed, always
  includes its safe item link, and retains the hourly cap.
- **Context:** Reply `/why` for the original decision, or use `/expand` or
  🔍 / 🔎 for more saved feed details. Optional web fallback adds cited context
  only when there are no unused feed details.
- **Group controls:** `/status`, `/usage`, `/mode preview`, `/pause`, and
  `/help`. Private administration requires dashboard pairing.

See [past release measurements](docs/VERIFICATION.md) for offline results and limits.

## Privacy and limits

- The first feed fetch establishes a baseline. Preview doesn't automatically
  send news, and a send that Signal couldn't confirm is never retried blindly.
- G1 retains member commands by default. Review permissions for every group.
  Only the approved administrator can use private controls.
- Keep the dashboard and unauthenticated Signal RPC off the public internet.
  Secrets stay in the private dashboard/config; don't put account data,
  real feeds, or private logs in issue reports.
- AI can be wrong. Feed summaries aren't independently verified. Free-tier
  availability varies; see quota, data handling, and account rules in the
  [provider guide](docs/PROVIDERS.md).

## Development and support

- [Development and tests](docs/DEVELOPMENT.md) · [Verification record](docs/VERIFICATION.md)
- [Operations and commands](docs/OPERATIONS.md) · [Changelog](docs/CHANGELOG.md)
- [Contribution guide](CONTRIBUTING.md) · [Security reporting](SECURITY.md)
