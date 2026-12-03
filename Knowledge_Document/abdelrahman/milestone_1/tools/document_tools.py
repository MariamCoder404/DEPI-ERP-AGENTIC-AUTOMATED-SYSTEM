"""
Milestone 1 — Document Extraction Tool
========================================
Implements ``extract_document_data`` behind a clean ``DocumentExtractorBackend``
interface so external OCR / PDF parsers (e.g., AWS Textract, Azure Document
Intelligence, Tesseract) can be integrated later without rewriting tool logic.

Important Dataset Reality:
    ``SmartERP_Synthetic_Dataset/documents.csv`` stores metadata and remote
    ``s3://smarterp-demo/...`` URI references—not physical PDF binaries.
    This module never pretends local PDFs exist when only metadata or binary
    stubs are supplied; unsupported binaries or remote-only references are
    explicitly flagged as ``needs_review`` with ``auto_transaction_allowed=False``.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from abdelrahman.milestone_1.schemas.m1_schemas import (
    CitationEvidence,
    ExtractDocumentInput,
    ExtractedDocumentData,
    ToolStandardResponse,
)
from abdelrahman.milestone_1.utils.audit_logger import log_tool_execution
from abdelrahman.milestone_1.utils.dataset_loader import (
    load_dataset_records,
    normalize_text,
)


SUPPORTED_DOC_TYPES: set[str] = {"invoice", "purchase_order", "contract"}

# Empirically grounded in SmartERP_Synthetic_Dataset/documents.csv:
# confidence <= 0.79 carries needs_review=True (0.72, 0.75, 0.79) while
# confidence >= 0.81 carries needs_review=False (0.81, 0.83, 0.93).
CONFIDENCE_REVIEW_THRESHOLD: float = 0.80
_CONFIDENCE_THRESHOLD: float = CONFIDENCE_REVIEW_THRESHOLD

# Per-document-type field weights (sum = 1.0 within each type)
_DOC_TYPE_WEIGHTS: dict[str, dict[str, float]] = {
    "invoice": {
        "invoice_number": 0.20,
        "supplier_name": 0.20,
        "po_reference": 0.15,
        "total_amount": 0.25,
        "line_items": 0.20,
    },
    "purchase_order": {
        "po_reference": 0.25,
        "supplier_name": 0.25,
        "total_amount": 0.25,
        "line_items": 0.25,
    },
    "contract": {
        "contract_reference": 0.35,
        "supplier_name": 0.25,
        "effective_date": 0.20,
        "expiry_date": 0.20,
    },
}


# =====================================================================
# Clean OCR / Extractor Backend Boundary
# =====================================================================


@dataclass
class ExtractionResult:
    """Raw structured output returned by a ``DocumentExtractorBackend``."""

    extracted_fields: dict[str, Any] = field(default_factory=dict)
    field_confidence: dict[str, float] = field(default_factory=dict)
    field_provenance: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    is_unsupported_binary: bool = False


class DocumentExtractorBackend(Protocol):
    """Adapter interface allowing pluggable OCR / PDF extraction providers."""

    def extract(self, text: str, doc_type: str, file_name: str) -> ExtractionResult:
        """Extract typed fields, confidence scores, and provenance from text."""
        ...


# =====================================================================
# Deterministic Regex / Heuristic Text Extractor
# =====================================================================


def _extract_invoice_number(text: str) -> tuple[str | None, str | None]:
    m = re.search(
        r"invoice\s+(?:number|no\.?|#)\s*[:.]?\s*([A-Z0-9][\w-]{2,})",
        text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1), "regex:labelled_invoice_number"
    m = re.search(r"(?:invoice\s*#)\s*([A-Z0-9][\w-]{2,})", text, re.IGNORECASE)
    if m:
        return m.group(1), "regex:hash_invoice_number"
    m = re.search(r"\b(INV[\w-]{3,})\b", text)
    if m:
        return m.group(1), "regex:bare_inv_token"
    return None, None


def _extract_supplier_name(text: str) -> tuple[str | None, str | None]:
    m = re.search(
        r"(?:supplier|vendor|from|sold\s+by)\s*[:.]?\s*(.+)",
        text,
        re.IGNORECASE,
    )
    if m:
        name = m.group(1).strip().split("\n")[0].strip(" .,;:")
        if name:
            return name, "regex:labelled_supplier"
    return None, None


def _extract_po_reference(text: str) -> tuple[str | None, str | None]:
    m = re.search(
        r"(?:PO|purchase\s+order)\s+(?:ref(?:erence)?|number|no\.?|#)\s*[:.]?\s*([A-Z0-9][\w-]{2,})",
        text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1), "regex:labelled_po_reference"
    m = re.search(r"\b(PO-[\w-]{3,})\b", text)
    if m:
        return m.group(1), "regex:bare_po_token"
    return None, None


def _extract_contract_reference(text: str) -> tuple[str | None, str | None]:
    m = re.search(
        r"(?:contract|agreement)\s+(?:id|ref(?:erence)?|number|no\.?|#)\s*[:.]?\s*([A-Z0-9][\w-]{2,})",
        text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1), "regex:labelled_contract_reference"
    m = re.search(r"\b(CTR-[\w-]{3,})\b", text)
    if m:
        return m.group(1), "regex:bare_ctr_token"
    return None, None


def _extract_date_field(text: str, labels: tuple[str, ...]) -> tuple[str | None, str | None]:
    label_group = "|".join(labels)
    m = re.search(
        rf"(?:{label_group})\s*[:.]?\s*(\d{{4}}-\d{{2}}-\d{{2}})",
        text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1), f"regex:iso_date_{labels[0]}"
    return None, None


def _extract_currency(text: str) -> tuple[str, str]:
    """
    Detect explicit currency markers; default to 'EGP' to match the SmartERP
    synthetic dataset.
    """
    if re.search(r"\bEGP\b|\bL\.\s*E\.?|\bLE\s+\d|ج\.م", text):
        return "EGP", "regex:explicit_egp_marker"
    if re.search(r"\begp\b", text, re.IGNORECASE):
        return "EGP", "regex:explicit_egp_marker"
    if re.search(r"\bUSD\b|\$", text, re.IGNORECASE):
        return "USD", "regex:explicit_usd_marker"
    if re.search(r"\bEUR\b|€", text, re.IGNORECASE):
        return "EUR", "regex:explicit_eur_marker"
    return "EGP", "default:dataset_currency_egp"


def _extract_total_amount(text: str) -> tuple[float | None, str | None]:
    """
    Extract monetary totals supporting both prefix (``EGP 5,000.00``,
    ``$1,105.00``) and suffix (``5,000.00 EGP``) formats.
    """
    # Prefix currency or bare number after Total label
    m = re.search(
        r"(?:total(?:\s+amount)?|grand\s+total|amount\s+due)\s*[:.]?\s*"
        r"(?:(?:EGP|USD|EUR|L\.\s*E\.?|[\$€])\s*)?([\d,]+\.?\d*)"
        r"(?:\s*(?:EGP|USD|EUR|L\.\s*E\.?))?",
        text,
        re.IGNORECASE,
    )
    if m and m.group(1):
        try:
            return float(m.group(1).replace(",", "")), "regex:labelled_total_amount"
        except ValueError:
            return None, None
    return None, None


def _extract_line_items(text: str) -> tuple[list[dict[str, Any]], str | None]:
    """
    Extract itemized rows in either numbered format:
        ``1. Widget A  x10  $50.00`` / ``1. Widget A  x10  EGP 50.00`` / ``1. Widget A  x10  50.00 EGP``
    or pipe-delimited format:
        ``Widget A | 10 | 50.00``
    """
    items: list[dict[str, Any]] = []
    numbered_pattern = re.compile(
        r"(?:^|\n)\s*\d+[\.\)]\s*(.+?)\s+"
        r"(?:x|qty\s*:?\s*)?(\d+)\s+"
        r"(?:(?:EGP|USD|EUR|[\$€])\s*)?([\d,]+\.?\d*)(?:\s*(?:EGP|USD|EUR))?",
        re.IGNORECASE,
    )
    for m in numbered_pattern.finditer(text):
        items.append(
            {
                "description": m.group(1).strip(),
                "quantity": int(m.group(2)),
                "unit_price": float(m.group(3).replace(",", "")),
            }
        )
    if items:
        return items, "regex:numbered_line_items"

    pipe_pattern = re.compile(
        r"(?:^|\n)\s*([^|\n]+?)\s*\|\s*(?:x|qty\s*:?\s*)?(\d+)\s*\|\s*"
        r"(?:(?:EGP|USD|EUR|[\$€])\s*)?([\d,]+\.?\d*)(?:\s*(?:EGP|USD|EUR))?",
        re.IGNORECASE,
    )
    for m in pipe_pattern.finditer(text):
        items.append(
            {
                "description": m.group(1).strip(),
                "quantity": int(m.group(2)),
                "unit_price": float(m.group(3).replace(",", "")),
            }
        )
    if items:
        return items, "regex:pipe_line_items"
    return [], None


class DeterministicRegexExtractor:
    """Default deterministic text-extraction backend (no external OCR)."""

    def extract(self, text: str, doc_type: str, file_name: str) -> ExtractionResult:
        currency, currency_prov = _extract_currency(text)
        inv_no, inv_prov = _extract_invoice_number(text)
        sup_name, sup_prov = _extract_supplier_name(text)
        po_ref, po_prov = _extract_po_reference(text)
        ctr_ref, ctr_prov = _extract_contract_reference(text)
        eff_date, eff_prov = _extract_date_field(text, ("effective\\s+date", "start\\s+date"))
        exp_date, exp_prov = _extract_date_field(text, ("expiry\\s+date", "expiration\\s+date", "end\\s+date"))
        total_amt, total_prov = _extract_total_amount(text)
        line_items, line_prov = _extract_line_items(text)

        fields: dict[str, Any] = {
            "invoice_number": inv_no,
            "supplier_name": sup_name,
            "po_reference": po_ref,
            "contract_reference": ctr_ref,
            "effective_date": eff_date,
            "expiry_date": exp_date,
            "total_amount": total_amt,
            "currency": currency,
            "line_items": line_items,
        }

        provenance: dict[str, str] = {"currency": currency_prov}
        field_conf: dict[str, float] = {}

        raw_prov_map = {
            "invoice_number": inv_prov,
            "supplier_name": sup_prov,
            "po_reference": po_prov,
            "contract_reference": ctr_prov,
            "effective_date": eff_prov,
            "expiry_date": exp_prov,
            "total_amount": total_prov,
            "line_items": line_prov,
        }

        for fname, prov in raw_prov_map.items():
            val = fields.get(fname)
            present = bool(val) or val == 0
            if present and prov:
                provenance[fname] = f"{file_name}:{prov}"
                field_conf[fname] = 0.90 if "labelled" in prov or "line_items" in prov else 0.75
            else:
                field_conf[fname] = 0.0

        return ExtractionResult(
            extracted_fields=fields,
            field_confidence=field_conf,
            field_provenance=provenance,
        )


_default_extractor = DeterministicRegexExtractor()


def _decode_input_content(raw_input: str) -> tuple[str, bool, list[str]]:
    """
    Decode raw UTF-8 text or base64-encoded content cleanly.

    Returns ``(decoded_text, is_unsupported_binary, messages)``.
    """
    stripped = raw_input.strip()
    if not stripped:
        return "", False, []

    # Heuristic: if content looks like valid base64 with no whitespace/newlines inside
    # or explicit data-URI prefix, attempt base64 decode safely.
    candidate = stripped
    if candidate.startswith("data:") and ";base64," in candidate:
        candidate = candidate.split(";base64,", 1)[1].strip()

    looks_like_base64 = (
        len(candidate) >= 16
        and len(candidate) % 4 == 0
        and re.fullmatch(r"[A-Za-z0-9+/=]+", candidate) is not None
    )
    if looks_like_base64:
        try:
            decoded_bytes = base64.b64decode(candidate, validate=True)
            if decoded_bytes.startswith(b"%PDF"):
                return (
                    "",
                    True,
                    [
                        "Input is a binary PDF payload; an external OCR/PDF parser "
                        "backend must be configured to extract text."
                    ],
                )
            decoded_text = decoded_bytes.decode("utf-8")
            return decoded_text, False, ["Decoded base64 UTF-8 text input."]
        except (binascii.Error, UnicodeDecodeError):
            # Might be binary image/PDF or plain un-encoded token
            if re.fullmatch(r"[A-Za-z0-9+/=]{24,}", candidate):
                return (
                    "",
                    True,
                    [
                        "Binary base64 payload could not be decoded as UTF-8 text; "
                        "OCR provider integration is required."
                    ],
                )

    return raw_input, False, []


def _lookup_document_metadata(document_id: str) -> Optional[dict[str, str]]:
    doc_norm = document_id.strip().upper()
    for row in load_dataset_records("documents"):
        if row["document_id"].strip().upper() == doc_norm:
            return row
    return None


# =====================================================================
#  extract_document_data
# =====================================================================


def extract_document_data(
    params: ExtractDocumentInput,
    extractor: DocumentExtractorBackend | None = None,
) -> ToolStandardResponse:
    """
    Parse supported document inputs deterministically, populate typed fields,
    attach field-level confidence and provenance, and enforce human review
    whenever extraction is uncertain or incomplete.

    Never triggers an automatic ERP transaction from uncertain results.
    """
    correlation_id = params.correlation_id or str(uuid.uuid4())
    doc_type = normalize_text(params.expected_doc_type)

    if doc_type not in SUPPORTED_DOC_TYPES:
        response = ToolStandardResponse(
            status="failed",
            summary=(
                f"UNSUPPORTED_DOCUMENT_TYPE: '{params.expected_doc_type}' is not supported. "
                f"Expected one of: {', '.join(sorted(SUPPORTED_DOC_TYPES))}."
            ),
            data={
                "error_code": "UNSUPPORTED_DOCUMENT_TYPE",
                "auto_transaction_allowed": False,
            },
            validation_messages=[
                f"Unsupported expected_doc_type '{params.expected_doc_type}'."
            ],
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code="UNSUPPORTED_DOCUMENT_TYPE",
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="extract_document_data",
            caller_roles=[],
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs={"file_name": params.file_name, "expected_doc_type": doc_type},
            outputs=response.model_dump(mode="json"),
            audit_metadata={"expected_doc_type": doc_type},
        )
        return response

    doc_meta = (
        _lookup_document_metadata(params.document_id)
        if params.document_id
        else None
    )
    resolved_storage_url = params.storage_url or (
        doc_meta.get("storage_url") if doc_meta else None
    )

    decoded_text, is_binary, decode_msgs = _decode_input_content(
        params.file_content_base64_or_text
    )
    validation_messages = list(decode_msgs)

    # Remote-only / binary PDF reference without extractable text
    if is_binary or not decoded_text.strip():
        meta_conf = float(doc_meta["confidence"]) if doc_meta and doc_meta.get("confidence") else 0.0
        reason = (
            validation_messages[0]
            if validation_messages
            else (
                f"Document reference '{resolved_storage_url or params.document_id}' "
                "points to remote/unavailable binary storage; no local file content is "
                "available for OCR extraction."
            )
        )
        if reason not in validation_messages:
            validation_messages.append(reason)

        extracted = ExtractedDocumentData(
            expected_doc_type=doc_type,
            document_id=params.document_id,
            storage_url=resolved_storage_url,
            currency="EGP",
            confidence_score=round(meta_conf, 4) if is_binary is False and doc_meta else 0.0,
            field_confidence={},
            field_provenance=(
                {"storage_url": f"documents.csv:{params.document_id}"}
                if doc_meta
                else {}
            ),
            review_status="unsupported_binary" if is_binary else "needs_review",
            auto_transaction_allowed=False,
        )
        evidence_list = []
        if doc_meta:
            evidence_list.append(
                CitationEvidence(
                    document_id=doc_meta["document_id"],
                    document_title=f"{doc_meta['document_type']} ({doc_meta['related_id']})",
                    chunk_id=f"{doc_meta['document_id']}-META",
                    page_number=1,
                    citation_text=(
                        f"Metadata only: status={doc_meta['status']}, "
                        f"confidence={doc_meta['confidence']}, "
                        f"needs_review={doc_meta['needs_review']}, "
                        f"storage_url={doc_meta['storage_url']}"
                    ),
                    relevance_score=1.0,
                )
            )

        response = ToolStandardResponse(
            status="needs_review",
            summary=(
                f"Document '{params.file_name}' requires manual review / OCR integration: {reason}"
            ),
            data=extracted.model_dump(mode="json"),
            validation_messages=validation_messages,
            evidence=evidence_list,
            constraints=[],
            approval_required=True,
            error_code="OCR_PROVIDER_REQUIRED",
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="extract_document_data",
            caller_roles=[],
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs={
                "file_name": params.file_name,
                "expected_doc_type": doc_type,
                "document_id": params.document_id,
                "storage_url": resolved_storage_url,
            },
            outputs=response.model_dump(mode="json"),
            audit_metadata={
                "expected_doc_type": doc_type,
                "review_status": extracted.review_status,
                "auto_transaction_allowed": False,
            },
        )
        return response

    backend = extractor or _default_extractor
    raw_result = backend.extract(decoded_text, doc_type, params.file_name)
    fields = raw_result.extracted_fields
    weights = _DOC_TYPE_WEIGHTS[doc_type]

    hits = 0.0
    missing_fields: list[str] = []
    for fname, weight in weights.items():
        val = fields.get(fname)
        present = bool(val) or val == 0
        if present:
            hits += weight
        else:
            missing_fields.append(fname)

    confidence_score = round(hits, 4)
    needs_review = confidence_score < _CONFIDENCE_THRESHOLD or bool(raw_result.is_unsupported_binary)
    review_status = "needs_review" if needs_review else "approved_for_downstream"
    auto_transaction_allowed = not needs_review

    extracted = ExtractedDocumentData(
        expected_doc_type=doc_type,
        document_id=params.document_id,
        storage_url=resolved_storage_url,
        invoice_number=fields.get("invoice_number"),
        supplier_name=fields.get("supplier_name"),
        po_reference=fields.get("po_reference"),
        contract_reference=fields.get("contract_reference"),
        effective_date=fields.get("effective_date"),
        expiry_date=fields.get("expiry_date"),
        total_amount=fields.get("total_amount"),
        currency=fields.get("currency", "EGP"),
        line_items=fields.get("line_items", []),
        confidence_score=confidence_score,
        field_confidence=raw_result.field_confidence,
        field_provenance=raw_result.field_provenance,
        review_status=review_status,
        auto_transaction_allowed=auto_transaction_allowed,
    )

    if needs_review:
        status = "needs_review"
        approval_required = True
        validation_messages.append(
            f"Extraction confidence {confidence_score:.2f} is below {_CONFIDENCE_THRESHOLD}; "
            "automatic ERP posting is blocked until human review."
        )
        if missing_fields:
            validation_messages.append(
                f"Missing fields for {doc_type}: {', '.join(missing_fields)}."
            )
        summary = (
            f"Extraction confidence {confidence_score:.2f} is below the "
            f"{_CONFIDENCE_THRESHOLD} threshold. Missing or unrecognised "
            f"fields: {', '.join(missing_fields)}."
        )
    else:
        status = "success"
        approval_required = False
        summary = (
            f"Document '{params.file_name}' ({doc_type}) extracted successfully "
            f"with confidence {confidence_score:.2f}."
        )

    evidence = [
        CitationEvidence(
            document_id=params.document_id or params.file_name,
            document_title=f"Extracted {doc_type}: {params.file_name}",
            chunk_id="EXTRACTED-FIELDS",
            page_number=1,
            citation_text=(
                "Extracted fields provenance: "
                + ", ".join(
                    f"{k}={v}" for k, v in sorted(raw_result.field_provenance.items())
                )
            ),
            relevance_score=confidence_score,
        )
    ]

    response = ToolStandardResponse(
        status=status,
        summary=summary,
        data=extracted.model_dump(mode="json"),
        validation_messages=validation_messages,
        evidence=evidence,
        constraints=[],
        approval_required=approval_required,
        correlation_id=correlation_id,
    )

    # Audit without storing raw document text in metadata/summary
    log_tool_execution(
        correlation_id=correlation_id,
        tool_name="extract_document_data",
        caller_roles=[],
        status=response.status,
        summary=response.summary,
        inputs=params.model_dump(mode="json"),
        outputs=response.model_dump(mode="json"),
        audit_metadata={
            "file_name": params.file_name,
            "expected_doc_type": doc_type,
            "confidence_score": confidence_score,
            "review_status": review_status,
            "auto_transaction_allowed": auto_transaction_allowed,
        },
    )

    return response
