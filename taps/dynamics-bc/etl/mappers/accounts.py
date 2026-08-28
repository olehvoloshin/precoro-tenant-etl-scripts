import constants
from utils import filter_out_previously_imported
import pandas as pd
import gluestick as gs


gl_accounts_cf = constants.ITEM_CUSTOM_FIELDS.get(constants.GL_ACCOUNT_ICF_NAME)
gl_accounts_cf_id = gl_accounts_cf.get("id")
gl_accounts_cf_options= gl_accounts_cf.get("options").get("data")
gl_accounts_mapping = {
    "code": "number",
    "name": "displayName",
    "id": "id",
    "externalId": "dynamicsId",
    "accountType": "accountType",
    "legalEntityId": "legalEntityId",
}

gl_accounts_lookup = {
    (opt["code"], opt["name"]): opt
    for opt in gl_accounts_cf_options
}

def assemble_parent_hierarchy(raw_gl_accounts):
    """
    Assigns parent ids/externalIds to leaf accounts.
    Returns a list of posting accounts with parent ids.
    """
    parent_ids = [] # {id: , externalId:}
    posting_accounts = []

    for account in raw_gl_accounts:
        # Handle parent assignment for children
        if parent_ids and not account.get("id"):
            parent_id = parent_ids[-1]
            if parent_id.get("id"):
                account["parent[id]"] = parent_id.get("id")
            else:
                account["parentExternalId"] = parent_id.get("externalId")

        # Handle "Begin-Total" (Push to stack)
        if account["accountType"] == "Begin_x002D_Total":
            # Instead of iterating with next(), we use the hash map for O(1) access
            matching_account = gl_accounts_lookup.get((account["code"], account["name"]))

            if matching_account:
                parent_id = {"id": matching_account["id"]}
            else:
                parent_id = {"externalId": account["externalId"]}
            parent_ids.append(parent_id)

        # Add to output list
        if account["accountType"] in ["Posting", "Begin_x002D_Total"]:
            posting_accounts.append(account)

        # Handle "End-Total" (Pop from stack)
        if account["accountType"] == "End_x002D_Total":
            if parent_ids: # Safety check to prevent crash if stack is empty
                parent_ids.pop()

    return posting_accounts

def map_accounts(accounts):
    if accounts is None or accounts.empty:
        return None

    # getattr with a default: tenants that never had AccountSetup wired up don't
    # define these constants in their constants.py at all, and a direct
    # constants.ACCOUNT_SETUP access would raise AttributeError and crash the
    # whole ETL run rather than just skipping the multi-LE path.
    account_setup = getattr(constants, "ACCOUNT_SETUP", {}) or {}
    bc_company_to_legal_entity_id = getattr(constants, "BC_COMPANY_TO_LEGAL_ENTITY_ID", {}) or {}
    account_setup_enabled = bool(account_setup.get("enabled") and bc_company_to_legal_entity_id)

    if account_setup_enabled:
        # Multi-legal-entity tenant: process every configured BC company, not just one.
        accounts = accounts[accounts["company_id"].isin(bc_company_to_legal_entity_id)]
    else:
        # Legacy single-company tenant. Falls back to dynamics_company_id, which may be
        # unset for AccountSetup tenants — in that case there's nothing to filter by.
        if not constants.dynamics_company_id:
            return None
        accounts = accounts[accounts["company_id"] == constants.dynamics_company_id]

    if accounts.empty:
        return None

    # Map existing Precoro accounts by externalId.
    existing_external_ids = {
        opt.get("externalId"): opt.get("id")
        for opt in gl_accounts_cf_options
        if opt.get("externalId")
    }

    accounts = accounts.rename(columns={"id": "dynamicsId"})
    accounts["displayName"] = accounts["displayName"].fillna(accounts["number"])

    # Build the parent/child (Begin-Total/End-Total) hierarchy per BC company —
    # each company's chart of accounts is its own independent hierarchy, so mixing
    # rows from different companies into one pass would corrupt the parent stack.
    posting_accounts = []
    for company_id, company_accounts in accounts.groupby("company_id", sort=False):
        legal_entity_id = (
            bc_company_to_legal_entity_id.get(company_id) if account_setup_enabled else None
        )

        # Map Dynamics records into Precoro payload shape.
        gl_accounts_raw = [
            gs.map_fields(account, gl_accounts_mapping)
            for i, account in company_accounts.iterrows()
        ]

        # Keep all accounts in output.
        # If a matching externalId is not found, keep id as None so this is treated as a new account.
        for account in gl_accounts_raw:
            ext_id = account.get("externalId")
            account["id"] = existing_external_ids.get(ext_id) or None
            account["legalEntityId"] = legal_entity_id

        posting_accounts.extend(assemble_parent_hierarchy(gl_accounts_raw))

    if not posting_accounts:
        return None

    gl_accounts_df = pd.DataFrame(posting_accounts)
    gl_accounts_df = gl_accounts_df.drop(columns=["accountType"])
    gl_accounts_df["custom_field_id"] = gl_accounts_cf_id

    # Snapshot filtering to avoid redundant updates of unchanged data.
    # Keyed on externalId (raw per-BC-record dynamicsId), not code: the same code
    # can legitimately exist in multiple companies, and a code-keyed snapshot can
    # only remember one hash per code — causing a genuinely new company's row to
    # be silently dropped as "unchanged" because a different company's row with
    # the same code was already synced before.
    gl_accounts_df = filter_out_previously_imported(
        gl_accounts_df,
        "gl_accounts_import_dynamics",
        constants.SNAPSHOT_DIR,
        pk="externalId"
    )

    return gl_accounts_df
