import Foundation
import CryptoKit

/// Query the private helper without sending project data. Version equality
/// alone is insufficient for older previews sharing the package version.
enum Compatibility {
    // Hash the compact solver payload before WebKit parses (and rounds) JSON numbers.
    static func resultDigest(_ text: String) -> String {
        var bytes = Data(text.utf8)
        if bytes.last == 10 { bytes.removeLast() }
        if bytes.last == 13 { bytes.removeLast() }
        return SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    }

    static func validate(_ program: URL, job: AnalysisJob, cancel: DispatchSemaphore) throws -> String {
        let problem = Problem(tr("工作台与求解器不兼容，请恢复配套版本。",
                                 "Incompatible solver. Restore the matching application bundle."))
        let schema = ["solve":"result", "verify":"verification"][job.command] ?? job.command
        let isNetlist = ["solve", "verify"].contains(job.command)
        let text: String
        do { text = try AnalysisJob.capabilities(program, cancel: cancel) }
        catch {
            if error.localizedDescription == tr("已取消", "Cancelled") { throw error }
            throw problem
        }
        guard let doc = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String:Any],
              doc["format"] as? String == "circuitcraft.capabilities/1",
              doc["product"] as? String == "circuitcraft",
              let version = doc["version"] as? String,
              version == (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String),
              let commands = doc["commands"] as? [String:String],
              commands[job.command] == "circuitcraft.\(schema)/1",
              let modes = doc["matrix"] as? [String], modes.contains(job.matrix),
              let limits = doc["limits"] as? [String:Int],
              let bytes = limits[isNetlist ? "netlist_bytes" : "request_bytes"],
              job.input.count <= bytes
        else { throw problem }
        return SHA256.hash(data: job.input).map { String(format: "%02x", $0) }.joined()
    }
}
