package io.soilgrowerx.fieldvoice

/**
 * Bounded rolling window of recent spoken transcript segments so a wake trigger can
 * attach the preceding 45 seconds of context (up to 1,600 chars by default).
 */
class RollingContextBuffer(
    private val windowMs: Long = DEFAULT_WINDOW_MS,
    private val maxChars: Int = DEFAULT_MAX_CHARS,
) {
    private data class Entry(val text: String, val timestampMs: Long)

    private val entries = ArrayDeque<Entry>()

    @Synchronized
    fun append(text: String, timestampMs: Long, engine: String? = null) {
        if (engine != null && engine.startsWith("media_gate_filtered")) return
        val cleaned = text.trim().replace(WHITESPACE_REGEX, " ")
        if (cleaned.isEmpty()) return
        if (NoiseAndDismissGate.isIsolatedNoise(cleaned)) return
        entries.addLast(Entry(cleaned, timestampMs))
        prune(timestampMs)
    }

    @Synchronized
    fun recentContext(nowMs: Long): String {
        prune(nowMs)
        if (entries.isEmpty()) return ""
        val joined = entries.joinToString(" ") { it.text }
        if (joined.length <= maxChars) return joined
        return joined.takeLast(maxChars).substringAfter(' ', missingDelimiterValue = joined.takeLast(maxChars))
    }

    @Synchronized
    fun size(): Int = entries.size

    @Synchronized
    fun clear() = entries.clear()

    private fun prune(nowMs: Long) {
        val cutoff = nowMs - windowMs
        while (entries.isNotEmpty() && entries.first().timestampMs < cutoff) {
            entries.removeFirst()
        }
    }

    companion object {
        const val DEFAULT_WINDOW_MS: Long = 45_000L
        const val DEFAULT_MAX_CHARS: Int = 1_600
        private val WHITESPACE_REGEX = Regex("""\s+""")
    }
}
