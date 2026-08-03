import constants
from utils import get_precoro_id
import pandas as pd
import gluestick as gs


payments_mapping = {
    "invoice[id]": "precoroInvoiceId",
    "payDate": "PaymentDate",
    "sumPaid": "PaymentAmount",
}

# Standard BC document type for an invoice's own vendor ledger entry. A payment
# or credit memo applied against the invoice updates THIS entry's
# Remaining_Amount - that's the one signal we need; the payment/credit-memo's
# own entry doesn't map to a Precoro invoice number, so it's not read here.
INVOICE_DOCUMENT_TYPE = "Invoice"

VENDOR_PAYMENTS_SNAPSHOT_NAME = "vendor_payments_import_dynamics"

"""
Payments are imported as follows:

The vendor_ledger_entries and purchase_invoices streams are synced from Dynamics BC

- We use the purchase_invoices stream to build a mapping between doc numbers and dynamics invoice ids
- We use the Bills target state snapshot to map dynamics invoice ids to precoro invoice ids

The vendor ledger entry for an Invoice has 2 fields of interest:
- Document_No: doc number of the paid invoice
- Amount / Remaining_Amount: total amount and how much of it is still unpaid

TotalPaid (Amount - Remaining_Amount) is BC's own running total of how much of
this invoice has been paid to date. We snapshot TotalPaid per precoroInvoiceId
(vendor_payments_import_dynamics) and only send the delta since last run to
Precoro as a new payment - this handles partial/incremental payments without
re-sending the same money twice.

We don't handle unapply/reversal (delta going negative) - those are simply
skipped, since Precoro payments can't be updated or deleted from here yet.
"""


def get_doc_number_id_mapping(purchase_invoices):
    if purchase_invoices is None or purchase_invoices.empty:
        doc_to_dynamics_id = gs.read_snapshots(constants.SNAPSHOT_DIR, "purchase_invoices_dynamics_doc_number_to_id")
    else:
        purchase_invoices = purchase_invoices[["number", "id", "company_id"]].copy()
        # Invoice numbers are only unique within a single BC company. A multi-LE
        # (AccountSetup) tenant can have the same number in two different
        # companies pointing at two different invoices, so the snapshot key
        # must be scoped by company, not the bare number.
        purchase_invoices["number"] = purchase_invoices["company_id"].astype(str) + "::" + purchase_invoices["number"].astype(str)
        purchase_invoices = purchase_invoices[["number", "id"]]
        doc_to_dynamics_id = gs.snapshot_records(purchase_invoices, "purchase_invoices_dynamics_doc_number_to_id", constants.SNAPSHOT_DIR, pk="number")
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
    # Only interested in the invoice's own entry, for a relevant company, that
    # corresponds with a purchaseInvoice Precoro created.
    vendor_payments = vendor_payments[vendor_payments["Document_Type"] == INVOICE_DOCUMENT_TYPE]

    account_setup_enabled = bool(constants.ACCOUNT_SETUP.get("enabled") and constants.BC_COMPANY_TO_LEGAL_ENTITY_ID)
    if account_setup_enabled:
        # Multi-legal-entity tenant: consider every configured BC company, not just one.
        vendor_payments = vendor_payments[vendor_payments["company_id"].isin(constants.BC_COMPANY_TO_LEGAL_ENTITY_ID)]
    else:
        # Legacy single-company tenant. Falls back to dynamics_company_id, which may be
        # unset for AccountSetup tenants - in that case there's nothing to filter by.
        if not constants.dynamics_company_id:
            return pd.DataFrame()
        vendor_payments = vendor_payments[vendor_payments["company_id"] == constants.dynamics_company_id]

    # doc_to_precoro_id keys are company-scoped ("{company_id}::{number}") - see get_doc_number_id_mapping.
    vendor_payments = vendor_payments.copy()
    vendor_payments["number"] = vendor_payments["company_id"].astype(str) + "::" + vendor_payments["Document_No"].astype(str)
    vendor_payments = vendor_payments.merge(doc_to_precoro_id, on="number", how="left")
    vendor_payments = vendor_payments[vendor_payments["precoroInvoiceId"].notna()]

    return vendor_payments


def map_payments(vendor_ledger_entries, purchase_invoices):

    if vendor_ledger_entries is None or vendor_ledger_entries.empty:
        return None

    doc_to_precoro_id = get_doc_number_id_mapping(purchase_invoices)
    if doc_to_precoro_id is None or doc_to_precoro_id.empty:
        return None

    vendor_payments = vendor_ledger_entries[["Document_Type", "Document_No", "Amount", "Remaining_Amount", "company_id"]]

    vendor_payments_df = filter_to_relevant_payments(vendor_payments, doc_to_precoro_id)
    if vendor_payments_df is None or vendor_payments_df.empty:
        return None

    vendor_payments_df = vendor_payments_df[["precoroInvoiceId", "Amount", "Remaining_Amount"]].copy()

    # Make values positive floats
    vendor_payments_df["Amount"] = vendor_payments_df["Amount"].abs().astype(float)
    vendor_payments_df["Remaining_Amount"] = vendor_payments_df["Remaining_Amount"].abs().astype(float)

    # BC's own running total of how much of this invoice has been paid to date.
    vendor_payments_df["TotalPaid"] = vendor_payments_df["Amount"] - vendor_payments_df["Remaining_Amount"]

    # Only the delta since our last run should be sent to Precoro as a new payment.
    existing_payments = gs.read_snapshots(constants.SNAPSHOT_DIR, VENDOR_PAYMENTS_SNAPSHOT_NAME)
    if existing_payments is None or existing_payments.empty:
        existing_payments = pd.DataFrame(columns=["precoroInvoiceId", "TotalPaid"])
    existing_payments = existing_payments.rename(columns={"TotalPaid": "PreviouslyPaid"})

    vendor_payments_df = vendor_payments_df.merge(
        existing_payments[["precoroInvoiceId", "PreviouslyPaid"]], on="precoroInvoiceId", how="left"
    )
    vendor_payments_df["PreviouslyPaid"] = vendor_payments_df["PreviouslyPaid"].fillna(0)

    vendor_payments_df["PaymentAmount"] = vendor_payments_df["TotalPaid"] - vendor_payments_df["PreviouslyPaid"]

    # Persist TotalPaid (not the delta) as the new baseline for next run's diff -
    # do this for every invoice we saw, even ones with no new payment this run,
    # so the baseline never silently reverts.
    gs.snapshot_records(
        vendor_payments_df[["precoroInvoiceId", "TotalPaid"]],
        VENDOR_PAYMENTS_SNAPSHOT_NAME,
        constants.SNAPSHOT_DIR,
        pk="precoroInvoiceId",
    )

    # We don't support reversed/negative payments (unapply) or payment
    # updates/deletes yet - skip anything that isn't a genuinely new, positive payment.
    vendor_payments_df = vendor_payments_df[vendor_payments_df["PaymentAmount"] > 0]
    if vendor_payments_df.empty:
        return None

    # Compute Payment date
    vendor_payments_df["PaymentDate"] = pd.Timestamp.today().strftime("%Y-%m-%dT00:00:00+00:00")

    # Map to precoro fields
    vendor_payments_list = [
        gs.map_fields(payment, payments_mapping)
        for i, payment in vendor_payments_df.iterrows()
    ]
    vendor_payments_df = pd.DataFrame(vendor_payments_list)

    return vendor_payments_df
