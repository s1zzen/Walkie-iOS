import enum
import pathlib

import yaml
from pydantic import Field, StrictFloat, StrictInt, StrictStr

from walkie_core.base import CoreModel
from walkie_core.catalog.interests import Interest


class DetectorVariant(enum.StrEnum):
    A = "A"
    B1 = "B1"


class Detector(CoreModel):
    variant: DetectorVariant
    corridor_m: StrictInt = Field(gt=0)
    confirm_s: StrictInt = Field(ge=0)
    steps_window_s: StrictInt = Field(ge=0)
    mute_after_false_s: StrictInt = Field(ge=0)
    renotify_interval_s: StrictInt = Field(ge=0)
    renotify_max: StrictInt = Field(ge=0)


class Protocol(CoreModel):
    """Параметры протокола эксперимента (`protocol.yaml`, дизайн, раздел 12)."""

    version: StrictStr
    timezone: StrictStr
    k_levels: tuple[StrictInt, ...] = Field(min_length=1)
    k_min_budget_s: dict[StrictInt, StrictInt]
    k_salt: StrictStr
    branch_salt: StrictStr
    candidates_top: StrictInt = Field(gt=0)
    candidates_per_interest: StrictInt = Field(gt=0)
    max_same_interest: StrictInt = Field(gt=0)
    max_venues: StrictInt = Field(gt=0)
    tolerance_min: StrictFloat = Field(gt=0)
    tolerance_max: StrictFloat = Field(gt=0)
    budget_min_s: StrictInt
    budget_max_s: StrictInt
    budget_presets_s: tuple[StrictInt, ...]
    min_places: StrictInt = Field(ge=1)
    radius_initial_m: StrictInt = Field(gt=0)
    radius_step_m: StrictInt = Field(gt=0)
    radius_max_m: StrictInt = Field(gt=0)
    visit_radius_m: StrictInt = Field(gt=0)
    min_dwell_s: StrictInt = Field(ge=0)
    tortuosity: StrictFloat = Field(ge=1)
    default_speed_kmh: StrictFloat = Field(gt=0)
    default_distance_limit_m: StrictInt = Field(gt=0)
    long_leg_limit_m: StrictInt = Field(gt=0)
    max_alternatives: StrictInt = Field(ge=0)
    start_window_s: StrictInt
    inactivity_timeout_s: StrictInt
    walk_stale_after_s: StrictInt
    rating_reminder_after_s: StrictInt = Field(gt=0)
    invite_link_ttl_s: StrictInt = Field(gt=0)
    steps_daily_max: StrictInt = Field(gt=0)
    generation_long_wait_s: StrictInt
    phrase_confidence_min: StrictFloat = Field(ge=0, le=1)
    phrase_max_length: StrictInt = Field(gt=0)
    phrase_parse_timeout_s: StrictFloat = Field(gt=0)
    group_max_members: StrictInt = Field(ge=2)
    group_min_ready: StrictInt = Field(gt=0)
    group_collect_s: StrictInt = Field(gt=0)
    group_reminder_after_s: StrictInt = Field(gt=0)
    group_vote_s: StrictInt = Field(gt=0)
    group_finish_after_s: StrictInt = Field(gt=0)
    group_variants: StrictInt = Field(gt=0)
    group_variant_places: StrictInt = Field(gt=0)
    detector: Detector
    visit_s: dict[Interest, StrictInt]
    named_visit_s: dict[StrictStr, StrictInt] = Field(default_factory=dict)

    def k_levels_for(self, budget_s: int) -> tuple[int, ...]:
        return tuple(k for k in self.k_levels if budget_s >= self.k_min_budget_s.get(k, 0))

    def radii_m(self) -> list[int]:
        radii = list(range(self.radius_initial_m, self.radius_max_m, self.radius_step_m))
        return [*radii, self.radius_max_m]


def load_protocol(path: pathlib.Path) -> Protocol:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    # Ключи visit_s в YAML – строки, enum из них собирается в нестрогом режиме.
    return Protocol.model_validate(raw, strict=False)
