// swift-tools-version: 6.3
import PackageDescription

let package = Package(
    name: "apple_inference",
    platforms: [
        .macOS(.v26)
    ],
    targets: [
        .executableTarget(
            name: "apple_inference"
        )
    ]
)
