from datetime import datetime
from enum import Enum
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field

class AuditAction(str, Enum):
    CREATE = "CREATE"
    SUPERSEDE = "SUPERSEDE"
    STATUS_CHANGE = "STATUS_CHANGE"
    LEGAL_HOLD = "LEGAL_HOLD"
    LEGAL_RELEASE = "LEGAL_RELEASE"
    ACCESS_LOGGED = "ACCESS_LOGGED"
    CASCADE_SKIP = "CASCADE_SKIP"

class AuditLog(BaseModel):
    id: Optional[str] = None
    node_id: Optional[str] = None
    action: AuditAction
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    actor_id: str
    actor_role: Optional[str] = None
    org_id: str
    reason: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    timestamp: Optional[datetime] = None

    class Config:
        from_attributes = True
