package io.soilgrowerx.fieldvoice

import java.util.Locale

/**
 * Stitches periodic BLE wearable speech chunks (typically arriving every 5 seconds)
 * into complete coherent utterances without cutting the speaker off mid-thought.
 *
 * Bypasses the stitch window immediately (0 ms) for direct questions ending in "?",
 * explicit read-back checks, and the radio proword "over".
 */
class CadenceUtteranceAssembler(
    val pauseFlushMs: Long = DEFAULT_PAUSE_FLUSH_MS,
    val maxHoldMs: Long = DEFAULT_MAX_HOLD_MS,
) {
    sealed class Decision {
        data class DispatchImmediate(val utterance: String) : Decision()
        data class Buffered(val pendingUtterance: String, val flushAfterMs: Long) : Decision()
        data class DispatchAssembled(val utterance: String) : Decision()
        data object Ignored : Decision()
    }

    private var active: Boolean = false
    private var startedAtMs: Long = 0L
    private var lastFragmentAtMs: Long = 0L
    private var assembledText: String = ""

    @Synchronized
    fun onFragment(fragment: String, nowMs: Long): Decision {
        val cleaned = normalizeText(fragment)
        if (cleaned.isEmpty()) return Decision.Ignored

        if (hasTrailingOverProword(cleaned)) {
            val body = stripTrailingOverProword(cleaned)
            if (!active) {
                clear()
                return if (body.isNotEmpty()) Decision.DispatchImmediate(body) else Decision.Ignored
            }
            val merged = if (body.isNotEmpty()) mergeWithOverlapDedupe(assembledText, body) else assembledText
            clear()
            return if (merged.isNotEmpty()) Decision.DispatchAssembled(merged) else Decision.Ignored
        }

        if (isInstantBypass(cleaned)) {
            if (!active) {
                clear()
                return Decision.DispatchImmediate(cleaned)
            }
            val merged = mergeWithOverlapDedupe(assembledText, cleaned)
            clear()
            return Decision.DispatchAssembled(merged)
        }

        if (!active) {
            active = true
            startedAtMs = nowMs
            lastFragmentAtMs = nowMs
            assembledText = cleaned
            return Decision.Buffered(assembledText, flushAfterMs = minOf(pauseFlushMs, maxHoldMs))
        }

        assembledText = mergeWithOverlapDedupe(assembledText, cleaned)
        lastFragmentAtMs = nowMs

        val elapsedTotal = (nowMs - startedAtMs).coerceAtLeast(0L)
        if (elapsedTotal >= maxHoldMs) {
            val out = assembledText
            clear()
            return Decision.DispatchAssembled(out)
        }

        val remainingHold = (maxHoldMs - elapsedTotal).coerceAtLeast(0L)
        return Decision.Buffered(assembledText, flushAfterMs = minOf(pauseFlushMs, remainingHold))
    }

    @Synchronized
    fun flushIfDue(nowMs: Long): String? {
        if (!active) return null
        val sinceLast = nowMs - lastFragmentAtMs
        val sinceStart = nowMs - startedAtMs
        if (sinceLast >= pauseFlushMs || sinceStart >= maxHoldMs) {
            val out = assembledText
            clear()
            return out
        }
        return null
    }

    @Synchronized
    fun clear() {
        active = false
        startedAtMs = 0L
        lastFragmentAtMs = 0L
        assembledText = ""
    }

    companion object {
        const val DEFAULT_PAUSE_FLUSH_MS: Long = 6_200L
        const val DEFAULT_MAX_HOLD_MS: Long = 22_000L
        const val MIN_DIRECT_QUESTION_WORDS: Int = 4

        private val WHITESPACE_REGEX = Regex("""\s+""")
        private val WORD_REGEX = Regex("""[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?""")
        private val INSTANT_READBACK_REGEX = Regex(
            """(?i)\b(?:read\s+(?:it|that)\s+back|did\s+you\s+(?:catch|hear)\s+(?:all\s+of\s+)?(?:that|it|me|everything))\b""",
        )
        private val RADIO_OVER_STANDALONE_REGEX = Regex(
            """(?i)^(?:(?:hey|ok|okay|yo|hi)\s+)?over[\s.!?]*$""",
        )
        private val RADIO_OVER_PUNCTUATED_TAIL_REGEX = Regex(
            """(?i)^(.+?)[\s]*[,.:;!?-]+[\s]*over[\s.!?]*$""",
        )
        private val NON_PROWORD_OVER_BEFORE_REGEX = Regex(
            """(?i)\b(?:come|go|goes|went|run|ran|start|hand|look|talk|read|check|think|sleep|head|stop|pull|move|take|get|turn|bend|flip|roll|switch|pass|watch|step|lean|walk|drive|fly|jump|climb|cross|carry|bring|send|do|all|be|is|are|was|were|it's|that's|we're|not|never|almost|nearly|just|right|back|done|game|way|far|well|more)\s*[,.:;!?-]*\s*$""",
        )

        fun normalizeText(raw: String): String =
            raw.trim().replace(WHITESPACE_REGEX, " ")

        fun hasTrailingOverProword(transcript: String): Boolean {
            val cleaned = normalizeText(transcript)
            if (cleaned.isEmpty()) return false
            if (NoiseAndDismissGate.isDismissPhrase(cleaned)) return false
            if (RADIO_OVER_STANDALONE_REGEX.matches(cleaned)) return true
            val tail = RADIO_OVER_PUNCTUATED_TAIL_REGEX.matchEntire(cleaned) ?: return false
            val prefix = tail.groupValues[1].trim()
            if (prefix.isEmpty()) return true
            return !NON_PROWORD_OVER_BEFORE_REGEX.containsMatchIn(prefix)
        }

        fun stripTrailingOverProword(transcript: String): String {
            val cleaned = normalizeText(transcript)
            if (RADIO_OVER_STANDALONE_REGEX.matches(cleaned)) return ""
            val tail = RADIO_OVER_PUNCTUATED_TAIL_REGEX.matchEntire(cleaned) ?: return cleaned
            return tail.groupValues[1].trim().trimEnd(',', ';', ':').trim()
        }

        fun isInstantBypass(transcript: String): Boolean {
            val cleaned = normalizeText(transcript)
            if (cleaned.isEmpty()) return false
            if (INSTANT_READBACK_REGEX.containsMatchIn(cleaned)) return true
            val trimmed = cleaned.trimEnd('"', '\'', ')', ']')
            if (trimmed.endsWith("?")) {
                val words = WORD_REGEX.findAll(trimmed).count()
                if (words >= MIN_DIRECT_QUESTION_WORDS) return true
            }
            return false
        }

        fun mergeWithOverlapDedupe(existing: String, next: String): String {
            val a = normalizeText(existing)
            val b = normalizeText(next)
            if (a.isEmpty()) return b
            if (b.isEmpty()) return a
            val aWords = a.split(' ')
            val bWords = b.split(' ')
            val maxOverlap = minOf(6, aWords.size, bWords.size)
            for (k in maxOverlap downTo 1) {
                val tail = aWords.takeLast(k).joinToString(" ").lowercase(Locale.US).trim(',', '.', '?', '!')
                val head = bWords.take(k).joinToString(" ").lowercase(Locale.US).trim(',', '.', '?', '!')
                if (tail == head) {
                    val remainder = bWords.drop(k).joinToString(" ")
                    return if (remainder.isEmpty()) a else "$a $remainder"
                }
            }
            return "$a $b"
        }
    }
}
