import unittest

from srv6_mobility.engine import Simulation
from srv6_mobility.scenarios import (
    REBUILD_DL_TEID,
    REBUILD_UL_TEID,
    rebuild_scenario,
)


class SessionRebuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenario = rebuild_scenario()
        cls.sim = Simulation(cls.scenario)
        cls.report = cls.sim.run()

    def test_rebuild_count_and_phase(self):
        state = self.sim.machine.get("sess-42")
        self.assertEqual(state.rebuild_count, 1)
        self.assertEqual(state.phase.value, "recovered")
        self.assertEqual(state.desired_ul_teid, REBUILD_UL_TEID)
        self.assertEqual(state.desired_dl_teid, REBUILD_DL_TEID)
        rebuild_records = [r for r in state.history if r.event_type == "session_rebuild"]
        self.assertEqual(len(rebuild_records), 2)
        self.assertEqual([r.to_phase for r in rebuild_records], ["rebuilding", "recovered"])

    def test_fault_exists_only_at_commit_slice(self):
        for t in range(0, 5):
            result = self.report.slice_results[t]
            ul = result.traffic["sess-42:uplink"]
            dl = result.traffic["sess-42:downlink"]
            if t == 4:
                self.assertEqual(ul.lost, 100)
                self.assertEqual(dl.lost, 100)
            else:
                self.assertEqual(ul.lost, 0, "ul t=%d" % t)
                self.assertEqual(dl.lost, 0, "dl t=%d" % t)

    def test_rebuild_slice_restores_both_directions(self):
        for t in range(5, self.scenario.slices):
            result = self.report.slice_results[t]
            ul = result.traffic["sess-42:uplink"]
            dl = result.traffic["sess-42:downlink"]
            self.assertEqual(ul.lost, 0, "ul t=%d" % t)
            self.assertEqual(dl.lost, 0, "dl t=%d" % t)
            self.assertEqual(ul.delivered_correct, 100)
            self.assertEqual(dl.delivered_correct, 100)
            self.assertEqual(result.findings, [])

    def test_total_loss_is_single_fault_slice(self):
        self.assertEqual(self.report.totals.lost, 200)

    def test_fresh_teids_active_and_old_flow_flushed(self):
        dp = self.sim.dp
        self.assertEqual(dp.teids[REBUILD_UL_TEID].status, "active")
        self.assertEqual(dp.teids[REBUILD_UL_TEID].owner_node, "upf-new")
        self.assertEqual(dp.teids[REBUILD_DL_TEID].status, "active")
        self.assertEqual(dp.teids[REBUILD_DL_TEID].owner_node, "gnb-01")
        self.assertNotIn(("upf-old", "sess-42"), dp.flows)
        new_flow = dp.flows[("upf-new", "sess-42")]
        self.assertEqual(new_flow.state, "active")
        self.assertEqual(new_flow.incoming_teid, REBUILD_UL_TEID)
        self.assertEqual(new_flow.outgoing_teid, REBUILD_DL_TEID)
        gnb_flow = dp.flows[("gnb-01", "sess-42")]
        self.assertEqual(gnb_flow.incoming_teid, REBUILD_DL_TEID)
        # The rebuilt uplink list now terminates at the new anchor.
        self.assertEqual(dp.lists["list-n3-ul-old"].terminator(),
                         "2001:db8:200::1")
        self.assertEqual(dp.lists["list-n6-dl-old"].terminator(),
                         "2001:db8:200::1")

    def test_error_anchors_confined_to_fault_slice(self):
        # The t=4 commit slice is faulty and stays in the audit history;
        # every slice from the rebuild at t=5 onwards must be clean.
        self.assertTrue(self.report.error_anchors)
        for anchor in self.report.error_anchors:
            self.assertEqual(anchor.first_slice, 4)
            self.assertEqual(anchor.last_slice, 4)
        for t in range(5, self.scenario.slices):
            self.assertEqual(self.report.slice_results[t].findings, [])
        final = self.report.slice_results[-1]
        self.assertEqual([f for f in final.findings if f.severity.value == "critical"], [])


if __name__ == "__main__":
    unittest.main()
