"""Call Claude to extract structured data from a PDF or image file.

The pipeline is the same for every document type; what varies (schema,
domain rules, validation) comes from the DocType registry in doctypes.py.
"""

import base64
import io
import json
import logging
import mimetypes
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
from PIL import Image
from typing import Literal

from pydantic import BaseModel, Field

from .doctypes import DOC_TYPES, DocType, get_doc_type

log = logging.getLogger("docextract")

DEFAULT_MODEL = "claude-opus-5-5"

# USD per 1M tokens (input, output). Update when you change models or prices change.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}

# A large multi-page PDF can take a while; anything beyond this is treated as a failure and retried.
REQUEST_TIMEOUT_S = 180

# Models that accept the server-side refusal fallback. Haiku 5.5 does not.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}

IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}

BASE_RULES = """You extract data from business documents for downstream software.

Rules:
- Copy values exactly as printed. Do not calculate, guess, or fill in values that are not on the document; use null instead.
- Numbers: plain decimals without currency symbols or thousands separators (1,234.50 -> 1234.50).
- Dates: convert to YYYY-MM-DD. If the day/month order is ambiguous, use the document's country conventions.
- Include every line item, in the order printed."""


def build_system_prompt(doc_type: DocType) -> str:
    # Stable per document type, so it can be prompt-cached later.
    return f"{BASE_RULES}\n\nDocument type: {doc_type.label}\nDomain rules:\n{doc_type.instructions}"


@dataclass
class ExtractionResult:
    doc_type: str
    data: BaseModel | None
    warnings: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    model: str = ""
    request_id: str | None = None  # quote this to Anthropic support; also our log key per call
    error: str | None = None

    @property
    def needs_review(self) -> bool:
        return self.data is None or bool(self.warnings)


def _image_bytes(path: Path, media_type: str, max_side: int | None) -> tuple[bytes, str]:
    """Return image bytes, downscaled so the longest side is at most max_side.

    Image input tokens grow with pixel count, so large scans are the main cost
    driver. Smaller images are cheaper but small print may become unreadable:
    measure accuracy before choosing a max_side.
    """
    raw = path.read_bytes()
    if not max_side:
        return raw, media_type
    with Image.open(io.BytesIO(raw)) as img:
        if max(img.size) <= max_side:
            return raw, media_type
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return buf.getvalue(), "image/jpeg"


def _file_block(path: Path, max_side: int | None = None) -> dict:
    """Build the content block Claude needs for this file type."""
    media_type = mimetypes.guess_type(path.name)[0]

    if media_type == "application/pdf":
        data = path.read_bytes()
        block_type = "document"
    elif media_type in IMAGE_TYPES:
        data, media_type = _image_bytes(path, media_type, max_side)
        block_type = "image"
    else:
        raise ValueError(f"Unsupported file type: {path.suffix} (use PDF, PNG, JPEG, GIF or WEBP)")

    return {
        "type": block_type,
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": base64.standard_b64encode(data).decode("utf-8"),
        },
    }


