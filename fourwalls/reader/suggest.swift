// Picks one answer from a list with the model built into macOS. Only SystemLanguageModel is used: it runs on this Mac.
import Foundation
import FoundationModels

struct Ask: Decodable { let items: [Item] }
struct Item: Decodable { let id: Int; let prompt: String; let instructions: String; let choices: [String]; let text: Bool }
func say(_ d: [String: Any]) { print(String(data: try! JSONSerialization.data(withJSONObject: d), encoding: .utf8)!); fflush(stdout) }

let model = SystemLanguageModel(useCase: .general, guardrails: .permissiveContentTransformations)
guard case .available = model.availability else { say(["error": "\(model.availability)"]); exit(0) }
let ask = try JSONDecoder().decode(Ask.self, from: FileHandle.standardInput.readDataToEndOfFile())
for item in ask.items {
    do {
        // Money questions pass Apple's filter only as plain text; Fourwalls then checks the answer against the same list
        if item.text {
            let s = LanguageModelSession(model: model, instructions: item.instructions + "\nAnswer with one of these and nothing else: " + item.choices.joined(separator: ", "))
            say(["id": item.id, "answer": try await s.respond(to: item.prompt, options: GenerationOptions(sampling: .greedy, maximumResponseTokens: 20)).content])
            continue
        }
        let schema = try GenerationSchema(root: DynamicGenerationSchema(name: "Answer", anyOf: item.choices), dependencies: [])
        let s = LanguageModelSession(model: model, instructions: item.instructions)
        let r = try await s.respond(to: item.prompt, schema: schema, options: GenerationOptions(sampling: .greedy))
        say(["id": item.id, "answer": try r.content.value(String.self)])
    } catch { say(["id": item.id, "problem": String("\(error)".prefix(160))]) }
}
