import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from azure.ai.contentunderstanding.models import AnalysisResult

import dynamic_schema


class DynamicSchemaTests(unittest.TestCase):
    def setUp(self):
        self.account_types = json.loads(dynamic_schema.ACCOUNT_TYPES_PATH.read_text(encoding="utf-8"))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.schemas_path = Path(directory.name) / "generated_schemas"
        schema_path_patch = patch.object(dynamic_schema, "GENERATED_SCHEMAS_PATH", self.schemas_path)
        schema_path_patch.start()
        self.addCleanup(schema_path_patch.stop)

    def test_request_schema_is_saved_before_azure_creation(self):
        client = MagicMock()
        client.begin_create_analyzer.return_value.result.return_value.as_dict.return_value = {"status": "ready"}
        template_before = dynamic_schema.SCHEMA_PATH.read_bytes()

        def verify_saved_schema(analyzer_id, definition, **kwargs):
            saved = json.loads((self.schemas_path / f"{analyzer_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(saved, definition)
            self.assertTrue(kwargs["allow_replace"])
            return client.begin_create_analyzer.return_value

        client.begin_create_analyzer.side_effect = verify_saved_schema
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            for account_type in self.account_types:
                definition = dynamic_schema.build_schema(account_type, self.account_types)
                dynamic_schema.create_analyzer(client, definition, f"signature_card_analyzer_{account_type}")

        self.assertEqual(
            {path.name for path in self.schemas_path.glob("*.json")},
            {f"signature_card_analyzer_{account_type}.json" for account_type in self.account_types},
        )
        self.assertEqual(dynamic_schema.SCHEMA_PATH.read_bytes(), template_before)
        self.assertIn(str(self.schemas_path), output.getvalue())
        self.assertIn("fields: account_number, name, address", output.getvalue())

    def test_failed_creation_keeps_latest_request_schema(self):
        client = MagicMock()
        client.begin_create_analyzer.side_effect = RuntimeError("Creation failed")
        analyzer_id = "signature_card_analyzer_checking"
        schema_path = self.schemas_path / f"{analyzer_id}.json"
        with contextlib.redirect_stdout(io.StringIO()):
            for description in ("First description", "Updated description"):
                config = {"checking": {"fields": ["name"], "field_descriptions": {"name": description}}}
                definition = dynamic_schema.build_schema("checking", config)
                with self.assertRaisesRegex(RuntimeError, "Creation failed"):
                    dynamic_schema.create_analyzer(client, definition, analyzer_id)
                self.assertEqual(json.loads(schema_path.read_text(encoding="utf-8")), definition)

    def test_documents_reuse_per_type_files_and_print_response_before_next_document(self):
        client = MagicMock()
        client.begin_create_analyzer.return_value.result.return_value.as_dict.return_value = {"status": "ready"}
        client.begin_analyze.return_value.result.return_value = AnalysisResult({"contents": []})
        account_types = ["checking", "business", "checking"]
        filenames = [f"{account_type}__Card {index}.pdf" for index, account_type in enumerate(account_types)]
        urls = [f"https://example.com/{filename}" for filename in filenames]
        output = io.StringIO()
        analyzed = []

        def verify_document_order(**kwargs):
            index = len(analyzed)
            self.assertEqual(kwargs["analyzer_id"], f"signature_card_analyzer_{account_types[index]}")
            schema_path = self.schemas_path / f"{kwargs['analyzer_id']}.json"
            current = json.loads(schema_path.read_text(encoding="utf-8"))
            self.assertEqual(current, dynamic_schema.build_schema(account_types[index], self.account_types))
            for previous in filenames[:index]:
                self.assertIn(f'"file": "{previous}"', output.getvalue())
            self.assertNotIn(f'"file": "{filenames[index]}"', output.getvalue())
            analyzed.append(filenames[index])
            return client.begin_analyze.return_value

        client.begin_analyze.side_effect = verify_document_order
        with patch.object(sys, "argv", ["dynamic_schema.py"]), \
                patch.object(dynamic_schema, "get_cu_client", return_value=client), \
                patch.object(dynamic_schema, "list_blob_urls", return_value=urls), \
                contextlib.redirect_stdout(output):
            exit_code = dynamic_schema.main()

        self.assertEqual(exit_code, 0)
        self.assertEqual(analyzed, filenames)
        self.assertIn(f'"file": "{filenames[-1]}"', output.getvalue())
        self.assertEqual(client.begin_create_analyzer.call_count, 2)
        self.assertEqual(
            {path.name for path in self.schemas_path.glob("*.json")},
            {"signature_card_analyzer_checking.json", "signature_card_analyzer_business.json"},
        )

    def test_field_additions_and_deletions_update_same_file_across_runs(self):
        client = MagicMock()
        client.begin_analyze.return_value.result.return_value = AnalysisResult({"contents": []})
        schema_path = self.schemas_path / "signature_card_analyzer_checking.json"
        with contextlib.redirect_stdout(io.StringIO()):
            for selected in (["name"], ["name", "address"], ["address"]):
                config = {"checking": {"fields": selected}}
                dynamic_schema.process_document(
                    client, "checking__Card.pdf", config, set(), "https://example.com/card.pdf", "url"
                )
                saved = json.loads(schema_path.read_text(encoding="utf-8"))
                self.assertEqual(saved, dynamic_schema.build_schema("checking", config))
                self.assertEqual(set(saved["fieldSchema"]["fields"]), set(selected))
                self.assertEqual(list(self.schemas_path.glob("*.json")), [schema_path])

            definition = dynamic_schema.build_schema("checking", config)
            with patch.object(Path, "write_text", side_effect=AssertionError("Unchanged schema was rewritten")):
                dynamic_schema.save_analyzer_schema(definition, "signature_card_analyzer_checking")

    def test_unconfigured_account_type_does_not_create_schema_file(self):
        client = MagicMock()
        with self.assertRaises(ValueError):
            dynamic_schema.process_document(
                client, "unknown__Card.pdf", self.account_types, set(), "https://example.com/card.pdf", "url"
            )
        client.begin_create_analyzer.assert_not_called()
        self.assertFalse(self.schemas_path.exists())

    def test_schemas_include_only_selected_fields(self):
        schemas = {
            account_type: dynamic_schema.build_schema(account_type, self.account_types)
            for account_type in self.account_types
        }
        self.assertEqual(set(schemas), {"checking", "savings", "joint", "business"})
        self.assertIn("signing_authority", schemas["joint"]["fieldSchema"]["fields"])
        self.assertNotIn("signing_authority", schemas["business"]["fieldSchema"]["fields"])
        self.assertIn("authorized_signers", schemas["business"]["fieldSchema"]["fields"])
        self.assertNotIn("beneficiary_names", schemas["business"]["fieldSchema"]["fields"])
        self.assertEqual(schemas["checking"]["models"]["completion"], "prebuilt-analyzer-completion")

    def test_filename_validation(self):
        self.assertEqual(
            dynamic_schema.parse_filename(Path("Joint__Jane Doe.pdf"), self.account_types),
            ("joint", "Jane Doe"),
        )
        self.assertEqual(
            dynamic_schema.parse_filename(Path("Account 8010003134084 - NC - Joint.pdf"), self.account_types),
            ("joint", "Account 8010003134084 - NC"),
        )
        self.assertEqual(
            dynamic_schema.parse_filename(Path("Account 123 - JOINT ACCOUNT.pdf"), self.account_types),
            ("joint", "Account 123"),
        )
        for filename in ("joint.pdf", "joint__.pdf", "unknown__Jane.pdf"):
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                dynamic_schema.parse_filename(Path(filename), self.account_types)

    def test_ambiguous_alias_is_rejected(self):
        account_types = {"joint": {"aliases": ["shared"]}, "business": {"aliases": ["SHARED"]}}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            dynamic_schema.parse_filename(Path("Account 123 - shared.pdf"), account_types)

    def test_build_schema_directly_from_filename(self):
        schema = dynamic_schema.build_schema_for_file("Account 8010003134084 - NC - Joint.pdf")
        fields = schema["fieldSchema"]["fields"]
        self.assertIn("signing_authority", fields)
        self.assertNotIn("authorized_signers", fields)
        self.assertEqual(fields["signing_authority"], self.account_types["joint"]["additional_fields"]["signing_authority"])

    def test_unknown_shared_field_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown shared fields"):
            dynamic_schema.build_schema("checking", {"checking": {"fields": ["not_a_field"]}})

    def test_field_descriptions_are_account_specific(self):
        account_types = {
            "checking": {
                "fields": ["name", "address"],
                "field_descriptions": {"name": "Only the checking account owner's name."},
            },
            "savings": {"fields": ["name"]},
        }
        checking = dynamic_schema.build_schema("checking", account_types)["fieldSchema"]["fields"]
        savings = dynamic_schema.build_schema("savings", account_types)["fieldSchema"]["fields"]
        template = json.loads(dynamic_schema.SCHEMA_PATH.read_text(encoding="utf-8"))["fieldSchema"]["fields"]
        self.assertEqual(checking["name"], {
            **template["name"], "description": account_types["checking"]["field_descriptions"]["name"],
        })
        self.assertEqual(checking["address"], template["address"])
        self.assertEqual(savings["name"], template["name"])
        self.assertEqual(set(checking), {"name", "address"})

    def test_configured_descriptions_are_in_generated_schemas(self):
        for account_type, config in self.account_types.items():
            with self.subTest(account_type=account_type):
                fields = dynamic_schema.build_schema(account_type, self.account_types)["fieldSchema"]["fields"]
                self.assertEqual(set(config["field_descriptions"]), set(config["fields"]))
                self.assertEqual(set(fields), set(config["fields"]) | set(config.get("additional_fields", {})))
                for name, description in config["field_descriptions"].items():
                    self.assertEqual(fields[name]["description"], description)
                    self.assertEqual(fields[name]["type"], "string")
                    self.assertEqual(fields[name]["method"], "generate")

    def test_invalid_field_descriptions_are_rejected(self):
        for descriptions in ({"address": "Not selected"}, {"name": " "}, {"name": None}):
            with self.subTest(descriptions=descriptions), self.assertRaises(ValueError):
                dynamic_schema.build_schema("checking", {
                    "checking": {"fields": ["name"], "field_descriptions": descriptions},
                })

    def test_additional_field_description_can_be_overridden_without_mutation(self):
        account_types = {"checking": {
            "fields": [],
            "additional_fields": {"custom": {"type": "string", "method": "generate", "description": "Original"}},
            "field_descriptions": {"custom": "Checking-specific instructions"},
        }}
        fields = dynamic_schema.build_schema("checking", account_types)["fieldSchema"]["fields"]
        self.assertEqual(fields["custom"]["description"], "Checking-specific instructions")
        self.assertEqual(fields["custom"]["type"], "string")
        self.assertEqual(fields["custom"]["method"], "generate")
        self.assertEqual(account_types["checking"]["additional_fields"]["custom"]["description"], "Original")

    def test_single_file_uses_filename_account_type_schema(self):
        client = MagicMock()
        client.begin_create_analyzer.return_value.result.return_value.as_dict.return_value = {"status": "ready"}
        client.begin_analyze_binary.return_value.result.return_value = AnalysisResult({
            "contents": [{"kind": "document", "fields": {"account_number": {"type": "string", "valueString": "00123"}}}]
        })
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            card = folder / "Account 8010003134084 - NC - Joint.pdf"
            card.write_bytes(b"test")
            output, errors = io.StringIO(), io.StringIO()
            with patch.object(sys, "argv", ["dynamic_schema.py", str(card)]), \
                    patch.object(dynamic_schema, "get_cu_client", return_value=client), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                exit_code = dynamic_schema.main()

        self.assertEqual(exit_code, 0)
        self.assertEqual(errors.getvalue(), "")
        self.assertIn('"account_number": "00123"', output.getvalue())
        self.assertIn('"account_name": "Account 8010003134084 - NC"', output.getvalue())
        self.assertEqual(client.begin_create_analyzer.call_count, 1)
        self.assertEqual(client.begin_analyze_binary.call_count, 1)
        create_call = client.begin_create_analyzer.call_args
        self.assertEqual(create_call.args[0], "signature_card_analyzer_joint")
        joint_fields = create_call.args[1]["fieldSchema"]["fields"]
        self.assertIn("signing_authority", joint_fields)
        self.assertNotIn("authorized_signers", joint_fields)
        self.assertEqual(client.begin_analyze_binary.call_args.kwargs["analyzer_id"], "signature_card_analyzer_joint")

    def test_hyphenated_account_type_uses_underscore_analyzer_id(self):
        account_types = {"joint-account": self.account_types["joint"]}
        client = MagicMock()
        client.begin_analyze.return_value.result.return_value = AnalysisResult({"contents": []})
        with contextlib.redirect_stdout(io.StringIO()):
            result = dynamic_schema.process_document(
                client, "joint-account__Jane.pdf", account_types, set(),
                "https://example.com/card.pdf", "url"
            )

        self.assertEqual(result["account_type"], "joint-account")
        self.assertEqual(client.begin_create_analyzer.call_args.args[0], "signature_card_analyzer_joint_account")
        self.assertEqual(client.begin_analyze.call_args.kwargs["analyzer_id"], "signature_card_analyzer_joint_account")

    def test_directory_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            output = io.StringIO()
            with patch.object(sys, "argv", ["dynamic_schema.py", directory]), \
                    contextlib.redirect_stderr(output):
                exit_code = dynamic_schema.main()
        self.assertEqual(exit_code, 1)
        self.assertIn("Signature card file does not exist", output.getvalue())

    def test_no_path_processes_blob_urls_by_filename_type(self):
        client = MagicMock()
        client.begin_create_analyzer.return_value.result.return_value.as_dict.return_value = {"status": "ready"}
        client.begin_analyze.return_value.result.return_value = AnalysisResult({"contents": []})
        urls = [
            "https://example.blob.core.windows.net/testck/AL%20Association%20Organization%20Resolution%20joint.pdf?sig=secret1",
            "https://example.blob.core.windows.net/testck/Account%208010003134084%20-%20NC%20-%20Joint%20with%20Survivorship%20-%20Terafina%20business.pdf?sig=secret2",
            "https://example.blob.core.windows.net/testck/NC%20Joint%20W%20Survivorship%20BPM%20checking.pdf?sig=secret3",
        ]
        output = io.StringIO()
        with patch.object(sys, "argv", ["dynamic_schema.py"]), \
                patch.object(dynamic_schema, "get_cu_client", return_value=client), \
                patch.object(dynamic_schema, "list_blob_urls", return_value=urls), \
                contextlib.redirect_stdout(output):
            exit_code = dynamic_schema.main()

        self.assertEqual(exit_code, 0)
        self.assertEqual(client.begin_create_analyzer.call_count, 3)
        self.assertEqual(client.begin_analyze.call_count, 3)
        analyzer_ids = [call.kwargs["analyzer_id"] for call in client.begin_analyze.call_args_list]
        self.assertEqual(analyzer_ids, [
            "signature_card_analyzer_joint",
            "signature_card_analyzer_business",
            "signature_card_analyzer_checking",
        ])
        created_ids = [call.args[0] for call in client.begin_create_analyzer.call_args_list]
        self.assertEqual(created_ids, analyzer_ids)
        passed_urls = [call.kwargs["inputs"][0].url for call in client.begin_analyze.call_args_list]
        self.assertEqual(passed_urls, urls)
        self.assertNotIn("sig=secret", output.getvalue())


if __name__ == "__main__":
    unittest.main()