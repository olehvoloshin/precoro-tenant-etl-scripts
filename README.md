# precoro-tenant-etl-scripts

Mirror of Hotglue tenant-specific ETL scripts (normally downloaded per-tenant from
Hotglue S3, not version-controlled) — kept here purely so changes can go through a
regular PR review before being re-uploaded to the tenant's flow.

Each file's path mirrors where it lives in the actual Hotglue tenant ETL folder,
e.g. `taps/dynamics-bc/etl/mappers/payments.py` corresponds to
`<tenant>/flows/<flow_id>/taps/dynamics-bc/etl/mappers/payments.py`.

After a PR here is approved, the changed file is downloaded and re-uploaded to the
tenant's Hotglue flow directly — this repo has no CI/deploy wired to it.
