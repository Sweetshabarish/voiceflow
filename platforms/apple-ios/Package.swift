// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "VoiceFlowShared",
    platforms: [.iOS(.v17), .macOS(.v13)],
    products: [.library(name: "VoiceFlowShared", targets: ["VoiceFlowShared"])],
    targets: [
        .target(name: "VoiceFlowShared", path: "Shared"),
        .testTarget(name: "VoiceFlowSharedTests", dependencies: ["VoiceFlowShared"], path: "Tests")
    ]
)
