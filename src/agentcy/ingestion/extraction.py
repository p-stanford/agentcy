"""Free-text -> Pydantic-validated JSON, via LangChain structured output.

The model is bound to `ExtractedContact` with `with_structured_output`, so the
schema is enforced at the tool-call layer and the model retries on a shape
mismatch rather than us regex-scraping JSON out of prose.

`extract_contact` reports two outcomes distinctly:
  - first_pass=True  -> the model's first response validated cleanly
  - first_pass=False -> it needed the repair pass (or failed outright)
That distinction is the whole point of the metric; collapsing them would make
the validation rate unfalsifiable.
"""

from __future__ import annotations

from dataclasses import dataclass

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from agentcy.config import get_settings
from agentcy.schemas import ExtractedContact

SYSTEM_PROMPT = """\
You extract structured contact details from raw CRM records.

Return only what the record actually supports. If a field is not stated or is \
not clearly inferable, leave it null - a null is correct and an invented value \
is a defect. Do not normalize a company name into one you recognise, and do not \
guess an email from a person's name.

Set `intent` from what the contact is asking for. Use "unknown" when the record \
gives no signal; do not default to "other" to avoid saying you don't know.
"""

_RECORD_TEMPLATE = """\
HubSpot object id: {object_id}

Properties:
{properties}

Free-text notes:
{notes}
"""


@dataclass(slots=True)
class ExtractionResult:
    contact: ExtractedContact
    first_pass: bool
    repair_error: str | None = None


def _build_model() -> BaseChatModel:
    """Resolve the configured chat model.

    `init_chat_model` dispatches on the provider name, so swapping vendors is a
    config change rather than a code change. Nothing downstream of here knows
    which provider answered - the pipeline is coupled to the Pydantic schema,
    not to an SDK.
    """
    settings = get_settings()
    if not settings.extraction_provider or not settings.extraction_model:
        raise RuntimeError(
            "AGENTCY_EXTRACTION_PROVIDER and AGENTCY_EXTRACTION_MODEL must be set; "
            "see .env.example"
        )

    kwargs: dict = {"timeout": settings.extraction_timeout_seconds}
    if settings.llm_api_key:
        kwargs["api_key"] = settings.llm_api_key

    return init_chat_model(
        settings.extraction_model,
        model_provider=settings.extraction_provider,
        **kwargs,
    )


def _render_record(payload: dict) -> str:
    properties = payload.get("properties") or {}
    rendered = "\n".join(f"  {k}: {v}" for k, v in sorted(properties.items())) or "  (none)"
    notes = payload.get("notes") or payload.get("body") or "(none)"
    return _RECORD_TEMPLATE.format(
        object_id=payload.get("objectId", "unknown"),
        properties=rendered,
        notes=notes,
    )


async def extract_contact(
    payload: dict, *, model: BaseChatModel | None = None
) -> ExtractionResult:
    """Extract one contact. Raises on unrecoverable failure so the job retries."""
    llm = model or _build_model()
    structured = llm.with_structured_output(ExtractedContact)

    messages = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=_render_record(payload)),
    ]

    try:
        contact = await structured.ainvoke(messages)
        return ExtractionResult(contact=_coerce(contact), first_pass=True)
    except ValidationError as exc:
        # One repair pass: hand the validation errors back and let the model fix
        # its own output. Anything still broken after this is a real failure.
        repair = HumanMessage(
            content=(
                "Your previous output failed validation with these errors:\n"
                f"{exc}\n\n"
                "Return a corrected extraction. Where a value cannot be made "
                "valid, use null rather than substituting a plausible one."
            )
        )
        contact = await structured.ainvoke([*messages, repair])
        return ExtractionResult(
            contact=_coerce(contact), first_pass=False, repair_error=str(exc)
        )


def _coerce(value: object) -> ExtractedContact:
    """`with_structured_output` may hand back a dict depending on the binding."""
    if isinstance(value, ExtractedContact):
        return value
    if isinstance(value, dict):
        return ExtractedContact.model_validate(value)
    raise TypeError(f"unexpected extraction result type: {type(value)!r}")
