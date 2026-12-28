// The only part of Fourwalls that is ever given Full Disk Access.
// It reads the Messages database, hands over bank messages through a pipe, and exits.
// Any program could start it, so the limits are enforced here and not left to the caller:
// only business sender names (never phone numbers or email addresses), and never one-time passwords.
// Usage: <pipe> <since, unix seconds> <CODE,CODE,...>
import Foundation
import SQLite3

@_silgen_name("sandbox_init")
func sandbox_init(_ profile: UnsafePointer<CChar>, _ flags: UInt64, _ error: UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>) -> Int32

let args = CommandLine.arguments
guard args.count == 4, let since = Double(args[2]) else { exit(2) }

// The output must be a private pipe that this user made, so nothing is ever written to disk
let out = open(args[1], O_WRONLY | O_NOFOLLOW)
var info = stat()
guard out >= 0, fstat(out, &info) == 0, info.st_mode & S_IFMT == S_IFIFO, info.st_uid == getuid(), info.st_mode & 0o077 == 0 else { exit(3) }

var why: UnsafeMutablePointer<CChar>?
guard sandbox_init("(version 1)(allow default)(deny network*)(deny file-write*)(deny process-fork)(deny process-exec*)", 0, &why) == 0 else { exit(4) }

func send(_ row: [String: Any]) {
    guard var line = try? JSONSerialization.data(withJSONObject: row) else { return }
    line.append(10)
    line.withUnsafeBytes { p in
        var at = 0
        while at < p.count {
            let n = write(out, p.baseAddress! + at, p.count - at)
            if n <= 0 { exit(5) }
            at += n
        }
    }
}

func has(_ text: String, _ pattern: String) -> Bool {
    text.range(of: pattern, options: [.regularExpression, .caseInsensitive]) != nil
}

/// "VM-HDFCBK-S" gives "HDFCBK". Anything that is not a registered business name gives nil.
func code(_ sender: String) -> String? {
    let s = sender.uppercased()
    guard s.range(of: "^([A-Z]{2}-)?[A-Z0-9]{3,11}(-[A-Z])?$", options: .regularExpression) != nil else { return nil }
    let parts = s.split(separator: "-").map(String.init)
    let core = parts.count == 1 ? parts[0] : (parts[0].count == 2 ? parts[1] : parts[0])
    return has(core, "[A-Z]") ? core : nil
}

/// Newer versions of macOS keep the text only inside an archived object.
func archived(_ d: Data) -> String? {
    guard let name = d.range(of: Data("NSString".utf8)) else { return nil }
    let b = [UInt8](d[name.upperBound...])
    guard let plus = b.prefix(8).firstIndex(of: 0x2B), plus + 1 < b.count else { return nil }
    var at = plus + 1, size = Int(b[at])
    at += 1
    if size == 0x81 || size == 0x82 {
        let width = size == 0x81 ? 2 : 4
        guard at + width <= b.count else { return nil }
        size = (0..<width).reduce(0) { $0 | Int(b[at + $1]) << (8 * $1) }
        at += width
    }
    guard size >= 0, at + size <= b.count else { return nil }
    return String(bytes: b[at..<(at + size)], encoding: .utf8)
}

var wanted = Set<String>()
for c in args[3].split(separator: ",") { if let k = code(String(c)) { wanted.insert(k) } }

var file = String(cString: getpwuid(getuid()).pointee.pw_dir) + "/Library/Messages/chat.db"
#if TESTING
file = ProcessInfo.processInfo.environment["FAKE_MESSAGES"] ?? "/nonexistent"
#endif

let encoded = file.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed)!
let query = """
    SELECT m.guid, h.id, m.date, m.text, m.attributedBody FROM message m JOIN handle h ON h.ROWID = m.handle_id
    WHERE m.is_from_me = 0 AND m.date >= ? ORDER BY m.date
    """
var db: OpaquePointer?, st: OpaquePointer?
var ready = false
// The second form is only for a database that cannot be opened normally without writing next to it
for mode in ["mode=ro", "mode=ro&immutable=1"] where !ready {
    sqlite3_close(db)
    ready = sqlite3_open_v2("file:\(encoded)?\(mode)", &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI, nil) == SQLITE_OK
        && sqlite3_prepare_v2(db, query, -1, &st, nil) == SQLITE_OK
}
guard ready else {
    let blocked = open(file, O_RDONLY) < 0
    send(["error": blocked && errno != ENOENT ? "permission" : blocked ? "missing" : "unreadable"])
    exit(0)
}

let epoch = 978307200.0  // Messages counts nanoseconds from 2001
sqlite3_bind_int64(st, 1, Int64(max(0, since - epoch) * 1e9))
var count = 0
while sqlite3_step(st) == SQLITE_ROW {
    guard let g = sqlite3_column_text(st, 0), let h = sqlite3_column_text(st, 1) else { continue }
    let sender = String(cString: h), known = code(sender)
    let approved = known.map(wanted.contains) ?? false
    // Other businesses are skipped unread. Phone numbers are looked at here only, for the scam check below.
    if known != nil && !approved { continue }
    var text = sqlite3_column_text(st, 3).map { String(cString: $0) } ?? ""
    if text.isEmpty, let p = sqlite3_column_blob(st, 4) { text = archived(Data(bytes: p, count: Int(sqlite3_column_bytes(st, 4)))) ?? "" }
    let at = Double(sqlite3_column_int64(st, 2)) / 1e9 + epoch
    if approved {
        if text.isEmpty || has(text, "\\bOTP\\b|one[ -]?time[ -]?(pass|pin|code)|verification code|passcode|\\bCVV\\b") { continue }
        send(["guid": String(cString: g), "sender": sender, "at": at, "text": text])
        count += 1
    } else if has(text, "(Rs\\.?|INR|₹) ?[0-9]") && has(text, "debited|credited|blocked|suspended|KYC") && has(text, "A/?c|account|card")
                && has(text, "https?://|www\\.|\\b[a-z0-9-]+\\.[a-z]{2,}/|click") {
        // A fake bank message: say that it exists, never what it says
        send(["guid": String(cString: g), "sender": sender, "at": at, "scam": true])
    }
}
send(["done": count])
