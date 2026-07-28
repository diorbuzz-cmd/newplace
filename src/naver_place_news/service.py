from __future__ import annotations

from .approval import approval_sha256
from .model import NewsDraft
from .publisher import PreSideEffectError, PublicationObservation, Publisher
from .repository import Repository


class PublishingService:
    def __init__(self, repository: Repository):
        self.repository = repository

    def create(self, draft: NewsDraft) -> str:
        return self.repository.create_draft(draft)

    def approve(self, draft_id: str) -> str:
        return self.repository.approve(draft_id)

    def publish_and_verify(self, draft_id: str, publisher: Publisher) -> dict[str, object]:
        publisher.preflight()
        package = self.repository.begin_publish(draft_id)
        try:
            receipt = publisher.publish(package)
        except PreSideEffectError:
            self.repository.record_failure(draft_id, "FAILED", "PRE_SIDE_EFFECT_FAILURE")
            return self.repository.get(draft_id)
        except Exception:
            self.repository.record_failure(draft_id, "UNKNOWN", "PUBLISH_OUTCOME_UNKNOWN")
            return self.repository.get(draft_id)

        self.repository.record_posted(draft_id, receipt.external_id)
        try:
            observation = publisher.read_back(receipt)
        except Exception:
            self.repository.record_failure(draft_id, "UNKNOWN", "READBACK_UNKNOWN")
            return self.repository.get(draft_id)
        return self._verify(draft_id, package.approval_sha256, receipt.external_id, observation)

    def reconcile(self, draft_id: str, publisher: Publisher) -> dict[str, object]:
        publisher.preflight()
        package = self.repository.package_for_reconcile(draft_id)
        try:
            receipt = publisher.locate(package.approval_sha256)
            if receipt is None:
                self.repository.record_failure(draft_id, "UNKNOWN", "ARTIFACT_NOT_FOUND")
                return self.repository.get(draft_id)

            current = self.repository.get(draft_id)
            if current["state"] in {"PUBLISHING", "UNKNOWN"}:
                self.repository.record_reconciled_posted(draft_id, receipt.external_id)
            elif current["state"] == "POSTED" and current["external_id"] != receipt.external_id:
                self.repository.record_failure(draft_id, "MISMATCH", "EXTERNAL_ID_MISMATCH")
                return self.repository.get(draft_id)
            observation = publisher.read_back(receipt)
        except Exception:
            current = self.repository.get(draft_id)
            if current["state"] in {"PUBLISHING", "POSTED", "UNKNOWN"}:
                self.repository.record_failure(draft_id, "UNKNOWN", "RECONCILIATION_UNKNOWN")
            return self.repository.get(draft_id)
        return self._verify(draft_id, package.approval_sha256, receipt.external_id, observation)

    def _verify(
        self,
        draft_id: str,
        expected_digest: str,
        expected_external_id: str,
        observation: PublicationObservation,
    ) -> dict[str, object]:
        try:
            observed_draft = NewsDraft.from_dict(
                {
                    "store_id": observation.store_id,
                    "title": observation.title,
                    "body": observation.body,
                    "image_paths": list(observation.image_paths),
                    "publish_at": observation.publish_at,
                }
            )
            computed = approval_sha256(observed_draft)
            matches = (
                computed == expected_digest
                and observation.approval_sha256 == expected_digest
                and bool(expected_external_id)
                and observation.external_id == expected_external_id
                and self.repository.get(draft_id)["external_id"] == expected_external_id
            )
        except (TypeError, ValueError):
            matches = False

        if matches:
            self.repository.record_verified(draft_id)
        else:
            self.repository.record_failure(draft_id, "MISMATCH", "READBACK_MISMATCH")
        return self.repository.get(draft_id)
