"""Register the operator and customer entry points."""
from . import tide_berths as supply
from . import transit_drafts as profiles
from . import swing_ranking as selection
from . import buoy_reservations as commitments
from . import arrival_receipts as feedback


def configure(db):
    for component in (supply, profiles, selection, commitments, feedback):
        component.configure(db)


ACTIONS = {
    "publish-buoy-chart": supply.publish,
    "set-buoy-status": supply.supersede,
    "buoy-chart-history": supply.history,
    "inspect-supply": supply.read,
    "supply-coverage": supply.operating_summary,
    "publish-transit-draft": profiles.publish,
    "transit-draft": profiles.read,
    "open-requests": profiles.account_queue,
    "request-changes": profiles.changes,
    "rank-bay-moorings": selection.issue,
    "buoy-shortlist": selection.read,
    "decision-drift": selection.decision_drift,
    "eligibility-summary": selection.diagnose,
    "hold-buoy": commitments.hold,
    "confirm-buoy": commitments.commit,
    "release-buoy": commitments.release,
    "buoy-receipt": commitments.read,
    "expire-holds": commitments.expire,
    "commitment-board": commitments.operation_board,
    "report-arrival-outcome": feedback.record,
    "arrival-outcome": feedback.read,
    "buoy-receipt-summary": feedback.summary,
    "outcome-timeline": feedback.history,
    "reconcile-outcomes": feedback.reconcile,
    "calculate-buoy-clearance": selection.clearance,

}

REPLAY_ACTIONS = {
    "publish-buoy-chart", "publish-transit-draft", "rank-bay-moorings", "report-arrival-outcome",
}
