from pydantic import StrictBool, StrictFloat, StrictInt

from walkie_core.base import CoreModel
from walkie_core.catalog.interests import VENUE_INTERESTS, Interest
from walkie_core.questionnaire.answers import Answers, chosen, chosen_one

P2_SELECTED_WEIGHT = 1.0
P2_OTHER_WEIGHT = 0.2
P1_GROUP_BONUS = 0.3

P1_GROUPS: dict[str, frozenset[Interest]] = {
    "embankment_views": frozenset({Interest.WATER, Interest.VIEWPOINTS}),
    "old_center": frozenset({Interest.ARCHITECTURE_HISTORY, Interest.QUIET_COURTYARDS, Interest.PHOTOGENIC_PLACES}),
    "parks_green": frozenset({Interest.PARKS_NATURE, Interest.OUTDOOR_SPORTS}),
    "city_venues": frozenset({Interest.COFFEE_DESSERTS, Interest.FOOD_MARKETS, Interest.LOCAL_SHOPS}),
}
P9_SPEED_KMH: dict[str, float] = {"fast": 5.5, "medium": 4.5, "slow": 3.5}
P10_LIMIT_M: dict[str, int] = {"up_to_3": 3000, "from_3_to_5": 5000, "from_5_to_8": 8000, "over_8": 12000}
P11_VENUE_FACTOR: dict[str, float] = {"must_have": 1.3, "if_on_the_way": 1.0, "rarely": 0.6, "no_stops": 0.3}


class Preferences(CoreModel):
    """Вектор предпочтений из анкеты профиля v2.0 (дизайн, раздел 6). Только то, что идет в отбор."""

    weights: dict[Interest, StrictFloat]
    speed_kmh: StrictFloat
    distance_limit_m: StrictInt
    avoid_bars: StrictBool
    avoid_noisy: StrictBool
    avoid_long_legs: StrictBool


def build_preferences(answers: Answers, default_speed_kmh: float, default_distance_limit_m: int) -> Preferences:
    selected = set(chosen(answers, "P2"))
    weights = {interest: P2_SELECTED_WEIGHT if interest.value in selected else P2_OTHER_WEIGHT for interest in Interest}
    p1 = chosen_one(answers, "P1")
    for interest in P1_GROUPS.get(p1, frozenset()) if p1 else ():
        weights[interest] += P1_GROUP_BONUS
    p11 = chosen_one(answers, "P11")
    if p11:
        for interest in VENUE_INTERESTS:
            weights[interest] *= P11_VENUE_FACTOR[p11]
    top = max(weights.values())
    p9 = chosen_one(answers, "P9")
    p10 = chosen_one(answers, "P10")
    avoid = set(chosen(answers, "P13"))
    return Preferences(
        weights={interest: weight / top for interest, weight in weights.items()},
        speed_kmh=P9_SPEED_KMH[p9] if p9 else default_speed_kmh,
        distance_limit_m=P10_LIMIT_M[p10] if p10 else default_distance_limit_m,
        avoid_bars="bars_alcohol" in avoid,
        avoid_noisy="noisy_crowded" in avoid,
        avoid_long_legs="long_transfers" in avoid,
    )


def ranked_interests(answers: Answers) -> list[Interest]:
    """Интересы P2 по весу: сначала выбранные с бонусом P1, затем остальные; порядок внутри – как в P2."""
    selected = set(chosen(answers, "P2"))
    p1 = chosen_one(answers, "P1")
    group = P1_GROUPS.get(p1, frozenset()) if p1 else frozenset()
    order = list(Interest)
    return sorted(order, key=lambda i: (i.value not in selected, i not in group, order.index(i)))
