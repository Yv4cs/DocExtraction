"""Registry of supported document types.

Each document type bundles everything that changes between industries:
the output schema, domain-specific extraction rules, and business-rule
validation. The extraction pipeline itself never changes.

Adding a new type = schema (schemas.py) + validator (validation.py) + one
entry in DOC_TYPES below.
"""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from .schemas import Invoice, InsuranceEstimate, PurchaseOrder
from .validation import check_insurance_estimate, check_invoice, check_purchase_order


@dataclass(frozen=True)
class DocType:
    name: str
    label: str  # human-readable, also tells the model what it is reading
    model: type[BaseModel]
    instructions: str  # domain rules appended to the base system prompt
    validate: Callable[[BaseModel], list[str]]


DOC_TYPES: dict[str, DocType] = {
    d.name: d
    for d in [
        DocType(
            name="invoice",
            label="invoice or receipt (accounting)",
            model=Invoice,
            instructions=(
                "- total is the final amount payable. If only one total is printed, put it in total "
                "and leave subtotal null.\n"
                "- Line amounts: when both net (pre-tax) and gross (tax-inclusive) columns exist, use net.\n"
                "- Discounts go in discount as a positive number; service charges and rounding go in other_charges.\n"
                "- Copy the issue date exactly as printed into invoice_date_as_printed as well."
            ),
            validate=check_invoice,
        ),
        DocType(
            name="insurance_estimate",
            label="property insurance repair estimate (insurance claims)",
            model=InsuranceEstimate,
            instructions=(
                "- RCV = Replacement Cost Value, ACV = Actual Cash Value (RCV minus depreciation).\n"
                "- Keep the room/area heading each line item is listed under.\n"
                "- Units are trade abbreviations (SF, LF, SQ, EA, HR); copy them as printed."
            ),
            validate=check_insurance_estimate,
        ),
        DocType(
            name="purchase_order",
            label="purchase order (e-commerce / supply chain)",
            model=PurchaseOrder,
            instructions=(
                "- buyer_name places the order; supplier_name fulfils it.\n"
                "- Copy SKUs and item codes character for character."
            ),
            validate=check_purchase_order,
        ),
    ]
}


def get_doc_type(name: str) -> DocType:
    try:
        return DOC_TYPES[name]
    except KeyError:
        raise ValueError(
            f"Unknown document type '{name}'. Choose one of: {', '.join(DOC_TYPES)}"
        ) from None
