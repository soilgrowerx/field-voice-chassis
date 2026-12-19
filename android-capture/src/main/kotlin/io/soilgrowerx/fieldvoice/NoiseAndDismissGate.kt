package io.soilgrowerx.fieldvoice

import java.util.Locale

/**
 * Lightweight pre-dispatch gates for hands-free voice loops:
 * - RMS energy floor (drops silence and breath noise)
 * - Isolated noise / filler scrubber
 * - Closing / radio dismiss proword detection ("out", "over and out", "that's all")
 */
object NoiseAndDismissGate {
    const val DEFAULT_MIN_SPEECH_RMS: Float = 750f

    private val WHITESPACE_REGEX = Regex("""\s+""")
    private val WORD_REGEX = Regex("""[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?""")

    private val ISOLATED_NOISE_WORDS = setOf(
        "uh", "um", "hmm", "hm", "ah", "oh", "eh", "er", "mhm",
        "thank", "thanks", "you", "bye", "okay", "ok", "yeah", "yep",
    )

    private val DISMISS_CORE_REGEX = Regex(
        """(?i)^(?:""" +
            """that(?:'s|\s+is)\s+(?:all|it)(?:\s+(?:for\s+now|right\s+now))?(?:[\s,]+(?:thanks|thank\s+you|please))?|""" +
            """never\s*mind(?:[\s,]+(?:thanks|thank\s+you|please))?|""" +
            """stand\s+down(?:[\s,]+(?:please|now))?|""" +
            """dismiss(?:ed)?(?:[\s,]+(?:please|now))?|""" +
            """(?:all|we(?:'re|\s+are)|i(?:'m|\s+am))\s+(?:good|set|done)(?:\s+(?:for\s+now|right\s+now))?(?:[\s,]+(?:thanks|thank\s+you))?|""" +
            """over\s+and\s+out|""" +
            """out""" +
            """)$""",
    )

    fun isIsolatedNoise(transcript: String): Boolean {
        val cleaned = transcript.trim().replace(WHITESPACE_REGEX, " ")
            .trimEnd('.', ',', '!', '?', ';', ':')
            .trim()
            .lowercase(Locale.US)
        if (cleaned.isEmpty()) return true
        val words = WORD_REGEX.findAll(cleaned).map { it.value }.toList()
        if (words.isEmpty()) return true
        return words.size <= 2 && words.all { it in ISOLATED_NOISE_WORDS }
    }

    fun isLikelyHallucination(
        transcript: String,
        peakRms: Float? = null,
        minSpeechRms: Float = DEFAULT_MIN_SPEECH_RMS,
        customBiasWords: Set<String> = emptySet(),
    ): Boolean {
        if (peakRms != null && peakRms < minSpeechRms) return true
        if (isIsolatedNoise(transcript)) return true
        val words = WORD_REGEX.findAll(transcript.lowercase(Locale.US)).map { it.value }.toList()
        if (words.size == 1 && words[0] in customBiasWords) return true
        return false
    }

    fun isDismissPhrase(transcript: String): Boolean {
        val cleaned = transcript
            .replace('\u2019', '\'')
            .replace('\u2018', '\'')
            .trim()
            .replace(WHITESPACE_REGEX, " ")
            .trimEnd('.', ',', '!', '?', ';', ':')
            .trim()
        if (cleaned.isEmpty()) return false
        return DISMISS_CORE_REGEX.matches(cleaned)
    }
}
