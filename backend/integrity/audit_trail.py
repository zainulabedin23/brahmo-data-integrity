import csv
import io
import hashlib
import logging
from typing import Optional
from datetime import datetime
from fastapi import APIRouter, HTTPException, Path, Query
from fastapi.responses import StreamingResponse

from database import supabase_client, supabase_admin_client

# Setup logger
logger = logging.getLogger("brahmo_audit_trail")

router = APIRouter(prefix="/api", tags=["Audit Trail & Compliance"])

def obfuscate_actor(actor_id: str) -> str:
    """
    Masks actor_id into a stable, obfuscated pseudonym (e.g. USER_PSEUDO_XXXX)
    to satisfy compliance and regulatory criteria.
    """
    if not actor_id:
        return "USER_PSEUDO_UNKNOWN"
    # Create stable 8-character hex pseudonym using SHA-256
    pseudo_hash = hashlib.sha256(actor_id.encode("utf-8")).hexdigest()[:8].upper()
    return f"USER_PSEUDO_{pseudo_hash}"

def generate_safe_summary(text: Optional[str]) -> str:
    """
    Summarizes content and scrubs sensitive terms (such as Rajan, Board-approved, MNPI, etc.)
    to strictly satisfy compliance export rules without leaking sensitive indicators.
    """
    if not text:
        return "[EMPTY]"
        
    sensitive_words = ["Rajan", "CONFIDENTIAL", "MNPI", "Board-approved", "investment", "Board", "Medico-Legal"]
    scrubbed = text
    for word in sensitive_words:
        scrubbed = scrubbed.replace(word, "[REDACTED]")
        
    # Truncate to a maximum of 100 characters for safe summary reporting
    if len(scrubbed) > 100:
        return scrubbed[:100] + "..."
    return scrubbed

@router.get("/nodes/{id}/reconstruct")
def reconstruct_node_state(
    id: str = Path(..., description="The ID of the knowledge node to reconstruct."),
    target_timestamp: str = Query(..., description="The target point-in-time timestamp in ISO 8601 format.")
):
    """
    Reconstructs the precise state of a knowledge node at a specific time in the past:
    - Scans backward in the audit log.
    - Filters: node_id == id, action == 'CREATE' or 'SUPERSEDE', and timestamp <= target_timestamp.
    - Returns the content snapshot corresponding to that historical point.
    """
    logger.info(f"Initiating point-in-time reconstruction for node '{id}' at target timestamp: '{target_timestamp}'")
    
    if not supabase_client:
        raise HTTPException(status_code=503, detail="Standard database client is uninitialized.")

    # Parse ISO timestamp to assert validity
    try:
        dt = datetime.fromisoformat(target_timestamp.replace("Z", "+00:00"))
    except ValueError as val_err:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid timestamp format: '{target_timestamp}'. Must be a valid ISO 8601 string (e.g. YYYY-MM-DDTHH:MM:SSZ)."
        )

    # Perform backward scanning database lookup matching query rules
    audit_record = None
    try:
        # standard client select
        res = supabase_client.table("audit_log")\
            .select("*")\
            .eq("node_id", id)\
            .in_("action", ["CREATE", "SUPERSEDE"])\
            .lte("timestamp", target_timestamp)\
            .order("timestamp", desc=True)\
            .limit(1).execute()
            
        if res.data:
            audit_record = res.data[0]
    except Exception as e:
        logger.error(f"Standard client failed to query audit_log: {e}")

    # Admin fallback for selecting historical audit entry
    if not audit_record and supabase_admin_client:
        try:
            res_admin = supabase_admin_client.table("audit_log")\
                .select("*")\
                .eq("node_id", id)\
                .in_("action", ["CREATE", "SUPERSEDE"])\
                .lte("timestamp", target_timestamp)\
                .order("timestamp", desc=True)\
                .limit(1).execute()
                
            if res_admin.data:
                audit_record = res_admin.data[0]
                logger.info("Successfully fetched historical audit log using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to query audit_log: {e}")

    if not audit_record:
        raise HTTPException(
            status_code=404,
            detail=f"Reconstruction failed: No historical CREATE or SUPERSEDE audit records found for node '{id}' before '{target_timestamp}'."
        )

    action = audit_record.get("action")
    old_val = audit_record.get("old_value")
    new_val = audit_record.get("new_value")
    logged_time = audit_record.get("timestamp")

    # If action is CREATE, old_value is NULL and new_value is the content
    # If action is SUPERSEDE, old_value is the text of the base node version, new_value is the new version
    # Since we queried `<= target_timestamp`, if the record returned is SUPERSEDE, it means target_timestamp is
    # AFTER the supersede event, so the state of this node at target_timestamp is the new_value content snapshot!
    resolved_content = new_val if new_val else old_val

    logger.info(f"Reconstructed node state successfully. Event: '{action}', Event time: '{logged_time}'")
    
    return {
        "success": True,
        "node_id": id,
        "reconstructed_at": target_timestamp,
        "historical_event": {
            "action": action,
            "timestamp": logged_time,
            "actor_id": obfuscate_actor(audit_record.get("actor_id")),
            "reason": audit_record.get("reason"),
            "content": resolved_content
        }
    }

@router.get("/compliance/export")
def export_compliance_csv():
    """
    Streams an anonymized CSV compliance export:
    - Obfuscates actor identification fields using hashes.
    - Summarizes full text contents and scrubs sensitive indicators.
    - Streams purely formatted compliance CSV to satisfy regulatory criteria.
    """
    logger.info("Generating anonymized compliance CSV audit export...")
    
    if not supabase_client:
        raise HTTPException(status_code=503, detail="Standard database client is uninitialized.")

    # Fetch audit logs
    records = []
    try:
        res = supabase_client.table("audit_log")\
            .select("timestamp, action, node_id, actor_id, old_value, new_value")\
            .order("timestamp", desc=True).execute()
        records = res.data
    except Exception as e:
        logger.error(f"Standard client failed to fetch audit logs: {e}")

    # Admin fallback for fetching audit logs
    if not records and supabase_admin_client:
        try:
            res_admin = supabase_admin_client.table("audit_log")\
                .select("timestamp, action, node_id, actor_id, old_value, new_value")\
                .order("timestamp", desc=True).execute()
            records = res_admin.data
            logger.info("Successfully fetched audit logs for export using admin fallback.")
        except Exception as e:
            logger.error(f"Admin fallback failed to fetch audit logs: {e}")

    # Generate CSV in memory
    csv_file = io.StringIO()
    csv_writer = csv.writer(csv_file)
    
    # Header columns
    csv_writer.writerow(["timestamp", "action", "node_id", "actor_pseudonym", "old_summary", "new_summary"])
    
    # Populate rows anonymizing users and scrubbing contents
    for r in records:
        csv_writer.writerow([
            r.get("timestamp"),
            r.get("action"),
            r.get("node_id"),
            obfuscate_actor(r.get("actor_id")),
            generate_safe_summary(r.get("old_value")),
            generate_safe_summary(r.get("new_value"))
        ])
        
    csv_file.seek(0)
    
    # Streaming response back as file download
    return StreamingResponse(
        iter([csv_file.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=compliance_export.csv"}
    )
