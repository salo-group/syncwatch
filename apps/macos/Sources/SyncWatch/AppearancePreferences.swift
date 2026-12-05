import AppKit
import Foundation
import SwiftUI
import SyncWatchDesign
import SyncWatchDomain
import SyncWatchLibrary

@MainActor final class AppearancePreferences: ObservableObject {
    @Published private(set) var state = LocalState()
    @Published private(set) var savingWatchState = false
    private(set) var canWrite = false
    private let store: SerializedLocalStateStore

    static var defaultURL: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("SyncWatch/local-state.json")
    }

    init(store: any LocalStateStore) {
        self.store = SerializedLocalStateStore(store)
        do {
            switch try self.store.read() {
            case .loaded(let value):
                try value.validate()
                state = value
                canWrite = true
            case .missing, .invalid:
                canWrite = true
                state.preferences.movieVolume = defaultMovieVolume
            case .unsupportedVersion: break
            }
        } catch { canWrite = false }
    }

    var editor: SettingsEditor {
        SettingsEditor(
            values: ["theme": state.preferences.theme, "language": state.preferences.language],
            editableFields: canWrite && !savingWatchState ? ["theme", "language"] : [],
            canSave: canWrite && !savingWatchState)
    }

    func save(_ values: [String: String], libraryOptions: Bool = false) -> Bool {
        guard canWrite, !savingWatchState, let theme = values["theme"], let language = values["language"] else {
            return false
        }
        var next = state
        next.preferences.theme = theme
        next.preferences.language = language
        if libraryOptions {
            guard let scan = values["scanSubfolders"], let refresh = values["automaticRefresh"],
                ["true", "false"].contains(scan), ["true", "false"].contains(refresh)
            else { return false }
            next.preferences.scanSubfolders = scan == "true"
            next.preferences.automaticRefresh = refresh == "true"
        }
        do {
            try next.validate()
            try store.write(next)
            state = next
            return true
        } catch { return false }
    }

    var defaultMovieVolume: Double {
        state.preferences.defaultMovieVolume ?? Double(SyncWatchPlayerSettings.defaults["defaultVolume"]!)! / 100
    }
    var openingMovieVolume: Double {
        state.preferences.rememberMovieVolume ? state.preferences.movieVolume : defaultMovieVolume
    }
    /// The watch checkpoint coalesces this acknowledged local change with current playback history.
    func rememberMovieVolume(_ value: Double) -> Bool {
        guard canWrite, state.preferences.rememberMovieVolume, value.isFinite, (0...1).contains(value),
            value != state.preferences.movieVolume
        else { return false }
        state.preferences.movieVolume = value
        return true
    }

    var playerSettingsEditor: PlayerSettingsEditor {
        PlayerSettingsEditor(
            values: [
                "skipSeconds": String(state.preferences.skipSeconds),
                "defaultVolume": PlayerSettingsEditor.canonical(defaultMovieVolume * 100),
                "rememberVolume": String(state.preferences.rememberMovieVolume),
            ],
            editableFields: canWrite && !savingWatchState ? ["skipSeconds", "defaultVolume", "rememberVolume"] : [],
            canSave: canWrite && !savingWatchState)
    }

    func savePlayerSettings(_ values: [String: String]) -> Bool {
        savePlayerSettings(values, currentMovieVolume: nil)
    }
    func savePlayerSettings(_ values: [String: String], currentMovieVolume: Double?) -> Bool {
        guard canWrite, !savingWatchState, let value = values["skipSeconds"],
            let field = SyncWatchPlayerSettings.fields.first(where: { $0.id == "skipSeconds" }),
            PlayerSettingsEditor.valid(value, for: field), let seconds = Int(value)
        else { return false }
        var next = state
        next.preferences.skipSeconds = seconds
        if let volume = values["defaultVolume"] {
            guard let field = SyncWatchPlayerSettings.fields.first(where: { $0.id == "defaultVolume" }),
                PlayerSettingsEditor.valid(volume, for: field), let number = Double(volume)
            else { return false }
            next.preferences.defaultMovieVolume = number / 100
        }
        if let remember = values["rememberVolume"] {
            guard ["true", "false"].contains(remember) else { return false }
            if remember == "true", !state.preferences.rememberMovieVolume, let currentMovieVolume {
                guard currentMovieVolume.isFinite, (0...1).contains(currentMovieVolume) else { return false }
                next.preferences.movieVolume = currentMovieVolume
            }
            next.preferences.rememberMovieVolume = remember == "true"
        }
        do {
            try next.validate()
            try store.write(next)
            state = next
            return true
        } catch { return false }
    }

    /// The WatchSession owner serializes checkpoints. Current appearance always wins the merge.
    func persistWatchState(_ value: LocalState) async -> Bool {
        guard !savingWatchState else { return false }
        var next = value
        next.preferences = state.preferences
        do { try next.validate() } catch { return false }
        state = next
        guard canWrite else { return false }
        savingWatchState = true
        defer { savingWatchState = false }
        let snapshot = next
        let destination = store
        return await Task.detached {
            do {
                try destination.write(snapshot)
                return true
            } catch { return false }
        }.value
    }

    var colorScheme: ColorScheme? {
        switch state.preferences.theme {
        case "dark": .dark
        case "light": .light
        default: nil
        }
    }
}

