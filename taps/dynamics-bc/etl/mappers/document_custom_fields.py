from constants import *
import constants
import pandas as pd
import gluestick as gs
from utils import filter_out_previously_imported


def map_document_custom_fields(dimensions, dimensions_values):
    new_dcf_df = None
    if dimensions is None or dimensions.empty or dimensions_values is None or dimensions_values.empty:
        return None

    # getattr with a default: tenants that never had AccountSetup wired up don't
    # define these constants in their constants.py at all, and a bare ACCOUNT_SETUP
    # reference would raise NameError and crash the whole ETL run rather than
    # just skipping the multi-LE path.
    account_setup = getattr(constants, "ACCOUNT_SETUP", {}) or {}
    bc_company_to_legal_entity_id = getattr(constants, "BC_COMPANY_TO_LEGAL_ENTITY_ID", {}) or {}
    account_setup_enabled = bool(account_setup.get("enabled") and bc_company_to_legal_entity_id)

    if account_setup_enabled:
        # Multi-legal-entity tenant: process every configured BC company, not just one.
        company_ids = list(bc_company_to_legal_entity_id.keys())
        dimensions = dimensions[dimensions["company_id"].isin(company_ids)]
        dimensions_values = dimensions_values[dimensions_values["company_id"].isin(company_ids)]
    else:
        # Legacy single-company tenant. Falls back to dynamics_company_id, which may be
        # unset for AccountSetup tenants — in that case there's nothing to filter by.
        if not dynamics_company_id:
            return None
        dimensions = dimensions[dimensions["company_id"] == dynamics_company_id]
        dimensions_values = dimensions_values[dimensions_values["company_id"] == dynamics_company_id]

    if dimensions.empty or dimensions_values.empty:
        return None

    # Join on company_id too — dimension codes are scoped per BC company, so without
    # this a dimension value from one company could match a same-coded dimension
    # definition from a different company.
    dimensions_values = dimensions_values.merge(
        dimensions[["displayName", "code", "company_id"]],
        left_on=["dimensionCode", "company_id"],
        right_on=["code", "company_id"],
    )

    for dcf_name, dimension_name in DCF_TO_DIMENSION.items():
        if dcf_name not in DOCUMENT_CUSTOM_FIELDS:
            # DCF doesn't exist in Precoro and we cannot create it through the API
            print(f"WARNING:DCF {dcf_name} does not exist in Precoro and we cannot create it through the API")
            continue

        filtered_dimensions_values = dimensions_values[dimensions_values["displayName"] == dimension_name]
        if filtered_dimensions_values.empty:
            continue

        dcf_id = DOCUMENT_CUSTOM_FIELDS[dcf_name]["id"]

        if account_setup_enabled:
            # Multi-legal-entity tenants: always send, and let target-precoro's
            # AccountSetup search (via the microservice) decide new vs existing.
            # A client-side "does this code/name exist anywhere in Precoro" check
            # can't tell whether THIS legal entity is already linked to it — it
            # would wrongly hide a legitimate new-LE dependency for an option that
            # already exists under a different legal entity.
            dimensions_values_to_add = filtered_dimensions_values.copy()
        else:
            dcf_options = DOCUMENT_CUSTOM_FIELDS[dcf_name].get("options", {}).get("data", [])
            dcf_options_codes = list(map(lambda dcf_option: dcf_option["code"].upper(), dcf_options))
            dcf_options_names = list(map(lambda dcf_option: dcf_option["name"], dcf_options))

            dimensions_values_to_add = filtered_dimensions_values[
                ~filtered_dimensions_values["dimensionValueCode"].isin(dcf_options_codes)
                & ~filtered_dimensions_values["dimensionValueName"].isin(dcf_options_names)
            ].copy()

        dimensions_values_to_add["custom_field_id"] = dcf_id
        dimensions_values_to_add["legalEntityId"] = (
            dimensions_values_to_add["company_id"].map(bc_company_to_legal_entity_id)
            if account_setup_enabled
            else None
        )

        if new_dcf_df is None:
            new_dcf_df = dimensions_values_to_add
        else:
            new_dcf_df = pd.concat([new_dcf_df, dimensions_values_to_add])

    if new_dcf_df is not None:
        new_dcf_df.drop(columns=["code"], inplace=True)

        new_dcf_df.rename(columns={
            "dimensionValueCode": "code",
            "dimensionValueName": "name",
            "id": "externalId"
        }, inplace=True)

        new_dcf_df = new_dcf_df[["custom_field_id", "code", "name", "externalId", "legalEntityId"]]

        if account_setup_enabled:
            # Skip re-sending genuinely unchanged rows. Keyed on externalId (the raw
            # per-BC-record dimension value id), not code/name: the same code/name can
            # legitimately exist in multiple companies (see the same issue already
            # fixed in accounts.py), so a code-or-name-keyed snapshot could conflate
            # two different companies' rows.
            new_dcf_df = filter_out_previously_imported(
                new_dcf_df,
                "document_custom_fields_import_dynamics",
                SNAPSHOT_DIR,
                pk="externalId",
            )
            if new_dcf_df.empty:
                return None

    return new_dcf_df
