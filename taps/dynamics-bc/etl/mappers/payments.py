import constants
from utils import get_precoro_id, filter_out_previously_imported
import pandas as pd
import gluestick as gs


payments_mapping = {
    "invoice[id]": "precoroInvoiceId",
    "payDate": "PaymentDate",
    "sumPaid": "PaymentAmount",
}

"""
Payments are imported as follows:

The vendor_ledger_entries and purchase_invoices streams are synced from Dynamics BC

- We use the purchase_invoices stream to build a mapping between doc numbers and dynamics invoice ids
- We use the Bills target state snapshot to map dynamics invoice ids to precoro invoice ids

The vendor ledger entries for Invoices have 3 fields of interest:
- DocNumber: This is the doc number of the paid invoice
- Amount: This is the total amount of the invoice
- RemainingAmount: This is how much has not been paid

We keep a snapshot called vendor_payments_import_dynamics to keep track of changes in these fields.

When we find a change in the vendor_payments_import_dynamics, we create a new payment object representing that difference

"""


def get_doc_number_id_mapping(purchase_invoices):
    if purchase_invoices is None or purchase_invoices.empty:
        doc_to_dynamics_id = gs.read_snapshots(constants.SNAPSHOT_DIR, "purchase_invoices_dynamics_doc_number_to_id")
    else:
        purchase_invoices = purchase_invoices[["number", "id"]]
        doc_to_dynamics_id = gs.snapshot_records(purchase_invoices,  "purchase_invoices_dynamics_doc_number_to_id", constants.SNAPSHOT_DIR, pk="number")
    if doc_to_dynamics_id is None or doc_to_dynamics_id.empty:
        return pd.DataFrame()
    doc_to_dynamics_id = doc_to_dynamics_id.rename(columns={"id": "dynamicsId"})
    doc_to_precoro_id = get_precoro_id(doc_to_dynamics_id, "dynamicsId", constants.SNAPSHOT_DIR, constants.EXPORT_FLOW_ID, "Bills")
    if "id" not in doc_to_precoro_id.columns:
        return pd.DataFrame()
    doc_to_precoro_id = doc_to_precoro_id.rename(columns={"id": "precoroInvoiceId"})
    doc_to_precoro_id = doc_to_precoro_id[["number", "precoroInvoiceId"]]
    return doc_to_precoro_id


def filter_to_relevant_payments(vendor_payments, doc_to_precoro_id):
    # Only interested in payments for relevant company, invoice doc type, and correspond with purchaseInvoices precoro created

    vendor_payments = vendor_payments[vendor_payments["Document_Type"] == "Bill"]

    vendor_payments = vendor_payments[vendor_payments["company_id"] == constants.dynamics_company_id]

    vendor_payments = vendor_payments.merge(doc_to_precoro_id, left_on="Document_No", right_on="number", how="left")
    vendor_payments = vendor_payments[vendor_payments["precoroInvoiceId"].notna()]

    return vendor_payments

def map_payments(vendor_ledger_entries, purchase_invoices):

    if vendor_ledger_entries is None or vendor_ledger_entries.empty:
        return None

    doc_to_precoro_id = get_doc_number_id_mapping(purchase_invoices)
    if doc_to_precoro_id is None or doc_to_precoro_id.empty:
        return None

    vendor_payments = vendor_ledger_entries[["Document_Type","Document_No", "Amount", "Remaining_Amount", "company_id"]]

    vendor_payments_df = filter_to_relevant_payments(vendor_payments, doc_to_precoro_id)
    if vendor_payments_df is None or vendor_payments_df.empty:
        return None



    # Filter out stale payments
    vendor_payments_df = vendor_payments_df[["precoroInvoiceId", "Amount", "Remaining_Amount"]].copy()

    # Make values positive floats
    vendor_payments_df["Amount"] = vendor_payments_df["Amount"].abs().astype(float)
    vendor_payments_df["Remaining_Amount"] = vendor_payments_df["Remaining_Amount"].abs().astype(float)

    if vendor_payments_df is None or vendor_payments_df.empty:
        return None

    # Outdated logic. Previously we were calculating it manually, but we can pull data from a field in BC Remaining_Amount
    # Compute Payment amount
    # vendor_payments_df["TotalPaid"] = abs(vendor_payments_df["Amount"]) - abs(vendor_payments_df["Remaining_Amount"])

    # existing_payments = gs.read_snapshots("vendor_payments_import_dynamics", constants.SNAPSHOT_DIR)
    # if existing_payments is None or existing_payments.empty:
    #     existing_payments = pd.DataFrame(columns=["precoroInvoiceId", "TotalPaid"])

    # gs.snapshot_records(vendor_payments_df[["precoroInvoiceId", "TotalPaid"]], "vendor_payments_import_dynamics", constants.SNAPSHOT_DIR, pk="precoroInvoiceId")
    # existing_payments = existing_payments.rename(columns={"TotalPaid": "PreviouslyPaid"})
    # vendor_payments_df = vendor_payments_df.merge(existing_payments, on="precoroInvoiceId", how="left")
    # vendor_payments_df["PreviouslyPaid"] = vendor_payments_df["PreviouslyPaid"].fillna(0)


    vendor_payments_df["PaymentAmount"] = vendor_payments_df["Amount"]

    vendor_payments_df = vendor_payments_df[vendor_payments_df["PaymentAmount"] > 0]



    # Compute Payment date
    vendor_payments_df["PaymentDate"] = pd.Timestamp.today().strftime("%Y-%m-%dT00:00:00+00:00")


        # Map to precoro fields
    vendor_payments_list = [
        gs.map_fields(payment, payments_mapping)
        for i, payment in vendor_payments_df.iterrows()
    ]
    vendor_payments_df = pd.DataFrame(vendor_payments_list)

    return vendor_payments_df
