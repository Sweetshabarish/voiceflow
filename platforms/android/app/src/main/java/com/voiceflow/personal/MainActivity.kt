package com.voiceflow.personal

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.provider.Settings as SystemSettings
import android.speech.SpeechRecognizer
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast

class MainActivity : Activity() {
    private lateinit var preferences: Settings
    private lateinit var vault: KeyVault
    private lateinit var permissionStatus: TextView
    private lateinit var keyboardStatus: TextView
    private lateinit var localStatus: TextView
    private lateinit var keyStatus: TextView
    private lateinit var privacyStatus: TextView
    private lateinit var provider: Spinner
    private lateinit var cleanup: Switch
    private lateinit var language: Spinner
    private lateinit var apiKey: EditText
    private lateinit var speechModel: EditText
    private lateinit var cleanupModel: EditText
    private lateinit var vocabulary: EditText
    private val languages = listOf("auto", "en", "hi", "ta", "te", "kn", "ml", "bn", "mr", "gu", "es", "fr", "de", "pt", "ja", "ko", "zh", "ar")
    private val languageLabels = listOf("Automatic / device language", "English", "Hindi", "Tamil", "Telugu", "Kannada", "Malayalam", "Bengali", "Marathi", "Gujarati", "Spanish", "French", "German", "Portuguese", "Japanese", "Korean", "Chinese", "Arabic")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        preferences = Settings(this)
        vault = KeyVault(this)
        val saved = preferences.load()
        window.statusBarColor = Ui.background
        window.navigationBarColor = Ui.background
        if (Build.VERSION.SDK_INT >= 30) window.setDecorFitsSystemWindows(false)
        val outer = FrameLayout(this).apply { setBackgroundColor(Ui.background) }
        val scroll = ScrollView(this).apply { isFillViewport = true; clipToPadding = false }
        val body = Ui.column(this).apply { setPadding(d(22), d(24), d(22), d(36)) }
        scroll.addView(body, FrameLayout.LayoutParams(-1, -2))
        outer.addView(scroll, FrameLayout.LayoutParams(-1, -1, Gravity.TOP or Gravity.CENTER_HORIZONTAL))
        outer.addOnLayoutChangeListener { _, left, _, right, _, _, _, _, _ ->
            val width = minOf(right - left, d(720))
            if (scroll.layoutParams.width != width) scroll.layoutParams = FrameLayout.LayoutParams(width, -1, Gravity.TOP or Gravity.CENTER_HORIZONTAL)
        }
        if (Build.VERSION.SDK_INT >= 30) outer.setOnApplyWindowInsetsListener { view, insets ->
            val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }
        setContentView(outer)

        val brand = LinearLayout(this).apply { gravity = Gravity.CENTER_VERTICAL }
        brand.addView(ImageView(this).apply { setImageResource(R.drawable.ic_voiceflow); contentDescription = "VoiceFlow" }, LinearLayout.LayoutParams(d(52), d(52)))
        brand.addView(Ui.text(this, "VoiceFlow", 26f, bold = true), LinearLayout.LayoutParams(-2, -2).apply { leftMargin = d(14) })
        body.addView(brand)
        add(body, Ui.text(this, "Your words.\nA little more effortless.", 32f, bold = true), 24)
        add(body, Ui.text(this, "Tap the mic in your keyboard. Speak naturally. Your words appear right where you’re writing.", 17f, Ui.muted), 12)

