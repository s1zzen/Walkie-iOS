from fastapi import APIRouter

from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import ClientConfig, ClientFeatures, DetectorConfig, Variant
from walkie_api.security import CurrentUser
from walkie_api.settings import get_protocol, get_settings

router = APIRouter(tags=["config"], route_class=ContractRoute)


@router.get("/v1/config", response_model=ClientConfig, response_model_exclude_none=True)
async def get_client_config(user: CurrentUser) -> ClientConfig:
    protocol = get_protocol()
    detector = protocol.detector
    return ClientConfig(
        features=ClientFeatures(social_enabled=get_settings().social_enabled),
        budget_min_s=protocol.budget_min_s,
        budget_max_s=protocol.budget_max_s,
        budget_presets_s=list(protocol.budget_presets_s),
        generation_long_wait_s=protocol.generation_long_wait_s,
        inactivity_timeout_s=protocol.inactivity_timeout_s,
        detector=DetectorConfig(
            variant=Variant(detector.variant.value),
            corridor_m=detector.corridor_m,
            confirm_s=detector.confirm_s,
            steps_window_s=detector.steps_window_s,
            mute_after_false_s=detector.mute_after_false_s,
            renotify_interval_s=detector.renotify_interval_s,
            renotify_max=detector.renotify_max,
        ),
        group_max_members=protocol.group_max_members,
        phrase_max_length=protocol.phrase_max_length,
        protocol_version=protocol.version,
    )
