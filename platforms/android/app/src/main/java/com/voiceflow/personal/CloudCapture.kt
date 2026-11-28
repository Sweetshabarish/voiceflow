package com.voiceflow.personal

import android.content.Context
import android.media.MediaRecorder
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import java.io.File

/** Main-thread recorder. Transfers ownership of one temporary file to onAudio. */
class CloudCapture(
    private val context: Context,
    private val onAudio: (File) -> Unit,
    private val onError: (String) -> Unit,
    private val onLevel: (Float) -> Unit,
) {
    private val handler = Handler(Looper.getMainLooper())
    private var recorder: MediaRecorder? = null
    private var file: File? = null
    private var started = 0L
    private var lastVoice = 0L
    private var heardSpeech = false
    private var running = false

    @Suppress("DEPRECATION")
    fun start() {
        check(!running)
        val directory = File(context.cacheDir, "dictation").apply { mkdirs() }
        file = File.createTempFile("voiceflow-", ".m4a", directory)
        val value = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(context) else MediaRecorder()
        recorder = value
        try {
            value.setAudioSource(MediaRecorder.AudioSource.MIC)
            value.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            value.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            value.setAudioChannels(1)
            value.setAudioSamplingRate(44_100)
            value.setAudioEncodingBitRate(64_000)
            value.setMaxDuration(130_000)
            value.setMaxFileSize(23_000_000)
            value.setOutputFile(file!!.absolutePath)
            value.setOnErrorListener { _, _, _ -> fail("Microphone recording was interrupted. Please try again.") }
            value.setOnInfoListener { _, what, _ ->
                if (what == MediaRecorder.MEDIA_RECORDER_INFO_MAX_DURATION_REACHED ||
                    what == MediaRecorder.MEDIA_RECORDER_INFO_MAX_FILESIZE_REACHED) finish()
            }
            value.prepare()
            value.start()
            running = true
            started = SystemClock.elapsedRealtime()
            lastVoice = started
            heardSpeech = false
            handler.postDelayed(meter, 100)
        } catch (_: Exception) {
            cancel()
            throw IllegalStateException("Could not open the microphone. Check permission and close other recording apps.")
        }
    }

    private val meter = object : Runnable {
        override fun run() {
            if (!running) return
            val amplitude = try { recorder?.maxAmplitude ?: 0 } catch (_: Exception) {
                fail("Microphone disconnected. Please try again."); return
            }
            val now = SystemClock.elapsedRealtime()
            onLevel((amplitude / 10_000f).coerceIn(0f, 1f))
            if (amplitude >= 900) { heardSpeech = true; lastVoice = now }
            if (now - started >= 120_000 || (heardSpeech && now - lastVoice >= 2300 && now - started >= 1500)) {
                finish(); return
            }
            if (!heardSpeech && now - started >= 8000) {
                fail("No speech detected. Move closer to your microphone and try again."); return
            }
            handler.postDelayed(this, 100)
        }
    }

    fun finish() {
        if (!running) return
        running = false
        handler.removeCallbacks(meter)
        val value = recorder
        recorder = null
        val captured = file
        file = null
        try {
            value?.stop()
        } catch (_: Exception) {
            captured?.delete()
            onError("Recording was too short or interrupted. Try a longer sentence.")
            return
        } finally { try { value?.release() } catch (_: Exception) { } }
        if (captured == null || captured.length() == 0L) {
            captured?.delete()
            onError("No audio was recorded. Please try again.")
        } else onAudio(captured)
    }

    private fun fail(message: String) { cancel(); onError(message) }

    fun cancel() {
        running = false
        handler.removeCallbacks(meter)
        val value = recorder
        recorder = null
        try { value?.stop() } catch (_: Exception) { }
        try { value?.release() } catch (_: Exception) { }
        file?.delete()
        file = null
    }
}