@MainActor struct ApplicationWorkspace: View {
    @StateObject private var preferences: AppearancePreferences
    @StateObject private var library: LibraryController
    @StateObject private var room: RoomController
    @StateObject private var watch: WatchSessionCoordinator
    @StateObject private var shared: RoomWatchCoordinator
    @StateObject private var account: AccountController
    @StateObject private var meet: MeetController
    private let lifecycle: ApplicationLifecycle
    init(lifecycle: ApplicationLifecycle) {
        self.lifecycle = lifecycle
        let stateURL: URL
        if let index = CommandLine.arguments.firstIndex(of: "--state-directory"),
            index + 1 < CommandLine.arguments.count
        {
            stateURL = URL(filePath: CommandLine.arguments[index + 1]).appendingPathComponent("local-state.json")
        } else {
            stateURL = AppearancePreferences.defaultURL
        }
        let preferences = AppearancePreferences(store: FileLocalStateStore(url: stateURL))
        let account = AccountController(
            directory: stateURL.deletingLastPathComponent(), deploymentOrigin: AccountDeployment.bundledOrigin)
        _account = StateObject(wrappedValue: account)
        _preferences = StateObject(wrappedValue: preferences)
        let room = RoomController(accountSource: { [weak account] in account?.roomAuthority })
        _meet = StateObject(wrappedValue: MeetController(room: room))
        let watch = WatchSessionCoordinator(
            preferences: preferences, media: MediaConfiguration.read(CommandLine.arguments))
        let library = LibraryController(
            store: FileLibraryAccessStore(
                url: stateURL.deletingLastPathComponent().appendingPathComponent(
                    "library-access.json")),
            selectedID: preferences.state.selectedMediaID,
            metadata: LibraryMetadataReader(media: MediaConfiguration.read(CommandLine.arguments)))
        library.configureOptions(
            scanSubfolders: preferences.state.preferences.scanSubfolders,
            automaticRefresh: preferences.state.preferences.automaticRefresh)
        let shared = RoomWatchCoordinator(
            room: room, watch: watch, helper: HelperConfiguration.read(CommandLine.arguments), library: library)
        _room = StateObject(wrappedValue: room)
        _watch = StateObject(wrappedValue: watch)
        _shared = StateObject(wrappedValue: shared)
        watch.onEndWatching = { [weak shared] in Task { await shared?.end() } }
        watch.onPlaylistUpdate = { [weak shared] in shared?.updatePlaylist($0) }
        watch.onPlaylistSelection = { [weak shared] in shared?.selectPlaylist($0) }
        _library = StateObject(wrappedValue: library)
    }
    @State private var showRoom = false
    @State private var showAccount = false
    @State private var showMeet = false
    @State private var showSettings = false
    @State private var editor = SettingsEditor()

