import unittest

from srv6_mobility.engine import Simulation
from srv6_mobility.model import FindingCode
from srv6_mobility.scenarios import (
    NEW_SID,
    OLD_SID,
    canonical_with_sid_fix,
    sid_change_scenario,
)


class SidChangeTest(unittest.TestCase):
    def test_sid_update_changes_computed_terminator_and_srh_order(self):
        report = Simulation(sid_change_scenario()).run()

        def ul_path(t):
            result = report.slice_results[t]
            return next(p for p in result.paths["sess-1"] if p.purpose == "n3-uplink")

        self.assertEqual(ul_path(0).terminator_sid(), OLD_SID)
        self.assertEqual(ul_path(1).terminator_sid(), OLD_SID)
        self.assertEqual(ul_path(2).terminator_sid(), NEW_SID)
        self.assertEqual(ul_path(5).terminator_sid(), NEW_SID)

        changed = ul_path(2)
        # SRH wire encoding reverses traversal order: final SID is Segment List[0].
        self.assertEqual(changed.encapsulation.srh_encoded[0], NEW_SID)
        self.assertEqual(changed.encapsulation.srh_traversal[-1], NEW_SID)
        rendered = changed.encapsulation.render()
        self.assertIn("wire_SegmentList=%s,%s" % (NEW_SID, "2001:db8:0:1::2"), rendered)

    def test_sid_change_without_control_update_is_flagged_as_drift(self):
        report = Simulation(sid_change_scenario()).run()
        codes = {f.code for f in report.slice_results[-1].findings}
        self.assertIn(FindingCode.STALE_ANCHOR, codes)
        # TEID still belongs to the old anchor while the list ends at the new.
        self.assertIn(FindingCode.TEID_OWNER_MISMATCH, codes)

    def test_single_sid_fix_repairs_uplink_but_not_return_path(self):
        scenario = canonical_with_sid_fix(at=6, slices=10)
        report = Simulation(scenario).run()

        def ul_traffic(t):
            return report.slice_results[t].traffic["sess-42:uplink"]

        def ul_findings(t):
            return [f for f in report.slice_results[t].findings if f.path_id == "ps-n3-ul"]

        # Commit at t=4 introduces the fault; the SID fix lands at t=6.
        self.assertEqual(ul_traffic(4).lost, 100)
        self.assertEqual(ul_traffic(5).lost, 100)
        self.assertTrue(any(f.code == FindingCode.STALE_ANCHOR for f in ul_findings(5)))
        for t in range(6, 10):
            self.assertEqual(ul_traffic(t).lost, 0, "ul still lost at t=%d" % t)
            self.assertFalse(
                any(f.code == FindingCode.STALE_ANCHOR for f in ul_findings(t)),
                "stale uplink anchor at t=%d" % t,
            )

        # The return list was not touched, so downlink stays broken.
        dl_t9 = report.slice_results[9].traffic["sess-42:downlink"]
        self.assertEqual(dl_t9.lost, 100)
        ret_findings = [f for f in report.slice_results[9].findings
                        if f.code == FindingCode.RETURN_PATH_STALE]
        self.assertTrue(ret_findings)

    def test_sid_update_event_with_new_segments_is_applied_at_slice(self):
        scenario = sid_change_scenario()
        sim = Simulation(scenario)
        report = sim.run()
        # The mutable data-plane list itself was replaced.
        self.assertEqual(sim.dp.lists["list-ul"].segments[-1], NEW_SID)
        self.assertEqual(report.slice_results[2].transitions[0].event_type, "sid_update")


if __name__ == "__main__":
    unittest.main()
