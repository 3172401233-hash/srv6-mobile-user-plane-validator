import unittest

from srv6_mobility.engine import Simulation
from srv6_mobility.model import EventType, FindingCode, HandoverEvent
from srv6_mobility.scenarios import (
    OLD_SID,
    NEW_SID,
    base_scenario,
    canonical_scenario,
    conflict_scenario,
)


def final_codes(report):
    return {f.code for f in report.slice_results[-1].findings}


class SidPathValidatorTest(unittest.TestCase):
    def test_canonical_flags_stale_anchor_and_stale_return_path(self):
        report = Simulation(canonical_scenario()).run()
        final = report.slice_results[-1].findings
        by_code = {}
        for finding in final:
            by_code.setdefault(finding.code, []).append(finding)

        self.assertIn(FindingCode.STALE_ANCHOR, by_code)
        ul_stale = next(f for f in by_code[FindingCode.STALE_ANCHOR]
                        if f.list_id == "list-n3-ul-old")
        self.assertEqual(ul_stale.anchor_node, "upf-old")
        self.assertEqual(ul_stale.anchor_sid, OLD_SID)
        self.assertEqual(ul_stale.detail["expected_anchor"], "upf-new")

        self.assertIn(FindingCode.RETURN_PATH_STALE, by_code)
        ret_stale = next(f for f in by_code[FindingCode.RETURN_PATH_STALE]
                         if f.list_id == "list-n6-dl-old")
        self.assertEqual(ret_stale.anchor_sid, OLD_SID)
        self.assertEqual(ret_stale.anchor_node, "upf-old")

    def test_unknown_sid_is_reported(self):
        scenario = base_scenario(slices=3)
        scenario.events = [
            HandoverEvent(
                at=1, type=EventType.SID_UPDATE, session_id="sess-1",
                list_id="list-ul", segments=["2001:db8:ffff::1"],
            )
        ]
        report = Simulation(scenario).run()
        self.assertIn(FindingCode.SID_UNKNOWN, final_codes(report))
        unknown = [f for f in report.findings if f.code == FindingCode.SID_UNKNOWN]
        self.assertTrue(any(f.anchor_sid == "2001:db8:ffff::1" for f in unknown))

    def test_duplicate_segment_in_list_is_reported(self):
        scenario = base_scenario(slices=3)
        scenario.events = [
            HandoverEvent(
                at=1, type=EventType.SID_UPDATE, session_id="sess-1",
                list_id="list-ul", segments=[OLD_SID, OLD_SID],
            )
        ]
        report = Simulation(scenario).run()
        self.assertIn(FindingCode.SID_DUPLICATE_IN_LIST, final_codes(report))

    def test_sid_conflict_dual_owner_is_reported_and_drops(self):
        report = Simulation(conflict_scenario()).run()
        codes = {f.code for f in report.findings}
        self.assertIn(FindingCode.SID_CONFLICT, codes)
        reasons = report.totals.loss_reasons
        self.assertIn("sid_conflict", reasons)
        self.assertGreater(reasons["sid_conflict"], 0)

    def test_teid_owner_mismatch_between_teid_and_terminator(self):
        report = Simulation(canonical_scenario()).run()
        mismatches = [f for f in report.slice_results[-1].findings
                      if f.code == FindingCode.TEID_OWNER_MISMATCH]
        self.assertTrue(mismatches)
        finding = mismatches[0]
        self.assertEqual(finding.teid, 0x20000001)
        self.assertEqual(finding.anchor_node, "upf-old")
        self.assertEqual(finding.detail["teid_owner"], "upf-new")

    def test_error_anchors_aggregate_old_anchor_first(self):
        report = Simulation(canonical_scenario()).run()
        anchors = report.error_anchors
        self.assertTrue(anchors)
        old_anchor = next(a for a in anchors if a.node_id == "upf-old" and a.sid == OLD_SID)
        self.assertIn("stale_anchor", old_anchor.codes)
        self.assertIn("return_path_stale", old_anchor.codes)
        self.assertEqual(old_anchor.first_slice, 4)
        self.assertEqual(old_anchor.last_slice, 11)
        self.assertGreaterEqual(old_anchor.occurrences, 16)

    def test_clean_base_scenario_has_no_critical_findings(self):
        report = Simulation(base_scenario(slices=4)).run()
        self.assertEqual(report.critical_findings(), [])
        self.assertEqual(report.slice_results[-1].findings, [])
        self.assertEqual(report.totals.lost, 0)

    def test_new_sid_constant_used_by_target_lists(self):
        scenario = canonical_scenario()
        new_list = next(lst for lst in scenario.segment_lists if lst.list_id == "list-n3-ul-new")
        self.assertEqual(new_list.terminator(), NEW_SID)
        self.assertEqual(new_list.srh_encoded()[0], NEW_SID)


if __name__ == "__main__":
    unittest.main()
