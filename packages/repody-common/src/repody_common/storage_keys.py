"""Where the files made from one uploaded document are stored.

Every module writes them under the document's id, so deleting a case finds them all, including the
ones a stopped run never recorded.
"""


def idp_report_prefix(source_artifact_id: str) -> str:
    return f"idp-reports/{source_artifact_id}/"


def fraud_prefix(source_artifact_id: str) -> str:
    return f"fraud/{source_artifact_id}/"


def case_prefix(case_id: str) -> str:
    """The uploaded documents themselves, and the rule reports."""
    return f"cases/{case_id}/"


def case_file_prefixes(case_id: str, source_artifact_ids: list[str]) -> list[str]:
    """Every prefix that can hold a file of the case."""
    prefixes = [case_prefix(case_id)]
    for artifact_id in source_artifact_ids:
        prefixes += (idp_report_prefix(artifact_id), fraud_prefix(artifact_id))
    return prefixes
