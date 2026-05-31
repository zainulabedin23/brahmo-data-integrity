import logging
from models.node import NodeStatus

logger = logging.getLogger("brahmo_status_machine")

def validate_state_transition(current_status: str, next_status: str) -> bool:
    """
    Validates state transitions for a knowledge node:
    - Irreversible Terminal Block: A node in 'SUPERSEDED' status cannot be transitioned.
    - Valid ACTIVE paths: SUPERSEDED, REVIEW_REQUIRED, EXPIRED, LEGAL_HOLD.
    - Valid REVIEW_REQUIRED paths: ACTIVE.
    - Valid LEGAL_HOLD paths: any target status (representing a release of administrative hold).
    """
    logger.info(f"Checking state transition: '{current_status}' -> '{next_status}'")
    
    # 1. Irreversible Terminal Block
    if current_status == NodeStatus.SUPERSEDED.value:
        logger.warning(f"Terminal state violation: Attempted to transition from '{current_status}' to '{next_status}'.")
        return False
        
    # 2. Define valid pathways
    # Note: previous target status from LEGAL_HOLD implies it can release back to ACTIVE, REVIEW_REQUIRED, EXPIRED, etc.
    valid_pathways = {
        NodeStatus.ACTIVE.value: {
            NodeStatus.SUPERSEDED.value,
            NodeStatus.REVIEW_REQUIRED.value,
            NodeStatus.EXPIRED.value,
            NodeStatus.LEGAL_HOLD.value
        },
        NodeStatus.REVIEW_REQUIRED.value: {
            NodeStatus.ACTIVE.value
        },
        NodeStatus.LEGAL_HOLD.value: {
            NodeStatus.ACTIVE.value,
            NodeStatus.REVIEW_REQUIRED.value,
            NodeStatus.EXPIRED.value,
            NodeStatus.SUPERSEDED.value
        }
    }
    
    allowed_next_states = valid_pathways.get(current_status, set())
    is_valid = next_status in allowed_next_states
    
    if not is_valid:
        logger.warning(f"Invalid state transition attempted: '{current_status}' -> '{next_status}'")
        
    return is_valid
