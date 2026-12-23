import XCTest
import WalkieCore
@testable import Walkie

@MainActor final class RehearsalTests: XCTestCase {
    func testFixtureHasDistinctAlternativesAndFixedFirstRoute() async throws {
        for area in 0...1 {
            let plans = try (0...2).map { try RehearsalState.plan(area:area,variant:$0,key:"test") }
            XCTAssertEqual(Set(plans.map { $0.pois.map(\.id) }).count, 3)
            XCTAssertTrue(plans.allSatisfy { $0.pois.count == 5 && $0.isDemo })
            XCTAssertEqual(plans[0],try RehearsalState.plan(area:area,variant:0,key:"test"))
        }
        XCTAssertThrowsError(try RehearsalState.plan(area:0,variant:3,key:"test"))
    }

    func testPrivateRehearsal() async throws {
        try XCTSkipUnless(ProcessInfo.processInfo.environment["WALKIE_RUN_REHEARSAL"] == "1")
        let suite = "RehearsalTests." + UUID().uuidString
        let store = try XCTUnwrap(UserDefaults(suiteName:suite))
        defer { store.removePersistentDomain(forName:suite) }
        let model = RehearsalModel(defaults:store)
        let now = Int(Date().timeIntervalSince1970)
        let input = ["area":"0","start":String(now),"end":String(now+300),"motive":"1","method":"maps","consent":"yes"]
        await model.request("group",extra:input)
        let state = try XCTUnwrap(model.snapshot, model.error ?? "")
        XCTAssertEqual(state.links.count,2)
        let restored = RehearsalModel(defaults:store)
        await restored.request("read")
        XCTAssertEqual(restored.snapshot?.links,state.links)
        await restored.request("vote","0")
        await restored.request("select","0")
        XCTAssertEqual(restored.snapshot?.choice,0)
        let plan = try RehearsalState.plan(area:0,variant:0,key:restored.key)
        restored.activate(plan)
        await restored.request("start")
        await restored.request("finish")
        XCTAssertEqual(restored.snapshot?.finished, true)
        await restored.request("next")
        XCTAssertNil(restored.error)
        XCTAssertNil(restored.snapshot?.offer)
        XCTAssertEqual(restored.snapshot?.offer_ready, false)
        XCTAssertEqual(restored.snapshot?.clicked, false)
        restored.reset()
        await restored.request("solo",extra:input)
        XCTAssertNotNil(restored.snapshot?.links["survey"])
        let code = try XCTUnwrap(store.string(forKey:"walkie.rehearsal.v1.token"))
        let assignment = restored.snapshot?.links
        restored.reset()
        await restored.resume(webCode:code)
        XCTAssertEqual(restored.snapshot?.links,assignment)
        XCTAssertTrue(["A","B","C"].contains(restored.snapshot?.arm ?? ""))
    }
}
