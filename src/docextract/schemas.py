"""Output schemas, one per document type.

The schema is the contract between the model and the rest of your system.
Field descriptions are sent to the model, so write them like instructions.
To support a new document type, add a schema here, a validator in
validation.py, and register both in doctypes.py.
"""

from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------- accounting


class LineItem(BaseModel):
    description: str = Field(description="Item or service description exactly as printed.")
    quantity: float | None = Field(description="Quantity, or null if not printed.")
    unit_price: float | None = Field(description="Price per unit, or null if not printed.")
    amount: float | None = Field(
        description=(
            "Line total as printed. If the line shows both a pre-tax (net) and a tax-inclusive "
            "(gross) total, use the PRE-TAX (net) one. Null if not printed."
        )
    )
    discount: float | None = Field(
        default=None,
        description="Discount printed on THIS line as a POSITIVE number, e.g. 'Disc: 0.30' -> 0.3. Null if none.",
    )


class Invoice(BaseModel):
    document_type: Literal["invoice", "receipt", "other"] = Field(
        description="'invoice' for bills with an invoice number/due date, 'receipt' for proof of payment."
    )
    vendor_name: str | None = Field(
        description=(
            "Business that issued the document. Prefer the registered legal entity (e.g. "
            "'GRAND COMPANIONS SDN BHD') over a brand or outlet name when both are printed."
        )
    )
    vendor_address: str | None = Field(
        description="Full vendor address as printed, including branch/outlet and unit lines, in reading order."
    )
    vendor_tax_id: str | None = Field(description="Tax / VAT / GST registration number of the vendor.")
    country: str | None = Field(
        description=(
            "ISO 3166-1 alpha-2 code of the vendor's country (US, MY, ID, VN...), inferred from "
            "the address, phone number, currency or tax ID. Null if unclear."
        )
    )
    customer_name: str | None = Field(description="Billed-to party, if printed.")
    invoice_number: str | None = Field(description="Invoice or receipt number exactly as printed.")
    invoice_date_as_printed: str | None = Field(
        description="The issue date copied character for character, e.g. '10/01/2014' or '15 Jan 2019'."
    )
    invoice_date: str | None = Field(description="Issue date in YYYY-MM-DD format.")
    due_date: str | None = Field(description="Payment due date in YYYY-MM-DD format.")
    currency: str | None = Field(description="ISO 4217 code such as USD, EUR, VND, MYR.")
    line_items: list[LineItem]
    prices_include_tax: bool | None = Field(
        description=(
            "True if printed prices and subtotal already include tax (tax shown as 'included'), "
            "false if tax is added on top of the subtotal, null if unclear."
        )
    )
    subtotal: float | None = Field(description="Subtotal as printed, before discounts and tax.")
    discount: float | None = Field(
        description="Total discount as a POSITIVE number, e.g. 'Discount -19,400' -> 19400. Null if none."
    )
    other_charges: float | None = Field(
        description=(
            "Sum of other printed adjustments between subtotal and total: service charge, "
            "rounding, delivery fee. Positive if added, negative if subtracted. Null if none."
        )
    )
    tax_amount: float | None = Field(description="Total tax, as printed.")
    total: float | None = Field(description="Final amount payable, as printed.")


# ----------------------------------------------------------------- insurance


class EstimateLineItem(BaseModel):
    area: str | None = Field(description="Room or area the line belongs to, e.g. 'Kitchen', 'Roof'.")
    description: str = Field(description="Repair or replacement activity exactly as printed.")
    quantity: float | None
    unit: str | None = Field(description="Unit of measure as printed, e.g. SF, LF, SQ, EA, HR.")
    unit_price: float | None
    rcv: float | None = Field(description="Replacement Cost Value of the line, as printed.")
    depreciation: float | None = Field(description="Depreciation amount of the line, as printed.")
    acv: float | None = Field(description="Actual Cash Value of the line, as printed.")


class InsuranceEstimate(BaseModel):
    claim_number: str | None
    policy_number: str | None
    insured_name: str | None = Field(description="Name of the insured / property owner.")
    property_address: str | None
    date_of_loss: str | None = Field(description="Date of loss in YYYY-MM-DD format.")
    type_of_loss: Literal["water", "fire", "wind", "hail", "theft", "other"] | None
    estimator: str | None = Field(description="Company or person who wrote the estimate.")
    line_items: list[EstimateLineItem]
    total_rcv: float | None = Field(description="Total Replacement Cost Value, as printed.")
    total_depreciation: float | None
    total_acv: float | None = Field(description="Total Actual Cash Value, as printed.")
    deductible: float | None
    net_claim: float | None = Field(description="Net claim amount payable, as printed.")


# ---------------------------------------------------------- e-commerce/supply


class OrderLineItem(BaseModel):
    sku: str | None = Field(description="SKU, item code or part number, as printed.")
    description: str
    quantity: float | None
    unit_price: float | None
    amount: float | None = Field(description="Line total as printed.")


class PurchaseOrder(BaseModel):
    po_number: str | None
    buyer_name: str | None = Field(description="Company placing the order.")
    supplier_name: str | None = Field(description="Company receiving the order.")
    order_date: str | None = Field(description="Order date in YYYY-MM-DD format.")
    delivery_date: str | None = Field(description="Requested delivery date in YYYY-MM-DD format.")
    ship_to_address: str | None
    payment_terms: str | None = Field(description="Payment terms as printed, e.g. 'Net 30'.")
    currency: str | None = Field(description="ISO 4217 code such as USD, EUR, VND.")
    line_items: list[OrderLineItem]
    subtotal: float | None
    shipping: float | None = Field(description="Shipping / freight charge, as printed.")
    tax_amount: float | None
    total: float | None
