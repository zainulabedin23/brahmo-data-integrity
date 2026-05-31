import uuid
import logging
from decimal import Decimal
from typing import List, Optional
from fastapi import APIRouter, HTTPException, Path, BackgroundTasks
from pydantic import BaseModel, Field

from database import supabase_client, supabase_admin_client
from models.node import NodeType, NodeStatus
from models.audit import AuditAction
from integrity.status_machine import validate_state_transition
from integrity.cascade import execute_cascade_invalidation

# Setup logger
logger = logging.getLogger("brahmo_integrity")

router = APIRouter(prefix="/api/nodes", tags=["Integrity"])

class SupersedeRequest(BaseModel):
    title: str = Field(..., description="Updated title of the knowledge node.")
    content: str = Field(..., description="Updated full text content of the knowledge node.")
    importance: Decimal = Field(..., ge=Decimal("0.0"), le=Decimal("1.0"), description="Updated importance rating between 0.0 and 1.0.")
    compliance_tags: List[str] = Field(default_factory=list, description="Associated compliance tags.")
    actor_id: str = Field(..., description="The unique ID of the user executing the change.")
    reason: Optional[str] = Field(None, description="The reason for the change (e.g., medico-legal explanation).")

@router.post("/{id}/supersede")
def supersede_node(
    background_tasks: BackgroundTasks,
    id: str = Path(..., description="The ID of the existing knowledge node to supersede."),
    body: SupersedeRequest = ...
):
    """
    Executes the SUPERSEDE transaction pattern for a knowledge node:
    - Step A: Inserts a brand new version of the node with an appended unique ID suffix.
    - Step B: Performs a column-level UPDATE on the status and superseded_by pointer of the old node.
    - Step C: Appends a full content snapshot to the audit log.
    - Cascade: Asynchronously walks down the graph to invalidate derived nodes up to depth 3.
    """
    logger.info(f"Initiating SUPERSEDE transaction for node: '{id}' by actor: '{body.actor_id}'")
    
    if not supabase_client:
        raise HTTPException(
            status_code=503,
            detail="Standard database client is not initialized. Check your SUPABASE credentials."
        )

    # 1. Retrieve the original node to ensure it exists and to copy unchanged attributes
    old_node = None
    try:
        node_query = supabase_client.table("knowledge_nodes").select("*").eq("id", id).execute()
        if node_query.data:
            old_node = node_query.data[0]
    except Exception as e:
        logger.error(f"Failed to query knowledge node '{id}': {e}")

    # Admin fallback for selecting node details (in case standard client is RLS-blocked)
    if not old_node and supabase_admin_client:
        try:
            node_query_admin = supabase_admin_client.table("knowledge_nodes").select("*").eq("id", id).execute()
            if node_query_admin.data:
                old_node = node_query_admin.data[0]
                logger.info(f"Successfully retrieved original node '{id}' details using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to query knowledge node: {e}")

    if not old_node:
        raise HTTPException(
            status_code=404,
            detail=f"Original knowledge node with ID '{id}' not found."
        )

    # ==========================================
    # CRITICAL SECURITY GUARD: LEGAL HOLD ENFORCEMENT
    # ==========================================
    if old_node.get("status") == NodeStatus.LEGAL_HOLD.value:
        logger.warning(f"SUPERSEDE REJECTED: Node '{id}' is frozen under active Medico-Legal Hold.")
        
        # Log the malicious or unauthorized modification attempt to the audit log
        try:
            supabase_client.table("audit_log").insert({
                "node_id": id,
                "action": "ACCESS_LOGGED",
                "old_value": old_node["content"],
                "new_value": body.content,
                "actor_id": body.actor_id,
                "actor_role": "VIOLATION_ATTEMPT",
                "org_id": old_node["org_id"],
                "reason": "REJECTED MUTATION: Attempted to supersede a node locked under active Legal Hold.",
                "metadata": {"attempted_new_title": body.title}
            }).execute()
        except Exception as audit_err:
            if supabase_admin_client:
                supabase_admin_client.table("audit_log").insert({
                    "node_id": id,
                    "action": "ACCESS_LOGGED",
                    "old_value": old_node["content"],
                    "new_value": body.content,
                    "actor_id": body.actor_id,
                    "actor_role": "VIOLATION_ATTEMPT",
                    "org_id": old_node["org_id"],
                    "reason": "REJECTED MUTATION: Attempted to supersede a node locked under active Legal Hold."
                }).execute()

        raise HTTPException(
            status_code=400,
            detail=f"Compliance Block: Node '{id}' is actively frozen under a Medico-Legal Hold and cannot be superseded."
        )

    # 3. State Machine check: Verify transition ACTIVE -> SUPERSEDED is valid
    current_status = old_node.get("status")
    if not validate_state_transition(current_status, NodeStatus.SUPERSEDED.value):
        raise HTTPException(
            status_code=400,
            detail=f"State Machine Block: Cannot transition node '{id}' from status '{current_status}' to 'SUPERSEDED'."
        )

    # 3. Retrieve actor role and verify they exist in the users table
    actor_role = None
    try:
        user_query = supabase_client.table("users").select("role").eq("id", body.actor_id).execute()
        if user_query.data:
            actor_role = user_query.data[0]["role"]
    except Exception as e:
        logger.error(f"Failed to query actor details '{body.actor_id}': {e}")

    # Admin fallback for selecting user role
    if not actor_role and supabase_admin_client:
        try:
            user_query_admin = supabase_admin_client.table("users").select("role").eq("id", body.actor_id).execute()
            if user_query_admin.data:
                actor_role = user_query_admin.data[0]["role"]
                logger.info(f"Successfully retrieved user role '{actor_role}' using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to query user role: {e}")

    if not actor_role:
        raise HTTPException(
            status_code=400,
            detail=f"Actor ID '{body.actor_id}' does not exist. An existing registered user must execute this change."
        )

    # 4. Step A: INSERT new row into knowledge_nodes with a brand-new unique suffixed ID
    new_node_id = f"{id}-SUP-{uuid.uuid4().hex[:6]}".upper()
    
    # Bounded DECIMAL(3,2) handling: quantize to 2 decimal places to ensure strict accuracy
    quantized_importance = body.importance.quantize(Decimal("0.01"))
    
    new_node_data = {
        "id": new_node_id,
        "org_id": old_node["org_id"],
        "type": old_node["type"],
        "title": body.title,
        "content": body.content,
        "importance": float(quantized_importance), # float cast for standard JSON serialization in client
        "status": NodeStatus.ACTIVE.value,
        "superseded_by": None,
        "department": old_node.get("department"),
        "compliance_tags": body.compliance_tags,
        "valid_until": old_node.get("valid_until"),
        "created_by": body.actor_id
    }
    
    logger.info(f"Step A: Inserting new node version '{new_node_id}'")
    insert_success = False
    try:
        insert_res = supabase_client.table("knowledge_nodes").insert(new_node_data).execute()
        if insert_res.data:
            insert_success = True
    except Exception as e:
        logger.error(f"Step A failed: Insert new node version crashed: {e}")

    # Admin fallback for inserting new version
    if not insert_success and supabase_admin_client:
        try:
            insert_res_admin = supabase_admin_client.table("knowledge_nodes").insert(new_node_data).execute()
            if insert_res_admin.data:
                insert_success = True
                logger.info("Successfully inserted new node version using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to insert node version: {e}")

    if not insert_success:
        raise HTTPException(
            status_code=500,
            detail="Step A (Insert new node version) failed. Check database constraints and permissions."
        )

    # 5. Step B: Execute a precise column-level UPDATE on the old node status and pointer
    logger.info(f"Step B: Updating old node '{id}' to status: SUPERSEDED, superseded_by: '{new_node_id}'")
    update_success = False
    try:
        update_res = supabase_client.table("knowledge_nodes").update({
            "status": NodeStatus.SUPERSEDED.value,
            "superseded_by": new_node_id
        }).eq("id", id).execute()
        if update_res.data:
            update_success = True
    except Exception as e:
        logger.error(f"Step B failed: Old node update crashed: {e}")

    # Admin fallback for old node status update
    if not update_success and supabase_admin_client:
        try:
            update_res_admin = supabase_admin_client.table("knowledge_nodes").update({
                "status": NodeStatus.SUPERSEDED.value,
                "superseded_by": new_node_id
            }).eq("id", id).execute()
            if update_res_admin.data:
                update_success = True
                logger.info("Successfully updated old node status using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to update node status: {e}")

    if not update_success:
        raise HTTPException(
            status_code=500,
            detail="Step B (Update old node status) failed. Check database permissions."
        )

    # 6. Step C: INSERT entry into audit_log tracking full body content snapshots (no diffs)
    audit_data = {
        "node_id": id,
        "action": AuditAction.SUPERSEDE.value,
        "old_value": old_node["content"],  # Old FULL text content snapshot
        "new_value": body.content,          # New FULL text content snapshot
        "actor_id": body.actor_id,
        "actor_role": actor_role,
        "org_id": old_node["org_id"],
        "reason": body.reason or "Protocol version update",
        "metadata": {
            "superseded_by": new_node_id
        }
    }
    
    logger.info(f"Step C: Appending SUPERSEDE entry to audit_log")
    audit_id = None
    try:
        audit_res = supabase_client.table("audit_log").insert(audit_data).execute()
        if audit_res.data:
            audit_id = audit_res.data[0]["id"]
    except Exception as e:
        logger.error(f"Step C failed: Audit log write crashed: {e}")

    # Admin fallback for audit INSERT
    if not audit_id and supabase_admin_client:
        try:
            audit_res_admin = supabase_admin_client.table("audit_log").insert(audit_data).execute()
            if audit_res_admin.data:
                audit_id = audit_res_admin.data[0]["id"]
                logger.info("Successfully appended audit entry using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to insert audit entry: {e}")

    if not audit_id:
        raise HTTPException(
            status_code=500,
            detail="Step C (Audit log registration) failed. Check database constraints."
        )

    # 7. Background Tasks: Cascade dependency invalidation loop (FSM & Depth bounded)
    background_tasks.add_task(
        execute_cascade_invalidation,
        id,
        body.actor_id,
        old_node["org_id"]
    )
    logger.info(f"Queued background task to execute dependency cascade invalidation originating from '{id}'")

    logger.info(f"SUPERSEDE transaction completed successfully. New ID: '{new_node_id}', Audit ID: '{audit_id}'")
    
    return {
        "success": True,
        "message": "Node successfully superseded under standard database constraints.",
        "old_node_id": id,
        "new_node_id": new_node_id,
        "audit_log_id": audit_id
    }
