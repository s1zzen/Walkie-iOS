import Foundation
import SwiftUI
import WalkieCore

struct RehearsalState: Decodable {
    let kind, arm, sample: String
    let area, motive, count, end: Int
    let links, answers: [String:String]
    let votes: [String:Int]
    let choice: Int?
    let started, finished, clicked, ready: Bool
    let offer: String?
    let offer_ready: Bool?
    let offer_at: Int?
    let offer_blocker: String?
    let survey: [String:String]?
    var solo: Bool { kind == "solo" }
    static let names = ["Архитектура", "Тихие дворы", "Прогулка у воды"]

    // The treatment is never an input to place selection.
    static func plan(area: Int, variant: Int, key: String) throws -> RoutePlan {
        guard RouteRequest.startAreas.indices.contains(area), names.indices.contains(variant) else {
            throw RouteRequestError.unsupportedArea
        }
        let all = try DemoRouteCatalog.route(for: RouteRequest(startArea: RouteRequest.startAreas[area],
            durationMinutes: 90, mood: "Больше движения"))
        var places = all.pois
        guard places.count == 6, var previous = all.start else { throw RouteRequestError.invalidCoordinate }
        places.remove(at: [4, 2, 1][variant])
        let id = "qa-" + key + "-" + String(variant)
        let legs = places.enumerated().map { index, poi in
            defer { previous = poi.coordinate }
            return RouteLeg(id: id + "-leg-" + String(index), coordinates: [previous, poi.coordinate])
        }
        let route = RoutePlan(id: id, routeID: id, title: all.title, pois: places, legs: legs,
                              isDemo: true, start: all.start, end: places.last?.coordinate)
        try route.validate()
        return route
    }
    func caption(for place: RoutePOI) -> String {
        if !solo { return place.displayCategory }
        let fact = RouteRequest.startAreas[area] + " · " + place.displayCategory
        return arm == "C" ? "В выбранном тобой районе · " + fact : "Район и категория места · " + fact
    }
}

@MainActor final class RehearsalModel: ObservableObject {
    @Published var snapshot: RehearsalState?
    @Published var error: String?
    @Published var busy = false
    private let defaults: UserDefaults
    private let storage = "walkie.rehearsal.v1." + (ProcessInfo.processInfo.environment["WALKIE_TEST_STORAGE_ID"].map { $0 + "." } ?? "")
    static var base: URL? {
        guard let raw = Bundle.main.object(forInfoDictionaryKey: "WalkieRehearsalURL") as? String,
              let url = URL(string: raw), url.host != nil,
              url.scheme == "https" || (BackendClient.developmentHTTPAllowed && url.host == "127.0.0.1" && url.scheme == "http")
        else { return nil }
        return url
    }
    init(defaults: UserDefaults = .standard) { self.defaults = defaults }
    var key: String { defaults.string(forKey: storage+"plan") ?? "" }
    var hasSession: Bool { !key.isEmpty }
    var activePlan: String? { defaults.string(forKey: storage+"active") }
    func reset() {
        for name in ["token","plan","active","pending","assignment"] { defaults.removeObject(forKey: storage+name) }
        snapshot = nil
        error = nil
    }
    func resume(webCode: String) async {
        let code = webCode.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !hasSession, !busy, code.count == 32, code.allSatisfy({ "0123456789abcdef".contains($0) }) else {
            error = "Введи полный код задания из браузера."
            return
        }
        defaults.set(code,forKey:storage+"token")
        defaults.set(UUID().uuidString,forKey:storage+"plan")
        await request("read")
        if snapshot == nil {
            reset()
            error = "Не удалось открыть задание. Проверь код и подключение."
        }
    }
    func request(_ action: String, _ value: String = "", extra: [String:String] = [:]) async {
        guard let base = Self.base, !busy else { return }
        busy = true
        defer { busy = false }
        error = nil
        let assignmentKey = storage + "assignment"
        var body = extra
        body["action"] = action
        body["value"] = value
        if action == "vote" || action == "select" {
            body["event_id"] = extra["event_id"] ?? UUID().uuidString.lowercased()
        }
        if !hasSession && ["solo","group"].contains(action) {
            // Save the consented parameters before sending. The server reuses the assignment
            // for the same session token even if only its first response was lost.
            let plan = UUID().uuidString
            let fields = ["action", "area", "motive", "method", "start", "end", "consent"]
            let assignment: [String: Any] = ["plan": plan, "base": base.absoluteString,
                                             "body": body.filter { fields.contains($0.key) }]
            defaults.set(assignment, forKey: assignmentKey)
            defaults.set(UUID().uuidString.lowercased().replacingOccurrences(of: "-", with: ""), forKey: storage+"token")
            defaults.set(plan, forKey: storage+"plan")
        }
        let pending = defaults.dictionary(forKey: assignmentKey)
        if let pending {
            guard pending["plan"] as? String == key, pending["base"] as? String == base.absoluteString,
                  let initial = pending["body"] as? [String:String], let kind = initial["action"],
                  (kind == "solo" || kind == "group"), action == "read" || action == kind else {
                error = "Не удалось восстановить параметры задания на этом стенде. Начни новый тест."
                return
            }
            body = initial
        }
        guard let token = defaults.string(forKey: storage+"token") else { return }
        let requestPlan = key
        do {
            var r = URLRequest(url: base.appendingPathComponent("session"), timeoutInterval: 8)
            r.httpMethod = "POST"
            r.setValue("application/json",forHTTPHeaderField:"Content-Type")
            r.setValue(token,forHTTPHeaderField:"X-Session")
            r.httpBody = try JSONEncoder().encode(body)
            let (data, response) = try await URLSession.shared.data(for:r)
            guard requestPlan == key else { return }
            let status = (response as? HTTPURLResponse)?.statusCode
            guard status == 200 else {
                if status != 400 { throw URLError(.badServerResponse) }
                error = "Проверь время и этап теста. Обнови данные или начни новый сценарий."
                return
            }
            let state = try JSONDecoder().decode(RehearsalState.self, from:data)
            guard state.sample == "qa", (0...3).contains(state.count), (0...1).contains(state.area),
                  (0...2).contains(state.motive), pending == nil || state.kind == body["action"]
            else { throw URLError(.cannotParseResponse) }
            if pending != nil { defaults.removeObject(forKey: assignmentKey) }
            snapshot = state
        } catch {
            guard requestPlan == key else { return }
            self.error = pending == nil
                ? "Тестовый сервис недоступен. Проверь подключение к стенду и повтори."
                : "Не удалось получить задание. Нажми «Обновить», чтобы повторить с теми же параметрами."
        }
    }
    func activate(_ plan: RoutePlan) {
        defaults.set(plan.id, forKey:storage+"active")
    }
    func record(_ record: SessionRecord?) async {
        guard let record, record.route.isDemo, record.route.id == activePlan else { return }
        if record.state == .finished { defaults.set("finish",forKey:storage+"pending") }
        else if record.state == .recording && defaults.string(forKey:storage+"pending") == nil {
            defaults.set("start",forKey:storage+"pending")
        }
        await flush()
    }
    func flush() async {
        guard !busy, let pending = defaults.string(forKey:storage+"pending") else { return }
        if snapshot?.started != true {
            await request("start")
            guard error == nil, snapshot?.started == true else { return }
        }
        if pending == "finish" {
            await request("finish")
            guard error == nil, snapshot?.finished == true else { return }
        }
        if defaults.string(forKey:storage+"pending") == pending { defaults.removeObject(forKey:storage+"pending") }
        else { await flush() }
    }
}