        val setup = card(body, "01  Make room for your voice")
        permissionStatus = Ui.text(this, "", 14f, Ui.muted)
        add(setup, permissionStatus, 12)
        add(setup, Ui.button(this, "Allow microphone", true) {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) toast("Microphone permission is already enabled.")
            else requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 11)
        }, 10)
        keyboardStatus = Ui.text(this, "", 14f, Ui.muted)
        add(setup, keyboardStatus, 18)
        add(setup, Ui.button(this, "Enable VoiceFlow keyboard") { startActivity(Intent(SystemSettings.ACTION_INPUT_METHOD_SETTINGS)) }, 10)
        add(setup, Ui.button(this, "Choose your keyboard") { getSystemService(InputMethodManager::class.java).showInputMethodPicker() }, 8)
        add(setup, Ui.text(this, "Android will show its standard keyboard privacy warning. VoiceFlow saves no typing history. Cloud features send only your recorded audio or dictation text when you explicitly use them.", 13f, Ui.muted), 12)

        val speech = card(body, "02  Choose how to transcribe")
        provider = spinner(listOf("On-device · private", "OpenAI cloud · API key required"), if (saved.provider == "cloud") 1 else 0)
        add(speech, provider, 12)
        localStatus = Ui.text(this, "", 14f, Ui.muted)
        add(speech, localStatus, 8)
        add(speech, Ui.text(this, "Dictation language", 14f, bold = true), 18)
        language = spinner(languageLabels, languages.indexOf(saved.language).coerceAtLeast(0))
        add(speech, language, 8)
        add(speech, Ui.text(this, "On-device availability depends on Android 12+, your phone’s speech service, and installed language packs. It never silently switches to cloud. Automatic uses your device language on-device; cloud detects the language.", 13f, Ui.muted), 10)

        val polish = card(body, "03  A finishing touch")
        cleanup = Switch(this).apply {
            setText(R.string.cloud_cleanup_label); textSize = 16f; setTextColor(Ui.text)
            isChecked = saved.cleanup; setPadding(0, d(12), 0, d(12))
        }
        add(polish, cleanup, 4)
        add(polish, Ui.text(this, "Optional punctuation and light grammar edits. Sends the transcript to OpenAI, even when speech recognition stays on-device. Original wording is used if cleanup fails a safety check. Local AI cleanup is not included on Android.", 13f, Ui.muted), 6)
        privacyStatus = Ui.text(this, "", 14f, Ui.lime)
        add(polish, privacyStatus, 14)
        provider.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) = refreshPrivacy()
            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        }
        cleanup.setOnCheckedChangeListener { _, _ -> refreshPrivacy() }

        val cloud = card(body, "Your cloud connection")
        add(cloud, Ui.text(this, "A personal OpenAI API key is needed for cloud features. API usage is billed separately from a ChatGPT subscription.", 13f, Ui.muted), 10)
        apiKey = field("Paste API key to save or replace", "", password = true)
        apiKey.isSaveEnabled = false
        apiKey.importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
        apiKey.imeOptions = EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING or EditorInfo.IME_ACTION_DONE
        add(cloud, apiKey, 14)
        keyStatus = Ui.text(this, "", 13f, Ui.muted)
        add(cloud, keyStatus, 8)
        add(cloud, Ui.button(this, "Remove saved API key") {
            try { vault.clear(); apiKey.text.clear(); refreshStatus(); toast("Saved API key removed.") }
            catch (error: Exception) { toast(error.message ?: "Could not remove the saved API key.") }
        }, 10)
        add(cloud, Ui.text(this, "Speech model", 14f, bold = true), 18)
        speechModel = field("Speech model", saved.speechModel)
        add(cloud, speechModel, 8)
        add(cloud, Ui.text(this, "Cleanup model", 14f, bold = true), 14)
        cleanupModel = field("Cleanup model", saved.cleanupModel)
        add(cloud, cleanupModel, 8)
        add(cloud, Ui.text(this, "Names & vocabulary", 14f, bold = true), 14)
        vocabulary = field("Names you say often", saved.vocabulary, multiline = true)
        add(cloud, vocabulary, 8)
        add(cloud, Ui.text(this, "The API key is encrypted with Android Keystore. Audio is kept only in private temporary storage, then deleted after recognition or cancellation. Requests go directly to api.openai.com over HTTPS.", 13f, Ui.muted), 12)
        add(body, Ui.button(this, "Save preferences", true) { save() }, 20)

        val tryIt = card(body, "Give it a try")
        add(tryIt, Ui.text(this, "Choose VoiceFlow, tap below, then tap the mic. Pause to finish, or tap the mic again. Text is inserted without sending your message.", 14f, Ui.muted), 10)
        add(tryIt, field("What’s on your mind?", "", multiline = true).apply {
            minLines = 3; inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
        }, 12)
        add(body, Ui.text(this, "Made for your phone and tablet.\nMicrophone access starts only when you tap the mic. Password and protected fields keep dictation off.", 13f, Ui.muted).apply { gravity = Gravity.CENTER }, 24)
        refreshStatus()
        refreshPrivacy()
    }

    override fun onResume() { super.onResume(); if (::permissionStatus.isInitialized) refreshStatus() }
    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        refreshStatus()
        if (requestCode == 11 && grantResults.firstOrNull() != PackageManager.PERMISSION_GRANTED) {
            toast("Microphone permission is needed only for dictation. You can enable it in Android app settings.")
        }
    }

    private fun refreshStatus() {
        permissionStatus.text = if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) "✓ Microphone permission enabled · never records automatically" else "Step 1 · Allow microphone access for dictation"
        val enabled = getSystemService(InputMethodManager::class.java).enabledInputMethodList.any { it.packageName == packageName }
        keyboardStatus.text = if (enabled) "✓ VoiceFlow keyboard enabled · choose it when writing" else "Step 2 · Enable VoiceFlow, then choose it as your keyboard"
        val local = Build.VERSION.SDK_INT >= 31 && try { SpeechRecognizer.isOnDeviceRecognitionAvailable(this) } catch (_: Exception) { false }
        localStatus.text = if (local) "✓ On-device speech service available. Language support may vary." else "On-device speech is unavailable on this device. Choose explicit cloud mode, or install an on-device speech service/language pack if your phone supports it."
        localStatus.setTextColor(if (local) Ui.lime else Ui.muted)
        keyStatus.text = if (vault.hasKey()) "✓ API key saved securely · its value is never displayed" else "No API key saved · on-device mode works without one"
    }

    private fun refreshPrivacy() {
        if (!::privacyStatus.isInitialized) return
        privacyStatus.text = when {
            provider.selectedItemPosition == 1 && cleanup.isChecked -> "Cloud enabled: audio for recognition, then text for AI cleanup."
            provider.selectedItemPosition == 1 -> "Cloud enabled: recorded audio is sent for recognition."
            cleanup.isChecked -> "Speech stays on-device. Dictation text is sent for AI cleanup."
            else -> "Fully on-device: no VoiceFlow cloud requests."
        }
    }

    private fun save() {
        try {
            val value = VoiceSettings(
                provider = if (provider.selectedItemPosition == 1) "cloud" else "local",
                cleanup = cleanup.isChecked,
                language = languages[language.selectedItemPosition],
                speechModel = speechModel.text.toString().trim(),
                cleanupModel = cleanupModel.text.toString().trim(),
                vocabulary = vocabulary.text.toString().trim(),
            )
            val newKey = apiKey.text.toString().trim()
            require((value.provider != "cloud" && !value.cleanup) || newKey.isNotEmpty() || vault.hasKey()) { "Add an API key before enabling cloud features." }
            if (newKey.isNotEmpty()) vault.save(newKey)
            preferences.save(value)
            apiKey.text.clear()
            refreshStatus()
            toast("Preferences saved. Open your keyboard and tap the mic.")
        } catch (error: Exception) { toast(error.message ?: "Could not save preferences.") }
    }

    private fun spinner(items: List<String>, selected: Int) = Spinner(this).apply {
        adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, items)
        setSelection(selected); minimumHeight = d(48)
        background = Ui.shape(Ui.key, 12, this@MainActivity)
    }
    private fun field(hintText: String, value: String, password: Boolean = false, multiline: Boolean = false) = EditText(this).apply {
        hint = hintText; setText(value); textSize = 15f; setTextColor(Ui.text); setHintTextColor(Ui.muted)
        background = Ui.shape(Ui.key, 12, this@MainActivity); setPadding(d(14), d(12), d(14), d(12))
        inputType = when {
            password -> InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            multiline -> InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
            else -> InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
        }
        if (!multiline) setSingleLine(true)
        maxLines = if (multiline) 6 else 1
        if (multiline) minLines = 2
        typeface = Typeface.create("sans-serif", Typeface.NORMAL)
    }
    private fun card(parent: LinearLayout, title: String): LinearLayout = Ui.column(this).also {
        it.background = Ui.shape(Ui.panel, 22, this); it.setPadding(d(20), d(20), d(20), d(20))
        add(parent, it, 20); it.addView(Ui.text(this, title, 18f, bold = true))
    }
    private fun add(parent: LinearLayout, child: View, top: Int = 0) = parent.addView(child, LinearLayout.LayoutParams(-1, -2).apply { topMargin = d(top) })
    private fun d(value: Int) = Ui.dp(this, value)
    private fun toast(value: String) = Toast.makeText(this, value, Toast.LENGTH_LONG).show()
}
