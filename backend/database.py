import os
import logging
from dotenv import load_dotenv
from supabase import create_client, Client

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("brahmo_database")

# Load environment variables from .env file
load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

# Check configuration status
if not SUPABASE_URL:
    logger.warning("SUPABASE_URL is not configured or is a placeholder.")
if not SUPABASE_KEY:
    logger.warning("SUPABASE_KEY is not configured or is a placeholder.")
if not SUPABASE_SERVICE_ROLE_KEY:
    logger.warning("SUPABASE_SERVICE_ROLE_KEY is not configured or is a placeholder.")

# Initialize the Standard Client (restricted by REVOKE / standard role)
supabase_client: Client = None
if SUPABASE_URL and SUPABASE_KEY:
    try:
        supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
        logger.info("Successfully initialized standard 'supabase_client'.")
    except Exception as e:
        logger.error(f"Error creating standard supabase_client: {e}")

# Initialize the Admin Client (service_role key, bypasses restrictions)
supabase_admin_client: Client = None
if SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY:
    try:
        supabase_admin_client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
        logger.info("Successfully initialized 'supabase_admin_client' (admin/service_role bypass context).")
    except Exception as e:
        logger.error(f"Error creating supabase_admin_client: {e}")