struct RehearsalView: View {
    @ObservedObject var model: RehearsalModel
    let open: (RoutePlan) async -> Bool
    @Environment(\.dismiss) private var dismiss
    @State private var webCode = ""
    @State private var area = 0
    @State private var motive = 0
    @State private var method = "maps"
    @State private var start = Date().addingTimeInterval(120)
    @State private var end = Date().addingTimeInterval(5520)
    @State private var consent = false
    @State private var group = false
    @State private var confirmReset = false

    var body: some View {
        NavigationStack {
            Form {
                Section { Text("Репетиция с условными маршрутами. Данные хранятся на тестовом сервере отдельно от исследования. Платежей нет.").font(.footnote) }
                if let s = model.snapshot { assigned(s) }
                else if !model.hasSession { entry }
                if let message = model.error { Text(message).foregroundStyle(.red) }
                if model.busy { ProgressView() }
                if model.hasSession {
                    Button("Обновить") { Task { await reload() } }
                    Button("Новый тест", role:.destructive) { confirmReset = true }
                }
            }.disabled(model.busy)
            .onChange(of:model.snapshot?.kind) { _,kind in
                if kind == "solo", let state = model.snapshot, state.count > 0 {
                    Task { await model.request("card") }
                }
            }
            .confirmationDialog("Отвязать тест от этого устройства?", isPresented:$confirmReset) {
                Button("Начать новый тест",role:.destructive) { model.reset(); consent = false }
            }
            .navigationTitle("Walkie · тест").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Закрыть") { dismiss() } }
            .task { if model.hasSession { await reload() } }
        }
    }

    private func reload() async { await model.request("read"); if model.error == nil { await model.flush() } }

