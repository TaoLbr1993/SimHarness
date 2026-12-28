"""Key-free Agent wrappers around the same policies used by the strategy lab."""

import json

from trafficverse.agent_harness.tracing import record_response
from trafficverse.api.models import VehicleControlRequest
from trafficverse.controllers.driving_policies import PolicyName, decide
from trafficverse.domain.models.observation import VehicleObservation


class _RuleDriver:
    policy: PolicyName

    def decide(
        self, observations: tuple[VehicleObservation, ...]
    ) -> tuple[VehicleControlRequest, ...]:
        """Only issue actions for vehicles whose observations support a decision."""
        actions = []
        explanations = []
        for observation in observations:
            vehicle_id = observation.ego.vehicle_id
            result = decide(self.policy, observation)
            command = result.command
            explanations.append(
                {
                    "vehicle_id": vehicle_id,
                    "policy": self.policy,
                    "reason": result.reason,
                    "leader_id": result.leader_id,
                    "influence_id": result.influence_id,
                    "gap_m": result.gap_m,
                    "desired_gap_m": result.desired_gap_m,
                    "closing_speed_mps": result.closing_speed_mps,
                    "target_speed_mps": result.target_speed_mps,
                    "desired_acceleration_mps2": command.desired_acceleration_mps2
                    if command
                    else None,
                }
            )
            if command is not None:
                actions.append(
                    VehicleControlRequest(
                        vehicle_id=vehicle_id,
                        desired_acceleration_mps2=command.desired_acceleration_mps2,
                    )
                )
        record_response(json.dumps(explanations, allow_nan=False, ensure_ascii=False))
        return tuple(actions)


class BalancedDriver(_RuleDriver):
    """Moderate acceleration and following distances for city traffic."""

    policy: PolicyName = "balanced"


class EcoDriver(_RuleDriver):
    """Gentle acceleration and a larger time headway."""

    policy: PolicyName = "eco"


class SwiftDriver(_RuleDriver):
    """Faster acceleration toward the lane limit with a shorter time headway."""

    policy: PolicyName = "swift"


class IdmDriver(_RuleDriver):
    """Use a dynamic gap based on speed and approach rate."""

    policy: PolicyName = "idm"


class DefensiveDriver(_RuleDriver):
    """Allow room for a reaction delay and unequal braking distances."""

    policy: PolicyName = "defensive"


class SmoothDriver(_RuleDriver):
    """Limit normal acceleration changes using the measured engine response."""

    policy: PolicyName = "smooth"


class PreviewDriver(_RuleDriver):
    """Anticipate braking by the first two visible cars in the same lane."""

    policy: PolicyName = "preview"


class QueueDriver(_RuleDriver):
    """Use a low-speed spacing and restart rule in stop-and-go traffic."""

    policy: PolicyName = "queue"


class MergeAssistDriver(_RuleDriver):
    """Leave room for a nearby vehicle whose observed path converges ahead."""

    policy: PolicyName = "merge_assist"
