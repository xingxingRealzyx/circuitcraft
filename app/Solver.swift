import Foundation
import Darwin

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
        guard ["solve", "verify", "trace", "spectrum", "study", "mixed", "periodic", "stability"].contains(command),
              ["auto", "dense", "sparse"].contains(matrix) else {
            throw Problem(tr("不支持的分析模式", "Unsupported analysis mode"))
        }
        guard text.utf8.count <= (["solve", "verify"].contains(command) ? 2 : 6) * 1024 * 1024 else {
            throw Problem(tr("输入过大，请缩小范围。", "Input too large. Reduce its scope."))
        }
        self.command = command
        self.matrix = matrix
        self.input = Data(text.utf8)
    }

    /// Scoped to the desktop worker, independent of matrix and sample budgets.
    struct Limits {
        var seconds: Double = 300
        var output = AnalysisJob.limit
        var residentMiB = 1024
    }

    func run(_ cli: URL, cancel: DispatchSemaphore) throws -> String {
        // A verification may replay the circuit with a second backend and finer time steps.
        try run(cli, cancel: cancel, limits: Limits(seconds: command == "verify" ? 1500 : 300))
    }

    func run(_ cli: URL, cancel: DispatchSemaphore, limits: Limits) throws -> String {
        try Self.invoke(cli, arguments: [command, "--matrix", matrix, "-"], input: input,
                        cancel: cancel, limits: limits)
    }

    /// Available only to the native host. Never accept arbitrary flags from a document.
    static func capabilities(_ cli: URL, cancel: DispatchSemaphore) throws -> String {
        try invoke(cli, arguments: ["--capabilities"], input: Data(), cancel: cancel,
                   limits: Limits(seconds: 5, output: 64 * 1024 - 1))
    }

    private static func invoke(_ cli: URL, arguments: [String], input: Data,
                               cancel: DispatchSemaphore, limits: Limits) throws -> String {
        let deadline = DispatchTime.now() + limits.seconds
        func check() throws {
            if cancel.wait(timeout: .now()) == .success { throw Problem(tr("已取消", "Cancelled")) }
            if DispatchTime.now() >= deadline {
                let value = String(format: "%g", limits.seconds)
                throw Problem(tr("计算超过 \(value) 秒", "Calculation exceeded \(value) seconds"))
            }
        }
        try check()
        let fs = FileManager.default
        let directory = fs.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try fs.createDirectory(at: directory, withIntermediateDirectories: false,
                               attributes: [.posixPermissions: 0o700])
        defer { try? fs.removeItem(at: directory) }
        let pipes = SolverPipes()
        defer { pipes.close() }
        let pid = try pipes.launch(cli, arguments, directory)
        // This worker alone owns the child until it calls waitpid. A cancelled
        // task can never signal a reused PID or leave a reader waiting for EOF.
        var exited = false
        defer { SolverPipes.reap(pid, exited: exited) }

        // Commit pages on demand. Large Data appends otherwise retain spare
        // capacity and dirty pages across successive reports. The extra byte
        // distinguishes exactly-at-limit from oversized output.
        let capacity = limits.output + 1
        guard let mapping = mmap(nil, capacity, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0),
              mapping != MAP_FAILED else { throw SolverPipes.ioError() }
        defer { munmap(mapping, capacity) }
        var used = 0, diagnostic = Data()
        var sent = 0
        var buffer = [UInt8](repeating: 0, count: 64 * 1024)
        var nextSample = DispatchTime.now()
        var status = siginfo_t()
        while true {
            try check()
            if !exited {
                exited = try SolverPipes.didExit(pid, &status)
                if exited {
                    // A helper that forks and exits must not keep its streams
                    // open through an orphan. Drain bytes already in the pipes.
                    kill(-pid, SIGKILL)
                } else if DispatchTime.now() >= nextSample {
                    if SolverPipes.residentBytes(pid) > UInt64(limits.residentMiB) * 1024 * 1024 {
                        throw Problem(tr("求解器内存超过 \(limits.residentMiB) MiB，请缩小分析范围。",
                                         "Solver memory exceeds \(limits.residentMiB) MiB. Reduce the analysis scope."))
                    }
                    nextSample = .now() + .milliseconds(20)
                }
            }
            // Service each ready direction once per pass, even under sustained
            // output. A blocked write or a noisy stderr cannot starve cancellation.
            let ready = poll(&pipes.events, 3, exited ? 0 : (pipes.finished ? 1 : 20))
            if ready < 0 {
                if errno == EINTR { continue }
                throw SolverPipes.ioError()
            }
            if ready == 0 && exited { break }
            if pipes.events[0].revents != 0 {
                try pipes.send(input, &sent)
            }
            if pipes.events[1].revents != 0 {
                let chunk = min(buffer.count, capacity - used)
                used += try pipes.read(1, into: mapping.advanced(by: used), count: chunk)
                guard used <= limits.output else {
                    if limits.output == limit {
                        throw Problem(tr("结果大于 96 MiB，请选择更少探针。", "Result exceeds 96 MiB. Select fewer probes."))
                    }
                    throw Problem(tr("求解器输出超限", "Solver output too large"))
                }
            }
            if pipes.events[2].revents != 0 {
                let count = try buffer.withUnsafeMutableBytes {
                    try pipes.read(2, into: $0.baseAddress!, count: $0.count)
                }
                diagnostic.append(contentsOf: buffer.prefix(min(count, 8192 - diagnostic.count)))
            }
            if exited && pipes.finished { break }
        }
        try check()
        // Only verify uses exit 2 for a complete report with numerical violations.
        let audit = arguments.first == "verify"
        guard status.si_code == CLD_EXITED,
              status.si_status == 0 || (audit && status.si_status == 2) else {
            throw Problem(diagnostic.isEmpty ? tr("求解器已退出", "Solver exited")
                          : String(decoding: diagnostic, as: UTF8.self))
        }
        let bytes = UnsafeRawBufferPointer(start: mapping, count: used)
        guard sent == input.count, used > 0, let result = String(bytes: bytes, encoding: .utf8) else {
            throw Problem(tr("结果为空或不完整", "Empty or incomplete result"))
        }
        if audit {
            let allowed = status.si_status == 2 ? ["fail"] : ["pass", "partial", "not_checked"]
            guard let doc = try? JSONSerialization.jsonObject(with: Data(bytes)) as? [String:Any],
                  doc["format"] as? String == "circuitcraft.verification/1",
                  let state = doc["status"] as? String, allowed.contains(state) else {
                throw Problem(tr("数值核验报告无效", "Invalid verification report"))
            }
        }
        try check()
        return result
    }
}

