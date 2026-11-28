import AVFoundation
import Foundation
import Speech
import VoiceFlowCore

/// Audio buffers stay in memory. On-device requests explicitly forbid server recognition.
final class AudioCapture {
    private let engine = AVAudioEngine()
    private let lock = NSLock()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var recognition: SFSpeechRecognitionTask?
    private var recognizer: SFSpeechRecognizer?
    private var converter: AVAudioConverter?
    private var outputFormat: AVAudioFormat?
    private var pcm = Data()
    private var text = ""
    private var final = false
    private var failure: Error?
    private var active = false
    private var tapInstalled = false
    private var local = true

    private func locked<T>(_ body: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return body() }

    func start(onDevice: Bool, locale: String, vocabulary: String,
               onLevel: @escaping (Double) -> Void, onFailure: @escaping (Error) -> Void) throws {
        guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else {
            throw FlowError.message("Grant Microphone permission in VoiceFlow Settings before dictating.")
        }
        local = onDevice
        if onDevice {
            guard SFSpeechRecognizer.authorizationStatus() == .authorized else {
                throw FlowError.message("Grant Speech Recognition permission for local mode first.")
            }
            guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: locale)),
                  recognizer.isAvailable, recognizer.supportsOnDeviceRecognition else {
                throw FlowError.message("On-device speech is unavailable for this Mac/language. Choose another language, or explicitly choose Cloud mode.")
            }
            self.recognizer = recognizer
            let request = SFSpeechAudioBufferRecognitionRequest()
            request.requiresOnDeviceRecognition = true
            request.shouldReportPartialResults = true
            request.addsPunctuation = true
            request.contextualStrings = vocabulary.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
            self.request = request
            recognition = recognizer.recognitionTask(with: request) { [weak self] result, error in
                guard let self else { return }
                let notify = self.locked { () -> Bool in
                    if let result { self.text = result.bestTranscription.formattedString; self.final = result.isFinal }
                    if let error, !self.final { self.failure = error }
                    return error != nil && self.active && !self.final
                }
                if notify { onFailure(FlowError.message("Local speech recognition stopped. Try another recording or supported language.")) }
            }
        }
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            cancel(); throw FlowError.message("No microphone input is available. Check macOS Sound settings.")
        }
        if !onDevice {
            guard let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16_000, channels: 1, interleaved: false),
                  let converter = AVAudioConverter(from: format, to: mono) else {
                cancel(); throw FlowError.message("This microphone format could not be converted for cloud transcription.")
            }
            outputFormat = mono; self.converter = converter
        }
        locked { active = true }
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            guard let self else { return }
            let isActive = self.locked { self.active }
            guard isActive else { return }
            var rms = 0.0
            if let samples = buffer.floatChannelData?[0], buffer.frameLength > 0 {
                for index in 0..<Int(buffer.frameLength) { let value = Double(samples[index]); rms += value * value }
                rms = sqrt(rms / Double(buffer.frameLength))
            }
            if onDevice { self.request?.append(buffer) }
            else if let converter = self.converter, let outputFormat = self.outputFormat,
                    let output = AVAudioPCMBuffer(pcmFormat: outputFormat,
                                                   frameCapacity: AVAudioFrameCount(Double(buffer.frameLength) * 16_000 / format.sampleRate + 32)) {
                var supplied = false
                var error: NSError?
                converter.convert(to: output, error: &error) { _, status in
                    if supplied { status.pointee = .noDataNow; return nil }
                    supplied = true; status.pointee = .haveData; return buffer
                }
                if let error { onFailure(error); return }
                if let samples = output.floatChannelData?[0] {
                    var chunk = Data(capacity: Int(output.frameLength) * 2)
                    for index in 0..<Int(output.frameLength) {
                        let sample = samples[index].isFinite ? samples[index] : 0
                        var value = Int16(max(-32767, min(32767, sample * 32767))).littleEndian
                        withUnsafeBytes(of: &value) { chunk.append(contentsOf: $0) }
                    }
                    self.locked { if self.active { self.pcm.append(chunk) } }
                }
            }
            onLevel(rms)
        }
        tapInstalled = true
        engine.prepare()
        do { try engine.start() }
        catch { cancel(); throw FlowError.message("The microphone could not start. Check permissions and input-device availability.") }
    }

    func stopInput() {
        locked { active = false }
        engine.stop()
        if tapInstalled { engine.inputNode.removeTap(onBus: 0); tapInstalled = false }
        request?.endAudio()
    }
    func finishLocal() async throws -> String {
        stopInput()
        recognition?.finish()
        for _ in 0..<80 {
            try Task.checkCancellation()
            let snapshot = locked { (final, failure, text) }
            if snapshot.0 { return snapshot.2.trimmingCharacters(in: .whitespacesAndNewlines) }
            if snapshot.1 != nil { throw FlowError.message("Local recognition could not finish. Please try again.") }
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        throw FlowError.message("The local speech recognizer did not finish in time. Please try again.")
    }
    func waveData() -> Data { locked { WAV.pcm16Mono(pcm) } }
    func cancel() {
        stopInput()
        recognition?.cancel()
        recognition = nil; request = nil; recognizer = nil
        converter = nil; outputFormat = nil
        locked { pcm.removeAll(keepingCapacity: false); text = ""; failure = nil; final = false }
    }
    deinit { cancel() }
}
