import Foundation
import Testing

@testable import SyncWatch

@MainActor @Test func packagedOriginEnablesSignInOnACleanAccount() throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: directory) }
    let file = directory.appendingPathComponent("AccountServiceOrigin.txt")
    let valid = "https://accounts.example.test:8443"
    #expect(AccountDeployment.read(file).isEmpty)
    for rejected in [
        "http://127.0.0.1:8788\n", "https://user@accounts.example.test\n",
        "https://accounts.example.test/auth\n", String(repeating: "a", count: 260) + "\n",
    ] {
        try Data(rejected.utf8).write(to: file)
        #expect(AccountDeployment.read(file).isEmpty)
    }
    try Data((valid + "\n").utf8).write(to: file)
    let account = AccountController(deploymentOrigin: AccountDeployment.read(file))
    #expect(account.presentation.service == valid)
    #expect(account.presentation.context.values["can.accountSignIn"] == "true")
    #expect(account.presentation.state == "signedOut" && account.roomAuthority == nil)
}