// Keep the CLI's own file descriptors blocking. The worker uses poll on
// nonblocking parent ends only. No netlist, result or error file is written.
private final class SolverPipes {
    private let parent: [FileHandle]
    private let child: [FileHandle]
    var events: [pollfd]
    var finished: Bool { events.allSatisfy { $0.fd == -1 } }

    init() {
        let input = Pipe(), output = Pipe(), error = Pipe()
        parent = [input.fileHandleForWriting, output.fileHandleForReading, error.fileHandleForReading]
        child = [input.fileHandleForReading, output.fileHandleForWriting, error.fileHandleForWriting]
        events = parent.enumerated().map { i, h in
            pollfd(fd: h.fileDescriptor, events: Int16(i == 0 ? POLLOUT : POLLIN), revents: 0)
        }
    }

    static func ioError() -> Problem {
        Problem(tr("求解器通信失败", "Solver communication failed"))
    }

    func close() {
        for handle in parent + child { try? handle.close() }
    }

    func launch(_ cli: URL, _ args: [String], _ cwd: URL) throws -> pid_t {
        for event in events {
            guard fcntl(event.fd, F_SETFL, O_NONBLOCK) != -1 else { throw Self.ioError() }
        }
        // An early CLI failure must not send SIGPIPE to the desktop process.
        guard fcntl(events[0].fd, F_SETNOSIGPIPE, 1) != -1 else { throw Self.ioError() }
        var attrs: posix_spawnattr_t?
        var files: posix_spawn_file_actions_t?
        func check(_ code: Int32) throws {
            if code != 0 { throw NSError(domain: NSPOSIXErrorDomain, code: Int(code)) }
        }
        try check(posix_spawnattr_init(&attrs))
        defer { posix_spawnattr_destroy(&attrs) }
        try check(posix_spawn_file_actions_init(&files))
        defer { posix_spawn_file_actions_destroy(&files) }
        try check(posix_spawnattr_setflags(&attrs, Int16(POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETPGROUP)))
        try check(posix_spawnattr_setpgroup(&attrs, 0))
        try check(posix_spawn_file_actions_addchdir_np(&files, cwd.path))
        for (i, handle) in child.enumerated() {
            try check(posix_spawn_file_actions_adddup2(&files, handle.fileDescriptor, Int32(i)))
        }
        var argv = ([cli.path] + args).map { s in strdup(s) }
        defer { for p in argv { free(p) } }
        guard !argv.contains(nil) else { throw Self.ioError() }
        argv.append(nil)
        var pid: pid_t = 0
        try check(posix_spawn(&pid, cli.path, &files, &attrs, argv, environ))
        for handle in child { try? handle.close() }
        return pid
    }

