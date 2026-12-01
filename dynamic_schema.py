import argparse
import json
import mimetypes
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from azure.ai.contentunderstanding import ContentUnderstandingClient
from azure.ai.contentunderstanding.models import AnalysisInput
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import AzureError
from dotenv import load_dotenv
from shared_files import list_blob_urls

load_dotenv(Path(__file__).with_name(".env"))
load_dotenv(Path(__file__).parent / ".venv" / ".env")
CU_ENDPOINT = os.getenv("CONTENTUNDERSTANDING_ENDPOINT", "").strip()
CU_KEY = os.getenv("CONTENTUNDERSTANDING_KEY", "").strip()
ANALYZER_ID = "signature_card_analyzer"
SCHEMA_PATH = Path(__file__).with_name("signature_card_schema.json")
ACCOUNT_TYPES_PATH = Path(__file__).with_name("account_types.json")
GENERATED_SCHEMAS_PATH = Path(__file__).with_name("generated_schemas")
SUPPORTED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}



def get_cu_client() -> ContentUnderstandingClient:
    if not CU_ENDPOINT or not CU_KEY:
        raise RuntimeError(
            "Set CONTENTUNDERSTANDING_ENDPOINT and CONTENTUNDERSTANDING_KEY in .env."
        )
    return ContentUnderstandingClient(
        endpoint=CU_ENDPOINT,
        credential=AzureKeyCredential(CU_KEY),
    )

def build_schema(account_type: str, account_types: dict) -> dict:
    template = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    account_config = account_types[account_type]
    shared_fields = template["fieldSchema"]["fields"]
    missing = set(account_config["fields"]) - shared_fields.keys()
    if missing:
        raise ValueError(f"Unknown shared fields for {account_type}: {', '.join(sorted(missing))}")
    fields = {name: shared_fields[name] for name in account_config["fields"]}
    fields.update(account_config.get("additional_fields", {}))
    descriptions = account_config.get("field_descriptions", {})
    unknown = set(descriptions) - fields.keys()
    if unknown:
        raise ValueError(f"Descriptions for unselected fields for {account_type}: {', '.join(sorted(unknown))}")
    for name, description in descriptions.items():
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"Description for {account_type}.{name} must be a non-empty string")
        fields[name] = {**fields[name], "description": description}
    template["fieldSchema"]["fields"] = fields
    template["description"] = f"Extract information from a {account_type} account signature card."
    return template


def parse_filename(path: Path, account_types: dict) -> tuple[str, str]:
    labels = {}
    for account_type, config in account_types.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", account_type):
            raise ValueError(f"Invalid account type key '{account_type}'")
        for label in [account_type, *config.get("aliases", [])]:
            normalized = label.strip().casefold()
            if not normalized:
                raise ValueError(f"Empty account type alias for '{account_type}'")
            if normalized in labels and labels[normalized] != account_type:
                raise ValueError(f"Account type label '{label}' is ambiguous")
            labels[normalized] = account_type

    if "__" in path.stem:
        label, account_name = path.stem.split("__", 1)
        account_type = labels.get(label.strip().casefold())
        if account_type is None:
            raise ValueError(f"Unknown account type or alias '{label.strip()}'")
    else:
        stem = path.stem.casefold()
        matches = [
            (label, account_type)
            for label, account_type in labels.items()
            if stem.endswith(label)
            and len(stem) > len(label)
            and stem[-len(label) - 1] in " -_"
        ]
        if not matches:
            raise ValueError("Filename must end with a configured account type or alias")
        label, account_type = max(matches, key=lambda match: len(match[0]))
        account_name = path.stem[:-len(label)].rstrip(" -_")

    account_name = account_name.strip()
    if not account_name:
        raise ValueError("Account details are missing from filename")
    return account_type, account_name


def build_schema_for_file(filename: str | Path, account_types: dict | None = None) -> dict:
    if account_types is None:
        account_types = json.loads(ACCOUNT_TYPES_PATH.read_text(encoding="utf-8"))
    account_type, _ = parse_filename(Path(filename), account_types)
    return build_schema(account_type, account_types)


