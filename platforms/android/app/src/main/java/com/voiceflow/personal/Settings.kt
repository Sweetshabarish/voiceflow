package com.voiceflow.personal

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class VoiceSettings(
    val provider: String = "local",
    val cleanup: Boolean = false,
    val language: String = "auto",
    val speechModel: String = "gpt-transcribe",
    val cleanupModel: String = "gpt-6.1-terra",
    val vocabulary: String = "VoiceFlow, ChatGPT, Claude",
)

class Settings(context: Context) {
    private val prefs = context.getSharedPreferences("voiceflow_settings", Context.MODE_PRIVATE)
    fun load() = VoiceSettings(
        provider = if (prefs.getString("provider", "local") == "cloud") "cloud" else "local",
        cleanup = prefs.getBoolean("cleanup", false),
        language = prefs.getString("language", "auto") ?: "auto",
        speechModel = prefs.getString("speech_model", "gpt-transcribe") ?: "gpt-transcribe",
        cleanupModel = prefs.getString("cleanup_model", "gpt-6.1-terra") ?: "gpt-6.1-terra",
        vocabulary = prefs.getString("vocabulary", "VoiceFlow, ChatGPT, Claude") ?: "",
    )
    fun save(value: VoiceSettings) {
        require(value.provider in setOf("local", "cloud"))
        val model = Regex("[A-Za-z0-9_.-]{1,100}")
        require(model.matches(value.speechModel) && model.matches(value.cleanupModel)) { "Enter valid model names." }
        prefs.edit().putString("provider", value.provider).putBoolean("cleanup", value.cleanup)
            .putString("language", value.language).putString("speech_model", value.speechModel)
            .putString("cleanup_model", value.cleanupModel).putString("vocabulary", value.vocabulary.take(2000)).apply()
    }
}

/** AES-GCM ciphertext in private preferences; AES key never leaves Android Keystore. */
class KeyVault(context: Context) {
    private val prefs = context.getSharedPreferences("voiceflow_secret", Context.MODE_PRIVATE)
    private val alias = "VoiceFlow.OpenAI.v1"
    private fun secret(create: Boolean): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val saved = store.getKey(alias, null) as? SecretKey
        if (saved != null) return saved
        require(create) { "Saved key is unavailable. Save your API key again." }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256).setRandomizedEncryptionRequired(true).build())
        }.generateKey()
    }
    fun hasKey(): Boolean = prefs.contains("ciphertext")
    fun save(value: String) {
        val key = value.trim()
        require(key.isNotEmpty() && key.length <= 1024 && key.all { it.code in 33..126 }) { "Paste a valid API key without spaces." }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secret(true))
        val encrypted = cipher.doFinal(key.toByteArray(Charsets.UTF_8))
        check(prefs.edit().putString("iv", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString("ciphertext", Base64.encodeToString(encrypted, Base64.NO_WRAP)).commit()) { "Could not save API key." }
    }
    fun read(): String {
        val encoded = prefs.getString("ciphertext", null) ?: return ""
        try {
            val iv = Base64.decode(prefs.getString("iv", ""), Base64.NO_WRAP)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, secret(false), GCMParameterSpec(128, iv))
            return String(cipher.doFinal(Base64.decode(encoded, Base64.NO_WRAP)), Charsets.UTF_8)
        } catch (_: Exception) {
            throw IllegalStateException("Saved API key cannot be unlocked. Open VoiceFlow and save it again.")
        }
    }
    fun clear() { check(prefs.edit().clear().commit()) { "Could not remove the saved API key. Try again." } }
}
