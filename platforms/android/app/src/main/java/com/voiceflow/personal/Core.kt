package com.voiceflow.personal

import java.util.Locale

/** Pure policy used by both the IME and JVM tests. */
object EditorPolicy {
    fun canDictate(inputType: Int, imeOptions: Int = 0): Boolean {
        if (inputType == 0 || imeOptions and 0x1000000 != 0) return false
        val kind = inputType and 0x0f
        val variation = inputType and 0x0ff0
        return !((kind == 1 && variation in setOf(0x80, 0x90, 0xe0)) ||
            (kind == 2 && variation == 0x10))
    }

    fun literalText(text: String): String = text.replace("\r\n", "\n").replace('\r', '\n')
        .replace("\t", "    ").filter { it == '\n' || (it.code >= 32 && it.code != 127) }
}

data class EditorIdentity(val packageName: String, val fieldId: Int, val inputType: Int, val imeOptions: Int)
data class SessionTicket(val epoch: Long, val serial: Long, val editor: EditorIdentity, val start: Int, val end: Int)

/** Runs on the IME main thread. A ticket can be committed exactly once. */
class SessionGate {
    private var epoch = 0L
    private var serial = 0L
    private var editor: EditorIdentity? = null
    private var selection = -1 to -1
    private var active: SessionTicket? = null

    fun start(editor: EditorIdentity, start: Int, end: Int) {
        invalidate()
        epoch++
        this.editor = editor
        selection = start to end
    }
    fun begin(): SessionTicket? {
        val current = editor ?: return null
        if (!EditorPolicy.canDictate(current.inputType, current.imeOptions)) return null
        return SessionTicket(epoch, ++serial, current, selection.first, selection.second).also { active = it }
    }
    fun selectionChanged(start: Int, end: Int): Boolean {
        val changed = selection != (start to end)
        selection = start to end
        if (changed && active != null) { invalidate(); return true }
        return false
    }
    fun accepts(ticket: SessionTicket): Boolean = active == ticket && ticket.epoch == epoch &&
        ticket.editor == editor && selection == (ticket.start to ticket.end)
    fun consume(ticket: SessionTicket): Boolean {
        if (!accepts(ticket)) return false
        active = null
        return true
    }
    fun invalidate() { serial++; active = null }
    fun finish() { invalidate(); epoch++; editor = null; selection = -1 to -1 }
}

object CleanupSafety {
    private val numbers = Regex("[+-]?\\d+(?:[.,:/-]\\d+)*%?")
    private val negation = Regex("\\b(?:no|not|never|without|neither|nor)\\b|नहीं|मत|இல்லை", RegexOption.IGNORE_CASE)
    private val contractions = Regex("\\b(?:cannot|can't|won't|shan't|\\w+n't)\\b", RegexOption.IGNORE_CASE)
    private val words = Regex("[\\p{L}\\p{N}]+")

    fun checked(original: String, edited: String): String {
        val result = EditorPolicy.literalText(edited).trim()
        require(result.isNotEmpty() && result.length <= 24_000) { "Cleanup returned no usable text." }
        require(!result.startsWith("```")) { "Cleanup returned formatting instead of dictation." }
        require(numbers.findAll(original).map { it.value }.toList() == numbers.findAll(result).map { it.value }.toList()) {
            "Cleanup changed a number."
        }
        fun negatives(value: String) = negation.findAll(contractions.replace(value.replace('’', '\''), " not "))
            .map { it.value.lowercase(Locale.ROOT) }.groupingBy { it }.eachCount()
        require(negatives(original) == negatives(result)) { "Cleanup changed a negation." }
        val source = words.findAll(original.lowercase(Locale.ROOT)).map { it.value }.toList()
        val output = words.findAll(result.lowercase(Locale.ROOT)).map { it.value }.toList()
        require(output.size <= source.size * 2 + 5 && output.size >= source.size / 2) { "Cleanup changed too much wording." }
        val sourceSet = source.toSet()
        if (source.size >= 5) require(output.count { it in sourceSet }.toDouble() / source.size >= 0.55) {
            "Cleanup changed too much content."
        }
        val labels = Regex("^(?:here(?:'s| is)|corrected(?: text| dictation)?\\s*:|output\\s*:|sure[,!])", RegexOption.IGNORE_CASE)
        require(!labels.containsMatchIn(result) || labels.containsMatchIn(original)) { "Cleanup added commentary." }
        return result
    }
}
