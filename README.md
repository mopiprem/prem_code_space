# Signature card analyzer

Use either filename format so the account type is the final token or label:

```text
<account-type>__<account-name>.<extension>
<account-details> - <account-type-or-alias>.<extension>
```

For example: `checking__Jane Smith.pdf` or `Account 8010003134084 - NC - Joint.pdf`. Account types and aliases are case-insensitive. For dash-separated filenames, the rightmost component that exactly matches a configured type or alias selects the schema; other components are returned as `account_name` and are not verified against the document. Add account names or labels as `aliases` in `account_types.json` when they identify a particular account type. A label must not be shared by different types. Supported extensions are PDF, PNG, JPG, JPEG, TIF, TIFF, and BMP. Folder processing is not recursive.

Run with no argument to list and process every blob in the configured container. Pass a local path to process only that file:

```powershell
python .\dynamic_schema.py
python .\dynamic_schema.py '.\signature_cards\Account 8010003134084 - NC - Joint.pdf'
```

The Blob Storage container defaults to `testck` in account `rgprivateb6qpg9644`; set `STORAGE_ACCOUNT_NAME`, `STORAGE_CONTAINER_NAME`, and `SAS_EXPIRY_HOURS` to override these values. `shared_files.py` creates read-only SAS URLs using `AZURE_STORAGE_CONNECTION_STRING` or `DefaultAzureCredential`. Keep the connection string and any SAS URLs private.

Edit `account_types.json` to select shared fields and add or override account-specific field descriptions. Shared field definitions and the analyzer template are in `signature_card_schema.json`. The four account types and their extra fields are examples; adjust them to match your cards. The script builds the analyzer definition in memory and does not overwrite the template.

Documents are processed one at a time: read the filename's configured account type, build its schema, save `generated_schemas/<analyzer_id>.json`, create its Azure analyzer if needed, analyze the document, and immediately print its response before starting the next document. Each encountered account type uses one stable filename, such as `generated_schemas/signature_card_analyzer_checking.json` or `generated_schemas/signature_card_analyzer_business.json`. The file is created only if missing; changed definitions overwrite the same file, and unchanged definitions are not rewritten. Adding or removing fields or changing descriptions in `account_types.json` takes effect on the next run when a document of that type is processed. No timestamped or versioned copies are created. Unknown account types are rejected before creating a schema file. Files for types not encountered in the run are left unchanged. Any old `current_schema.json` is left untouched and is no longer used.

The terminal prints the current filename, account type, analyzer ID, snapshot path, and selected field names. Open the snapshot's `fieldSchema.fields` to inspect selected fields, additional fields, and effective account-specific descriptions. The shared `signature_card_schema.json` remains unchanged. The snapshot is retained if Azure rejects a request; it is not confirmation of the deployed analyzer. The analyzer status is printed separately after successful creation. Snapshots contain schema definitions only, not document contents, extracted values, or SAS URLs.

Use `field_descriptions` to customize each selected field's extraction instructions for a specific account type without repeating its `type` or `method`:

```json
"checking": {
	"fields": ["account_number", "name", "address"],
	"field_descriptions": {
		"account_number": "The checking account number as written. Preserve leading zeros; exclude routing numbers.",
		"name": "The checking account owners' full names. Exclude beneficiaries and bank staff.",
		"address": "The checking account owners' mailing address. Exclude the bank branch address."
	}
}
```

Descriptions not overridden here use the shared template. `additional_fields` adds output fields with their own definitions and descriptions; it is not needed to customize existing fields. `field_descriptions` can also override an additional field's description but cannot introduce a new output field. Unknown field names and empty descriptions are rejected. Customize these instructions to match your actual documents, then rerun the script to replace the account-type analyzers. More specific descriptions do not guarantee extraction accuracy; verify results against representative cards.

To build a schema directly in Python without calling Azure:

```python
from dynamic_schema import build_schema_for_file

schema = build_schema_for_file("Account 8010003134084 - NC - Joint.pdf")
```

The script creates or replaces one Azure analyzer per account type as needed, then analyzes each matching blob URL without downloading the document locally. A local path still processes only that file; directory input is not supported yet. Extracted results are printed to the terminal and may contain sensitive information. A signature check reports only an explicitly recorded status; it does not authenticate a signature.

The Azure Content Understanding endpoint and key must be set as `CONTENTUNDERSTANDING_ENDPOINT` and `CONTENTUNDERSTANDING_KEY` in the environment or in `.env`. The resource must have the completion and embedding model deployment aliases configured. Store credentials outside source control; `.venv/.env` is also supported but will be lost if the virtual environment is removed.