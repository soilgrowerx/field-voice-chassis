package io.soilgrowerx.fieldvoice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FieldVoiceCoreTest {
    @Test
    fun `stitches periodic 5-second chunks into one utterance`() {
        val asm = CadenceUtteranceAssembler()
        val d1 = asm.onFragment("Save a note about", nowMs = 0L)
        assertTrue(d1 is CadenceUtteranceAssembler.Decision.Buffered)
        assertNull(asm.flushIfDue(nowMs = 5_000L))

        val d2 = asm.onFragment("the north culvert grate", nowMs = 5_000L)
        assertTrue(d2 is CadenceUtteranceAssembler.Decision.Buffered)
        assertNull(asm.flushIfDue(nowMs = 10_000L))

        val d3 = asm.onFragment("grate replacement.", nowMs = 10_000L)
        assertTrue(d3 is CadenceUtteranceAssembler.Decision.Buffered)
        val flushed = asm.flushIfDue(nowMs = 16_300L)
        assertEquals("Save a note about the north culvert grate replacement.", flushed)
    }

    @Test
    fun `over proword dispatches immediately at 0ms without phrasal verb false positives`() {
        assertTrue(CadenceUtteranceAssembler.hasTrailingOverProword("Check the invoice, over."))
        assertEquals(
            "Check the invoice",
            CadenceUtteranceAssembler.stripTrailingOverProword("Check the invoice, over."),
        )
        assertFalse(CadenceUtteranceAssembler.hasTrailingOverProword("Ask him to come over."))
        assertFalse(CadenceUtteranceAssembler.hasTrailingOverProword("Let us start over."))
        assertFalse(CadenceUtteranceAssembler.hasTrailingOverProword("Over and out."))

        val asm = CadenceUtteranceAssembler()
        asm.onFragment("Log the drainage inspection.", nowMs = 1_000L)
        val flushed = asm.onFragment("Over.", nowMs = 4_000L)
        assertTrue(flushed is CadenceUtteranceAssembler.Decision.DispatchAssembled)
        assertEquals(
            "Log the drainage inspection.",
            (flushed as CadenceUtteranceAssembler.Decision.DispatchAssembled).utterance,
        )
    }

    @Test
    fun `direct questions bypass the stitch timer immediately`() {
        val asm = CadenceUtteranceAssembler()
        val dec = asm.onFragment("Did you catch all of that?", nowMs = 1_000L)
        assertTrue(dec is CadenceUtteranceAssembler.Decision.DispatchImmediate)
    }

    @Test
    fun `rolling context buffer enforces window and filters gated chunks`() {
        val buf = RollingContextBuffer(windowMs = 45_000L, maxChars = 1_600)
        buf.append("Filtered silence", timestampMs = 1_000L, engine = "media_gate_filtered_local")
        buf.append("um", timestampMs = 2_000L, engine = "local_stt")
        assertEquals(0, buf.size())

        buf.append("Old note outside window.", timestampMs = 1_000L, engine = "local_stt")
        buf.append("Recent note inside window.", timestampMs = 40_000L, engine = "local_stt")
        val ctx = buf.recentContext(nowMs = 50_000L)
        assertFalse(ctx.contains("Old note"))
        assertTrue(ctx.contains("Recent note"))
    }

    @Test
    fun `noise and dismiss gates handle RMS floor, bias words, and radio out`() {
        assertTrue(NoiseAndDismissGate.isLikelyHallucination("Check status.", peakRms = 400f))
        assertTrue(NoiseAndDismissGate.isLikelyHallucination("GlossaryWord.", peakRms = 2_000f, customBiasWords = setOf("glossaryword")))
        assertFalse(NoiseAndDismissGate.isLikelyHallucination("Check status.", peakRms = 2_000f))

        assertTrue(NoiseAndDismissGate.isDismissPhrase("Out."))
        assertTrue(NoiseAndDismissGate.isDismissPhrase("Over and out."))
        assertTrue(NoiseAndDismissGate.isDismissPhrase("That's all, thanks."))
        assertFalse(NoiseAndDismissGate.isDismissPhrase("Figure that out."))
        assertFalse(NoiseAndDismissGate.isDismissPhrase("Check it out."))
    }
}
