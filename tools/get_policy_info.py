import asyncio
import logging
from typing import Annotated
from pydantic import BaseModel, Field
from langchain_core.tools import tool, InjectedToolArg
from sqlalchemy import func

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

class PolicyDetail(BaseModel):
    """Full details of a single insurance policy."""
    policy_number: str
    policy_type: str
    status: str
    premium_amount: float
    coverage_amount: float
    deductible: float = 0.0
    start_date: str | None = None
    end_date: str | None = None
    description: str | None = None
    customer_name: str
    active_claims_count: int = 0


class PolicyInfoOutput(BaseModel):
    """Response from get_policy_info tool."""
    success: bool = True
    message: str = ""
    customer_name: str | None = None
    policies: list[PolicyDetail] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# LangChain Tool
# ---------------------------------------------------------------------------

def _get_policy_info_sync(
    policy_number: str | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    status_filter: str | None = None,
    auth_customer_id: str | None = None,
) -> str:
    """Synchronous DB work for get_policy_info, run inside asyncio.to_thread."""
    output = PolicyInfoOutput(success=False, message="")

    # Resolve token if passed masked arg
    resolved_policy_num = resolve_pii(policy_number) if policy_number else None
    resolved_email = resolve_pii(customer_email) if customer_email else None
    resolved_phone = resolve_pii(customer_phone) if customer_phone else None

    with db_session() as db:
        try:
            query = db.query(Policy)

            if resolved_policy_num:
                query = query.filter(
                    (Policy.policy_number == resolved_policy_num) | (Policy.policy_number == policy_number)
                )
            elif resolved_email:
                query = (
                    query.join(Customer, Policy.customer_id == Customer.id)
                    .filter((Customer.email == resolved_email) | (Customer.email == customer_email))
                )
            elif resolved_phone:
                query = (
                    query.join(Customer, Policy.customer_id == Customer.id)
                    .filter((Customer.phone == resolved_phone) | (Customer.phone == customer_phone))
                )
            elif auth_customer_id:
                query = query.filter(Policy.customer_id == auth_customer_id)
            else:
                output.message = (
                    "Please provide a policy number, customer email, or phone number to look up."
                )
                return mask_text(output.model_dump_json())

            if status_filter:
                query = query.filter(Policy.status == status_filter.lower())

            # Scope to authenticated user if provided
            if auth_customer_id:
                query = query.filter(Policy.customer_id == auth_customer_id)

            policies = query.order_by(Policy.start_date.desc()).all()

            if not policies:
                output.message = (
                    "No policies found matching the provided criteria. "
                    "Please verify the information and try again."
                )
                return mask_text(output.model_dump_json())

            # Get the customer name from the first policy's customer
            first_policy = policies[0]
            customer = db.query(Customer).filter(Customer.id == first_policy.customer_id).first()
            customer_name = customer.full_name if customer else "Unknown"

            if customer:
                register_pii(customer.full_name, "NAME")
                register_pii(customer.first_name, "NAME")
                register_pii(customer.last_name, "NAME")
                register_pii(customer.email, "EMAIL")
                if customer.phone:
                    register_pii(customer.phone, "PHONE")

            output.customer_name = customer_name
            output.success = True

            # Batch active claim counts for all policies in a single query (avoid N+1)
            policy_ids = [p.id for p in policies]
            claim_count_rows = (
                db.query(Claim.policy_id, func.count(Claim.id))
                .filter(
                    Claim.policy_id.in_(policy_ids),
                    Claim.status.in_(["submitted", "under_review", "approved"]),
                )
                .group_by(Claim.policy_id)
                .all()
            )
            active_claims_map = {pid: count for pid, count in claim_count_rows}

            for policy in policies:
                register_pii(policy.policy_number, "POLICY_NO")
                active_claims = active_claims_map.get(policy.id, 0)

                detail = PolicyDetail(
                    policy_number=policy.policy_number,
                    policy_type=str(policy.policy_type),
                    status=str(policy.status),
                    premium_amount=safe(policy.premium_amount),
                    coverage_amount=safe(policy.coverage_amount),
                    deductible=safe(policy.deductible),
                    start_date=safe(policy.start_date),
                    end_date=safe(policy.end_date),
                    description=policy.description,
                    customer_name=customer_name,
                    active_claims_count=active_claims or 0,
                )
                output.policies.append(detail)

            # Human-readable summary
            parts = []
            for p in output.policies:
                parts.append(
                    f"{p.policy_number}: {p.policy_type} — "
                    f"Coverage ₹{p.coverage_amount:,.0f}, "
                    f"Premium ₹{p.premium_amount:,.0f}, "
                    f"Status: {p.status}"
                )
            output.message = (
                f"Found {len(output.policies)} policy(ies) for {customer_name}. | "
                + " | ".join(parts)
            )

        except Exception as e:
            if isinstance(e, RETRYABLE_EXCEPTIONS):
                raise
            logger.exception("Error querying policies")
            output.message = "Error while looking up policies."
            output.success = False

    return mask_text(output.model_dump_json())


@tool
@retry_on_db_error()
async def get_policy_info(
    policy_number: str | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    status_filter: str | None = None,
    auth_customer_id: Annotated[str | None, InjectedToolArg] = None,
    customer_id: Annotated[str | None, InjectedToolArg] = None,
) -> str:
    """Look up insurance policy details for a customer.

    Retrieves policy information including coverage amounts, premiums,
    deductibles, validity dates, and active claims count. Use this when
    a customer asks about their policy coverage, premium, expiry date,
    or wants to see what policies they have.

    Args:
        policy_number: A specific policy number (e.g. 'POL-HLT-2024-001').
        customer_email: The customer's registered email address.
        customer_phone: The customer's registered phone number.
        status_filter: Optional filter by status ('active', 'expired', 'cancelled', 'pending').

    At least one of policy_number, customer_email, or customer_phone must be provided.
    """
    effective_id = auth_customer_id or customer_id
    async with DB_SEMAPHORE:
        return await asyncio.to_thread(
            _get_policy_info_sync,
            policy_number, customer_email, customer_phone, status_filter,
            effective_id,
        )