    @ViewBuilder private var entry: some View {
        Section("Задание из браузера") {
            SecureField("Код задания",text:$webCode).textInputAutocapitalization(.never).autocorrectionDisabled()
            Button("Продолжить по коду") { Task { await model.resume(webCode:webCode); webCode = "" } }
                .disabled(webCode.isEmpty)
        }
        Section("План прогулки") {
            Picker("Формат",selection:$group) { Text("Один").tag(false); Text("С друзьями").tag(true) }.pickerStyle(.segmented)
            Picker("Район",selection:$area) { ForEach(0..<2) { Text(RouteRequest.startAreas[$0]).tag($0) } }
            DatePicker("С",selection:$start,in:Date()...)
            DatePicker("До",selection:$end,in:start...)
            Picker("Обычно ищу",selection:$method) {
                Text("На карте").tag("maps"); Text("В подборках").tag("lists"); Text("Иначе").tag("other")
            }
            Picker("Цель",selection:$motive) { ForEach(0..<3) { Text(RouteRequest.moods[$0]).tag($0) } }
            Toggle(group ? "Мы втроём согласны на тест. Используем вымышленные данные." : "Согласен на тест. Готового плана пока нет.",isOn:$consent).accessibilityIdentifier("rehearsal.consent")
            Button("Получить задание") {
                Task { await model.request(group ? "group" : "solo",extra:["area":String(area),"motive":String(motive),
                    "method":method,"start":String(Int(start.timeIntervalSince1970)),"end":String(Int(end.timeIntervalSince1970)),"consent":"yes"]) }
            }.disabled(!consent || end <= start || start.timeIntervalSinceNow < -60 || end.timeIntervalSinceNow > (group ? 86400 : 604800))
            .onChange(of: group) { _,_ in consent = false }
            Text(group ? "Выбери время в ближайшие сутки." : "Выбери время в ближайшие семь дней.").font(.caption)
        }
    }

    @ViewBuilder private func assigned(_ s: RehearsalState) -> some View {
        Section(s.solo ? "Моя прогулка" : "Компания · 3 человека") {
            Text(RouteRequest.startAreas[s.area] + " · " + RouteRequest.moods[s.motive])
            Text("До " + Date(timeIntervalSince1970:Double(s.end)).formatted())
            if s.solo && s.count == 0 { Text("Спланируй прогулку привычным способом. После указанного времени открой опрос.") }
            if s.survey != nil { Text("Ответ получен") }
            else {
                ForEach(s.links.keys.sorted(),id:\.self) { role in
                    if let token = s.links[role], let base = RehearsalModel.base, let url = URL(string: base.absoluteString + "/#" + token) {
                        let name = s.solo ? "Опрос после прогулки" : (role == "friend1" ? "Друг 1" : "Друг 2")
                        HStack {
                            Link(name,destination:url)
                            Spacer()
                            if let answer = s.answers[role] { Text(answer == "yes" ? "Подходит" : "Не подходит").font(.caption) }
                            ShareLink(item:url) { Image(systemName:"square.and.arrow.up") }.buttonStyle(.borderless)
                        }
                    }
                }
                Text("Локальная ссылка откроется на устройстве с подключением к тестовому серверу.").font(.caption)
            }
        }
        if !s.finished {
            ForEach(0..<s.count,id:\.self) { i in
                if let plan = try? RehearsalState.plan(area:s.area,variant:i,key:model.key) {
                    Section(s.solo ? plan.title : RehearsalState.names[i]) {
                        ForEach(plan.pois) { poi in
                            VStack(alignment:.leading) { Text(poi.name); Text(s.caption(for:poi)).font(.caption).foregroundStyle(.secondary) }
                        }
                        if !s.solo {
                            Button("Голосовать · " + String(s.votes.values.filter { $0 == i }.count)) {
                                Task { await model.request("vote",String(i)) }
                            }.disabled(s.started)
                        }
                        Button("Открыть маршрут") {
                            Task {
                                if s.solo { await model.request("details") }
                                if !s.solo && !s.started { await model.request("select",String(i)) }
                                guard s.solo || model.snapshot?.choice == i else { return }
                                if await open(plan) { model.activate(plan); dismiss() }
                            }
                        }.disabled(s.started && !s.solo && s.choice != i).accessibilityIdentifier("rehearsal.open.\(i)")
                    }
                }
            }
        } else {
            Section("Следующая прогулка") {
                if let offer = s.offer {
                    if let preview = try? RehearsalState.plan(area:1-s.area,variant:0,key:model.key) {
                        Text(preview.title + " · 5 мест")
                        Text(preview.pois.prefix(2).map(\.name).joined(separator:" → ") + " и ещё 3 места").font(.caption)
                    }
                    Text(offer == "subscription" ? "Подписка на 30 дней · 299 ₽, автопродление за 299 ₽" :
                            (offer == "once" ? "Одна прогулка · 299 ₽ без продления" : "Один маршрут · " + offer + " ₽"))
                    if s.clicked { Text("Тест завершён. Списаний и подписок нет.") }
                    else { Button("Проверить предложение") { Task { await model.request("intent") } } }
                } else if s.offer_ready == false {
                    if s.offer_blocker == "survey" {
                        Text("Сначала заполни опрос после прогулки и нажми «Обновить».")
                    } else if s.offer_blocker == "share" {
                        Text("Для продолжения нужно, чтобы друг открыл ссылку. Затем нажми «Обновить».")
                    } else if let time = s.offer_at {
                        Text("Следующий план будет доступен не раньше " + Date(timeIntervalSince1970: Double(time)).formatted() + ". Затем нажми «Обновить».")
                    } else { Text("Следующий план пока недоступен. Обнови данные позже.") }
                } else { Button("Запросить следующий план") { Task { await model.request("next") } } }
            }
        }
    }
}
