import unittest

from srv6_mobility.model import EventType, SessionPhase, UeSession
from srv6_mobility.state_machine import InvalidTransition, UserPlaneStateMachine


def make_session(session_id: str = "sess-1") -> UeSession:
    return UeSession(
        session_id=session_id,
        ue_id="ue-1",
        gnb_id="gnb-01",
        initial_upf="upf-old",
        ul_teid=0x10000001,
        dl_teid=0x30000001,
    )


def event(at: int, event_type: EventType, session_id: str = "sess-1", **kwargs):
    from srv6_mobility.model import HandoverEvent

    return HandoverEvent(at=at, type=event_type, session_id=session_id, **kwargs)


class UserPlaneStateMachineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.machine = UserPlaneStateMachine()
        self.machine.add_session(make_session())

    def test_initial_phase_is_established_on_initial_upf(self):
        state = self.machine.get("sess-1")
        self.assertEqual(state.phase, SessionPhase.ESTABLISHED)
        self.assertEqual(state.control_anchor, "upf-old")
        self.assertEqual(state.desired_ul_teid, 0x10000001)
        self.assertEqual(state.history[0].to_phase, "established")

    def test_prepare_then_commit_handover_sequence(self):
        self.machine.apply(
            event(
                2,
                EventType.HANDOVER_PREPARE,
                target_upf="upf-new",
                new_ul_teid=0x20000001,
                new_dl_teid=0x30000002,
                target_lists={"n3-uplink": "list-ul-new", "n6-downlink": "list-ret-new"},
            )
        )
        state = self.machine.get("sess-1")
        self.assertEqual(state.phase, SessionPhase.PREPARING)
        self.assertEqual(state.target_upf, "upf-new")
        self.assertEqual(state.desired_ul_teid, 0x20000001)
        self.assertEqual(state.desired_lists["n3-uplink"], "list-ul-new")

        record = self.machine.apply(
            event(
                4,
                EventType.HANDOVER_COMMIT,
                target_upf="upf-new",
                new_ul_teid=0x20000001,
                new_dl_teid=0x30000002,
            )
        )
        state = self.machine.get("sess-1")
        self.assertEqual(state.phase, SessionPhase.MIGRATED)
        self.assertEqual(state.control_anchor, "upf-new")
        self.assertIsNone(state.target_upf)
        self.assertEqual(record.from_phase, "preparing")
        self.assertEqual(record.to_phase, "migrated")
        phases = [item.to_phase for item in state.history]
        self.assertIn("preparing", phases)
        self.assertIn("migrated", phases)

    def test_commit_allowed_directly_from_established(self):
        self.machine.apply(
            event(3, EventType.HANDOVER_COMMIT, target_upf="upf-new",
                  new_ul_teid=0x20000001, new_dl_teid=0x30000002)
        )
        self.assertEqual(self.machine.get("sess-1").phase, SessionPhase.MIGRATED)
        self.assertEqual(self.machine.get("sess-1").control_anchor, "upf-new")

    def test_commit_requires_target_upf(self):
        with self.assertRaises(InvalidTransition):
            self.machine.apply(event(1, EventType.HANDOVER_PREPARE))

    def test_release_then_commit_is_illegal(self):
        self.machine.apply(event(1, EventType.SESSION_RELEASE))
        self.assertEqual(self.machine.get("sess-1").phase, SessionPhase.RELEASED)
        with self.assertRaises(InvalidTransition):
            self.machine.apply(event(2, EventType.HANDOVER_COMMIT, target_upf="upf-new"))

    def test_rebuild_records_two_transitions_and_recovers(self):
        self.machine.apply(
            event(4, EventType.HANDOVER_COMMIT, target_upf="upf-new")
        )
        final_record = self.machine.apply(
            event(
                6,
                EventType.SESSION_REBUILD,
                target_upf="upf-new",
                new_ul_teid=0x40000001,
                new_dl_teid=0x40000002,
            )
        )
        state = self.machine.get("sess-1")
        self.assertEqual(state.phase, SessionPhase.RECOVERED)
        self.assertEqual(state.rebuild_count, 1)
        self.assertEqual(state.desired_ul_teid, 0x40000001)
        self.assertEqual(final_record.to_phase, "recovered")
        self.assertEqual(state.history[-2].to_phase, "rebuilding")

    def test_sid_and_flow_events_do_not_change_phase(self):
        self.machine.apply(
            event(1, EventType.SID_UPDATE, list_id="list-ul", segments=["2001:db8::1"])
        )
        self.machine.apply(event(2, EventType.FLOW_TABLE_FLUSH, node_id="upf-old"))
        self.machine.apply(event(3, EventType.TEID_UPDATE, new_ul_teid=0x99999999))
        self.assertEqual(self.machine.get("sess-1").phase, SessionPhase.ESTABLISHED)

    def test_unknown_session_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.machine.apply(event(1, EventType.SID_UPDATE, session_id="ghost"))


if __name__ == "__main__":
    unittest.main()