def _cost(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


def extract(
    path: str | Path,
    doc_type: str = "invoice",
    client: anthropic.Anthropic | None = None,
    model: str | None = None,
    max_image_side: int | None = None,
) -> ExtractionResult:
    path = Path(path)
    dt = get_doc_type(doc_type)
    messages = [_document_turn(path, dt, max_image_side)]
    return _run(dt, messages, client, model)


CORRECTION_PROMPT = """Automatic business-rule checks flagged your extraction:
{warnings}

Re-read the document and look closely at the values involved (digits, decimal points, missed or merged lines, line discounts, tax).
Return the complete corrected extraction.
If the document itself is inconsistent as printed, keep the printed values: do not change a value just to make the arithmetic work."""


def correct(
    path: str | Path,
    doc_type: str,
    previous: dict,
    warnings: list[str],
    client: anthropic.Anthropic | None = None,
    model: str | None = None,
    max_image_side: int | None = None,
) -> ExtractionResult:
    """Self-correction: send the validator's warnings back with the first answer.

    Costs a second full call (the document is sent again), so run it only on
    flagged documents. The result is validated again; if warnings remain, the
    document still goes to a human.
    """
    path = Path(path)
    dt = get_doc_type(doc_type)
    messages = [
        _document_turn(path, dt, max_image_side),
        {"role": "assistant", "content": json.dumps(previous, ensure_ascii=False)},
        {"role": "user", "content": CORRECTION_PROMPT.format(warnings="\n".join(f"- {w}" for w in warnings))},
    ]
    return _run(dt, messages, client, model)


def _document_turn(path: Path, dt: DocType, max_image_side: int | None) -> dict:
    if max_image_side is None and os.getenv("DOCEXTRACT_MAX_IMAGE_SIDE"):
        max_image_side = int(os.environ["DOCEXTRACT_MAX_IMAGE_SIDE"])
    return {
        "role": "user",
        "content": [
            _file_block(path, max_image_side),  # the document goes before the instruction text
            {"type": "text", "text": f"Extract the data from this {dt.label}."},
        ],
    }


def _run(dt: DocType, messages: list[dict], client: anthropic.Anthropic | None, model: str | None) -> ExtractionResult:
    client = client or anthropic.Anthropic(timeout=REQUEST_TIMEOUT_S, max_retries=3)
    model = model or os.getenv("DOCEXTRACT_MODEL", DEFAULT_MODEL)
    request = dict(
        model=model,
        max_tokens=16000,
        system=build_system_prompt(dt),
        messages=messages,
        output_format=dt.model,
    )

    start = time.perf_counter()
    if model in FALLBACK_MODELS:
        # If the model declines on a safety false positive, the API re-runs the
        # request on a fallback model inside the same call.
        response = client.beta.messages.parse(
            **request, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
        )
    else:
        response = client.messages.parse(**request)
    latency = time.perf_counter() - start

    usage = response.usage
    served_by = response.model  # differs from `model` if a fallback ran
    result = ExtractionResult(
        doc_type=dt.name,
        data=None,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cost_usd=_cost(served_by, usage.input_tokens, usage.output_tokens),
        latency_s=latency,
        model=served_by,
        request_id=response._request_id,
    )

    # Always check why the model stopped before trusting the output.
    if response.stop_reason == "refusal":
        result.error = "Model refused the request."
    elif response.stop_reason == "max_tokens":
        result.error = "Output was cut off (max_tokens). The document may be too long."
    elif response.parsed_output is None:
        result.error = "Model returned no parsable output."
    else:
        result.data = response.parsed_output
        result.warnings = dt.validate(result.data)

    log.info("extract doc_type=%s model=%s request_id=%s in=%d out=%d cost=%.4f warnings=%d error=%s",
             dt.name, served_by, result.request_id, result.input_tokens, result.output_tokens,
             result.cost_usd, len(result.warnings), result.error)
    return result


# ----------------------------------------------------------------- classify

CLASSIFIER_MODEL = "claude-haiku-5-5"  # an easy task: the cheapest model is enough (measure it in the eval)


class _Classification(BaseModel):
    doc_type: Literal[tuple(DOC_TYPES)] | None = Field(  # type: ignore[valid-type]
        description="The document type, or null if it is none of the listed types."
    )


def classify(path: str | Path, client: anthropic.Anthropic | None = None,
             model: str = CLASSIFIER_MODEL) -> tuple[str | None, float]:
    """Pick the document type, so users do not have to. Returns (doc_type, cost_usd).

    Sent as a small image (800 px): the layout is enough to tell an invoice from
    an insurance estimate, and fewer pixels = fewer input tokens.
    """
    client = client or anthropic.Anthropic()
    options = "\n".join(f"- {d.name}: {d.label}" for d in DOC_TYPES.values())
    response = client.messages.parse(
        model=model,
        max_tokens=200,
        system=f"Classify the business document. Types:\n{options}",
        messages=[{"role": "user", "content": [_file_block(Path(path), 800),
                                                {"type": "text", "text": "Which type is this document?"}]}],
        output_format=_Classification,
    )
    cost = _cost(response.model, response.usage.input_tokens, response.usage.output_tokens)
    log.info("classify %s -> %s request_id=%s", Path(path).name,
             response.parsed_output and response.parsed_output.doc_type, response._request_id)
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        return None, cost
    return response.parsed_output.doc_type, cost
