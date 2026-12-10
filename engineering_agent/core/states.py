"""SECTION 14 of the spec - central state vocabulary.

HOW IT WORKS
    Every module reports progress with the string constants defined here instead of ad-hoc
    text, so the state manager, the database (System_States table) and the report all speak
    the same language. `StateManager` records each transition with a timestamp so a run is
    fully traceable (spec section 20).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

# --- main pipeline states (spec 14.1) ---------------------------------------------------
IDLE, IMPORTING, VALIDATING, SEGMENTING, SCANNING = "IDLE", "IMPORTING", "VALIDATING", "SEGMENTING", "SCANNING"
DETECTING, MERGING, RECONSTRUCTING = "DETECTING", "MERGING", "RECONSTRUCTING"
ANALYSING, CLASSIFYING, VERIFYING = "ANALYSING", "CLASSIFYING", "VERIFYING"
CLASH_CHECKING, GENERATING_ERRORS = "CLASH_CHECKING", "GENERATING_ERRORS"
CORRECTING, REVALIDATING = "CORRECTING", "REVALIDATING"
COMPLETED, COMPLETED_WITH_ERRORS, FAILED, CANCELLED = "COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED", "CANCELLED"
WAITING_FOR_INPUT, MANUAL_REVIEW = "WAITING_FOR_INPUT", "MANUAL_REVIEW"

# --- import states (spec 3.3) -----------------------------------------------------------
IMPORT_FAILED, UNSUPPORTED_FORMAT = "IMPORT_FAILED", "UNSUPPORTED_FORMAT"
UNIT_CONFIRMATION_REQUIRED, READY_FOR_ANALYSIS = "UNIT_CONFIRMATION_REQUIRED", "READY_FOR_ANALYSIS"

# --- per-check verdicts used by every discipline module ---------------------------------
# AEC-Verify AI plan section 11.2 - the ONLY seven result states a check may return.
# INCOMPLETE / REVIEW_REQUIRED / ERROR must never be converted into PASS.
PASS, FAIL, WARNING = "PASS", "FAIL", "WARNING"
NOT_APPLICABLE, INCOMPLETE, REVIEW_REQUIRED, ERROR = "NOT_APPLICABLE", "INCOMPLETE", "REVIEW_REQUIRED", "ERROR"
RESULT_STATES = (PASS, FAIL, WARNING, NOT_APPLICABLE, INCOMPLETE, REVIEW_REQUIRED, ERROR)
# Legacy names kept as aliases so earlier modules keep working:
DATA_MISSING = INCOMPLETE          # an input needed for the check was not supplied
PROVISIONAL = REVIEW_REQUIRED      # passed only with illustrative/assumed data -> a human must confirm
NOT_VERIFIED = INCOMPLETE          # no applicable standard / jurisdiction known

# --- clearance / conflict vocabulary (spec 7 and 11) ------------------------------------
CLEARANCE_VALID, CLEARANCE_VIOLATION, GEOMETRIC_CLASH = "CLEARANCE_VALID", "CLEARANCE_VIOLATION", "GEOMETRIC_CLASH"
CLEARANCE_STANDARD_MISSING = "CLEARANCE_STANDARD_MISSING"
INTENTIONAL_INTERSECTION = "INTENTIONAL_INTERSECTION"   # plan 10.1: approved opening / designed penetration
HARD_CLASH, CLEARANCE_CONFLICT, ACCESS_CONFLICT, DESIGN_CONFLICT, NO_CONFLICT = (
    "HARD_CLASH", "CLEARANCE_CONFLICT", "ACCESS_CONFLICT", "DESIGN_CONFLICT", "NO_CONFLICT")

# --- final model status (spec 19.3) -----------------------------------------------------
MODEL_VERIFIED, MODEL_FAILED_VERIFICATION = "MODEL_VERIFIED", "MODEL_FAILED_VERIFICATION"
MODEL_INCOMPLETE, MODEL_REQUIRES_REVIEW = "MODEL_INCOMPLETE", "MODEL_REQUIRES_REVIEW"
MODEL_ANALYSIS_FAILED = "MODEL_ANALYSIS_FAILED"

# Allowed transitions (spec 14.2). Anything else is a programming error and is rejected.
TRANSITIONS = {
    IDLE: {IMPORTING}, IMPORTING: {VALIDATING, FAILED},
    VALIDATING: {SEGMENTING, WAITING_FOR_INPUT, FAILED},
    WAITING_FOR_INPUT: {VALIDATING, CANCELLED, FAILED},
    SEGMENTING: {SCANNING, FAILED}, SCANNING: {DETECTING, COMPLETED, FAILED},
    DETECTING: {MERGING, ANALYSING, FAILED}, MERGING: {RECONSTRUCTING, FAILED},
    RECONSTRUCTING: {ANALYSING, FAILED}, ANALYSING: {CLASSIFYING, FAILED},
    CLASSIFYING: {VERIFYING, MANUAL_REVIEW, FAILED}, MANUAL_REVIEW: {VERIFYING, FAILED},
    VERIFYING: {CLASH_CHECKING, GENERATING_ERRORS, WAITING_FOR_INPUT, FAILED},
    CLASH_CHECKING: {COMPLETED, GENERATING_ERRORS, FAILED},
    GENERATING_ERRORS: {REVALIDATING, COMPLETED_WITH_ERRORS, CORRECTING, FAILED},
    CORRECTING: {REVALIDATING, FAILED}, REVALIDATING: {COMPLETED, GENERATING_ERRORS, FAILED},
    COMPLETED: {IDLE, REVALIDATING}, COMPLETED_WITH_ERRORS: {IDLE, REVALIDATING},
    FAILED: {IDLE}, CANCELLED: {IDLE},
}


@dataclass
class StateManager:
    """Central state manager: every module calls `to()` when it starts, ends or fails."""
    state: str = IDLE
    history: list = field(default_factory=list)

    def to(self, new_state: str, module: str = "pipeline", note: str = "") -> None:
        if new_state != self.state and new_state not in TRANSITIONS.get(self.state, set()):
            raise ValueError(f"Illegal state transition {self.state} -> {new_state}")
        self.history.append({"module": module, "previous": self.state, "current": new_state,
                             "timestamp": time.time(), "note": note})
        self.state = new_state
