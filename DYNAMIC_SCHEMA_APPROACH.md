# Dynamic Schema and Azure Content Understanding Approach

## Purpose

This application analyzes bank signature-card documents with Azure Content Understanding (CU). Account types can have different output fields and extraction instructions. Rather than maintaining a separate handwritten analyzer definition for every document, the program selects an account-type configuration from the filename and combines it with a shared analyzer template at runtime.

The design keeps three responsibilities separate:

- `signature_card_schema.json` supplies common CU analyzer settings and reusable field definitions.
- `account_types.json` selects fields and provides account-specific descriptions or additional fields.
- `dynamic_schema.py` resolves the document's account type, builds the effective schema, creates the CU analyzer, sends the document for analysis, and prints the extracted values.

## How Dynamic Schema Selection Works

A supported filename identifies an account type in one of two forms:

```text
<account-type>__<account-name>.pdf
<account-details> - <account-type-or-alias>.pdf
```

Matching is case-insensitive. The second form uses the rightmost matching configured account type or alias. For example, `Account 123 - Joint.pdf` selects `joint`; the remaining text is reported as the account name. An unknown or ambiguous type is rejected instead of silently using the wrong schema.

For each document, the program reads that account type's configuration and builds a fresh schema in memory:

1. Copy the common analyzer template.
2. Select the shared fields named by that type's `fields` list.
3. Add any configured `additional_fields`.
4. Apply `field_descriptions` overrides to selected or additional fields.
5. Set the analyzer description for the account type.

A description override changes only the field's instructions; it does not add an output field or replace its type and method. Fields without an override retain the shared description. Unknown shared field names, descriptions for unselected fields, and empty descriptions are rejected during schema construction.

For example, `checking.fields` controls which shared fields are returned, while `checking.field_descriptions.account_number` can tell CU exactly what counts as a checking account number and what identifiers to exclude. `additional_fields` is for genuinely new output fields, not just alternate descriptions.

## Azure Content Understanding Flow

The script creates a `ContentUnderstandingClient` from `CONTENTUNDERSTANDING_ENDPOINT` and `CONTENTUNDERSTANDING_KEY`. For each account type encountered during a run, it creates or replaces one analyzer using an ID such as `signature_card_analyzer_checking`. The call uses `allow_replace=True`, so the definition derived from the current configuration is submitted to Azure. Further documents of that same account type in that run reuse the analyzer rather than creating it again.

After the analyzer is ready, the document is analyzed sequentially:

- Blob mode sends the blob's read-only SAS URL to CU; the file is not downloaded by this script.
- Local-file mode sends the file bytes and a MIME type inferred from its extension.
- The CU result is converted into a simpler list containing each field's `valueString`.
- The program prints a JSON response with the filename, account type, account name, and extracted contents before moving to the next blob.

This is schema-driven extraction, not custom model training. The template currently configures CU's prebuilt document base analyzer and the completion and embedding deployment aliases. The resource must have those aliases available.

## Inspecting and Updating Schemas

Before analyzer creation, the effective definition is saved locally as:

```text
generated_schemas/signature_card_analyzer_<account-type>.json
```

For example, the business configuration maps to `generated_schemas/signature_card_analyzer_business.json`. The same path is reused: it is created when missing and overwritten only when the serialized definition changes. Adding or removing fields or changing descriptions in `account_types.json` therefore updates the existing JSON file the next time a document of that type is processed. No timestamped schema copies are created. Account types not encountered in a run are not written during that run.

This local JSON is the request definition the program intends to send; it is useful for validating selected fields, descriptions, and analyzer settings. It is not proof that Azure accepted or activated that definition. Check the printed analyzer status and Azure-side analyzer state to verify deployment. The shared `signature_card_schema.json` remains unchanged.

The analyzer is created or replaced once per encountered account type per program run. Consequently, configuration edits made while a run is already in progress are not reloaded for later documents in that same run; restart the program to pick up edits. A type that does not appear in the input is not proactively created or updated.

## Running and Operational Notes

Run against the configured Blob Storage container:

```powershell
python .\dynamic_schema.py
```

Run against one local document:

```powershell
python .\dynamic_schema.py '.\signature_cards\checking__Jane Smith.pdf'
```

The supported extensions are PDF, PNG, JPG, JPEG, TIF, TIFF, and BMP. Blob storage settings and authentication are managed through the environment and `shared_files.py`; keep storage connection strings, CU keys, SAS URLs, and extracted customer data private. Results may contain sensitive personal or financial information.

Extraction quality depends on document quality and the specificity of the field descriptions. Validate results against representative documents, especially for similar concepts such as account owners, beneficiaries, and authorized signers. A signature check reports only a status explicitly present on the document; it does not authenticate a signature. The automated tests mock Azure calls and verify schema selection, generated definitions, and processing order; they do not measure live extraction accuracy or confirm Azure resource state.
