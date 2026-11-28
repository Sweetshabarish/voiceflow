import AVFoundation
import Speech

/// Input tap stays active only during the visible, user-initiated session.
/// Buffers between dictations are discarded; only a current request collects audio.
final class AudioCapture: @unchecked Sendable {
    struct Meter { var hasSpeech: Bool; var lastVoice: Date; var error: String? }
    private let lock = NSLock()
    private var localRequest: SFSpeechAudioBufferRecognitionRequest?
    private var converter: AVAudioConverter?
    private var collectingCloud = false
    private var samples = Data()
    private var meter = Meter(hasSpeech: false, lastVoice: Date(), error: nil)

    func begin(local: SFSpeechAudioBufferRecognitionRequest?, cloud: Bool, format: AVAudioFormat) throws {
        lock.lock(); defer { lock.unlock() }
        localRequest = local
        collectingCloud = cloud
        samples = Data()
        meter = Meter(hasSpeech: false, lastVoice: Date(), error: nil)
        if cloud {
            guard let target = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000, channels: 1, interleaved: true),
                  let conversion = AVAudioConverter(from: format, to: target) else { throw VoiceError.message("This microphone format is unsupported.") }
            converter = conversion
        } else { converter = nil }
    }

    func append(_ buffer: AVAudioPCMBuffer) {
        lock.lock(); defer { lock.unlock() }
        guard localRequest != nil || collectingCloud else { return }
        if let values = buffer.floatChannelData?[0], buffer.frameLength > 0 {
            var energy: Float = 0
            for index in 0..<Int(buffer.frameLength) { energy += values[index] * values[index] }
            if sqrt(energy / Float(buffer.frameLength)) > 0.012 {
                meter.hasSpeech = true
                meter.lastVoice = Date()
            }
        }
        localRequest?.append(buffer)
        guard collectingCloud, let converter else { return }
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * 16_000 / buffer.format.sampleRate + 64)
        guard let output = AVAudioPCMBuffer(pcmFormat: converter.outputFormat, frameCapacity: capacity) else { return }
        var supplied = false
        var error: NSError?
        let status = converter.convert(to: output, error: &error) { _, state in
            if supplied { state.pointee = .noDataNow; return nil }
            supplied = true
            state.pointee = .haveData
            return buffer
        }
        guard status != .error else { meter.error = "Audio conversion failed. Try another microphone."; return }
        let chunk = output.audioBufferList.pointee.mBuffers
        if let bytes = chunk.mData {
            if samples.count + Int(chunk.mDataByteSize) <= 2_000_000 { samples.append(bytes.assumingMemoryBound(to: UInt8.self), count: Int(chunk.mDataByteSize)) }
            else { meter.error = "The recording reached its size limit." }
        }
    }

    func state() -> Meter { lock.lock(); defer { lock.unlock() }; return meter }
    func detach() -> Data {
        lock.lock(); defer { lock.unlock() }
        localRequest = nil; collectingCloud = false; converter = nil
        let output = samples; samples = Data(); return output
    }
}
