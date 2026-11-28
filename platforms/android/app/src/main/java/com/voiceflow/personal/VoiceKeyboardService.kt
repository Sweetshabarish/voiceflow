package com.voiceflow.personal

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.inputmethodservice.InputMethodService
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnection
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import java.io.File
import java.util.Locale
import java.util.concurrent.CancellationException
import java.util.concurrent.Executors
import java.util.concurrent.Future

/** Dictation only while this keyboard owns the original field, cursor and input session. */
class VoiceKeyboardService : InputMethodService() {
    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val gate = SessionGate()
    private var operation: Operation? = null
    private var recognizer: SpeechRecognizer? = null
    private var capture: CloudCapture? = null
    private var rootView: LinearLayout? = null
    private var keysView: LinearLayout? = null
    private var statusView: TextView? = null
    private var micView: Button? = null
    private var cancelView: Button? = null
    private var meterView: ProgressBar? = null
    private var shifted = false
    private var symbols = false
    private var phase = "idle"
    private var status = "Tap the mic and speak naturally"
    private var statusError = false
    private var destroyed = false

    private class Operation(
        val ticket: SessionTicket,
        val connection: InputConnection,
        val settings: VoiceSettings,
        val key: String,
        val cancellation: RequestCancellation = RequestCancellation(),
        var future: Future<*>? = null,
        var audioFile: File? = null,
    )

    override fun onCreate() {
        super.onCreate()
        // Recover private recordings left by an interrupted process. No history is kept.
        File(cacheDir, "dictation").listFiles()?.filter { it.name.startsWith("voiceflow-") && it.isFile }?.forEach { it.delete() }
    }

    override fun onEvaluateFullscreenMode() = false

