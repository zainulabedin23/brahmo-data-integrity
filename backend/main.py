import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from database import supabase_client, supabase_admin_client
from integrity.supersede_handler import router as supersede_router
from integrity.legal_hold import router as legal_hold_router
from integrity.node_reader import router as reader_router
from integrity.audit_trail import router as audit_router

app = FastAPI(
    title="Brahmo Data Integrity Service",
    description="FastAPI Backend for verifying and managing append-only medical knowledge graph integrity under DB-level constraints.",
    version="1.0.0"
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include all core integrity modules
app.include_router(supersede_router)
app.include_router(legal_hold_router)
app.include_router(reader_router)
app.include_router(audit_router)

@app.get("/")
def health_check():
    """
    Health-check endpoint returning the status of the server and database client initialization.
    """
    return {
        "status": "healthy",
        "service": "brahmo-data-integrity-backend",
        "database": {
            "standard_client_initialized": supabase_client is not None,
            "admin_client_initialized": supabase_admin_client is not None
        }
    }

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)