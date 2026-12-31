import Foundation

struct Problem: LocalizedError {
    let errorDescription: String?
    init(_ description: String) { errorDescription = description }
}

// Empty or overly large records never reach WebKit. The child can only receive
// a whitelisted command and stdin, never a file name supplied by a document.
struct AnalysisJob {
    static let limit = 96 * 1024 * 1024
    let command: String
    let matrix: String
    let input: Data

    init(_ command: String, matrix: String, text: String) throws {
        guard ["solve", "trace", "spectrum", "study", "mixed", "periodic", "stability"].contains(command),
              ["auto", "dense", "sparse"].contains(matrix) else {
            throw Problem(tr("不支持的分析模式", "Unsupported analysis mode"))
        }
        let data = Data(text.utf8)
        guard data.count <= (command == "solve" ? 2 : 6) * 1024 * 1024 else {
            throw Problem(tr("输入过大，请缩小范围。", "Input too large. Reduce its scope."))
        }
        self.command = command
        self.matrix = matrix
        self.input = data
    }

    func run(_ cli: URL, cancel: DispatchSemaphore) throws -> String {
        let fs = FileManager.default
        let directory = fs.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try fs.createDirectory(at: directory, withIntermediateDirectories: false,
                               attributes: [.posixPermissions: 0o700])
        defer { try? fs.removeItem(at: directory) }
        func temporary(_ name: String, bytes: Data = Data()) throws -> FileHandle {
            let path = directory.appendingPathComponent(name)
            try bytes.write(to: path, options: .withoutOverwriting)
            let handle = try FileHandle(forUpdating: path)
            try fs.removeItem(at: path)
            return handle
        }
        let stdin = try temporary("input", bytes: input)
        let stdout = try temporary("out")
        let stderr = try temporary("err")
        defer { try? stdin.close(); try? stdout.close(); try? stderr.close() }
        let process = Process()
        process.executableURL = cli
        process.arguments = [command, "--matrix", matrix, "-"]
        process.standardInput = stdin
        process.standardOutput = stdout
        process.standardError = stderr
        process.currentDirectoryURL = directory
        try process.run()
        let until = DispatchTime.now() + 300
        while process.isRunning {
            let cancelled = cancel.wait(timeout: .now() + .milliseconds(40)) == .success
            let tooBig = ((try? stdout.offset()) ?? 0) > Self.limit
            if cancelled || tooBig || DispatchTime.now() > until {
                if process.isRunning { process.terminate() }
                process.waitUntilExit()
                if tooBig { throw Problem(tr("结果大于 96 MiB，请选择更少探针。", "Result exceeds 96 MiB. Select fewer probes.")) }
                throw Problem(cancelled ? tr("已取消", "Cancelled") : tr("计算超过 300 秒", "Calculation exceeded 300 seconds"))
            }
        }
        process.waitUntilExit()
        if process.terminationStatus != 0 {
            try stderr.seek(toOffset: 0)
            let data = try stderr.read(upToCount: 8192) ?? Data()
            throw Problem(data.isEmpty ? tr("求解器已退出", "Solver exited") : String(decoding: data, as: UTF8.self))
        }
        guard try stdout.seekToEnd() <= Self.limit else {
            throw Problem(tr("结果大于 96 MiB，请选择更少探针。", "Result exceeds 96 MiB. Select fewer probes."))
        }
        try stdout.seek(toOffset: 0)
        guard let data = try stdout.readToEnd(), let result = String(data: data, encoding: .utf8) else {
            throw Problem(tr("结果为空", "Empty result"))
        }
        return result
    }
}

struct Schematic {
    let packet: [String: Any]
    let probes: [String: String]
    let appearance: WorkbenchAppearance

    static func number(_ input: Any) -> Double? {
        guard let n = input as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(),
              n.doubleValue.isFinite else { return nil }
        return n.doubleValue
    }

    init(_ data: Data) throws {
        let invalid = Problem("Invalid CircuitCraft probe snapshot")
        func label(_ s: String) -> Bool {
            !s.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty && s.utf8.count <= 2048
                && s.rangeOfCharacter(from:.controlCharacters) == nil
        }
        guard data.count <= 24 * 1024 * 1024,
              let p = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              p["format"] as? String == "circuitcraft.probes/1", let title = p["title"] as? String,
              let doc = p["document_id"] as? String, label(doc), label(title),
              let revision = p["revision"].flatMap(Self.number), revision >= 0, revision.rounded() == revision,
              let hash = p["fingerprint"] as? String, hash.utf8.count == 64,
              hash.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) || (65...70).contains($0) }),
              let keys = p["probes"] as? [String: Any],
              let r = p["result"] as? [String: Any],
              let version = r["version"] as? String, label(version),
              let kind = r["kind"] as? String, ["op", "tran", "dc", "ac"].contains(kind),
              let ticks = r["axis"] as? [Any], (1...100000).contains(ticks.count),
              let lang = p["language"] as? String, let language = WorkbenchAppearance.Language(rawValue: lang),
              let style = p["theme"] as? String, let theme = WorkbenchAppearance.Theme(rawValue: style)
        else { throw invalid }
        let axis = ticks.compactMap(Self.number)
        guard axis.count == ticks.count, kind != "op" || axis == [0],
              kind != "ac" || axis[0] > 0, kind != "tran" || axis[0] == 0 else { throw invalid }
        let reverse = kind == "dc" && axis[0] > axis[axis.count-1]
        for i in 1..<axis.count where reverse ? axis[i] >= axis[i-1] : axis[i] <= axis[i-1] {
            throw invalid
        }
        var found = [String: String]()
        for key in ["voltage", "current"] {
            if keys[key] == nil || keys[key] is NSNull {
                guard r[key] == nil || r[key] is NSNull else { throw invalid }
                continue
            }
            guard let name = keys[key] as? String, label(name),
                  let values = r[key] as? [Any], values.count == axis.count else { throw invalid }
            for v in values {
                if kind == "ac" {
                    guard let pair = v as? [Any], pair.count == 2, pair.allSatisfy({ Self.number($0) != nil }) else { throw invalid }
                } else if Self.number(v) == nil { throw invalid }
            }
            found[key] = name
        }
        guard !found.isEmpty else { throw invalid }
        appearance = WorkbenchAppearance(theme: theme, language: language)
        probes = found
        packet = p
    }

    func response(key: String, name: String) throws -> Data {
        guard probes[key] == name else { throw Problem("Unknown probe") }
        var data = try JSONSerialization.data(withJSONObject: ["probe": key, "name": name])
        data.append(10)
        return data
    }
}
