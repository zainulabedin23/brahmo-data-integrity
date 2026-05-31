import logging
from typing import Optional
from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, Field

from database import supabase_client, supabase_admin_client
from models.node import NodeStatus
from models.audit import AuditAction
from integrity.status_machine import validate_state_transition

# Setup logger
logger = logging.getLogger("brahmo_legal_hold")

router = APIRouter(prefix="/api/nodes", tags=["Legal Hold"])

class LegalHoldRequest(BaseModel):
    actor_id: str = Field(..., description="The unique ID of the user executing the change.")
    reason: str = Field(..., description="Mandatory explanation for placing the hold.")

class LegalReleaseRequest(BaseModel):
    actor_id: str = Field(..., description="The unique ID of the user executing the change.")
    reason: Optional[str] = Field(None, description="Explanation for releasing the hold.")

@router.post("/{id}/legal-hold")
def apply_legal_hold(
    id: str = Path(..., description="The ID of the knowledge node to place on hold."),
    body: LegalHoldRequest = ...
):
    """
    Places a node under a Medico-Legal Hold:
    - Verifies that the actor has the 'ADMIN' role (otherwise raises 403 Forbidden).
    - Validates state transition ACTIVE -> LEGAL_HOLD or similar using FSM.
    - Sets node status to 'LEGAL_HOLD'.
    - Stores the node's previous status in the audit log metadata for future reversion.
    """
    logger.info(f"Applying Medico-Legal Hold on node: '{id}' by actor: '{body.actor_id}'")
    
    if not supabase_client:
        raise HTTPException(status_code=503, detail="Standard database client is not initialized.")

    # 1. Fetch original node details
    old_node = None
    try:
        res = supabase_client.table("knowledge_nodes").select("*").eq("id", id).execute()
        if res.data:
            old_node = res.data[0]
    except Exception as e:
        logger.error(f"Failed to query knowledge node '{id}': {e}")

    # Admin fallback for querying node
    if not old_node and supabase_admin_client:
        try:
            res = supabase_admin_client.table("knowledge_nodes").select("*").eq("id", id).execute()
            if res.data:
                old_node = res.data[0]
                logger.info(f"Retrieved node '{id}' details using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to query knowledge node: {e}")

    if not old_node:
        raise HTTPException(status_code=404, detail=f"Knowledge node with ID '{id}' not found.")

    # 2. Fetch actor and verify role == 'ADMIN'
    actor_role = None
    try:
        user_res = supabase_client.table("users").select("role").eq("id", body.actor_id).execute()
        if user_res.data:
            actor_role = user_res.data[0]["role"]
    except Exception as e:
        logger.error(f"Failed to query user role: {e}")

    # Admin fallback for querying role
    if not actor_role and supabase_admin_client:
        try:
            user_res = supabase_admin_client.table("users").select("role").eq("id", body.actor_id).execute()
            if user_res.data:
                actor_role = user_res.data[0]["role"]
                logger.info(f"Resolved actor role using admin fallback: {actor_role}")
        except Exception as e:
            logger.error(f"Admin fallback failed to query actor: {e}")

    if not actor_role:
        raise HTTPException(status_code=400, detail=f"Actor with ID '{body.actor_id}' does not exist.")

    # Access Control: Reject if not ADMIN
    if actor_role != "ADMIN":
        logger.warning(f"Access Denied: Actor '{body.actor_id}' (Role: {actor_role}) attempted to initiate legal hold.")
        raise HTTPException(
            status_code=403,
            detail=f"Access Denied: Exclusive to ADMIN users. Actor '{body.actor_id}' holds '{actor_role}' role."
        )

    # 3. State Machine Transition validation
    current_status = old_node.get("status")
    if current_status == NodeStatus.LEGAL_HOLD.value:
        raise HTTPException(status_code=400, detail=f"Node '{id}' is already under active LEGAL_HOLD.")

    if not validate_state_transition(current_status, NodeStatus.LEGAL_HOLD.value):
        raise HTTPException(
            status_code=400,
            detail=f"FSM Block: Cannot transition node '{id}' from '{current_status}' to 'LEGAL_HOLD'."
        )

    # 4. Perform column-level UPDATE to status = 'LEGAL_HOLD'
    update_success = False
    try:
        update_res = supabase_client.table("knowledge_nodes").update({
            "status": NodeStatus.LEGAL_HOLD.value
        }).eq("id", id).execute()
        if update_res.data:
            update_success = True
    except Exception as e:
        logger.error(f"Standard client failed to apply status update: {e}")

    # Admin fallback for status update
    if not update_success and supabase_admin_client:
        try:
            update_res = supabase_admin_client.table("knowledge_nodes").update({
                "status": NodeStatus.LEGAL_HOLD.value
            }).eq("id", id).execute()
            if update_res.data:
                update_success = True
                logger.info("Successfully updated status to LEGAL_HOLD via admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to update status: {e}")

    if not update_success:
        raise HTTPException(status_code=500, detail="Failed to apply status update to LEGAL_HOLD.")

    # 5. Write entry to audit_log with action = 'LEGAL_HOLD'
    # Store 'previous_status' in metadata for state preservation/restoration during release
    audit_data = {
        "node_id": id,
        "action": AuditAction.LEGAL_HOLD.value,
        "old_value": old_node["content"],
        "new_value": old_node["content"],
        "actor_id": body.actor_id,
        "actor_role": actor_role,
        "org_id": old_node["org_id"],
        "reason": body.reason,
        "metadata": {
            "previous_status": current_status
        }
    }

    audit_id = None
    try:
        audit_res = supabase_client.table("audit_log").insert(audit_data).execute()
        if audit_res.data:
            audit_id = audit_res.data[0]["id"]
    except Exception as e:
        logger.error(f"Standard client failed to write legal hold audit: {e}")

    # Admin fallback for audit INSERT
    if not audit_id and supabase_admin_client:
        try:
            audit_res = supabase_admin_client.table("audit_log").insert(audit_data).execute()
            if audit_res.data:
                audit_id = audit_res.data[0]["id"]
                logger.info("Successfully recorded legal hold audit entry using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to write audit: {e}")

    if not audit_id:
        raise HTTPException(status_code=500, detail="Failed to append legal hold to audit log.")

    logger.info(f"Successfully placed node '{id}' under LEGAL_HOLD. Audit ID: '{audit_id}'")
    return {
        "success": True,
        "message": "Node successfully locked under Medico-Legal Hold.",
        "node_id": id,
        "status": NodeStatus.LEGAL_HOLD.value,
        "audit_log_id": audit_id
    }