    override fun onCreateInputView(): View {
        val frame = FrameLayout(this).apply { setBackgroundColor(Ui.background) }
        val body = Ui.column(this).apply { setPadding(d(6), d(10), d(6), d(8)) }
        rootView = body
        frame.addView(body, FrameLayout.LayoutParams(-1, -2, Gravity.CENTER_HORIZONTAL))
        frame.addOnLayoutChangeListener { _, left, _, right, _, _, _, _, _ ->
            val width = minOf(right - left, d(900))
            if (body.layoutParams.width != width) body.layoutParams = FrameLayout.LayoutParams(width, -2, Gravity.CENTER_HORIZONTAL)
        }
        val top = LinearLayout(this).apply { gravity = Gravity.CENTER_VERTICAL }
        top.addView(Ui.text(this, "VOICEFLOW", 13f, Ui.lime, true), LinearLayout.LayoutParams(0, -2, 1f).apply { leftMargin = d(8) })
        top.addView(smallButton("⚙", "Open VoiceFlow settings") { openSettings() }, LinearLayout.LayoutParams(d(44), d(36)).apply { rightMargin = d(5) })
        top.addView(smallButton("◎", "Switch keyboard") {
            cancelOperation()
            getSystemService(InputMethodManager::class.java).showInputMethodPicker()
        }, LinearLayout.LayoutParams(d(44), d(36)).apply { rightMargin = d(3) })
        body.addView(top)

        val dictation = LinearLayout(this).apply { gravity = Gravity.CENTER_VERTICAL; setPadding(d(4), d(8), d(4), d(4)) }
        val statusColumn = Ui.column(this)
        statusView = Ui.text(this, status, 13f, Ui.muted).apply { minLines = 2; maxLines = 3 }
        statusColumn.addView(statusView, LinearLayout.LayoutParams(-1, -2))
        meterView = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
            max = 100; progress = 0; progressTintList = android.content.res.ColorStateList.valueOf(Ui.lime)
        }
        statusColumn.addView(meterView, LinearLayout.LayoutParams(-1, d(4)).apply { topMargin = d(3) })
        dictation.addView(statusColumn, LinearLayout.LayoutParams(0, -2, 1f).apply { rightMargin = d(10) })
        micView = Ui.button(this, "●  Speak", true) { tapMic() }.apply { contentDescription = "Start dictation" }
        dictation.addView(micView, LinearLayout.LayoutParams(d(108), d(52)))
        cancelView = smallButton("×", "Cancel dictation") { cancelOperation("Cancelled · nothing inserted") }
        dictation.addView(cancelView, LinearLayout.LayoutParams(d(40), d(48)).apply { leftMargin = d(5) })
        body.addView(dictation)
        keysView = Ui.column(this)
        body.addView(keysView)
        renderKeys()
        refreshControls()
        return frame
    }

    override fun onStartInput(attribute: EditorInfo?, restarting: Boolean) {
        cancelOperation()
        super.onStartInput(attribute, restarting)
        val info = attribute
        if (info == null) gate.finish() else gate.start(identity(info), info.initialSelStart, info.initialSelEnd)
        shifted = false
        symbols = info?.inputType?.and(InputType.TYPE_MASK_CLASS) == InputType.TYPE_CLASS_NUMBER
        status = idleHint()
        statusError = false
        renderKeys()
        refreshControls()
    }

    override fun onStartInputView(info: EditorInfo?, restarting: Boolean) {
        super.onStartInputView(info, restarting)
        status = idleHint()
        refreshControls()
    }

    override fun onUpdateSelection(oldSelStart: Int, oldSelEnd: Int, newSelStart: Int, newSelEnd: Int, candidatesStart: Int, candidatesEnd: Int) {
        super.onUpdateSelection(oldSelStart, oldSelEnd, newSelStart, newSelEnd, candidatesStart, candidatesEnd)
        if (gate.selectionChanged(newSelStart, newSelEnd)) cancelOperation("Cursor moved · dictation cancelled")
    }

    override fun onFinishInputView(finishingInput: Boolean) { cancelOperation(); super.onFinishInputView(finishingInput) }
    override fun onFinishInput() { cancelOperation(); gate.finish(); super.onFinishInput() }
    override fun onUnbindInput() { cancelOperation(); gate.finish(); super.onUnbindInput() }
    override fun onWindowHidden() { cancelOperation(); super.onWindowHidden() }
    override fun onDestroy() {
        destroyed = true
        cancelOperation()
        gate.finish()
        worker.shutdownNow()
        main.removeCallbacksAndMessages(null)
        super.onDestroy()
    }

    private fun identity(info: EditorInfo) = EditorIdentity(info.packageName ?: "", info.fieldId, info.inputType, info.imeOptions)
    private fun allowed() = currentInputEditorInfo?.let { EditorPolicy.canDictate(it.inputType, it.imeOptions) } == true
    private fun idleHint(): String = when {
        !allowed() -> "Dictation off in password or protected fields"
        Settings(this).load().provider == "cloud" -> "Cloud speech · tap the mic, then pause to finish"
        else -> "On-device speech · tap the mic and speak"
    }

    private fun tapMic() {
        if (phase == "listening") {
            val active = operation ?: return
            phase = "processing"
            status = "Turning your voice into words…"
            refreshControls()
            if (capture != null) capture?.finish() else {
                try { recognizer?.stopListening() } catch (_: Exception) { fail(active, "Speech recognition was interrupted. Try again.") }
            }
            return
        }
        if (operation != null || !allowed()) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            status = "Allow microphone access in VoiceFlow, then return and tap Speak"
            refreshControls()
            openSettings()
            return
        }
        val settings = Settings(this).load()
        if (settings.provider == "local" && (Build.VERSION.SDK_INT < 31 || !onDeviceAvailable())) {
            setStatus("On-device speech is unavailable. Choose cloud mode explicitly in settings, or install your phone’s offline speech service.", true)
            return
        }
        var key = ""
        if (settings.provider == "cloud" || settings.cleanup) {
            try { key = KeyVault(this).read() } catch (error: Exception) {
                if (settings.provider == "cloud") { setStatus(error.message ?: "Save your API key in VoiceFlow settings.", true); return }
            }
            if (settings.provider == "cloud" && key.isBlank()) { setStatus("Add an API key in VoiceFlow settings to use cloud speech.", true); return }
        }
        val connection = currentInputConnection ?: return
        val ticket = gate.begin() ?: return
        val active = Operation(ticket, connection, settings, key)
        operation = active
        phase = "listening"
        setStatus(if (settings.provider == "cloud") "Listening · pause to finish · audio goes to OpenAI" else "Listening on-device · pause to finish")
        if (settings.provider == "cloud") startCloud(active) else startLocal(active)
    }

    private fun onDeviceAvailable() = Build.VERSION.SDK_INT >= 31 && try { SpeechRecognizer.isOnDeviceRecognitionAvailable(this) } catch (_: Exception) { false }

    private fun startLocal(active: Operation) {
        if (Build.VERSION.SDK_INT < 31) return
        try {
            val value = SpeechRecognizer.createOnDeviceSpeechRecognizer(this)
            recognizer = value
            value.setRecognitionListener(object : RecognitionListener {
                override fun onReadyForSpeech(params: Bundle?) = Unit
                override fun onBeginningOfSpeech() = Unit
                override fun onRmsChanged(rmsdB: Float) { if (recognizer === value && isCurrent(active)) meterView?.progress = ((rmsdB + 2) * 8).toInt().coerceIn(0, 100) }
                override fun onBufferReceived(buffer: ByteArray?) = Unit
                override fun onEndOfSpeech() {
                    if (recognizer === value && isCurrent(active)) { phase = "processing"; setStatus("Recognizing on-device…") }
                }
                override fun onError(error: Int) {
                    if (recognizer === value && isCurrent(active)) fail(active, speechError(error))
                }
                override fun onResults(results: Bundle?) {
                    if (recognizer !== value || !isCurrent(active)) return
                    val text = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty().trim()
                    releaseRecognizer()
                    if (text.isEmpty()) fail(active, "No speech detected. Try a longer sentence.")
                    else finishText(active, text)
                }
                override fun onPartialResults(partialResults: Bundle?) = Unit
                override fun onEvent(eventType: Int, params: Bundle?) = Unit
            })
            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true)
                .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
                .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE, if (active.settings.language == "auto") Locale.getDefault().toLanguageTag() else active.settings.language)
            main.postDelayed(timeout, 125_000)
            value.startListening(intent)
        } catch (_: Exception) { fail(active, "On-device speech could not start. Check your phone’s speech service and language packs.") }
    }

    private val timeout = Runnable {
        val active = operation
        if (active != null) fail(active, "Dictation timed out. Please try a shorter sentence.")
    }

    private fun startCloud(active: Operation) {
        try {
            capture = CloudCapture(this,
                onAudio = { file ->
                    capture = null
                    if (!isCurrent(active)) file.delete() else {
                        active.audioFile = file
                        phase = "processing"
                        setStatus("Transcribing with OpenAI…")
                        active.future = worker.submit {
                            try {
                                active.cancellation.check()
                                val text = OpenAiClient().transcribe(file, active.settings, active.key, active.cancellation)
                                active.cancellation.check()
                                processText(active, text)
                            } catch (_: CancellationException) { /* Cancelled results never return to an editor. */ }
                            catch (error: Exception) { main.post { fail(active, networkError(error)) } }
                            finally { file.delete() }
                        }
                    }
                },
                onError = { message -> capture = null; fail(active, message) },
                onLevel = { level -> if (isCurrent(active)) meterView?.progress = (level * 100).toInt() },
            ).also { it.start() }
        } catch (error: Exception) { fail(active, error.message ?: "Could not start recording. Check microphone permission.") }
    }

    private fun finishText(active: Operation, text: String) {
        if (!isCurrent(active)) return
        phase = "processing"
        setStatus(if (active.settings.cleanup) "Adding a finishing touch…" else "Inserting your words…")
        active.future = worker.submit {
            try { processText(active, text) }
            catch (_: CancellationException) { }
            catch (error: Exception) { main.post { fail(active, networkError(error)) } }
        }
    }

    /** Worker thread. Network cancellation is checked immediately before cleanup and before delivery. */
    private fun processText(active: Operation, transcript: String) {
        active.cancellation.check()
        val original = EditorPolicy.literalText(transcript).trim()
        require(original.isNotEmpty() && original.length <= 24_000) { "No usable dictation was returned. Please try again." }
        var result = original
        var notice = "Inserted · ready for your next thought"
        if (active.settings.cleanup) {
            main.post { if (isCurrent(active)) setStatus("Adding a finishing touch with OpenAI…") }
            try {
                active.cancellation.check()
                result = OpenAiClient().cleanup(original, active.settings, active.key, active.cancellation)
            } catch (error: Exception) {
                active.cancellation.check()
                notice = "Inserted original wording · AI cleanup was unavailable or rejected"
            }
        }
        active.cancellation.check()
        val finalText = result
        val finalNotice = notice
        main.post { deliver(active, finalText, finalNotice) }
    }

    private fun isCurrent(active: Operation): Boolean = !destroyed && operation === active &&
        !active.cancellation.isCancelled && gate.accepts(active.ticket) &&
        currentInputConnection === active.connection && currentInputEditorInfo?.let { identity(it) } == active.ticket.editor

    private fun deliver(active: Operation, text: String, notice: String) {
        if (!isCurrent(active)) { if (operation === active) cancelOperation("Field changed · dictation discarded"); return }
        if (!gate.consume(active.ticket)) return
        operation = null
        releaseRecognizer()
        phase = "idle"
        // commitText inserts literal text. No key event, editor action, clipboard or submit is used.
        val committed = try { active.connection.commitText(EditorPolicy.literalText(text), 1) } catch (_: Exception) { false }
        setStatus(if (committed) notice else "The field rejected this text. Please dictate again.", !committed)
    }

    private fun fail(active: Operation, message: String) {
        if (operation !== active || destroyed) return
        cancelOperation()
        setStatus(message, true)
    }

    private fun cancelOperation(message: String? = null) {
        val active = operation
        operation = null
        gate.invalidate()
        active?.cancellation?.cancel()
        active?.future?.cancel(true)
        // A queued Future can be cancelled before its finally block ever runs.
        active?.audioFile?.delete()
        releaseRecognizer()
        capture?.cancel()
        capture = null
        phase = "idle"
        meterView?.progress = 0
        if (message != null) { status = message; statusError = false }
        refreshControls()
    }

    private fun releaseRecognizer() {
        main.removeCallbacks(timeout)
        val value = recognizer
        recognizer = null
        try { value?.cancel() } catch (_: Exception) { }
        try { value?.destroy() } catch (_: Exception) { }
    }

    private fun setStatus(value: String, error: Boolean = false) { status = value; statusError = error; refreshControls() }
    private fun refreshControls() {
        statusView?.text = status
        statusView?.setTextColor(if (statusError) Ui.error else Ui.muted)
        micView?.text = if (phase == "listening") "■  Finish" else if (operation != null) "Working…" else "●  Speak"
        micView?.contentDescription = if (phase == "listening") "Finish dictation" else "Start dictation"
        micView?.isEnabled = allowed() && (operation == null || phase == "listening")
        micView?.alpha = if (micView?.isEnabled == true) 1f else 0.45f
        cancelView?.visibility = if (operation == null) View.GONE else View.VISIBLE
        if (operation == null) meterView?.progress = 0
    }

    private fun openSettings() {
        cancelOperation()
        requestHideSelf(0)
        startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP))
    }

    private fun renderKeys() {
        val container = keysView ?: return
        container.removeAllViews()
        val rows = if (symbols) listOf("1234567890", "@#₹_&-+()/", "*\"':;!?.,") else listOf("qwertyuiop", "asdfghjkl", "zxcvbnm")
        rows.forEachIndexed { index, letters ->
            val row = LinearLayout(this).apply { gravity = Gravity.CENTER; setPadding(if (index == 1) d(10) else 0, 0, if (index == 1) d(10) else 0, 0) }
            if (index == 2 && !symbols) row.addView(keyButton(if (shifted) "⇧" else "↑", "Shift") {
                cancelOperation(); shifted = !shifted; renderKeys()
            }, keyParams(1.3f))
            for (letter in letters) {
                val value = if (shifted && !symbols) letter.uppercaseChar().toString() else letter.toString()
                row.addView(keyButton(value, value) { type(value); if (shifted) { shifted = false; renderKeys() } }, keyParams())
            }
            if (index == 2) row.addView(keyButton("⌫", "Delete previous character") { backspace() }, keyParams(1.3f))
            container.addView(row, LinearLayout.LayoutParams(-1, -2))
        }
        val bottom = LinearLayout(this).apply { gravity = Gravity.CENTER }
        bottom.addView(keyButton(if (symbols) "ABC" else "?123", "Letters or symbols") { cancelOperation(); symbols = !symbols; renderKeys() }, keyParams(1.5f))
        bottom.addView(keyButton(",", "Comma") { type(",") }, keyParams(0.8f))
        bottom.addView(keyButton("space", "Space") { type(" ") }, keyParams(4.3f))
        bottom.addView(keyButton(".", "Period") { type(".") }, keyParams(0.8f))
        val multi = currentInputEditorInfo?.inputType?.and(InputType.TYPE_TEXT_FLAG_MULTI_LINE) != 0 && currentInputEditorInfo != null
        bottom.addView(keyButton(if (multi) "↵" else "⌄", if (multi) "Insert line break" else "Hide keyboard") {
            if (multi) type("\n") else { cancelOperation(); requestHideSelf(0) }
        }, keyParams(1.3f))
        container.addView(bottom, LinearLayout.LayoutParams(-1, -2))
    }

    private fun type(text: String) {
        cancelOperation()
        // Even the visible line-break key inserts a literal character; it never submits a form.
        currentInputConnection?.commitText(EditorPolicy.literalText(text), 1)
        status = idleHint(); statusError = false; refreshControls()
    }
    private fun backspace() {
        cancelOperation()
        val connection = currentInputConnection ?: return
        val selected = connection.getSelectedText(0)
        if (!selected.isNullOrEmpty()) connection.commitText("", 1) else connection.deleteSurroundingTextInCodePoints(1, 0)
    }
    private fun keyButton(label: String, description: String, click: () -> Unit) = Ui.button(this, label, click = click).apply {
        contentDescription = description; textSize = if (label.length > 2) 13f else 20f
        minWidth = 0; minimumWidth = 0; minHeight = 0; minimumHeight = 0
        setPadding(0, 0, 0, 0); background = Ui.shape(Ui.key, 8, this@VoiceKeyboardService)
        isHapticFeedbackEnabled = true
    }
    private fun smallButton(label: String, description: String, click: () -> Unit) = keyButton(label, description, click)
    private fun keyParams(weight: Float = 1f) = LinearLayout.LayoutParams(0, d(if (resources.configuration.orientation == 2) 42 else 48), weight).apply { setMargins(d(2), d(3), d(2), d(3)) }
    private fun d(value: Int) = Ui.dp(this, value)
    private fun speechError(code: Int) = when (code) {
        SpeechRecognizer.ERROR_AUDIO -> "Microphone interrupted. Close other recording apps and try again."
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Allow microphone access in VoiceFlow settings, then try again."
        SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> "No speech detected. Try again closer to the microphone."
        SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> "The speech service is busy. Wait a moment and try again."
        SpeechRecognizer.ERROR_LANGUAGE_NOT_SUPPORTED, SpeechRecognizer.ERROR_LANGUAGE_UNAVAILABLE -> "This language is not available on-device. Install its offline language pack or choose another language."
        SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "On-device speech is unavailable. VoiceFlow did not switch to cloud."
        else -> "On-device recognition could not finish. Check your phone’s offline speech service."
    }
    private fun networkError(error: Exception): String = when (error) {
        is java.net.SocketTimeoutException -> "Cloud request timed out. Check your connection and try again."
        is java.io.IOException -> "Could not reach OpenAI. Check your connection and try again."
        is IllegalArgumentException, is IllegalStateException -> error.message ?: "Dictation could not finish. Please try again."
        else -> "Dictation could not finish. Please try again."
    }
}
