from datetime import datetime

from service.domain import swing_ranking as mooring, transit_drafts as transits, tide_berths as charts

from .domain_support import FIRST, HOLD, ITEM, STEPS, DatabaseCase


class TidalClearances(DatabaseCase):
    def test_fractional_depth_rounds_down_in_both_tidal_directions(self):
        self.assertEqual(mooring.minimum_tide([(0, 2), (10, -3)], 2, 7), -2)
        self.assertEqual(mooring.minimum_tide([(0, -3), (10, 2)], 3, 8), -2)

    def test_gap_is_disqualifying_only_if_it_covers_time_inside_visit(self):
        samples = [(0, 10), (18000, 0), (20000, 10)]
        self.assertIsNone(mooring.minimum_tide(samples, 17999, 19000))
        self.assertEqual(mooring.minimum_tide(samples, 18000, 19000), 0)

    def test_clearance_does_not_extrapolate_before_first_sample(self):
        self.assertIsNone(mooring.minimum_tide([(10, 20), (20, 30)], 9, 15))

    def test_contact_with_obstacle_exclusion_circle_is_ineligible(self):
        spec = charts.validate_spec(STEPS[0]["data"]["spec"])
        criteria = transits.validate_criteria(STEPS[2]["data"]["criteria"])
        spec["obstacles"][0].update(x=spec["x"] + criteria["rode"] + criteria["length"] + 300, y=spec["y"])
        now = int(datetime.fromisoformat(FIRST["as_of"]).timestamp())
        self.assertEqual(mooring.measure(spec, criteria, now), "swing_obstruction")

    def test_duplicate_observations_cannot_replace_current_chart(self):
        self.play(0)
        spec = STEPS[0]["data"]["spec"]
        corrupted = {**spec, "tide_samples": [spec["tide_samples"][0], spec["tide_samples"][0]]}
        self.rejected("publish-buoy-chart", self.item_update(spec=corrupted), "invalid_action_input", 422)
        self.assertEqual(self.call("inspect-supply", {"item_id": ITEM})["revision"], 1)

    def test_reserved_buoy_cannot_be_selected_for_overlapping_visit(self):
        self.play(0, 1, 2, 3)
        self.call("publish-transit-draft", {**STEPS[2]["data"], "request_id": "crossing-two"})
        plan = {**FIRST, "request_id": "crossing-two", "decision_id": "plan-two"}
        self.assertIn(ITEM, self.call("rank-bay-moorings", plan)["item_ids"])
        self.play(6, 8)
        self.rejected("hold-buoy", {**HOLD, "decision_id": "plan-two", "commitment_id": "second-buoy"},
                      "overlapping_reservation", 409)
        latest = self.call("rank-bay-moorings", {**plan, "decision_id": "plan-refreshed"})
        self.assertEqual(latest["exclusions"]["overlapping_reservation"], 1)
