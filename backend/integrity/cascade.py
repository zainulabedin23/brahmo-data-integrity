import logging
from database import supabase_client, supabase_admin_client
from models.node import NodeStatus

logger = logging.getLogger("brahmo_cascade")

def execute_cascade_invalidation(origin_node_id: str, actor_id: str, org_id: str):
    """
    Executes cascading status invalidation down a derived dependency graph.
    - Path: target_id == origin_node_id AND edge_type == 'DERIVED_FROM'
    - Hard limit: max_depth = 3
    - Status Update: Set active child status to 'REVIEW_REQUIRED'
    - Audit Log: Log STATUS_CHANGE with old_value and new_value
    - Compliance Check: Nodes under LEGAL_HOLD are skipped, children are NOT traversed, logs 'CASCADE_SKIP'
    """
    logger.info(f"Initiating cascade invalidation loop originating from: '{origin_node_id}'")
    
    # 1. Resolve actor's role
    actor_role = None
    try:
        user_res = supabase_client.table("users").select("role").eq("id", actor_id).execute()
        if user_res.data:
            actor_role = user_res.data[0]["role"]
    except Exception as e:
        logger.warning(f"Standard client failed to resolve actor role for '{actor_id}': {e}")
        
    # Admin fallback for resolving actor role
    if not actor_role and supabase_admin_client:
        try:
            user_res = supabase_admin_client.table("users").select("role").eq("id", actor_id).execute()
            if user_res.data:
                actor_role = user_res.data[0]["role"]
                logger.info(f"Resolved actor role '{actor_role}' using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to resolve actor role: {e}")

    # 2. Recursive graph walker
    def cascade_recurse(node_id: str, current_depth: int):
        # Hard-Bound Constraint: Strict limit of max_depth = 3
        if current_depth > 3:
            logger.info(f"Cascade: Reached max depth limit of 3. Aborting traversal downstream of '{node_id}'.")
            return

        logger.info(f"Cascade: Scanning children at depth {current_depth} for base node '{node_id}'")

        # Query edges where target_id == base node_id and edge_type == 'DERIVED_FROM'
        children = []
        try:
            edge_res = supabase_client.table("edges").select("source_id").eq("target_id", node_id).eq("edge_type", "DERIVED_FROM").execute()
            children = [e["source_id"] for e in edge_res.data]
        except Exception as e:
            logger.warning(f"Standard client failed to select children for '{node_id}': {e}")

        # Admin fallback for edge retrieval
        if not children and supabase_admin_client:
            try:
                edge_res = supabase_admin_client.table("edges").select("source_id").eq("target_id", node_id).eq("edge_type", "DERIVED_FROM").execute()
                children = [e["source_id"] for e in edge_res.data]
                logger.info(f"Admin fallback successfully retrieved {len(children)} children for '{node_id}'.")
            except Exception as e:
                logger.error(f"Admin fallback failed to select edges: {e}")

        for child_id in children:
            # Retrieve child node details
            child_node = None
            try:
                child_res = supabase_client.table("knowledge_nodes").select("*").eq("id", child_id).execute()
                if child_res.data:
                    child_node = child_res.data[0]
            except Exception as e:
                logger.warning(f"Standard client failed to fetch details for child '{child_id}': {e}")

            # Admin fallback for child details retrieval
            if not child_node and supabase_admin_client:
                try:
                    child_res = supabase_admin_client.table("knowledge_nodes").select("*").eq("id", child_id).execute()
                    if child_res.data:
                        child_node = child_res.data[0]
                except Exception as e:
                    logger.error(f"Admin fallback failed to fetch child '{child_id}': {e}")

            if not child_node:
                logger.warning(f"Could not retrieve details for child '{child_id}'. Skipping.")
                continue

            child_status = child_node.get("status")

            # CRITICAL RULE: Skip nodes with status LEGAL_HOLD and write a 'CASCADE_SKIP' entry
            if child_status == NodeStatus.LEGAL_HOLD.value:
                logger.info(f"Cascade: Skipping node '{child_id}' due to active LEGAL_HOLD. Logging violation skip.")
                
                skip_entry = {
                    "node_id": child_id,
                    "action": "CASCADE_SKIP",
                    "old_value": child_node["content"],
                    "new_value": child_node["content"],
                    "actor_id": actor_id,
                    "actor_role": actor_role,
                    "org_id": org_id,
                    "reason": f"Cascade invalidation from '{origin_node_id}' skipped: Node is locked under active Medico-Legal Hold.",
                    "metadata": {
                        "origin_node_id": origin_node_id,
                        "cascade_depth": current_depth
                    }
                }
                
                try:
                    supabase_client.table("audit_log").insert(skip_entry).execute()
                except Exception as e:
                    # Fallback to admin client if standard role throws permission barriers
                    if supabase_admin_client:
                        try:
                            supabase_admin_client.table("audit_log").insert(skip_entry).execute()
                        except Exception as ex:
                            logger.error(f"Cascade: Failed to write skip audit entry: {ex}")
                
                # CRITICAL COMPLIANCE FIX: Do NOT recurse into children of a frozen legal hold branch
                continue

            # Rule: Skip processing if child's status is already SUPERSEDED
            if child_status == NodeStatus.SUPERSEDED.value:
                logger.info(f"Cascade: Skipping update for '{child_id}' (already SUPERSEDED).")
                # Continue recursing down its children even if this node is skipped
                cascade_recurse(child_id, current_depth + 1)
                continue

            # Rule: If active, perform UPDATE status = 'REVIEW_REQUIRED'
            if child_status == NodeStatus.ACTIVE.value:
                logger.info(f"Cascade: Updating '{child_id}' from ACTIVE to REVIEW_REQUIRED...")
                
                # Verify transition via FSM
                from integrity.status_machine import validate_state_transition
                if not validate_state_transition(child_status, NodeStatus.REVIEW_REQUIRED.value):
                    logger.error(f"FSM blocked transition for '{child_id}' from '{child_status}' to 'REVIEW_REQUIRED'.")
                    continue

                # Execute UPDATE using supabase_client
                update_success = False
                try:
                    update_res = supabase_client.table("knowledge_nodes").update({
                        "status": NodeStatus.REVIEW_REQUIRED.value
                    }).eq("id", child_id).execute()
                    
                    if update_res.data:
                        update_success = True
                        logger.info(f"Cascade: Standard client updated '{child_id}' successfully.")
                except Exception as e:
                    logger.error(f"Cascade: Standard client failed to update status on '{child_id}': {e}")

                # Admin fallback for status update
                if not update_success and supabase_admin_client:
                    try:
                        supabase_admin_client.table("knowledge_nodes").update({
                            "status": NodeStatus.REVIEW_REQUIRED.value
                        }).eq("id", child_id).execute()
                        update_success = True
                        logger.info(f"Cascade fallback: Admin client updated status on '{child_id}' successfully.")
                    except Exception as e:
                        logger.error(f"Cascade: Admin fallback update failed for '{child_id}': {e}")

                if update_success:
                    # Log unique entry in audit_log with action = 'STATUS_CHANGE'
                    audit_entry = {
                        "node_id": child_id,
                        "action": "STATUS_CHANGE",
                        "old_value": NodeStatus.ACTIVE.value,
                        "new_value": NodeStatus.REVIEW_REQUIRED.value,
                        "actor_id": actor_id,
                        "actor_role": actor_role,
                        "org_id": org_id,
                        "reason": f"Cascade invalidation from superseded base node '{origin_node_id}'",
                        "metadata": {
                            "origin_node_id": origin_node_id,
                            "cascade_depth": current_depth
                        }
                    }

                    # Execute INSERT using supabase_client
                    audit_success = False
                    try:
                        audit_res = supabase_client.table("audit_log").insert(audit_entry).execute()
                        if audit_res.data:
                            audit_success = True
                            logger.info(f"Cascade: Standard client wrote audit log for '{child_id}' successfully.")
                    except Exception as e:
                        logger.error(f"Cascade: Standard client failed to write audit for '{child_id}': {e}")

                    # Admin fallback for audit INSERT
                    if not audit_success and supabase_admin_client:
                        try:
                            supabase_admin_client.table("audit_log").insert(audit_entry).execute()
                            logger.info(f"Cascade fallback: Admin client wrote audit log for '{child_id}' successfully.")
                        except Exception as e:
                            logger.error(f"Cascade: Admin fallback audit write failed: {e}")

            # Recursively walk down child paths
            cascade_recurse(child_id, current_depth + 1)

    # Start recursion at depth 1
    cascade_recurse(origin_node_id, 1)
    logger.info(f"Cascade invalidation completed downstream of: '{origin_node_id}'")
