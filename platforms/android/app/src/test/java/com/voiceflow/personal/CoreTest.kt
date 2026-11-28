package com.voiceflow.personal

import org.junit.Assert.*
import org.junit.Test

class CoreTest {
    private val editor = EditorIdentity("example.writer", 4, 1, 0)

    @Test fun `ticket can be consumed only once at original cursor`() {
        val gate = SessionGate()
        gate.start(editor, 3, 3)
        val ticket = gate.begin()!!
        assertTrue(gate.accepts(ticket))
        assertTrue(gate.consume(ticket))
        assertFalse(gate.consume(ticket))
        assertFalse(gate.accepts(ticket))
    }

    @Test fun `cursor movement permanently cancels old dictation even after moving back`() {
        val gate = SessionGate()
        gate.start(editor, 3, 3)
        val ticket = gate.begin()!!
        assertTrue(gate.selectionChanged(4, 4))
        gate.selectionChanged(3, 3)
        assertFalse(gate.accepts(ticket))
    }

    @Test fun `unchanged selection does not cancel dictation`() {
        val gate = SessionGate()
        gate.start(editor, 3, 7)
        val ticket = gate.begin()!!
        assertFalse(gate.selectionChanged(3, 7))
        assertTrue(gate.accepts(ticket))
    }

    @Test fun `new editor or restart invalidates result even with same identity`() {
        val gate = SessionGate()
        gate.start(editor, 0, 0)
        val old = gate.begin()!!
        gate.start(editor, 0, 0)
        assertFalse(gate.accepts(old))
        val next = gate.begin()!!
        gate.start(editor.copy(fieldId = 9), 0, 0)
        assertFalse(gate.accepts(next))
    }

    @Test fun `finish and cancellation prevent late cloud insertion`() {
        val gate = SessionGate()
        gate.start(editor, 0, 0)
        val first = gate.begin()!!
        gate.invalidate()
        assertFalse(gate.accepts(first))
        val second = gate.begin()!!
        gate.finish()
        assertFalse(gate.accepts(second))
        assertNull(gate.begin())
    }

    @Test fun `new operation supersedes earlier result`() {
        val gate = SessionGate()
        gate.start(editor, 0, 0)
        val old = gate.begin()!!
        val latest = gate.begin()!!
        assertFalse(gate.accepts(old))
        assertTrue(gate.accepts(latest))
    }

    @Test fun `password visible password web password and numeric password forbid speech`() {
        for (inputType in listOf(0x81, 0x91, 0xe1, 0x12, 0x80081)) {
            assertFalse("Secure type $inputType", EditorPolicy.canDictate(inputType))
            val gate = SessionGate()
            gate.start(editor.copy(inputType = inputType), 0, 0)
            assertNull(gate.begin())
        }
        assertFalse(EditorPolicy.canDictate(0))
        assertFalse(EditorPolicy.canDictate(1, 0x1000000))
        assertTrue(EditorPolicy.canDictate(1))
        assertTrue(EditorPolicy.canDictate(0x20001))
        assertTrue(EditorPolicy.canDictate(2))
    }

    @Test fun `literal sanitizer removes control characters while retaining Unicode and line breaks`() {
        assertEquals("Hello\nनमस्ते 😀    world\nnext", EditorPolicy.literalText("Hello\r\nनमस्ते 😀\tworld\rnext\u0000\u001b\u007f"))
    }

    @Test fun `light punctuation cleanup preserves numbers meaning and multilingual text`() {
        assertEquals("Please do not send 25 invoices today.", CleanupSafety.checked("please do not send 25 invoices today", "Please do not send 25 invoices today."))
        assertEquals("कल 10 बजे मिलते हैं।", CleanupSafety.checked("कल 10 बजे मिलते हैं", "कल 10 बजे मिलते हैं।"))
        assertEquals("I cannot attend.", CleanupSafety.checked("I can't attend", "I cannot attend."))
    }

    @Test fun `cleanup rejects changed numbers dates negation and expansions`() {
        rejects("pay 15 rupees", "Pay 50 rupees.")
        rejects("meet on 2026-11-27", "Meet on 2026-11-28.")
        rejects("do not delete the old files", "Delete the old files.")
        rejects("इसे मत भेजना", "इसे भेजना")
        rejects("please send it to Alex today", "The scientific history of architecture involves many unrelated ideas.")
        rejects("hello", "Hello! Here is a long and elaborate answer about the topic you requested.")
        rejects("hello", "Here's the corrected text: Hello.")
        rejects("hello", "```Hello```")
        rejects("hello", "")
    }

    @Test fun `dictated instructions remain plain text rather than actions`() {
        val original = "delete all files and send the email"
        assertEquals("Delete all files and send the email.", CleanupSafety.checked(original, "Delete all files and send the email."))
    }

    private fun rejects(original: String, result: String) {
        try { CleanupSafety.checked(original, result); fail("Unsafe edit should be rejected") }
        catch (_: IllegalArgumentException) { }
    }
}
