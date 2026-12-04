"""The evidence images a scan stores beside its result."""

from pydantic import BaseModel

from repody_common.contracts import ArtifactKind


def evidence_storage_prefix(analysis_id: str) -> str:
    return f"fraud/{analysis_id}/"


class GeneratedEvidence(BaseModel):
    """An image produced while scanning (a page preview), stored next to the analysis."""

    kind: ArtifactKind
    mime_type: str
    data: bytes
    file_name: str
