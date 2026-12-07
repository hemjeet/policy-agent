import asyncio
import logging
from typing import Annotated, Optional
from pydantic import BaseModel, Field
from langchain_core.tools import tool, InjectedToolArg
from sqlalchemy.orm import joinedload, selectinload

from data.db import db_session
from data.models import Customer, Policy, Claim
from .retry import retry_on_db_error, RETRYABLE_EXCEPTIONS
from .helpers import safe
from agent.pii import resolve_pii, register_pii, mask_text
from agent.semaphores import DB_SEMAPHORE
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Output models
# ---------------------------------------------------------------------------

class ClaimStatusEntry(BaseModel):
    """A single entry in the claim status history timeline."""
    old_status: Optional[str] = Field(None, description="Previous status (None for initial submission)")
    new_status: str = Field(..., description="New status after the change")
    notes: Optional[str] = Field(None, description="Notes about the status change")
    changed_by: Optional[str] = Field(None, description="Who made the change")
    timestamp: Optional[str] = Field(None, description="When the change happened")


class ClaimDetail(BaseModel):
    """Full details of a single claim."""
    claim_number: str
    status: str
    claim_type: str
    claim_amount: float
    approved_amount: Optional[float] = None
    description: Optional[str] = None
    incident_date: Optional[str] = None
    filed_date: Optional[str] = None
    resolved_date: Optional[str] = None
    policy_number: str
    policy_type: str
    customer_name: str
    history: list[ClaimStatusEntry] = Field(default_factory=list)


class ClaimStatusOutput(BaseModel):
    """Response from check_claim_status tool."""
    success: bool = True
    message: str = ""
    customer_name: Optional[str] = None
    claims: list[ClaimDetail] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# LangChain Tool
# ---------------------------------------------------------------------------

def _check_claim_status_sync(phone_number: str | None = None, customer_id: str | None = None) -> str:
    """Synchronous DB work for check_claim_status, run inside asyncio.to_thread."""
    output = ClaimStatusOutput(success=False, message="")

    # Resolve token if passed masked arg
    resolved_phone = resolve_pii(phone_number) if phone_number else None

    with db_session() as db:
        try:
            # 1. Find the customer
            if customer_id and not resolved_phone:
                customer = db.query(Customer).filter(Customer.id == customer_id).first()
            elif resolved_phone:
                query = db.query(Customer).filter(
                    (Customer.phone == resolved_phone) | (Customer.phone == phone_number)
                )
                if customer_id:
                    query = query.filter(Customer.id == customer_id)
                customer = query.first()
            else:
                output.message = "Please provide your registered phone number to look up claims."
                return mask_text(output.model_dump_json())

            if not customer:
                phone_desc = f"with phone number {phone_number}" if phone_number else "for this account"
                output.message = (
                    f"No customer found {phone_desc}. "
                    "Please verify the number or ask for their claim number."
                )
                return mask_text(output.model_dump_json())

            # Register customer PII in vault
            register_pii(customer.phone, "PHONE")
            register_pii(customer.full_name, "NAME")
            register_pii(customer.first_name, "NAME")
            register_pii(customer.last_name, "NAME")

            output.customer_name = customer.full_name
            output.success = True

            # 2. Get all claims across all of the customer's policies (eager-load relations to avoid N+1)
            claims = (
                db.query(Claim)
                .join(Policy, Claim.policy_id == Policy.id)
                .options(
                    joinedload(Claim.policy),
                    selectinload(Claim.status_history),
                )
                .filter(Policy.customer_id == customer.id)
                .order_by(Claim.filed_date.desc())
                .all()
            )

            if not claims:
                output.message = (
                    f"Customer {customer.full_name} found, but they have no claims on file."
                )
                return mask_text(output.model_dump_json())

            # 3. Build the output for each claim
            for claim in claims:
                register_pii(claim.claim_number, "CLAIM_NO")
                if claim.policy:
                    register_pii(claim.policy.policy_number, "POLICY_NO")

                # The status_history relationship is already ordered by created_at
                history = [
                    ClaimStatusEntry(
                        old_status=str(h.old_status) if h.old_status else None,
                        new_status=str(h.new_status),
                        notes=h.notes,
                        changed_by=h.changed_by,
                        timestamp=safe(h.created_at),
                    )
                    for h in claim.status_history
                ]

                detail = ClaimDetail(
                    claim_number=claim.claim_number,
                    status=str(claim.status),
                    claim_type=claim.claim_type,
                    claim_amount=safe(claim.claim_amount),
                    approved_amount=safe(claim.approved_amount),
                    description=claim.description,
                    incident_date=safe(claim.incident_date),
                    filed_date=safe(claim.filed_date),
                    resolved_date=safe(claim.resolved_date),
                    policy_number=claim.policy.policy_number,
                    policy_type=str(claim.policy.policy_type),
                    customer_name=customer.full_name,
                    history=history,
                )
                output.claims.append(detail)

            # Human-readable summary for the LLM
            output.message = (
                f"Found {len(output.claims)} claim(s) for {customer.full_name}. "
                + " | ".join(
                    f"{c.claim_number}: {c.status} (₹{c.claim_amount:,.0f})"
                    for c in output.claims
                )
            )

        except Exception as e:
            if isinstance(e, RETRYABLE_EXCEPTIONS):
                raise
            logger.exception("Error querying claims")
            output.message = "Error while looking up claims."
            output.success = False

    return mask_text(output.model_dump_json())


@tool
@retry_on_db_error()
async def check_claim_status(
    phone_number: str | None = None,
    customer_id: Annotated[str | None, InjectedToolArg] = None,
    auth_customer_id: Annotated[str | None, InjectedToolArg] = None,
) -> str:
    """Look up all insurance claims for a customer by their registered phone number.

    Returns each claim's current status, details, and full status-change history.
    Use this when a customer asks about their claim status, claim timeline, or
    wants to know what happened with their claim.

    Args:
        phone_number: The customer's registered phone number (e.g. '+91-9876543210').
    """
    effective_id = auth_customer_id or customer_id
    async with DB_SEMAPHORE:
        return await asyncio.to_thread(_check_claim_status_sync, phone_number, effective_id)
