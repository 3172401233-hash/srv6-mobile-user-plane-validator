"""Deterministic per-timeslice traffic accounting.

Packets are offered per direction and propagate through the ordered tunnel
legs of the computed path chain.  Each leg is resolved by
:meth:`DataPlane.inspect_leg`; a failed binding drops the cohort and records
the reason.  A leg that forwards over a non-control anchor marks the cohort
as routed via the old anchor (the "return traffic still uses the old path"
symptom), even if a later leg drops it.
"""
from __future__ import annotations

from typing import Dict, List

from .dataplane import DataPlane
from .model import DirectionTraffic, LegTraffic, UserPlanePath
from .state_machine import SessionState


def account_direction(
    direction: str,
    legs: List[UserPlanePath],
    dp: DataPlane,
    state: SessionState,
    offered: int,
) -> DirectionTraffic:
    result = DirectionTraffic(direction=direction, offered=offered)
    cohort = offered
    routed_old = False
    stale_counted = False

    for path in legs:
        inspection = dp.inspect_leg(path, state.control_anchor, state.gnb_id)
        leg = LegTraffic(
            path_id=path.path_id,
            purpose=path.purpose,
            direction=direction,
            offered=cohort,
            delivered=0,
            lost=0,
            misrouted=0,
        )

        if inspection.status == "drop":
            reason = inspection.drop_code.value if inspection.drop_code else "drop"
            leg.lost = cohort
            leg.status = "dropped"
            leg.drop_node = inspection.drop_node
            leg.loss_reasons = {reason: cohort} if cohort else {}
            result.lost += cohort
            result.loss_reasons[reason] = result.loss_reasons.get(reason, 0) + cohort
            result.legs.append(leg)
            cohort = 0
            break

        leg.delivered = cohort
        if inspection.routed_old:
            routed_old = True
            leg.misrouted = cohort
            leg.status = "misrouted"
            if not stale_counted and cohort:
                result.stale_path_packets += cohort
                stale_counted = True
        else:
            leg.status = "forwarded"
        result.legs.append(leg)

    if cohort > 0:
        if routed_old:
            result.delivered_old_anchor += cohort
        else:
            result.delivered_correct += cohort
    return result


def account_session(
    dp: DataPlane,
    state: SessionState,
    paths: List[UserPlanePath],
    offered_uplink: int,
    offered_downlink: int,
) -> Dict[str, DirectionTraffic]:
    by_purpose = {path.purpose: path for path in paths}
    uplink_legs = [by_purpose["n3-uplink"], by_purpose["n6-uplink"]]
    downlink_legs = [by_purpose["n6-downlink"], by_purpose["n3-downlink"]]
    return {
        "uplink": account_direction(
            "uplink", uplink_legs, dp, state, offered_uplink
        ),
        "downlink": account_direction(
            "downlink", downlink_legs, dp, state, offered_downlink
        ),
    }
