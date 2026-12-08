"""What the sandboxed child returns for one file, and the evidence images it produced."""

from pydantic import BaseModel

from repody_common.contracts import ArtifactKind, FraudFinding


class GeneratedEvidence(BaseModel):
    """An image produced while scanning (a page preview), stored next to the analysis."""

    kind: ArtifactKind
    mime_type: str
    data: bytes
    file_name: str


class FileInspection(BaseModel):
    """One file's inspection, as the parser child answers it (validated by the parent)."""

    page_count: int
    findings: list[FraudFinding]
    previews: list[GeneratedEvidence] = []
