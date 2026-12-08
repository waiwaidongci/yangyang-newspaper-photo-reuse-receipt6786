"""Wire each guide's actions through the same transactional operator interface."""
from . import audiences, decisions, desk, index, occupancy, releases


def configure(db):
    releases.configure(db)
    audiences.configure(db)
    index.configure(db)
    desk.configure(db)
    occupancy.configure(db)


def stage(db, data):
    return releases.stage(db, data, decisions.validate, index.write)


ACTIONS = {
    "open-evidence-shelf": releases.create,
    "advance-evidence-clock": releases.advance,
    "stage-photo-rights-edition": stage,
    "publish-photo-rights-edition": releases.publish,
    "register-audience": audiences.grant,
    "revoke-audience": audiences.revoke,
    "show-audience": audiences.inspect,
    "check-audience-export": audiences.check_export,
    "review-audience-transfer": audiences.review_transfer,
    "reader-epoch-history": audiences.replay_summary,
    "compare-audience-epoch": audiences.profile_change,
    "check-photo-reuse-placement": index.answer,
    "verify-reference": index.verify,
    "recheck-proof-set": index.compare_proof_set,
    "compare-evidence-questions": index.compare,
    "explain-retrieved-excerpts": index.explain,
    "open-photo-placement-file": desk.open_file,
    "refine-evidence-question": desk.follow,
    "read-current-evidence": desk.reread,
    "list-evidence-turns": desk.recent_turns,
    "prepare-evidence-copy": desk.prepare,
    "issue-evidence-copy": desk.issue,
    "withdraw-evidence-copy": desk.withdraw,
    "submit-negative-print-plan": occupancy.submit_plan,
    "register-negative-exclusivity": occupancy.register_exclusivity,
    "inspect-negative-occupancy": occupancy.inspect,
}

# Idempotent writes: a retried Idempotency-Key returns the stored receipt instead
# of creating a second occupation or exclusivity record.
REPLAY_ACTIONS = {
    "submit-negative-print-plan",
    "register-negative-exclusivity",
}
