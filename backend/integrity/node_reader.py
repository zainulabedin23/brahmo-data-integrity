import logging
from fastapi import APIRouter, HTTPException, Path, Query
from database import supabase_client, supabase_admin_client
from models.node import NodeStatus

logger = logging.getLogger("brahmo_reader")
router = APIRouter(prefix="/api/nodes", tags=["Node Reader"])

@router.get("/{id}")
def get_node(
    id: str = Path(..., description="The ID of the node to fetch."),
    actor_id: str = Query(..., description="The ID of the user reading the node.")
):
    """
    Fetches a knowledge node's details.
    If the node is under a LEGAL_HOLD, an audit entry with action='ACCESS_LOGGED'
    is automatically written with a full content snapshot.
    """
    if not supabase_client:
        raise HTTPException(status_code=503, detail="Database client uninitialized.")

    # Fetch node
    res = supabase_client.table("knowledge_nodes").select("*").eq("id", id).execute()
    if not res.data and supabase_admin_client:
        res = supabase_admin_client.table("knowledge_nodes").select("*").eq("id", id).execute()

    if not res.data:
        raise HTTPException(status_code=404, detail="Node not found.")

    node = res.data[0]

    # If the node is frozen on legal hold, explicitly log this read interaction
    if node.get("status") == NodeStatus.LEGAL_HOLD.value:
        logger.info(f"Compliance: Node '{id}' is under LEGAL_HOLD. Logging read access by user '{actor_id}'.")
        
        access_log = {
            "node_id": id,
            "action": "ACCESS_LOGGED",
            "old_value": node["content"],
            "new_value": node["content"],
            "actor_id": actor_id,
            "org_id": node["org_id"],
            "reason": "Authorized compliance review of locked legal data."
        }
        try:
            supabase_client.table("audit_log").insert(access_log).execute()
        except Exception:
            if supabase_admin_client:
                supabase_admin_client.table("audit_log").insert(access_log).execute()

    return node