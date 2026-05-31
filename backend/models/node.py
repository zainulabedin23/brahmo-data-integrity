from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Dict, Any, List, Optional
from pydantic import BaseModel, Field, field_validator

class UserRole(str, Enum):
    ADMIN = "ADMIN"
    HOD = "HOD"
    EDITOR = "EDITOR"
    VIEWER = "VIEWER"

class NodeType(str, Enum):
    CONSTRAINT = "CONSTRAINT"
    DECISION = "DECISION"
    ANTI_PATTERN = "ANTI_PATTERN"
    FACT = "FACT"

class NodeStatus(str, Enum):
    ACTIVE = "ACTIVE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    SUPERSEDED = "SUPERSEDED"
    EXPIRED = "EXPIRED"
    LEGAL_HOLD = "LEGAL_HOLD"

class EdgeType(str, Enum):
    SUPPORTS = "SUPPORTS"
    CONTRADICTS = "CONTRADICTS"
    SUPERSEDES = "SUPERSEDES"
    DERIVED_FROM = "DERIVED_FROM"
    REQUIRES = "REQUIRES"

class Organization(BaseModel):
    id: str
    name: str
    config: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class User(BaseModel):
    id: str
    org_id: str
    name: str
    role: UserRole
    department: str
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class KnowledgeNode(BaseModel):
    id: str
    org_id: str
    type: NodeType
    title: str
    content: str
    importance: Decimal = Field(..., ge=Decimal("0.0"), le=Decimal("1.0"))
    status: NodeStatus = Field(default=NodeStatus.ACTIVE)
    superseded_by: Optional[str] = None
    department: Optional[str] = None
    compliance_tags: List[str] = Field(default_factory=list)
    valid_until: Optional[datetime] = None
    created_by: str
    created_at: Optional[datetime] = None

    @field_validator("importance")
    @classmethod
    def validate_importance_precision(cls, v: Decimal) -> Decimal:
        # PostgreSQL DECIMAL(3,2) accepts up to 3 digits total, with 2 decimal places.
        # This implies it should be between 0.00 and 1.00 inclusive.
        # Quantizing or rounding to 2 decimal places to ensure strict compliance.
        return v.quantize(Decimal("0.01"))

    class Config:
        from_attributes = True

class Edge(BaseModel):
    id: Optional[str] = None
    source_id: str
    target_id: str
    edge_type: EdgeType
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True
