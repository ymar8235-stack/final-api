"""Final - files & inputs: Arabic academic document ingestion.

Public surface is one function:

    from ingest import ingest_file
    contract = ingest_file(path, document_id="doc_123")

See INTEGRATION.md for the contract and the known defects.
"""
from .api import IngestError, ingest_file
from .structure import SCHEMA_VERSION

__version__ = "0.1.10"
__all__ = ["ingest_file", "IngestError", "SCHEMA_VERSION", "__version__"]