    var body: some View {
        ApplicationChrome(
            playerPresented: watch.playerPresented,
            library: AnyView(
                LibraryWorkspace(
                    presentation: meet.libraryPresentation(
                        account.libraryPresentation(
                            shared.libraryPresentation(watch.libraryPresentation(library.presentation)))),
                    language: preferences.state.preferences.language
                ) { action, value in
                    if action != "openLibraryAudio" && action != "openLibrarySubtitles" { library.dismissTracks() }
                    if action == "openLibraryAudio" || action == "openLibrarySubtitles" {
                        library.openTracks(
                            action == "openLibraryAudio" ? "audio" : "subtitles",
                            language: preferences.state.preferences.language)
                    } else if action == "chooseFolder" {
                        chooseFolder()
                    } else if action == "rescan" {
                        library.rescan()
                    } else if action == "selectMovie", let value {
                        library.select(value)
                    } else if action == "startWatching", let selection = library.selectedMedia() {
                        shared.start(selection)
                    } else if action == "continueWatching" {
                        watch.continueWatching()
                    } else if action == "endWatching" {
                        Task { await shared.end() }
                    } else if action == "openCall" {
                        meet.present()
                        showMeet = true
                    } else if action == "openRoom" {
                        showRoom = true
                    } else if action == "openAccount" {
                        if account.presentation.service.isEmpty {
                            account.presentation.service = room.editor.values["serviceAddress"] ?? ""
                        }
                        showAccount = true
                    } else if action == "openSettings" {
                        editor = library.settingsEditor(preferences.editor)
                        showSettings = true
                    }
                }.selectionHandlers(
                    menu: watch.playerPresented ? nil : library.tracks.menu,
                    onSelection: library.selectTrack, onDismiss: library.dismissTracks)), player: playerContent
        )
        .background(WindowCloseGate(close: close))
        .onReceive(library.$roomRevision) { revision in
            room.updateLibrary(revision: revision, files: library.roomFiles)
        }
        .onChange(of: watch.playerPresented) { if $0 { library.dismissTracks() } }
        .onChange(of: room.connected) { _ in
            shared.membershipChanged()
            meet.membershipChanged()
        }
        .task(
            id: room.callMembership().map {
                CallRoomBinding(owner: ObjectIdentifier($0.owner), member: $0.memberID, epoch: $0.epoch)
            }
        ) {
            meet.membershipChanged()
        }
        .task {
            account.restore()
            lifecycle.prepareForTermination = {
                [
                    weak sessionOwner = watch, weak catalogOwner = library, weak roomOwner = room,
                    weak sharedOwner = shared, weak accountOwner = account, weak meetOwner = meet
                ] in
                await meetOwner?.close()
                await sharedOwner?.close()
                await accountOwner?.close()
                await sessionOwner?.close()
                await roomOwner?.close()
                await catalogOwner?.closeAndWait()
            }
            library.restore()
            await watch.prepareRuntime()
            await WatchAcceptance.run(preferences: preferences, library: library, watch: watch)
        }
        .onDisappear {
            let sessionOwner = watch
            let catalogOwner = library
            let roomOwner = room
            let sharedOwner = shared
            let accountOwner = account
            let meetOwner = meet
            Task {
                await meetOwner.close()
                await sharedOwner.close()
                await accountOwner.close()
                await sessionOwner.close()
                await roomOwner.close()
                await catalogOwner.closeAndWait()
            }
        }
        .alert(
            SyncWatchCopy.text("brand", language: preferences.state.preferences.language),
            isPresented: Binding(
                get: {
                    !WatchAcceptance.requested
                        && (library.errorKey != nil || watch.errorKey != nil || shared.errorKey != nil)
                },
                set: {
                    if !$0 {
                        library.errorKey = nil
                        watch.errorKey = nil
                        shared.errorKey = nil
                    }
                })
        ) {
            Button(SyncWatchCopy.text("close", language: preferences.state.preferences.language)) {
                library.errorKey = nil
                watch.errorKey = nil
                shared.errorKey = nil
            }
        } message: {
            Text(
                SyncWatchCopy.text(
                    library.errorKey ?? watch.errorKey ?? shared.errorKey ?? "libraryUnavailable",
                    language: preferences.state.preferences.language))
        }
        .sheet(isPresented: $showSettings) {
            SettingsDialog(
                editor: $editor, language: preferences.state.preferences.language,
                folderPath: library.folderPath, canChooseFolder: library.canConfigure, onChooseFolder: chooseFolder,
                onSave: { values in
                    let options = editor.editableFields.contains("scanSubfolders")
                    guard !options || library.canConfigure else { return false }
                    let saved = preferences.save(values, libraryOptions: options)
                    if saved {
                        library.configureOptions(
                            scanSubfolders: preferences.state.preferences.scanSubfolders,
                            automaticRefresh: preferences.state.preferences.automaticRefresh)
                        watch.preferencesChanged()
                    }
                    return saved
                }, onClose: { showSettings = false })
        }
        .task(
            id: AccountRoomBinding(
                authority: account.roomAuthority.map { ObjectIdentifier($0) }, name: account.presentation.name)
        ) {
            await shared.bindAccount(account.roomAuthority, name: account.presentation.name)
            meet.membershipChanged()
        }
        .sheet(isPresented: $showRoom, onDismiss: { room.clearSecrets() }) {
            RoomConnectionSheet(
                room: room, account: account, shared: shared, language: preferences.state.preferences.language
            ) {
                showRoom = false
            }
        }
        .sheet(isPresented: $showAccount, onDismiss: { Task { await account.dismiss() } }) {
            AccountConnectionSheet(account: account, language: preferences.state.preferences.language) {
                showAccount = false
            }
        }
        .sheet(isPresented: $showMeet, onDismiss: { Task { await meet.dismiss() } }) {
            MeetConnectionSheet(
                meet: meet, language: preferences.state.preferences.language, onClose: { showMeet = false },
                onOpenRoom: {
                    showMeet = false
                    showRoom = true
                })
        }
        .preferredColorScheme(preferences.colorScheme)
        .environment(\.locale, Locale(identifier: preferences.state.preferences.language))
    }
    private var playerContent: AnyView {
        if let controller = watch.player {
            return AnyView(
                ConfiguredPlaybackPane(
                    controller: controller, preferences: preferences,
                    roomNotice: shared.playerNotice, onSaved: watch.preferencesChanged,
                    onOpenCall: {
                        meet.present()
                        showMeet = true
                    }
                )
                .id(controller.scope.mediaGeneration))
        }
        return AnyView(EmptyView())
    }
    private func close() async {
        let sessionOwner = watch
        let catalogOwner = library
        await meet.close()
        await shared.close()
        await sessionOwner.close()
        await room.close()
        await account.close()
        await catalogOwner.closeAndWait()
    }
    private func chooseFolder() {
        guard library.canConfigure else { return }
        let picker = NSOpenPanel()
        picker.canChooseDirectories = true
        picker.canChooseFiles = false
        picker.allowsMultipleSelection = false
        picker.title = SyncWatchCopy.text("folder", language: preferences.state.preferences.language)
        picker.prompt = SyncWatchCopy.text("chooseFolder", language: preferences.state.preferences.language)
        let selected: (NSApplication.ModalResponse) -> Void = { response in
            if response == .OK, let url = picker.url { library.choose(url) }
        }
        if let window = NSApp.keyWindow {
            picker.beginSheetModal(for: window, completionHandler: selected)
        } else {
            picker.begin(completionHandler: selected)
        }
    }

}

private struct AccountRoomBinding: Equatable {
    let authority: ObjectIdentifier?
    let name: String
}
private struct CallRoomBinding: Equatable {
    let owner: ObjectIdentifier
    let member: String
    let epoch: String
}
