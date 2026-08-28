import os
import json
from utils import get_data, get_custom_field_ids

ROOT_DIR = os.environ.get("ROOT_DIR", ".")
INPUT_DIR = f"{ROOT_DIR}/sync-output"
OUTPUT_DIR = f"{ROOT_DIR}/etl-output"
SNAPSHOT_DIR = f"{ROOT_DIR}/snapshots"


EXPORT_FLOW_ID = "inwtHEvWU"
IMPORT_FLOW_ID = os.environ.get("FLOW", "L2ks5vLUL")

# Get tenant config
config_path = f'{SNAPSHOT_DIR}/tenant-config.json'

if os.path.exists(config_path):
    with open(config_path) as f:
        config = json.load(f)
else:
    raise Exception("No 'tenant-config.json' provided.")

api_creds = config['apiCredentials']

HEADERS = {
  'X-AUTH-TOKEN': api_creds.get('X-AUTH-TOKEN'),
  'email': api_creds.get('email')
}

item_custom_field_names = config.get("itemCustomFields") or {}
document_custom_field_names = config.get("documentCustomFields") or {}
dynamics_company_id = config.get("dynamics_company_id")

PRECORO_API_URL = config.get("base_url", "https://api.precoro.com")
if not PRECORO_API_URL.startswith("https://"):
    PRECORO_API_URL = f"https://{PRECORO_API_URL}"


# Get custom fields

GL_ACCOUNT_ICF_NAME = item_custom_field_names.get("gl_account", "GL Account")
DCF_TO_DIMENSION = config.get("dcf_to_dimension", {})

# Get Document Custom Fields
DOCUMENT_CUSTOM_FIELDS = get_data(url=f'{PRECORO_API_URL}/documentcustomfields',headers=HEADERS)
DOCUMENT_CUSTOM_FIELDS = get_custom_field_ids(DOCUMENT_CUSTOM_FIELDS)

# Item customfields
url = f"{PRECORO_API_URL}/itemcustomfields"

ITEM_CUSTOM_FIELDS = get_data(url=f'{PRECORO_API_URL}/itemcustomfields',headers=HEADERS)
ITEM_CUSTOM_FIELDS = get_custom_field_ids(ITEM_CUSTOM_FIELDS)
