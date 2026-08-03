import gluestick as gs
import pandas as pd

import constants
from utils import filter_out_previously_exported, get_cleaned_floating_string


class BaseSuppliersMapper:
    vendor_field_mapping = {
        "externalId": "id",
        "id": "externalId",
        "vendorName": "name",
        "currency": "currency",
        "email": "email",
        "website": "website",
        "vendorNumber": "uniqueCode",
        "addresses": "addresses",
        "phoneNumbers": "phoneNumbers",
    }

    def map_country_from_custom_field(self, supplier):
        custom_field_name = constants.COUNTRY_CODE_CUSTOM_FIELD
        if not custom_field_name:
            return ""

        supplier_custom_field = constants.SUPPLIER_CUSTOM_FIELDS.get(custom_field_name, {})
        supplier_custom_options = supplier_custom_field.get("options", {}).get("data", [])

        supplier_custom_fields = gs.parse_objs(supplier.get("dataSupplierCustomFields", {})).get("data", [])
        for record in supplier_custom_fields:
            supplier_cf = record.get("supplierCustomField", {})
            if supplier_cf.get("id") == supplier_custom_field.get("id"):
                custom_field_option_id = str(record.get("value"))
                return next(
                    (
                        option.get("code")
                        for option in supplier_custom_options
                        if str(option.get("id")) == custom_field_option_id
                    ),
                    "",
                )

        return ""

    def map_supplier_row(self, supplier):
        mapped_supplier = gs.map_fields(supplier, self.vendor_field_mapping)
        return mapped_supplier

    def map(self, suppliers, dynamics_company_id):
        if suppliers is None or suppliers.empty:
            return None

        normalized = suppliers.copy()
        
        account_setup = constants.config.get("AccountSetup", {})
        if account_setup and "supplierLegalEntities" in normalized.columns:
            exploded_rows = []
            for _, row in normalized.iterrows():
                legal_entities_data = gs.parse_objs(row.get("supplierLegalEntities"))
                entities = legal_entities_data.get("data", [])
                
                if entities:
                    for entity in entities:
                        new_row = row.copy()
                        legal_entity_id = str(entity.get("legalEntity", {}).get("id"))
                        subsidiary_id = account_setup.get("legalEntity", {}).get(legal_entity_id, dynamics_company_id)
                        new_row["subsidiaryId"] = subsidiary_id
                        exploded_rows.append(new_row)
                else:
                    new_row = row.copy()
                    new_row["subsidiaryId"] = dynamics_company_id
                    exploded_rows.append(new_row)
            normalized = pd.DataFrame(exploded_rows)
        else:
            normalized["subsidiaryId"] = dynamics_company_id

        normalized["id"] = get_cleaned_floating_string(normalized["id"])
        normalized = normalized.fillna(
            {
                "legalAddress": "",
                "city": "",
                "state": "",
                "postalCode": "",
                "country": "",
            }
        )

        normalized["addresses"] = normalized.apply(
            lambda row: [
                {
                    "line1": row.get("legalAddress"),
                    "city": row.get("city"),
                    "state": row.get("state"),
                    "postalCode": row.get("postalCode"),
                    "country": (
                        self.map_country_from_custom_field(row)
                        if constants.COUNTRY_CODE_CUSTOM_FIELD
                        else row.get("country")
                    ),
                }
            ],
            axis=1,
        )

        normalized["phone"] = get_cleaned_floating_string(normalized["phone"])
        normalized["phoneNumbers"] = normalized["phone"].apply(
            lambda phone: [{"phoneNumber": str(phone)}] if pd.notna(phone) else None
        )
        normalized = normalized.drop(columns="phone")

        mapped_rows = [self.map_supplier_row(supplier) for _, supplier in normalized.iterrows()]
        vendors_df = pd.DataFrame(mapped_rows)

        if vendors_df.empty:
            return None

        vendors_df["subsidiaryId"] = normalized["subsidiaryId"].values

        cols = vendors_df.columns.tolist()
        if "id" in vendors_df.columns:
            new_vendors_df = vendors_df[vendors_df["id"].isna()].copy()
            old_vendors_df = filter_out_previously_exported(
                vendors_df,
                "vendors_export_dynamics",
                constants.SNAPSHOT_DIR,
                pk="externalId",
                cols_for_hashing=cols,
            )
            old_vendors_df = old_vendors_df[~old_vendors_df["id"].isna()].copy()
            vendors_df = pd.concat([new_vendors_df, old_vendors_df], ignore_index=True)
        else:
            filter_out_previously_exported(
                vendors_df,
                "vendors_export_dynamics",
                constants.SNAPSHOT_DIR,
                pk="externalId",
                cols_for_hashing=cols,
            )

        return vendors_df


def map_suppliers(suppliers, dynamics_company_id):
    mapper = BaseSuppliersMapper()
    if constants.config.get("RakutenTV"):
        from mappers.suppliers.rakuten import RakutenSuppliersMapper

        mapper = RakutenSuppliersMapper()
    return mapper.map(suppliers, dynamics_company_id)
