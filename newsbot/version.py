from pathlib import Path


VERSION = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
RELEASES = {
    "1.2.1": ("🩸 Crimson", (
        "🧠 Add custom OpenAI-compatible providers from the G1 dashboard",
        "🧪 Test a saved endpoint with a synthetic article",
        "🎚️ Set fallback priority and daily attempt caps",
        "🔐 Custom keys stay with the saved endpoint",
        "📡 /watch 12 on · prioritize a feed every minute",
    )),
    "1.2.0": ("🩸 Crimson", (
        "📡 /watch 12 on · prioritize a feed every minute",
        "🎯 /watch 12 · see intake and off-focus skips",
        "⚡ Faster queue wakeups and batch processing",
        "🧠 Optional DeepSeek Flash 1214 and Kilo routes",
        "🩸 Blood ranks related stories on supported hosts",
    )),
    "1.1.7": ("Nexus", (
        "👥 Independent groups on one Signal account",
        "⚖️ Share provider budgets with equal, ranked or custom weights",
        "🔐 Pair a private administrator from the dashboard",
        "🔕 Mute related coverage and prioritize fresh articles",
        "🎬 Discover Nitter clips up to 10 MB",
    )),
    "1.1.6": ("Swift", (
        "⚡ Wake the editor and sender as news arrives",
        "📰 See the next rolling slot in /queue and set /queueage 30m",
        "🎯 Catch incident rewrites and include partial receipts in /summary",
        "⏱ Bound provider retries and shrink batches after timeouts",
        "🎬 Check /videos diagnostics and use 🔍 or 🔎 for details",
    )),
    "1.1.5": ("Tempo", (
        "📰 Reserve rolling-hour news slots before sending, even across restarts",
        "🔕 Match retitled feed coverage against recent posts and active story mutes",
        "☕ Keep the installed Signal runtime on upgrade, including Java on Debian 13",
        "⚡ Compare each candidate against its active mutes in one pass",
        "💬 Retire the direct-message test command",
    )),
    "1.1.0": ("Continuity", (
        "🎯 Compare clear rewrites against several days of coverage",
        "🔕 Check active story mutes before asking the editor",
        "🔎 Trace why an expansion fell back to web search or stopped",
        "📰 Keep the rolling post count useful when Signal returns mixed receipts",
        "🎬 Improve feed video discovery without borrowing media from other entries",
    )),
    "1.0.9": ("Lens", (
        "🎯 Find earlier coverage behind similar headlines",
        "↩️ Skip clear rewrites while retaining corrections and recoveries",
        "🔕 Apply story mutes without hiding a changed outcome",
        "🧾 Inspect which prior posts were supplied to the editor",
        "🎬 Separate media selected for sending from confirmed delivery",
    )),
    "1.0.8": ("Cadence", (
        "🗳️ Keep editable targets after partial group delivery",
        "🧹 Schedule cleanup for partially delivered bot replies",
        "🔕 Recognize repeat verdict and breach coverage",
        "🎬 Read galleries and clips from rich feed content",
        "⚡ Reuse recent story tokens and skip needless HTML parsing",
    )),
    "1.0.7": ("Relay", (
        "🎬 Optional feed and Nitter MP4 videos",
        "🖼️ More same-entry galleries and media diagnostics",
        "🔎 Optional cited web details when the feed has no more",
        "🎯 Stronger repeat checks and safe links on instant posts",
        "💬 Trusted-group direct-message test",
    )),
    "1.0.6": ("Clarity", (
        "📊 Usage bars in one reply",
        "🗳️ Score adjustments without a vote count",
        "🔎 Quoted details from the original feed",
        "🎯 Fewer repeat stories and duplicate pictures",
        "🤖 More opt-in free model choices",
    )),
    "1.0.5": ("Sift", (
        "🎯 Stricter relevance and fewer repeats",
        "🚨 Emergency and per-feed instant posts",
        "🗳️ 45-minute votes and reversible story mutes",
        "🖼️ Up to four photos from the right entry",
        "🧾 Clearer recaps, footers and replies",
    )),
}
