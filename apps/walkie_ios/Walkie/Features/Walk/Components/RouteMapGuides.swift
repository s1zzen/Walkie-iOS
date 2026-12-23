import MapKit
import SwiftUI
import WalkieCore

/// Visual cues only. Neither an endpoint nor an arrow is a visit.
struct RouteMapGuides: MapContent {
    let plan: RoutePlan
    let viewport: RouteViewport

    var body: some MapContent {
        ForEach(viewport.arrows(for: plan)) { arrow in
            Annotation("", coordinate: arrow.point.coordinate) {
                Image(systemName: arrow.bothWays ? "arrow.left.and.right" : "arrow.right")
                    .font(.system(size: 12, weight: .heavy))
                    .foregroundStyle(.white)
                    .padding(3).background(WK.C.violet, in: Capsule())
                    .rotationEffect(.radians(arrow.angle - viewport.heading))
                    .accessibilityHidden(true)
                    .allowsHitTesting(false)
            }.annotationTitles(.hidden)
        }
        ForEach(RouteEndpoint.pins(for: plan)) { pin in
            Annotation(pin.title, coordinate: pin.coordinate.clLocation) {
                Circle()
                    .fill(pin.isStart ? WK.C.lime : WK.C.ink)
                    .frame(width: 15, height: 15)
                    .overlay(Circle().strokeBorder(WK.C.ink, lineWidth: 3))
                    .overlay(alignment: .bottom) {
                        Label(pin.title, systemImage: pin.isStart ? "play.fill" : "flag.checkered")
                            .font(.system(size: 12, weight: .bold))
                            .foregroundStyle(pin.isStart ? WK.C.ink : Color.white)
                            .padding(.horizontal, 9).padding(.vertical, 5)
                            .background(pin.isStart ? WK.C.lime : WK.C.ink, in: Capsule())
                            .overlay(Capsule().strokeBorder(.white, lineWidth: 2))
                            .fixedSize().offset(y: pin.atStop ? -31 : -17)
                    }
                    .shadow(color: .black.opacity(0.18), radius: 3, y: 1)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(pin.title)
                    .accessibilityIdentifier(pin.isStart ? "route.startPin" : "route.finishPin")
            }.annotationTitles(.hidden)
        }
    }
}

struct RouteEndpoint: Identifiable {
    let coordinate: Coordinate
    let title: String
    let isStart: Bool
    let atStop: Bool
    var id: Bool { isStart }

    static func pins(for plan: RoutePlan) -> [Self] {
        let start = plan.start ?? plan.legs.first?.coordinates.first
        let finish = plan.end ?? plan.legs.last?.coordinates.last
        func atStop(_ point: Coordinate) -> Bool { plan.pois.contains { $0.coordinate == point } }
        var result: [Self] = []
        if let start {
            result.append(Self(coordinate: start, title: start == finish ? "Старт и финиш" : "Старт",
                               isStart: true, atStop: atStop(start)))
        }
        // The API repeats the last POI as end when no separate destination was requested.
        if let finish, finish != start, finish != plan.pois.last?.coordinate {
            result.append(Self(coordinate: finish, title: "Финиш", isStart: false, atStop: atStop(finish)))
        }
        return result
    }
}

struct RouteViewport {
    var width: CGFloat = 0
    var visibleWidth: Double = 0
    var heading: Double = 0

    mutating func update(_ context: MapCameraUpdateContext) {
        visibleWidth = context.rect.width
        heading = context.camera.heading * .pi / 180
    }

    struct Arrow: Identifiable {
        let id: Int
        let point: MKMapPoint
        let angle: Double
        let from: Coordinate
        let to: Coordinate
        var bothWays: Bool
    }

    /// Keep a single two-way arrow when consecutive legs retrace the same street.
    func arrows(for plan: RoutePlan) -> [Arrow] {
        guard width > 0, visibleWidth > 0 else { return [] }
        let scale = visibleWidth / Double(width)
        let pins = (plan.pois.map(\.coordinate) + RouteEndpoint.pins(for: plan).map(\.coordinate))
            .map { MKMapPoint($0.clLocation) }
        var result: [Arrow] = []
        for leg in plan.legs {
            for (from, to) in zip(leg.coordinates, leg.coordinates.dropFirst()) {
                let a = MKMapPoint(from.clLocation), b = MKMapPoint(to.clLocation)
                let dx = b.x - a.x, dy = b.y - a.y
                guard hypot(dx, dy) >= 26 * scale else { continue }
                let mid = MKMapPoint(x: (a.x + b.x) / 2, y: (a.y + b.y) / 2)
                let angle = atan2(dy, dx)
                if let index = result.firstIndex(where: { $0.from == to && $0.to == from }) {
                    result[index].bothWays = true
                    continue
                }
                guard result.count < 24,
                      !pins.contains(where: { hypot($0.x - mid.x, $0.y - mid.y) < 34 * scale }),
                      !result.contains(where: { hypot($0.point.x - mid.x, $0.point.y - mid.y) < 62 * scale })
                else { continue }
                result.append(Arrow(id: result.count, point: mid, angle: angle,
                                    from: from, to: to, bothWays: false))
            }
        }
        return result
    }
}