    private func finish(_ i: Int) {
        try? parent[i].close()
        events[i].fd = -1
    }

    func send(_ input: Data, _ sent: inout Int) throws {
        if sent < input.count {
            let n = input.withUnsafeBytes { bytes in
                Darwin.write(events[0].fd, bytes.baseAddress!.advanced(by: sent), min(65536, input.count - sent))
            }
            if n > 0 { sent += n }
            else if errno == EPIPE { finish(0); return }
            else if errno != EAGAIN && errno != EINTR { throw Self.ioError() }
        }
        if sent == input.count { finish(0) }
    }

    func read(_ i: Int, into buffer: UnsafeMutableRawPointer, count: Int) throws -> Int {
        let n = Darwin.read(events[i].fd, buffer, count)
        if n == 0 { finish(i) }
        if n >= 0 { return n }
        if errno == EINTR || errno == EAGAIN { return 0 }
        throw Self.ioError()
    }

    static func residentBytes(_ pid: pid_t) -> UInt64 {
        var task = proc_taskinfo()
        let size = Int32(MemoryLayout<proc_taskinfo>.stride)
        return proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &task, size) == size ? task.pti_resident_size : 0
    }

    static func didExit(_ pid: pid_t, _ status: inout siginfo_t) throws -> Bool {
        status = siginfo_t()
        if waitid(P_PID, id_t(pid), &status, WEXITED | WNOHANG | WNOWAIT) < 0 && errno != EINTR {
            throw ioError()
        }
        return status.si_pid == pid
    }

    static func reap(_ pid: pid_t, exited: Bool) {
        if !exited {
            kill(-pid, SIGTERM)
            let grace = DispatchTime.now() + .milliseconds(120)
            var status = siginfo_t()
            while DispatchTime.now() < grace && (try? didExit(pid, &status)) == false { usleep(5000) }
            kill(-pid, SIGKILL)
        }
        let deadline = DispatchTime.now() + .milliseconds(500)
        while DispatchTime.now() < deadline {
            let result = waitpid(pid, nil, WNOHANG)
            if result == pid || (result < 0 && errno != EINTR) { return }
            usleep(5000)
        }
        // Avoid blocking a window close on a process stuck in kernel I/O.
        DispatchQueue.global(qos: .utility).async {
            while waitpid(pid, nil, 0) < 0 && errno == EINTR {}
        }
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
