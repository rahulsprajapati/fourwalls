// Suggests a category with the model built into macOS. Only SystemLanguageModel is used: it runs on this Mac.
import Foundation
import FoundationModels

struct Ask: Decodable { let instructions: String; let choices: [String]; let items: [Item] }
struct Item: Decodable { let id: Int; let prompt: String }
func say(_ d: [String: Any]) { print(String(data: try! JSONSerialization.data(withJSONObject: d), encoding: .utf8)!); fflush(stdout) }

let model = SystemLanguageModel(useCase: .general, guardrails: .permissiveContentTransformations)
guard case .available = model.availability else { say(["error": "\(model.availability)"]); exit(0) }
let ask = try JSONDecoder().decode(Ask.self, from: FileHandle.standardInput.readDataToEndOfFile())
let schema = try GenerationSchema(root: DynamicGenerationSchema(name: "Category", anyOf: ask.choices), dependencies: [])
for item in ask.items {
    do {
        let s = LanguageModelSession(model: model, instructions: ask.instructions)
        let r = try await s.respond(to: item.prompt, schema: schema, options: GenerationOptions(sampling: .greedy))
        say(["id": item.id, "category": try r.content.value(String.self)])
    } catch { say(["id": item.id, "problem": String("\(error)".prefix(160))]) }
}