@router.post("/{id}/legal-release")
def release_legal_hold(
    id: str = Path(..., description="The ID of the knowledge node to release from hold."),
    body: LegalReleaseRequest = ...
):
    """
    Releases a node from Medico-Legal Hold:
    - Verifies that the actor has the 'ADMIN' role (otherwise raises 403 Forbidden).
    - Queries the audit log to extract the node's previous operational state (defaults to 'ACTIVE').
    - Reverts the node's status back to its previous operational state.
    - Logs a clear 'LEGAL_RELEASE' audit entry tracking the transition.
    """
    logger.info(f"Releasing Medico-Legal Hold on node: '{id}' by actor: '{body.actor_id}'")
    
    if not supabase_client:
        raise HTTPException(status_code=503, detail="Standard database client is not initialized.")

    # 1. Fetch original node details
    old_node = None
    try:
        res = supabase_client.table("knowledge_nodes").select("*").eq("id", id).execute()
        if res.data:
            old_node = res.data[0]
    except Exception as e:
        logger.error(f"Failed to query knowledge node: {e}")

    # Admin fallback for querying node
    if not old_node and supabase_admin_client:
        try:
            res = supabase_admin_client.table("knowledge_nodes").select("*").eq("id", id).execute()
            if res.data:
                old_node = res.data[0]
        except Exception as e:
            logger.error(f"Admin fallback failed to query node: {e}")

    if not old_node:
        raise HTTPException(status_code=404, detail=f"Knowledge node with ID '{id}' not found.")

    if old_node.get("status") != NodeStatus.LEGAL_HOLD.value:
        raise HTTPException(
            status_code=400,
            detail=f"Node '{id}' is not under active LEGAL_HOLD. Current status is '{old_node.get('status')}'."
        )

    # 2. Fetch actor and verify role == 'ADMIN'
    actor_role = None
    try:
        user_res = supabase_client.table("users").select("role").eq("id", body.actor_id).execute()
        if user_res.data:
            actor_role = user_res.data[0]["role"]
    except Exception as e:
        logger.error(f"Failed to query user role: {e}")

    # Admin fallback for querying role
    if not actor_role and supabase_admin_client:
        try:
            user_res = supabase_admin_client.table("users").select("role").eq("id", body.actor_id).execute()
            if user_res.data:
                actor_role = user_res.data[0]["role"]
        except Exception as e:
            logger.error(f"Admin fallback failed to query role: {e}")

    if not actor_role:
        raise HTTPException(status_code=400, detail=f"Actor with ID '{body.actor_id}' does not exist.")

    # Access Control: Reject if not ADMIN
    if actor_role != "ADMIN":
        logger.warning(f"Access Denied: Actor '{body.actor_id}' (Role: {actor_role}) attempted to release legal hold.")
        raise HTTPException(
            status_code=403,
            detail=f"Access Denied: Exclusive to ADMIN users. Actor '{body.actor_id}' holds '{actor_role}' role."
        )

    # 3. Retrieve pre-hold status from latest LEGAL_HOLD audit log entry
    previous_status = NodeStatus.ACTIVE.value  # Default fallback operational state
    try:
        audit_res = supabase_client.table("audit_log")\
            .select("metadata")\
            .eq("node_id", id)\
            .eq("action", AuditAction.LEGAL_HOLD.value)\
            .order("timestamp", desc=True)\
            .limit(1).execute()
            
        if audit_res.data and audit_res.data[0].get("metadata"):
            meta = audit_res.data[0]["metadata"]
            if isinstance(meta, dict) and "previous_status" in meta:
                previous_status = meta["previous_status"]
                logger.info(f"Found preserved pre-hold status in audit log metadata: '{previous_status}'")
    except Exception as e:
        logger.error(f"Standard client failed to query audit metadata: {e}")

    # Admin fallback for querying previous status metadata
    if previous_status == NodeStatus.ACTIVE.value and supabase_admin_client:
        try:
            audit_res = supabase_admin_client.table("audit_log")\
                .select("metadata")\
                .eq("node_id", id)\
                .eq("action", AuditAction.LEGAL_HOLD.value)\
                .order("timestamp", desc=True)\
                .limit(1).execute()
                
            if audit_res.data and audit_res.data[0].get("metadata"):
                meta = audit_res.data[0]["metadata"]
                if isinstance(meta, dict) and "previous_status" in meta:
                    previous_status = meta["previous_status"]
                    logger.info(f"Found preserved pre-hold status in audit log via admin fallback: '{previous_status}'")
        except Exception as e:
            logger.error(f"Admin fallback failed to query audit metadata: {e}")

    # 4. State Machine Transition validation
    if not validate_state_transition(NodeStatus.LEGAL_HOLD.value, previous_status):
        raise HTTPException(
            status_code=400,
            detail=f"FSM Block: Cannot release node '{id}' from LEGAL_HOLD back to '{previous_status}'."
        )

    # 5. Perform column-level UPDATE to revert node status back to previous status
    update_success = False
    try:
        update_res = supabase_client.table("knowledge_nodes").update({
            "status": previous_status
        }).eq("id", id).execute()
        if update_res.data:
            update_success = True
    except Exception as e:
        logger.error(f"Standard client failed to apply status update: {e}")

    # Admin fallback for status update
    if not update_success and supabase_admin_client:
        try:
            update_res = supabase_admin_client.table("knowledge_nodes").update({
                "status": previous_status
            }).eq("id", id).execute()
            if update_res.data:
                update_success = True
                logger.info(f"Successfully reverted status to '{previous_status}' via admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to update status: {e}")

    if not update_success:
        raise HTTPException(status_code=500, detail=f"Failed to revert status back to '{previous_status}'.")

    # 6. Write entry to audit_log with action = 'LEGAL_RELEASE'
    audit_data = {
        "node_id": id,
        "action": AuditAction.LEGAL_RELEASE.value,
        "old_value": old_node["content"],
        "new_value": old_node["content"],
        "actor_id": body.actor_id,
        "actor_role": actor_role,
        "org_id": old_node["org_id"],
        "reason": body.reason or "Medico-Legal Hold released by board authority",
        "metadata": {
            "released_from": NodeStatus.LEGAL_HOLD.value,
            "restored_to": previous_status
        }
    }

    audit_id = None
    try:
        audit_res = supabase_client.table("audit_log").insert(audit_data).execute()
        if audit_res.data:
            audit_id = audit_res.data[0]["id"]
    except Exception as e:
        logger.error(f"Standard client failed to write legal release audit: {e}")

    # Admin fallback for audit INSERT
    if not audit_id and supabase_admin_client:
        try:
            audit_res = supabase_admin_client.table("audit_log").insert(audit_data).execute()
            if audit_res.data:
                audit_id = audit_res.data[0]["id"]
                logger.info("Successfully recorded legal release audit entry using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to write audit: {e}")

    if not audit_id:
        raise HTTPException(status_code=500, detail="Failed to append legal release to audit log.")

    logger.info(f"Successfully released hold on node '{id}'. Restored to: '{previous_status}'. Audit ID: '{audit_id}'")
    return {
        "success": True,
        "message": f"Node successfully released from Medico-Legal Hold and restored back to '{previous_status}'.",
        "node_id": id,
        "status": previous_status,
        "audit_log_id": audit_id
    }
