"""SRv6 mobile user-plane state machine and SID path validator.

All tunnel / forwarding state modelled by this package is a deterministic
simulation. It never opens sockets or configures real network equipment.

Target runtime: Python 3.8.2 (standard library only).
"""

from .model import (
    Direction,
    EventType,
    FindingCode,
    Scenario,
    SessionPhase,
    Severity,
    SimulationReport,
    load_scenario,
    scenario_from_dict,
)
from .state_machine import InvalidTransition, UserPlaneStateMachine
from .engine import Simulation, run_with_recovery
from .recovery import RecoveryPlanner

__all__ = [
    "Direction",
    "EventType",
    "FindingCode",
    "Scenario",
    "SessionPhase",
    "Severity",
    "SimulationReport",
    "load_scenario",
    "scenario_from_dict",
    "InvalidTransition",
    "UserPlaneStateMachine",
    "Simulation",
    "run_with_recovery",
    "RecoveryPlanner",
    "__version__",
]

__version__ = "1.0.0"
