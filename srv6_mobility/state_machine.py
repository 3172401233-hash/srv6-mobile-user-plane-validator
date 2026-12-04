"""Mobile user-plane state machine.

The state machine owns the *control/authoritative* view of a UE session:
which UPF is the current anchor, which TEIDs the control plane has
negotiated and which target segment lists are intended.  The installed data
plane (segment lists on gNB / DN and flow tables on UPFs) is deliberately
owned by :mod:`srv6_mobility.dataplane` so that control/data drift -- the
bug described in the task -- remains visible to the validator.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .model import EventType, HandoverEvent, SessionPhase, TransitionRecord, UeSession


class InvalidTransition(RuntimeError):
    """Raised when an event is not legal in the current session phase."""


@dataclass
class SessionState:
    session_id: str
    ue_id: str
    gnb_id: str
    phase: SessionPhase
    control_anchor: str
    desired_ul_teid: int
    desired_dl_teid: int
    ue_ip: str = ""
    target_upf: Optional[str] = None
    # purpose ("n3-uplink" / "n3-downlink" / "n6-downlink") -> list id
    desired_lists: Dict[str, str] = field(default_factory=dict)
    rebuild_count: int = 0
    history: List[TransitionRecord] = field(default_factory=list)


# Events that do not move the lifecycle phase.
_PHASE_PRESERVING = {
    EventType.SID_UPDATE,
    EventType.TEID_UPDATE,
    EventType.FLOW_TABLE_FLUSH,
    EventType.PATH_REPAIR,
}

_LEGAL_PHASES: Dict[EventType, frozenset] = {
    EventType.SESSION_CREATE: frozenset(
        {SessionPhase.ABSENT, SessionPhase.RELEASED, SessionPhase.ESTABLISHED}
    ),
    EventType.HANDOVER_PREPARE: frozenset(
        {SessionPhase.ESTABLISHED, SessionPhase.MIGRATED, SessionPhase.RECOVERED}
    ),
    EventType.HANDOVER_COMMIT: frozenset(
        {
            SessionPhase.PREPARING,
            SessionPhase.ESTABLISHED,
            SessionPhase.MIGRATED,
            SessionPhase.RECOVERED,
        }
    ),
    EventType.SESSION_REBUILD: frozenset(
        {
            SessionPhase.ESTABLISHED,
            SessionPhase.PREPARING,
            SessionPhase.MIGRATED,
            SessionPhase.REBUILDING,
            SessionPhase.RECOVERED,
        }
    ),
    EventType.SESSION_RELEASE: frozenset(
        {
            SessionPhase.ESTABLISHED,
            SessionPhase.PREPARING,
            SessionPhase.SWITCHING,
            SessionPhase.MIGRATED,
            SessionPhase.REBUILDING,
            SessionPhase.RECOVERED,
        }
    ),
}


class UserPlaneStateMachine:
    """Per-session explicit state machine with auditable transitions."""

    def __init__(self) -> None:
        self.sessions: Dict[str, SessionState] = {}

    def add_session(self, session: UeSession) -> SessionState:
        if session.session_id in self.sessions:
            raise ValueError("session already registered: %s" % session.session_id)
        state = SessionState(
            session_id=session.session_id,
            ue_id=session.ue_id,
            gnb_id=session.gnb_id,
            phase=SessionPhase.ESTABLISHED,
            control_anchor=session.initial_upf,
            desired_ul_teid=session.ul_teid,
            desired_dl_teid=session.dl_teid,
            ue_ip=session.ue_ip,
        )
        state.history.append(
            TransitionRecord(
                timeslice=0,
                session_id=session.session_id,
                event_type=EventType.SESSION_CREATE.value,
                from_phase=SessionPhase.ABSENT.value,
                to_phase=SessionPhase.ESTABLISHED.value,
                note="session established on %s" % session.initial_upf,
            )
        )
        self.sessions[session.session_id] = state
        return state

    def get(self, session_id: str) -> SessionState:
        if session_id not in self.sessions:
            raise KeyError("unknown session: %s" % session_id)
        return self.sessions[session_id]

    def apply(self, event: HandoverEvent, timeslice: Optional[int] = None) -> TransitionRecord:
        at = event.at if timeslice is None else timeslice
        state = self.get(event.session_id)
        current = state.phase

        if event.type in _PHASE_PRESERVING:
            record = self._record(at, state, event, current, current, event.note)
            state.history.append(record)
            return record

        legal = _LEGAL_PHASES.get(event.type)
        if legal is not None and current not in legal:
            raise InvalidTransition(
                "event %s not legal for session %s in phase %s"
                % (event.type.value, event.session_id, current.value)
            )

        if event.type == EventType.SESSION_CREATE:
            target = SessionPhase.ESTABLISHED
            note = event.note or "session (re)created"
            if current == SessionPhase.RELEASED and event.target_upf:
                state.control_anchor = event.target_upf
            record = self._record(at, state, event, current, target, note)
            state.phase = target
            state.history.append(record)
            return record

        if event.type == EventType.HANDOVER_PREPARE:
            if not event.target_upf:
                raise InvalidTransition("handover_prepare requires target_upf")
            state.target_upf = event.target_upf
            if event.target_lists:
                state.desired_lists.update(event.target_lists)
            if event.new_ul_teid is not None:
                state.desired_ul_teid = event.new_ul_teid
            if event.new_dl_teid is not None:
                state.desired_dl_teid = event.new_dl_teid
            record = self._record(
                at,
                state,
                event,
                current,
                SessionPhase.PREPARING,
                event.note or "prepare anchor %s" % event.target_upf,
            )
            state.phase = SessionPhase.PREPARING
            state.history.append(record)
            return record

        if event.type == EventType.HANDOVER_COMMIT:
            anchor = event.target_upf or state.target_upf
            if not anchor:
                raise InvalidTransition("handover_commit requires target_upf")
            state.control_anchor = anchor
            state.target_upf = None
            if event.new_ul_teid is not None:
                state.desired_ul_teid = event.new_ul_teid
            if event.new_dl_teid is not None:
                state.desired_dl_teid = event.new_dl_teid
            if event.target_lists:
                state.desired_lists.update(event.target_lists)
            record = self._record(
                at,
                state,
                event,
                current,
                SessionPhase.MIGRATED,
                event.note or "anchor switched to %s" % anchor,
            )
            state.phase = SessionPhase.MIGRATED
            state.history.append(record)
            return record

        if event.type == EventType.SESSION_REBUILD:
            if event.target_upf:
                state.control_anchor = event.target_upf
            if event.new_ul_teid is not None:
                state.desired_ul_teid = event.new_ul_teid
            if event.new_dl_teid is not None:
                state.desired_dl_teid = event.new_dl_teid
            if event.target_lists:
                state.desired_lists.update(event.target_lists)
            state.rebuild_count += 1
            rebuilding = self._record(
                at,
                state,
                event,
                current,
                SessionPhase.REBUILDING,
                event.note or "session rebuild #%d" % state.rebuild_count,
            )
            state.phase = SessionPhase.REBUILDING
            state.history.append(rebuilding)
            recovered = self._record(
                at,
                state,
                event,
                SessionPhase.REBUILDING,
                SessionPhase.RECOVERED,
                "rebuild complete and bindings reinstalled",
            )
            state.phase = SessionPhase.RECOVERED
            state.history.append(recovered)
            return recovered

        if event.type == EventType.SESSION_RELEASE:
            record = self._record(
                at, state, event, current, SessionPhase.RELEASED, event.note
            )
            state.phase = SessionPhase.RELEASED
            state.history.append(record)
            return record

        raise InvalidTransition("unhandled event type: %s" % event.type)

    def mark_recovered(self, session_id: str, timeslice: int, note: str = "") -> TransitionRecord:
        state = self.get(session_id)
        record = self._record(
            timeslice,
            state,
            HandoverEvent(at=timeslice, type=EventType.PATH_REPAIR, session_id=session_id),
            state.phase,
            SessionPhase.RECOVERED,
            note or "validation clean",
        )
        state.phase = SessionPhase.RECOVERED
        state.history.append(record)
        return record

    @staticmethod
    def _record(
        at: int,
        state: SessionState,
        event: HandoverEvent,
        from_phase: SessionPhase,
        to_phase: SessionPhase,
        note: str,
    ) -> TransitionRecord:
        return TransitionRecord(
            timeslice=at,
            session_id=state.session_id,
            event_type=event.type.value,
            from_phase=from_phase.value if isinstance(from_phase, SessionPhase) else str(from_phase),
            to_phase=to_phase.value if isinstance(to_phase, SessionPhase) else str(to_phase),
            note=note,
        )
