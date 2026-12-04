"""Simulation engine: walk timeslices, apply events, compute paths/reports."""
from __future__ import annotations

import copy
from typing import Dict, List

from .dataplane import DataPlane
from .model import (
    DirectionTraffic,
    FlowEntry,
    HandoverEvent,
    RecoveryPlan,
    SimulationReport,
    SliceResult,
    TrafficTotals,
)
from .path_builder import build_session_paths
from .recovery import RecoveryPlanner
from .state_machine import UserPlaneStateMachine
from .traffic import account_session
from .validator import SidPathValidator, aggregate_error_anchors


class Simulation:
    def __init__(self, scenario) -> None:
        self.scenario = scenario
        self.machine = UserPlaneStateMachine()
        for session in scenario.sessions:
            self.machine.add_session(session)
        self.dp = DataPlane(scenario)
        self.validator = SidPathValidator(scenario)
        self.slice_results: List[SliceResult] = []

    # -- event application -------------------------------------------------

    def _apply_event(self, event: HandoverEvent, timeslice: int):
        event = HandoverEvent(
            at=timeslice,
            type=event.type,
            session_id=event.session_id,
            target_upf=event.target_upf,
            target_sid=event.target_sid,
            new_ul_teid=event.new_ul_teid,
            new_dl_teid=event.new_dl_teid,
            list_id=event.list_id,
            segments=list(event.segments) if event.segments else None,
            node_id=event.node_id,
            target_lists=dict(event.target_lists) if event.target_lists else None,
            order=event.order,
            note=event.note,
        )
        state = self.machine.get(event.session_id)

        # Capture pre-switch bindings so commit/rebuild can retire them.
        old_ul_teid = state.desired_ul_teid
        old_dl_teid = state.desired_dl_teid
        old_anchor = state.control_anchor

        record = self.machine.apply(event, timeslice)

        etype = event.type.value
        if etype == "handover_prepare":
            self._on_prepare(event, timeslice)
        elif etype == "handover_commit":
            self._on_commit(event, timeslice, old_ul_teid, old_dl_teid, old_anchor)
        elif etype == "session_rebuild":
            self._on_rebuild(event, timeslice, old_ul_teid, old_dl_teid, old_anchor)
        elif etype == "sid_update":
            self.dp.apply_sid_update(event)
        elif etype == "teid_update":
            self.dp.apply_teid_update(event)
        elif etype == "flow_table_flush":
            self.dp.flush_flow(event.session_id, event.node_id)
        return record

    def _on_prepare(self, event: HandoverEvent, t: int) -> None:
        state = self.machine.get(event.session_id)
        target = event.target_upf or state.target_upf
        if not target:
            return
        if event.new_ul_teid is not None:
            self.dp.upsert_teid(event.new_ul_teid, event.session_id, target, "uplink", "allocated")
        if event.new_dl_teid is not None:
            self.dp.upsert_teid(event.new_dl_teid, event.session_id, state.gnb_id, "downlink", "allocated")
        self.dp.upsert_flow(
            FlowEntry(
                node_id=target,
                session_id=event.session_id,
                incoming_teid=event.new_ul_teid or state.desired_ul_teid,
                outgoing_teid=event.new_dl_teid or state.desired_dl_teid,
                list_id=(event.target_lists or {}).get("n3-downlink"),
                peer_node=state.gnb_id,
                state="prepared",
                since_slice=t,
                purpose="n3",
            )
        )

    def _on_commit(self, event: HandoverEvent, t: int,
                   old_ul_teid: int, old_dl_teid: int, old_anchor: str) -> None:
        state = self.machine.get(event.session_id)
        new_anchor = state.control_anchor

        # Resolve the bindings that are actually installed in the data plane
        # before this commit mutates them.  The state machine's "desired"
        # TEIDs may already have been updated by handover_prepare, so they
        # must not be used as the legacy generation here.
        ul_path = self.dp.path_for(event.session_id, "n3-uplink")
        previous_ul_teid = (
            ul_path.teid if ul_path is not None and ul_path.teid is not None else old_ul_teid
        )
        source_flow = self.dp.flow_for(old_anchor, event.session_id)
        if source_flow is not None and source_flow.outgoing_teid is not None:
            previous_dl_teid = source_flow.outgoing_teid
        else:
            gnb_flow_before = self.dp.flow_for(state.gnb_id, event.session_id)
            previous_dl_teid = (
                gnb_flow_before.incoming_teid
                if gnb_flow_before is not None and gnb_flow_before.incoming_teid is not None
                else old_dl_teid
            )

        # Activate the target UPF flow installed during prepare.
        target_flow = self.dp.flow_for(new_anchor, event.session_id)
        if target_flow is not None:
            target_flow.state = "active"
            target_flow.since_slice = t
            target_flow.incoming_teid = state.desired_ul_teid
            target_flow.outgoing_teid = state.desired_dl_teid
            if state.desired_lists.get("n3-downlink"):
                target_flow.list_id = state.desired_lists["n3-downlink"]
        else:
            self.dp.upsert_flow(
                FlowEntry(
                    node_id=new_anchor,
                    session_id=event.session_id,
                    incoming_teid=state.desired_ul_teid,
                    outgoing_teid=state.desired_dl_teid,
                    list_id=state.desired_lists.get("n3-downlink"),
                    peer_node=state.gnb_id,
                    state="active",
                    since_slice=t,
                )
            )

        # The source UPF flow is not deleted by a plain commit: it lingers as
        # a stale old flow-table entry (the operational bug being modelled).
        if old_anchor != new_anchor:
            self.dp.mark_flow_stale(old_anchor, event.session_id)

        # Control/N2 TEID signalling completes at commit: the gNB writes the
        # new UPF UL TEID and accepts only the new gNB DL TEID.
        self.dp.set_leg_teid(event.session_id, "n3-uplink", state.desired_ul_teid)
        self.dp.upsert_teid(state.desired_ul_teid, event.session_id, new_anchor, "uplink", "active")
        self.dp.upsert_teid(state.desired_dl_teid, event.session_id, state.gnb_id, "downlink", "active")
        gnb_flow = self.dp.flow_for(state.gnb_id, event.session_id)
        if gnb_flow is not None:
            gnb_flow.incoming_teid = state.desired_dl_teid
            gnb_flow.state = "active"
        else:
            self.dp.upsert_flow(
                FlowEntry(
                    node_id=state.gnb_id,
                    session_id=event.session_id,
                    incoming_teid=state.desired_dl_teid,
                    state="active",
                    since_slice=t,
                    purpose="n3",
                )
            )

        # Retire the legacy tunnel TEIDs; the stale source UPF flow still
        # references the old downlink TEID, which then fails at the gNB.
        self.dp.set_teid_status(previous_ul_teid, "released")
        self.dp.set_teid_status(previous_dl_teid, "released")

    def _on_rebuild(self, event: HandoverEvent, t: int,
                    old_ul_teid: int, old_dl_teid: int, old_anchor: str) -> None:
        state = self.machine.get(event.session_id)
        anchor = state.control_anchor
        self.dp.upsert_teid(state.desired_ul_teid, event.session_id, anchor, "uplink", "active")
        self.dp.upsert_teid(state.desired_dl_teid, event.session_id, state.gnb_id, "downlink", "active")
        self.dp.set_leg_teid(event.session_id, "n3-uplink", state.desired_ul_teid)

        anchor_flow = self.dp.flow_for(anchor, event.session_id)
        if anchor_flow is not None:
            anchor_flow.state = "active"
            anchor_flow.incoming_teid = state.desired_ul_teid
            anchor_flow.outgoing_teid = state.desired_dl_teid
            if state.desired_lists.get("n3-downlink"):
                anchor_flow.list_id = state.desired_lists["n3-downlink"]

        gnb_flow = self.dp.flow_for(state.gnb_id, event.session_id)
        if gnb_flow is not None:
            gnb_flow.incoming_teid = state.desired_dl_teid
            gnb_flow.state = "active"

        if event.list_id and event.segments is not None:
            self.dp.apply_sid_update(event)

        self.dp.set_teid_status(old_ul_teid, "released")
        self.dp.set_teid_status(old_dl_teid, "released")
        if old_anchor != anchor:
            self.dp.mark_flow_stale(old_anchor, event.session_id)

    # -- main loop ---------------------------------------------------------

    def run(self) -> SimulationReport:
        for t in range(self.scenario.slices):
            events = [e for e in self.scenario.events if e.at == t]
            events.sort(key=lambda e: (e.order, e.type.value))
            transitions = []
            for event in events:
                transitions.append(self._apply_event(event, t))

            phases: Dict[str, str] = {}
            paths_by_session: Dict[str, List] = {}
            findings = []
            traffic: Dict[str, DirectionTraffic] = {}
            for session in self.scenario.sessions:
                state = self.machine.get(session.session_id)
                phases[session.session_id] = state.phase.value
                paths = build_session_paths(self.scenario, self.dp, state, t)
                paths_by_session[session.session_id] = paths
                findings.extend(self.validator.validate_session(t, state, paths, self.dp))
                session_traffic = account_session(
                    self.dp,
                    state,
                    paths,
                    self.scenario.traffic.offered_uplink,
                    self.scenario.traffic.offered_downlink,
                )
                for direction, dt in session_traffic.items():
                    traffic["%s:%s" % (session.session_id, direction)] = dt

            findings.extend(self.validator.validate_global(t, self.dp))
            self.slice_results.append(
                SliceResult(
                    timeslice=t,
                    phases=phases,
                    transitions=transitions,
                    paths=paths_by_session,
                    findings=findings,
                    traffic=traffic,
                )
            )

        all_findings = [f for result in self.slice_results for f in result.findings]
        anchors = aggregate_error_anchors(all_findings)
        totals = self._aggregate_totals()
        provisional = SimulationReport(
            scenario_name=self.scenario.name,
            slices=self.scenario.slices,
            slice_results=self.slice_results,
            findings=all_findings,
            error_anchors=anchors,
            totals=totals,
            recovery_plan=RecoveryPlan(),
        )
        plan = RecoveryPlanner().plan(provisional, self.scenario, self.machine, self.dp)
        return SimulationReport(
            scenario_name=self.scenario.name,
            slices=self.scenario.slices,
            slice_results=self.slice_results,
            findings=all_findings,
            error_anchors=anchors,
            totals=totals,
            recovery_plan=plan,
        )

    def _aggregate_totals(self) -> TrafficTotals:
        totals = TrafficTotals(
            offered_uplink=self.scenario.traffic.offered_uplink * self.scenario.slices,
            offered_downlink=self.scenario.traffic.offered_downlink * self.scenario.slices,
        )
        for result in self.slice_results:
            for key, dt in result.traffic.items():
                totals.delivered_correct += dt.delivered_correct
                totals.delivered_old_anchor += dt.delivered_old_anchor
                totals.lost += dt.lost
                totals.stale_path_packets += dt.stale_path_packets
                for reason, count in dt.loss_reasons.items():
                    totals.loss_reasons[reason] = totals.loss_reasons.get(reason, 0) + count
        return totals


def run_with_recovery(scenario, plan, start_slice: int = 8) -> SimulationReport:
    """Re-run a deep-copied scenario with the plan's actions injected."""
    recovered_scenario = copy.deepcopy(scenario)
    extra_events = plan.ordered_events(start_slice)
    recovered_scenario.events = list(recovered_scenario.events) + extra_events
    last_event_slice = max([e.at for e in extra_events], default=start_slice)
    recovered_scenario.slices = max(recovered_scenario.slices, last_event_slice + 2)
    simulation = Simulation(recovered_scenario)
    report = simulation.run()
    report.recovered = True
    return report
