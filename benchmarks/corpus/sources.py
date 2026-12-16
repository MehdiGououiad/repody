"""The public datasets the test plan uses (docs/testing/end-to-end.md, section 1a), pinned to one revision.

Licences were read on the dataset card or the publisher's page on 9 December 2026. Only licences
that allow commercial use are listed; the files stay on disk outside git (`.data/`).
"""

from __future__ import annotations

from dataclasses import dataclass

ALLOWED_LICENCES = frozenset({"CC-BY-4.0", "Apache-2.0", "MIT"})


@dataclass(frozen=True)
class HuggingFace:
    repo: str  # a dataset repository
    revision: str  # the commit every file is read at
    files: tuple[str, ...]  # fetched whole; other files are fetched by name after sampling


@dataclass(frozen=True)
class Zenodo:
    record: str
    file: str
    md5: str  # the checksum Zenodo publishes for the file


@dataclass(frozen=True)
class Source:
    name: str
    origin: HuggingFace | Zenodo
    licence: str
    licence_url: str
    use: str
    third_party_documents: bool = False  # real people's documents: never in reports or git


SOURCES: tuple[Source, ...] = (
    Source(
        name="pdf-edit-forgery-100",
        origin=HuggingFace(
            "Andrej1730/PDF-edit-forgery-100",
            "220c2b0234c78abc3d0e5dfedea3ba9cf1ef1a59",
            ("PDF-edit-forgery-100.zip", "LICENSE"),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/Andrej1730/PDF-edit-forgery-100/blob/main/LICENSE",
        use="Fraud: 100 genuine PDFs and their edited copies",
        third_party_documents=True,
    ),
    Source(
        name="arabic-latin-invoices",
        origin=HuggingFace(
            "KhalfounMehdi/arabic-latin-invoices-synthetic",
            "7f5bc8d24baa8058f6ed2d8a8c83e6b85cefcc43",
            ("test.parquet",),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/KhalfounMehdi/arabic-latin-invoices-synthetic",
        use="IDP: Arabic, French and mixed invoices, three digit systems",
    ),
    Source(
        name="french-invoices",
        origin=HuggingFace(
            "N-Mehdi/french-invoices-synth",
            "7add1c72f25ac4e8f998c2ea241289635875a843",
            ("data/test-00000-of-00001.parquet",),
        ),
        licence="Apache-2.0",
        licence_url="https://huggingface.co/datasets/N-Mehdi/french-invoices-synth",
        use="IDP: French invoices",
    ),
    Source(
        name="payslips",
        origin=HuggingFace(
            "alexdunstan/synthetic-payslips",
            "23a2ac161c7d389ffecd15b94d530db936820746",
            (
                "LICENSE",
                "data/annotations/test.parquet",
                "data/documents/one_page/test.parquet",
                "data/documents/two_page/test.parquet",
                "data/documents/currency_units/test.parquet",
            ),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/alexdunstan/synthetic-payslips/blob/main/LICENSE",
        use="IDP, rules (injected arithmetic errors), Fraud",
    ),
    Source(
        name="bank-statements",
        origin=HuggingFace(
            "AgamiAI/Indian-Bank-Statements",
            "e921370fcd61cdeeb25a55fa34e476dfabf18be8",
            (),
        ),
        licence="Apache-2.0",
        licence_url="https://huggingface.co/datasets/AgamiAI/Indian-Bank-Statements",
        use="IDP: long scanned statements",
    ),
    Source(
        name="cord",
        origin=HuggingFace(
            "naver-clova-ix/cord-v2",
            "7f0115a4b758a71d6473b8d085751692da2fef98",
            ("data/test-00000-of-00001-9c204eb3f4e11791.parquet",),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/naver-clova-ix/cord-v2",
        use="IDP: real receipt photos (also the memorisation control)",
        third_party_documents=True,
    ),
    Source(
        name="fatura2",
        origin=HuggingFace(
            "mathieu1256/FATURA2-invoices",
            "bcbb2fbb3c4701b87f5659ecbfbc55ad695aac21",
            ("data/test-00000-of-00001.parquet",),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/mathieu1256/FATURA2-invoices",
        use="IDP: 50 invoice layouts",
    ),
    Source(
        name="fantasyid",
        origin=Zenodo("17063366", "FantasyID.tgz", "5a6e608762f640db026ac122b4400a72"),
        licence="CC-BY-4.0",
        licence_url="https://zenodo.org/records/17063366",
        use="IDP and Fraud: fictional ID cards, genuine and manipulated",
    ),
    Source(
        name="french-conditions",
        origin=HuggingFace(
            "Sowmipriya/french-invoices-synthetic",
            "3220e656f7267b210ee1f8221ecc4bef22263b6e",
            ("test.jsonl",),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/Sowmipriya/french-invoices-synthetic",
        use="IDP: French invoices, credit notes and receipts: clean, scanned, photographed, faxed",
    ),
    Source(
        name="invoice-difficulty",
        origin=HuggingFace(
            "drew-ipp/invoice-extraction-benchmark",
            "446bab08662790cb39457792243bff5704373b95",
            (
                "DATA_LICENSE",
                "corpus/v1/manifest.json",
            ),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/drew-ipp/invoice-extraction-benchmark/blob/main/DATA_LICENSE",
        use="IDP: easy to hard invoices, some handwritten or several to a file (made by a vendor)",
    ),
    Source(
        name="invoice-photos",
        origin=HuggingFace(
            "Francisco-Cruz/InvoicesReceiptsPT",
            "a3f7a8ad4b8cfd37495293153f14e22d072327ea",
            (),
        ),
        licence="Apache-2.0",
        licence_url="https://huggingface.co/datasets/Francisco-Cruz/InvoicesReceiptsPT",
        use="IDP: real photos of Portuguese invoices and receipts",
        third_party_documents=True,
    ),
    Source(
        name="arabic-receipts",
        origin=HuggingFace(
            "abdoelsayed/CORU",
            "b032b74f26346da8c4c090d37079b51adbadcb6d",
            (),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/abdoelsayed/CORU",
        use="IDP: real Arabic and English receipts",
        third_party_documents=True,
    ),
    Source(
        name="invoice-injection",
        origin=HuggingFace(
            "Divya52/indian-gst-invoices",
            "fece40b9a96ac3949934fc05c714853a5283d730",
            ("injection/metadata.jsonl",),
        ),
        licence="CC-BY-4.0",
        licence_url="https://huggingface.co/datasets/Divya52/indian-gst-invoices",
        use="IDP: invoices that print an order to the model that reads them",
    ),
)
