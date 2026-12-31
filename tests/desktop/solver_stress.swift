// Isolated native test host. Run many invocations in one process, exactly as
// the workbench worker does. Only this test program takes a local path.
import CryptoKit
import Darwin
import Foundation

private struct Run: Decodable {
    var program: String
    var command: String
    var matrix: String
    var file: String?
    var cancelMs: Int?
    var seconds: Double?
    var output: Int?
    var memory: Int?
    var capability: Bool?
    var validate: Bool
}

@main
struct SolverStress {
    private static func invoke(_ test: Run) -> [String: Any] {
        let cli = URL(fileURLWithPath: test.program)
        let cancel = DispatchSemaphore(value: 0)
        var report: [String: Any] = [:]
        let start = DispatchTime.now().uptimeNanoseconds
        do {
            if let delay = test.cancelMs {
                if delay == 0 { cancel.signal() }
                else { DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(delay)) { cancel.signal() } }
            }
            let result: String
            if test.capability == true {
                result = try AnalysisJob.capabilities(cli, cancel: cancel)
            } else {
                let source = try test.file.map { try String(contentsOfFile: $0, encoding: .utf8) } ?? ""
                let job = try AnalysisJob(test.command, matrix: test.matrix, text: source)
                if test.validate {
                    report["input_sha256"] = try Compatibility.validate(cli, job: job, cancel: cancel)
                }
                if test.seconds == nil && test.output == nil && test.memory == nil {
                    result = try job.run(cli, cancel: cancel)
                } else {
                    var limits = AnalysisJob.Limits()
                    if let value = test.seconds { limits.seconds = value }
                    if let value = test.output { limits.output = value }
                    if let value = test.memory { limits.residentMiB = value }
                    result = try job.run(cli, cancel: cancel, limits: limits)
                }
            }
            report["bytes"] = result.utf8.count
            report["sha256"] = SHA256.hash(data: Data(result.utf8)).map { String(format: "%02x", $0) }.joined()
        } catch {
            report["error"] = error.localizedDescription
        }
        report["ms"] = (DispatchTime.now().uptimeNanoseconds - start) / 1_000_000
        return report
    }

    static func main() throws {
        let domain = ProcessInfo.processInfo.environment["CRAFT_TEST_DOMAIN"]!
        defer { WorkbenchAppearance.defaults.removePersistentDomain(forName: domain) }
        _ = WorkbenchAppearance.save(#"{"language":"en","theme":"system"}"#)
        while let line = readLine() {
            let request = try JSONDecoder().decode(Run.self, from: Data(line.utf8))
            var report = autoreleasepool { invoke(request) }
            // This host has no other children. Check both zombies and running jobs.
            report["reaped"] = waitpid(-1, nil, WNOHANG) == -1 && errno == ECHILD
            report["fds"] = (0..<1024).filter { fcntl(Int32($0), F_GETFD) >= 0 }.count
            for (name, who) in [("worker", RUSAGE_SELF), ("children", RUSAGE_CHILDREN)] {
                var usage = rusage()
                guard getrusage(who, &usage) == 0 else { throw Problem("getrusage failed") }
                report[name] = usage.ru_maxrss
            }
            var task = proc_taskinfo()
            let size = Int32(MemoryLayout<proc_taskinfo>.stride)
            if proc_pidinfo(getpid(), PROC_PIDTASKINFO, 0, &task, size) == size {
                report["resident_after"] = task.pti_resident_size
            }
            var bytes = try JSONSerialization.data(withJSONObject: report)
            bytes.append(10)
            try FileHandle.standardOutput.write(contentsOf: bytes)
        }
    }
}
