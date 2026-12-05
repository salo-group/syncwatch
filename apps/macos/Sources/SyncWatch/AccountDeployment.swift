import Foundation
import SyncWatchRoom

/// Read a package resource. It configures the endpoint, not an account or a session.
enum AccountDeployment {
    static var bundledOrigin: String {
        read(Bundle.main.url(forResource: "AccountServiceOrigin", withExtension: "txt"))
    }

    static func read(_ file: URL?) -> String {
        guard let file,
            let values = try? file.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
            values.isRegularFile == true, values.isSymbolicLink != true,
            let handle = try? FileHandle(forReadingFrom: file)
        else { return "" }
        defer { try? handle.close() }
        guard let bytes = try? handle.read(upToCount: 258),
            (2...257).contains(bytes.count), bytes.last == 10,
            bytes.dropLast().allSatisfy({ (33...126).contains($0) })
        else { return "" }
        let value = String(decoding: bytes.dropLast(), as: UTF8.self)
        return value.hasPrefix("https://") && (try? RoomAddress(value)) != nil ? value : ""
    }
}
