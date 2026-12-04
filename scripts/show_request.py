"""See exactly what the SDK sends to the API and how the reply becomes a Pydantic object.

Nothing leaves your machine: a fake HTTP transport captures the request and
returns a canned reply. Cost: $0.

    uv run python scripts/show_request.py
"""

import json

import anthropic
import httpx2
from pydantic import ValidationError

from docextract.extractor import extract

captured = {}

FAKE_JSON = {  # what the model would write, as JSON text
    "document_type": "receipt", "vendor_name": "SAIGON COFFEE HOUSE", "vendor_address": None,
    "vendor_tax_id": None, "country": "VN", "customer_name": None, "invoice_number": "R-88213",
    "invoice_date_as_printed": "28/11/2026", "invoice_date": "2026-11-28", "due_date": None,
    "currency": "USD",
    "line_items": [{"description": "Latte", "quantity": 2, "unit_price": 3.5, "amount": 7.0}],
    "prices_include_tax": False, "subtotal": 9.75, "discount": None, "other_charges": None,
    "tax_amount": 0.98, "total": 11.73,
}


def fake_api(reply_text: str):
    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["body"] = json.loads(request.content)
        return httpx2.Response(200, json={
            "id": "msg_fake", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": reply_text}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        })
    return anthropic.Anthropic(
        api_key="fake", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    )


def short(obj, n=120):
    s = json.dumps(obj, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "..."


# ---- 1. BEFORE the call: what goes over the wire -------------------------
result = extract("data/samples/receipt_bad_total.png", client=fake_api(json.dumps(FAKE_JSON)),
                 model="claude-haiku-5-5")
body = captured["body"]
print("=" * 70, "\n1. REQUEST BODY SENT TO POST /v1/messages (top-level keys)")
print("  ", list(body))
print("\n   system:", short(body["system"], 160))
print("   messages[0].content[0]:", short({**body["messages"][0]["content"][0],
      "source": {**body["messages"][0]["content"][0]["source"], "data": "<base64 image, truncated>"}}))
print("   messages[0].content[1]:", short(body["messages"][0]["content"][1]))

fmt = body["output_config"]["format"]
print("\n   output_config.format.type:", fmt["type"])
schema = fmt["schema"]
print("   schema top-level keys:", list(schema))
print("   required fields:", schema.get("required"))
print("   additionalProperties:", schema.get("additionalProperties"))
print("\n   Three properties as the model receives them:")
for name in ["amount_in_LineItem", "prices_include_tax", "discount"]:
    if name == "amount_in_LineItem":
        defs = schema.get("$defs") or schema.get("definitions") or {}
        print("    LineItem.amount ->", json.dumps(defs["LineItem"]["properties"]["amount"], indent=None))
    else:
        print(f"    {name} ->", json.dumps(schema["properties"][name]))

# ---- 2. AFTER the call: JSON text -> Pydantic object -> validator --------
print("\n" + "=" * 70, "\n2. REPLY PARSED INTO A PYDANTIC OBJECT")
print("   type(result.data):", type(result.data).__name__)
print("   result.data.total:", result.data.total, "| type:", type(result.data.total).__name__)
print("   validator warnings:", result.warnings)

# ---- 3. What if the reply did not match the schema? ----------------------
print("\n" + "=" * 70, "\n3. A REPLY THAT BREAKS THE SCHEMA (total is text)")
bad = {**FAKE_JSON, "total": "eleven dollars"}
try:
    extract("data/samples/receipt_bad_total.png", client=fake_api(json.dumps(bad)), model="claude-haiku-5-5")
except ValidationError as e:
    print("   Pydantic rejected it:", e.errors()[0]["loc"], "-", e.errors()[0]["msg"])
