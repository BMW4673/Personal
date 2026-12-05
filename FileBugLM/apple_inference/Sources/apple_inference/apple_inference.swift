import Foundation
import FoundationModels

struct RequestPayload: Codable {
    var prompt: String
    var instructions: String?
    var model: String?
}

struct ResponsePayload: Codable {
    var response: String
    var model: String
}

@main
struct AppleInference {
    static func main() async {
        let args = CommandLine.arguments

        guard SystemLanguageModel.default.availability == .available else {
            fputs("Error: Apple Intelligence is unavailable on this device.\n", stderr)
            exit(1)
        }

        var prompt = ""
        var instructions: String? = nil
        var jsonMode = false

        if args.contains("--json") {
            jsonMode = true
            let data = FileHandle.standardInput.readDataToEndOfFile()
            if let payload = try? JSONDecoder().decode(RequestPayload.self, from: data) {
                prompt = payload.prompt
                instructions = payload.instructions
            } else if let str = String(data: data, encoding: .utf8), !str.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                prompt = str.trimmingCharacters(in: .whitespacesAndNewlines)
            }
        } else if args.count > 1 {
            prompt = args[1]
            instructions = args.count > 2 ? args[2] : nil
        } else {
            let data = FileHandle.standardInput.readDataToEndOfFile()
            if let str = String(data: data, encoding: .utf8), !str.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                prompt = str.trimmingCharacters(in: .whitespacesAndNewlines)
            } else {
                prompt = "Hello from Apple Intelligence."
            }
        }

        do {
            let session: LanguageModelSession
            if let instructions = instructions, !instructions.isEmpty {
                session = LanguageModelSession(model: SystemLanguageModel.default, instructions: instructions)
            } else {
                session = LanguageModelSession()
            }

            let response = try await session.respond(to: prompt)
            let resultText = response.content.trimmingCharacters(in: .whitespacesAndNewlines)

            if jsonMode {
                let resp = ResponsePayload(response: resultText, model: "apple-intelligence")
                if let jsonData = try? JSONEncoder().encode(resp), let jsonStr = String(data: jsonData, encoding: .utf8) {
                    print(jsonStr)
                } else {
                    print("{\"response\": \(resultText.debugDescription), \"model\": \"apple-intelligence\"}")
                }
            } else {
                print(resultText)
            }
        } catch {
            fputs("Error: \(error)\n", stderr)
            exit(1)
        }
    }
}
