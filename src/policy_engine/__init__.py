"""policy-engine: a small, embeddable three-state policy engine for AI agent actions."""

from .engine import (
    ALLOW,
    CONFLICT_RESOLUTION,
    DECISIONS,
    DENY,
    ESCALATE,
    Decision,
    Evidence,
    Policy,
    PolicyEngine,
    PolicyEngineError,
    PolicyValidationError,
    RequestValidationError,
    Rule,
    TraceEntry,
)
from .review_queue import (
    InvalidStateError,
    NotEscalatedError,
    ProposalNotFoundError,
    ReviewItem,
    ReviewNotFoundError,
    ReviewQueue,
    ReviewQueueError,
    RuleProposal,
)
from .task_contract import (
    AUTHORIZED,
    BLOCKED,
    REVIEW_REQUIRED,
    TaskContract,
    TaskResult,
    evaluate_contract,
)

__version__ = "0.1.0"

__all__ = [
    "ALLOW", "DENY", "ESCALATE", "DECISIONS", "CONFLICT_RESOLUTION",
    "AUTHORIZED", "BLOCKED", "REVIEW_REQUIRED",
    "Decision", "Evidence", "TraceEntry", "Policy", "PolicyEngine", "Rule",
    "TaskContract", "TaskResult", "evaluate_contract",
    "ReviewQueue", "ReviewItem", "RuleProposal",
    "PolicyEngineError", "PolicyValidationError", "RequestValidationError",
    "ReviewQueueError", "NotEscalatedError", "ReviewNotFoundError",
    "ProposalNotFoundError", "InvalidStateError",
    "__version__",
]
