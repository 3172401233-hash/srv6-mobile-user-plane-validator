import unittest
from pathlib import Path

from srv6_mobility.engine import Simulation, run_with_recovery
from srv6_mobility.model import EventType, load_scenario
from srv6_mobility.scenarios import CANONICAL_JSON, NEW_SID, OLD_SID, canonical_scenario

REPO_ROOT = Path(__file__).resolve().parent.parent


class UpfHandoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenario = canonical_scenario()
        cls.sim = Simulation(cls.scenario)
        cls.report = cls.sim.run()

    def traffic(self, timeslice, direction):
        result = self.report.slice_results[timeslice]
        return result.traffic["sess-42:%s" % direction]

    def test_json_input_loads_and_matches_builtin_scenario(self):
        loaded = load_scenario(str(CANONICAL_JSON))
        self.assertEqual(loaded.name, self.scenario.name)
        self.assertEqual(len(loaded.events), 2)
        report = Simulation(loaded).run()
        self.assertEqual(report.totals.lost, self.report.totals.lost)

    def test_pre_switch_slices_forward_all_traffic(self):
        for t in range(0, 4):
            ul = self.traffic(t, "uplink")
            dl = self.traffic(t, "downlink")
            self.assertEqual(ul.lost, 0, "uplink lost at t=%d" % t)
            self.assertEqual(dl.lost, 0, "downlink lost at t=%d" % t)
            self.assertEqual(ul.delivered_correct, 100)
            self.assertEqual(dl.delivered_correct, 100)
            critical = [f for f in self.report.slice_results[t].findings
                        if f.severity.value == "critical"]
            self.assertEqual(critical, [], "unexpected critical at t=%d" % t)

    def test_phase_progression_follows_prepare_commit(self):
        phases = [r.phases["sess-42"] for r in self.report.slice_results]
        self.assertEqual(phases[0], "established")
        self.assertEqual(phases[2], "preparing")
        self.assertEqual(phases[3], "preparing")
        self.assertEqual(phases[4], "migrated")
        self.assertTrue(all(p == "migrated" for p in phases[4:]))

    def test_post_switch_slices_lose_both_directions(self):
        for t in range(4, 12):
            self.assertEqual(self.traffic(t, "uplink").lost, 100, "ul t=%d" % t)
            self.assertEqual(self.traffic(t, "downlink").lost, 100, "dl t=%d" % t)

    def test_aggregate_lost_traffic_and_reasons(self):
        totals = self.report.totals
        self.assertEqual(totals.offered_uplink, 1200)
        self.assertEqual(totals.offered_downlink, 1200)
        self.assertEqual(totals.lost, 1600)
        self.assertEqual(totals.loss_reasons["teid_owner_mismatch"], 800)
        self.assertEqual(totals.loss_reasons["teid_released"], 800)
        # Return traffic is steered over the old anchor for every fault slice.
        self.assertEqual(totals.stale_path_packets, 800)

    def test_uplink_path_keeps_old_terminator_after_commit(self):
        result = self.report.slice_results[11]
        ul_path = next(p for p in result.paths["sess-42"] if p.purpose == "n3-uplink")
        self.assertEqual(ul_path.terminator_sid(), OLD_SID)
        self.assertEqual(ul_path.anchor_upf, "upf-old")
        self.assertIn("GTP-U[TEID=0x20000001]", ul_path.encapsulation.render())
        self.assertIn("SRH", ul_path.encapsulation.render())

    def test_return_path_uses_stale_list_and_old_flow(self):
        result = self.report.slice_results[11]
        dl_ret = next(p for p in result.paths["sess-42"] if p.purpose == "n6-downlink")
        dl_n3 = next(p for p in result.paths["sess-42"] if p.purpose == "n3-downlink")
        self.assertEqual(dl_ret.segment_list_id, "list-n6-dl-old")
        self.assertEqual(dl_ret.terminator_sid(), OLD_SID)
        self.assertEqual(dl_n3.segment_list_id, "list-n3-dl-old")
        self.assertEqual(dl_n3.installed_teid, 0x30000001)
        self.assertEqual(dl_n3.ingress_node, "upf-old")

    def test_old_flow_table_is_marked_stale_not_deleted(self):
        old_flow = self.sim.dp.flows.get(("upf-old", "sess-42"))
        self.assertIsNotNone(old_flow)
        self.assertEqual(old_flow.state, "stale")
        new_flow = self.sim.dp.flows.get(("upf-new", "sess-42"))
        self.assertIsNotNone(new_flow)
        self.assertEqual(new_flow.state, "active")

    def test_recovery_plan_is_ordered_and_event_convertible(self):
        plan = self.report.recovery_plan
        types = [a.action_type for a in plan.actions]
        self.assertEqual(types[0], "verify_anchor")
        self.assertEqual(types[-1], "revalidate")
        list_actions = [a for a in plan.actions if a.action_type == "update_segment_list"]
        self.assertEqual([a.list_id for a in list_actions],
                         ["list-n3-ul-old", "list-n6-dl-old"])
        self.assertEqual(list_actions[0].segments[-1], NEW_SID)
        self.assertEqual(list_actions[1].segments[-1], NEW_SID)
        flush_actions = [a for a in plan.actions if a.action_type == "flush_flow"]
        self.assertEqual(len(flush_actions), 1)
        self.assertEqual(flush_actions[0].target_node, "upf-old")

        events = plan.ordered_events(8)
        self.assertEqual([e.type for e in events],
                         [EventType.SID_UPDATE, EventType.SID_UPDATE,
                          EventType.FLOW_TABLE_FLUSH])
        self.assertEqual([e.at for e in events], [8, 9, 10])
        self.assertEqual(events[0].list_id, "list-n3-ul-old")
        self.assertEqual(events[1].list_id, "list-n6-dl-old")
        self.assertEqual(events[2].node_id, "upf-old")

    def test_recovery_run_restores_zero_loss_final_slice(self):
        recovered = run_with_recovery(self.scenario, self.report.recovery_plan, start_slice=8)
        final = recovered.slice_results[-1]
        ul = final.traffic["sess-42:uplink"]
        dl = final.traffic["sess-42:downlink"]
        self.assertEqual(ul.lost, 0)
        self.assertEqual(dl.lost, 0)
        self.assertEqual(ul.delivered_correct, 100)
        self.assertEqual(dl.delivered_correct, 100)
        self.assertEqual(final.findings, [])
        self.assertEqual(
            sum(dt.lost for r in recovered.slice_results for k, dt in r.traffic.items()
                if k.endswith(":uplink")),
            400,
        )
        self.assertEqual(
            sum(dt.lost for r in recovered.slice_results for k, dt in r.traffic.items()
                if k.endswith(":downlink")),
            500,
        )

    def test_recovery_switches_uplink_at_first_injected_slice(self):
        recovered = run_with_recovery(self.scenario, self.report.recovery_plan, start_slice=8)
        t8 = recovered.slice_results[8]
        self.assertEqual(t8.traffic["sess-42:uplink"].lost, 0)
        self.assertEqual(t8.traffic["sess-42:downlink"].lost, 100)
        t9 = recovered.slice_results[9]
        self.assertEqual(t9.traffic["sess-42:downlink"].lost, 0)


if __name__ == "__main__":
    unittest.main()