def save_analyzer_schema(definition: dict, analyzer_id: str) -> None:
    GENERATED_SCHEMAS_PATH.mkdir(parents=True, exist_ok=True)
    schema_path = GENERATED_SCHEMAS_PATH / f"{analyzer_id}.json"
    schema_json = json.dumps(definition, indent=2) + "\n"
    if not schema_path.exists() or schema_path.read_text(encoding="utf-8") != schema_json:
        schema_path.write_text(schema_json, encoding="utf-8")
    print(f"Analyzer '{analyzer_id}' schema file: {schema_path}", flush=True)
    print(f"Analyzer '{analyzer_id}' fields: {', '.join(definition['fieldSchema']['fields'])}", flush=True)


def create_analyzer(client, definition: dict, analyzer_id: str) -> None:
    save_analyzer_schema(definition, analyzer_id)
    poller = client.begin_create_analyzer(analyzer_id, definition, allow_replace=True)
    analyzer = poller.result()
    print(f"Analyzer '{analyzer_id}' status: {analyzer.as_dict().get('status')}", flush=True)


def analyze_file(client, path: str, analyzer_id: str = ANALYZER_ID) -> list[dict]:
    mime_type = mimetypes.guess_type(path)[0] or "application/pdf"
    poller = client.begin_analyze_binary(
        analyzer_id=analyzer_id,
        binary_input=Path(path).read_bytes(),
        content_type=mime_type,
    )
    return extract_fields(poller.result())


def analyze_blob_url(client, url: str, analyzer_id: str) -> list[dict]:
    poller = client.begin_analyze(
        analyzer_id=analyzer_id,
        inputs=[AnalysisInput(url=url)],
    )
    return extract_fields(poller.result())


def extract_fields(result) -> list[dict]:
    result = result.as_dict()
    return [
        {name: field.get("valueString") for name, field in content.get("fields", {}).items()}
        for content in result.get("contents", [])
    ]


def process_document(client, filename: str, account_types: dict, created_analyzers: set, source: str, source_type: str) -> dict:
    file_path = Path(filename)
    if file_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported signature card file type: {file_path.suffix}")

    account_type, account_name = parse_filename(file_path, account_types)
    analyzer_id = f"{ANALYZER_ID}_{account_type.replace('-', '_')}"
    print(f"Processing '{filename}' as account type '{account_type}'", flush=True)
    definition = build_schema(account_type, account_types)
    if account_type not in created_analyzers:
        create_analyzer(client, definition, analyzer_id)
        created_analyzers.add(account_type)
    else:
        save_analyzer_schema(definition, analyzer_id)

    if source_type == "url":
        contents = analyze_blob_url(client, source, analyzer_id)
    else:
        contents = analyze_file(client, source, analyzer_id)
    return {
        "file": filename,
        "account_type": account_type,
        "account_name": account_name,
        "contents": contents,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze signature cards by account type.")
    parser.add_argument("path", nargs="?", help="One local signature card file; omit to process configured Blob Storage container")
    args = parser.parse_args()
    account_types = json.loads(ACCOUNT_TYPES_PATH.read_text(encoding="utf-8"))
    try:
        cu_client = get_cu_client()
        account_types = json.loads(ACCOUNT_TYPES_PATH.read_text(encoding="utf-8"))
        created_analyzers = set()

        if args.path and args.path.strip():
            file_path = Path(args.path.strip().strip("\"'"))
            if not file_path.is_file():
                print(f"Signature card file does not exist: {file_path}", file=sys.stderr)
                return 1
            result = process_document(
                cu_client, file_path.name, account_types, created_analyzers, str(file_path), "file"
            )
            print(json.dumps(result, indent=2, default=str), flush=True)
            return 0

        blob_urls = list_blob_urls()
        print(f"Found {len(blob_urls)} blob(s) in the configured container.")
        failed = False
        for url in blob_urls:
            filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
            try:
                result = process_document(
                    cu_client, filename, account_types, created_analyzers, url, "url"
                )
                print(json.dumps(result, indent=2, default=str), flush=True)
            except (AzureError, OSError, RuntimeError, ValueError, KeyError) as error:
                print(f"Failed to process blob '{filename}': {error}", file=sys.stderr)
                failed = True
        return 1 if failed else 0
    except (AzureError, OSError, RuntimeError, ValueError, KeyError) as error:
        print(f"Failed to process signature cards: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
