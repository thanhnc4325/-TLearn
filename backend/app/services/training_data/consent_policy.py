"""Training-consent policy (Master 4.2).

The policy text, its version and its approval now live in the database (`training_consent_policy_versions`, see `policy_service.py`): an approved text is immutable, carries its SHA-256, the approving Admin,
the approval time/reason and a legal-review reference, and every transition writes an append-only event. The old mechanism (a constant here compared with the environment variable
`TRAINING_CONSENT_POLICY_APPROVED_VERSION`) is retired: that variable is no longer read by any decision. Proposed texts for the owner are in `policy_proposals.py`.
"""

from app.services.training_data.policy_service import text_sha256  # noqa: F401  (re-export for callers that only need the hash)
