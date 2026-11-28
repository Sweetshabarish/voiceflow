// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "VoiceFlowMac",
    platforms: [.macOS(.v14)],
    products: [.library(name: "VoiceFlowCore", targets: ["VoiceFlowCore"])],
    targets: [
        .target(name: "VoiceFlowCore", path: "Sources/VoiceFlowCore"),
        .testTarget(name: "VoiceFlowCoreTests", dependencies: ["VoiceFlowCore"], path: "Tests/VoiceFlowCoreTests")
    ],
    swiftLanguageVersions: [.v5]
)
