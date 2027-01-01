# 🩸 Crimson 1.2.1

Crimson runs the Python host alongside two generic amd64 Blood native workers (`newsbot/crimson-rank` and `newsbot/crimson-service`, each linking only `libc.so.6` and the dynamic loader). The host retains SQLite persistence, TLS/HTTPS requests, the dashboard, media codec/fingerprinting checks, and safe fallbacks whenever a native worker is unavailable or encounters unsupported shapes. The existing JVM `signal-cli` daemon remains separate.

- `newsbot/crimson-rank` (240 KB) accelerates batch story-similarity ranking over integer token IDs with empty environment and stdin/stdout framing.
- `newsbot/crimson-service` (1.1 MB) runs persistent Blood modules (`intake`, `planning`, `commands`, `editor`, `signalwire`) over a private socketpair for feed parsing (Atom and social HTML feeds with strict entry-count and date-format gating before falling back to `feedparser`), queue selection (microsecond precision), shared-provider budget evaluation, editorial decision/feedback/routing checks, command parsing, emoji BMP `So` checks, and Signal receipt classification. Host-side vetoes always remain active for publishing, deletions, and URL/media safety.

## 📡 Faster coverage for a trusted X account

1. Use an existing public RSS subscription for the account, such as a Nitter feed. Find its number with `/feeds`. Adding a feed records a baseline, so only subsequent entries can post.
2. Send `/watch 12 on` for feed 12. A healthy watched feed gets a one-minute interval, with its normal interval retained. Failure backoff still applies. The public instance can cache entries or omit them. Use this only where the publisher allows it.
3. Use `/watch 12` to see counts for new entries discovered in the past 24 hours. An empty baseline, a failing feed and an off-focus skip need different fixes. The off-focus count is a subset of skips based on recorded reasons. Inspect individual reasons in News & history. Check `/queue` for delay after intake, rolling slots and provider capacity. Check `/usage` for cooldowns.
4. For short first-party announcements, explicitly include model launches, newly published weights, API changes, pricing changes, benchmark results and availability in the existing focus. Check whether the saved exclusions reject routine product announcements. Preserve the rest of the group's policy. A watched feed keeps exclusions, scoring, repeat checks, mutes and delivery rules. The existing `/feed instant 12 on` separately bypasses AI and focus for new headlines. Use it only when that is intentional.
5. Send `/watch 12 off` to return to the saved interval. Private administrators can use `/group G2 watch 12 on`. Each profile has its own feed IDs.

A watched item goes ahead of newer ordinary items for AI review. Items get oldest-first service after two minutes or half the configured queue lifetime, whichever comes first. Queue expiry still applies. Idle arrivals coalesce for 35 ms. A partial batch left after local skips can wake the next review immediately. These changes do not increase daily AI budgets or hourly posting limits.

Polling recognizes a restricted subset of plain RSS 2.0 with item IDs, absolute links and optional GMT dates. Rich feeds, Atom, XML extensions, ambiguous dates and non-ASCII input use the full parser. Both paths use the same URL, age, duplicate and media checks. Failed polls respect the saved interval even when it exceeds one hour. See [local measurements](VERIFICATION.md) for limits on performance claims.

## 🧠 Provider choices

Add aliases under **G1 → AI models**. Existing choices, keys, routing and thresholds are preserved. Review provider terms before enabling an alias. Selected public text, focus, exclusions and bounded story context go to the chosen provider. Use a dedicated unbilled account, disable automatic top-ups and keep keys out of Signal.

- **[Custom OpenAI-compatible providers](PROVIDERS.md#custom-providers)** support public HTTPS endpoints. Save a disabled route and test it before enabling. Charges may apply.
- **TokenRouter** accepts only `deepseek/deepseek-v4.1-flash-1214-free`. Use a dedicated TokenRouter key. The [free route](https://www.tokenrouter.com/models/deepseek/deepseek-v4.1-flash-1214-free/) is capacity-limited. DeepSeek's [direct API](https://api-docs.deepseek.com/quick_start/pricing) is separately billed. No automatic fallback to a paid checkpoint is configured.
- **Kilo** uses a specific `vendor/model:free` identifier with no key. Check the [current model catalog](https://api.kilo.ai/api/gateway/models) and [anonymous access rules](https://kilo.ai/docs/gateway/authentication). Avoid trial-only endpoints. Anonymous requests share per-IP limits.

Start in preview with one alias selected and fallback off to compare a fixed set of fresh announcements, rewrites, corrections and off-topic posts. Compare actual provider/model IDs, decisions, latency and missed developments. A valid JSON response does not demonstrate a better editor. No provider was tested live during development.

## Native ranking

For large histories, the worker receives temporary integer IDs representing sets of words. It receives no configuration files, provider keys, raw prompts or article text. Input travels through stdin with an empty child environment. A timeout, invalid result or unavailable binary falls back to the existing scorer. The host retains text normalization, named event matching and final editorial checks. The native worker has no application-level C bindings. Its Linux executable uses system libc. The Blood toolchain's [security notice](https://github.com/anomalyco/blood/blob/dev/.github/SECURITY.md) rules out relying on its experimental TLS for live credentials.

Build on an isolated Linux amd64 development host with Blood 0.0.28 and Clang. The upstream compiler binary itself needs x86-64-v3. Build for generic Intel compatibility, run native tests on the older target CPU and inspect the linked libraries. Do not install the compiler on the VPS.

```bash
export BLOOD_CPU=generic BLOOD_JOBS=1
(cd blood/crimson && blood check && blood test && blood build --release -o ../../newsbot/crimson-rank)
(cd blood/service && blood check && blood build --release -o ../../newsbot/crimson-service)
```

For an existing installation see [Debian migration and rollback](CRIMSON-UPGRADE.md). Keep private backups on the VPS.
