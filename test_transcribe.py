"""Offline regression tests. Run: python -m unittest -v test_transcribe.py

No real API calls. The optional SDK test uses httpx.MockTransport and a dummy key.
Set EGG_SLIP_SAMPLE_DIR to the supplied JPG directory to include the real scans.
"""

import contextlib
import asyncio
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from PIL import Image
import transcribe as t
import egg_slip_prompt as prompts


def response(text, finish="STOP", thought=None):
    parts = [NS(text=text, thought=False)]
    if thought:
        parts.insert(0, NS(text=thought, thought=True))
    return NS(candidates=[NS(finish_reason=finish, content=NS(parts=parts))],
              prompt_feedback=None, usage_metadata=NS(total_token_count=100), model_version="offline-fixture")


def transcript(sections=()):
    return "Species: TEST FIXTURE ONLY\nANNOTATIONS:\n" + "".join(
        f"{section}: TEST FIXTURE BACK\n" for section in sections if section != "FRONT"
    ) + "TRANSCRIPTION NOTES:"


PASTED_E15 = '''==================================================
ID: Accipiter_Cooperii_E15
============================

COLLECTION OF CARNEGIE MUSEUM, PITTSBURGH, PENNA.
Name: Accipiter cooperi
Locality: -
Date: -
Incubation: - Identification: -
Nest: -
One egg badly chipped and cracked
" " cracked
Fragment sent to R. Kahring, Inst. für Paläontologie, Berlin
9 May 1994
Set No.: - Collector: Frederic S. Webster
A.O.U. No.: 333
Set Mark: 333a FSW
No. of Eggs: 3
ANNOTATIONS:
(top left) 15
(bottom right) form A291 [3-14-32-1m]
TRANSCRIPTION NOTES:'''


class APIKeyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scripts = self.root / "Egg Slip Scanning" / "scripts"
        self.scripts.mkdir(parents=True)
        self.other = self.root / "Program Files" / "Microsoft VS Code"
        self.other.mkdir(parents=True)
        self.args = t.parse_args(["E15", "--csv", str(self.scripts.parent / "master.csv"),
                                  "--base-dir", str(self.scripts.parent / "Family")])
        contexts = contextlib.ExitStack()
        self.addCleanup(contexts.close)
        contexts.enter_context(patch.dict(os.environ, {}, clear=True))
        contexts.enter_context(patch.object(t, "__file__", str(self.scripts / "transcribe.py")))
        contexts.enter_context(patch.object(Path, "cwd", return_value=self.other))
        self.output = contexts.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def test_dotenv_beside_script_from_unrelated_vscode_directory(self):
        (self.scripts / ".env").write_text("GEMINI_API_KEY=offline-script-token\n", encoding="utf-8")
        self.assertEqual(t.load_api_key(self.args), "offline-script-token")
        self.assertIn(str(self.scripts / ".env"), self.output.getvalue())
        self.assertNotIn("offline-script-token", self.output.getvalue())

    def test_dotenv_in_project_root(self):
        (self.scripts.parent / ".env").write_text("GOOGLE_API_KEY=offline-root-token\n", encoding="utf-8")
        self.assertEqual(t.load_api_key(self.args), "offline-root-token")

    def test_dotenv_precedes_stale_environment_key(self):
        (self.scripts / ".env").write_text("GEMINI_API_KEY=offline-file-token", encoding="utf-8")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "offline-stale-token"}):
            self.assertEqual(t.load_api_key(self.args), "offline-file-token")

    def test_environment_fallback_and_blank_gemini_uses_google(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "  ", "GOOGLE_API_KEY": " offline-process-token "}):
            self.assertEqual(t.load_api_key(self.args), "offline-process-token")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "offline-gemini-token", "GOOGLE_API_KEY": "offline-google-token"}):
            self.assertEqual(t.load_api_key(self.args), "offline-gemini-token")

    def test_quotes_comments_export_bom_and_windows_encodings(self):
        path = self.scripts / ".env"
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            for value in ('"offline-dummy-token" # comment', "'offline-dummy-token'", "offline-dummy-token # comment"):
                with self.subTest(encoding=encoding, value=value):
                    path.write_text("# setup\nIGNORED=anything\nexport GEMINI_API_KEY = " + value + "\n", encoding=encoding)
                    self.assertEqual(t.load_api_key(self.args), "offline-dummy-token")
        self.assertNotIn("offline-dummy-token", self.output.getvalue())

    def test_script_dotenv_precedes_project_and_current_directory(self):
        for parent, token in ((self.other, "offline-cwd"), (self.scripts.parent, "offline-root"),
                              (self.scripts, "offline-script")):
            (parent / ".env").write_text("GEMINI_API_KEY=" + token, encoding="utf-8")
        self.assertEqual(t.load_api_key(self.args), "offline-script")

    def test_explicit_dotenv_and_missing_path(self):
        explicit = self.root / "config.env"
        explicit.write_text("GEMINI_API_KEY=offline-explicit-token", encoding="utf-8")
        (self.scripts / ".env").write_text("GEMINI_API_KEY=offline-default-token", encoding="utf-8")
        self.args.env_file = str(explicit)
        self.assertEqual(t.load_api_key(self.args), "offline-explicit-token")
        explicit.unlink()
        with self.assertRaisesRegex(ValueError, "--env-file"):
            t.load_api_key(self.args)

    def test_malformed_quote_error_never_contains_key(self):
        (self.scripts / ".env").write_text('GEMINI_API_KEY="offline-private-token', encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            t.load_api_key(self.args)
        self.assertNotIn("offline-private-token", str(caught.exception) + self.output.getvalue())

    def test_missing_or_empty_key_gives_setup_hint(self):
        self.assertEqual(t.load_api_key(self.args), "")
        self.assertIn(".env.txt", self.output.getvalue())
        (self.scripts / ".env").write_text('GEMINI_API_KEY=""\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no usable API key"):
            t.load_api_key(self.args)

    def test_api_key_assignment_and_bare_google_key(self):
        path = self.scripts / ".env"
        for content, expected in (("API_KEY=offline-assignment", "offline-assignment"),
                                  ("AQ.offline-dummy-token-for-testing", "AQ.offline-dummy-token-for-testing")):
            with self.subTest(form=content.split("=", 1)[0]):
                path.write_text(content, encoding="utf-8")
                self.assertEqual(t.load_api_key(self.args), expected)
                self.assertNotIn(expected, self.output.getvalue())

    def test_windows_hidden_txt_extension_has_specific_error(self):
        (self.scripts / ".env.txt").write_text("GEMINI_API_KEY=offline-hidden-extension", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"Rename the file to \.env") as caught:
            t.load_api_key(self.args)
        self.assertNotIn("offline-hidden-extension", str(caught.exception))

    def test_check_config_shows_version_and_script_without_reading_csv(self):
        (self.scripts / ".env").write_text("GEMINI_API_KEY=offline-config-token", encoding="utf-8")
        with patch.object(t, "load_database") as database, patch.object(t, "Transcriber") as transcriber:
            self.assertEqual(t.main(["--check-config"]), 0)
            database.assert_not_called()
            transcriber.assert_not_called()
        output = self.output.getvalue()
        self.assertIn(t.SCRIPT_VERSION, output)
        self.assertIn(str(self.scripts / "transcribe.py"), output)
        self.assertIn("No API request was sent", output)
        self.assertNotIn("offline-config-token", output)

    def test_missing_key_stops_without_manual_prompt(self):
        try:
            from google import genai
        except ImportError:
            self.skipTest("Install google-genai for client initialization verification")
        with patch.object(genai, "Client") as constructor, patch.object(t.getpass, "getpass") as prompt:
            with self.assertRaisesRegex(RuntimeError, "No API key loaded"):
                t.Transcriber(self.args).ensure_client()
            constructor.assert_not_called()
            prompt.assert_not_called()

    def test_unusable_dotenv_is_fatal_instead_of_repeating_for_every_card(self):
        try:
            from google import genai
        except ImportError:
            self.skipTest("Install google-genai for client initialization verification")
        (self.scripts / ".env").write_text("WRONG_NAME=offline-invalid-format", encoding="utf-8")
        with patch.object(genai, "Client") as constructor, patch.object(t.getpass, "getpass") as prompt:
            with self.assertRaisesRegex(RuntimeError, "API key setup error"):
                t.Transcriber(self.args).ensure_client()
            constructor.assert_not_called()
            prompt.assert_not_called()

    def test_ensure_client_uses_dotenv_without_prompting(self):
        try:
            from google import genai
        except ImportError:
            self.skipTest("Install google-genai for client initialization verification")
        (self.scripts / ".env").write_text("GEMINI_API_KEY=offline-init-token", encoding="utf-8")
        with patch.object(genai, "Client") as constructor, patch.object(t.getpass, "getpass") as prompt:
            engine = t.Transcriber(self.args)
            engine.ensure_client()
            engine.ensure_client()
            constructor.assert_called_once()
            self.assertEqual(constructor.call_args.kwargs["api_key"], "offline-init-token")
            self.assertFalse(constructor.call_args.kwargs["vertexai"])
            prompt.assert_not_called()

    def test_actual_sdk_uses_developer_endpoint_and_key_header_despite_environment(self):
        try:
            from google import genai
            import httpx
        except ImportError:
            self.skipTest("Install google-genai for the SDK transport test")
        (self.scripts / ".env").write_text("GEMINI_API_KEY=offline-header-token", encoding="utf-8")
        captured = []

        def handler(request):
            captured.append(request)
            return httpx.Response(200, json={"name": "models/" + t.MODEL})

        sync_http = httpx.Client(transport=httpx.MockTransport(handler))
        async_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addCleanup(sync_http.close)
        self.addCleanup(lambda: asyncio.run(async_http.aclose()))
        real_client = genai.Client

        def factory(**kwargs):
            kwargs["http_options"].update(httpx_client=sync_http, httpx_async_client=async_http)
            return real_client(**kwargs)

        with patch.dict(os.environ, {"GOOGLE_GENAI_USE_VERTEXAI": "true", "GOOGLE_GENAI_USE_ENTERPRISE": "true",
                                     "GOOGLE_GEMINI_BASE_URL": "https://wrong.invalid"}), \
                patch.object(genai, "Client", side_effect=factory):
            engine = t.Transcriber(self.args)
            self.addCleanup(engine.close)
            engine.ensure_client()
            engine.client.models.get(model=t.MODEL)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].url.host, "generativelanguage.googleapis.com")
        self.assertEqual(captured[0].headers["x-goog-api-key"], "offline-header-token")
        self.assertNotIn("authorization", captured[0].headers)

    def test_provider_selects_only_its_own_key_from_shared_dotenv(self):
        (self.scripts / ".env").write_text(
            "GEMINI_API_KEY=offline-google\nAPI_KEY=offline-legacy\nOPENAI_API_KEY=offline-openai\n")
        self.assertEqual(t.load_api_key(self.args), "offline-google")
        self.args.provider = "openai"
        self.assertEqual(t.load_api_key(self.args), "offline-openai")
        self.assertNotIn("offline-openai", self.output.getvalue())

    def test_openai_never_uses_generic_or_google_key(self):
        (self.scripts / ".env").write_text("GEMINI_API_KEY=offline-google\nAPI_KEY=offline-legacy\n")
        self.args.provider = "openai"
        self.assertEqual(t.load_api_key(self.args), "")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "offline-openai-env"}):
            self.assertEqual(t.load_api_key(self.args), "offline-openai-env")


class Clock:
    def __init__(self):
        self.now = 0.0
        self.delays = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        if seconds < 0:
            raise AssertionError("Negative sleep")
        self.delays.append(seconds)
        self.now += seconds


class FakeAPIError(Exception):
    def __init__(self, code, details=None, headers=None):
        super().__init__(f"HTTP {code}: offline fixture")
        self.code = code
        self.details = details or {}
        self.response = NS(headers=headers or {})


class FakeClient:
    def __init__(self, outcomes=(), clock=None):
        self.models = self
        self.outcomes = list(outcomes)
        self.calls = []
        self.starts = []
        self.clock = clock
        self.closed = False

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.clock:
            self.starts.append(self.clock.time())
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        labels = [part["text"].split("SECTION: ")[-1] for part in kwargs["contents"][0]["parts"]
                  if "text" in part and "\nSECTION: " in part["text"]]
        return response(transcript(labels))

    def close(self):
        self.closed = True


def openai_response(text, status="completed", reason=None):
    return NS(status=status, model="offline-openai-fixture", incomplete_details=NS(reason=reason),
              output=[NS(type="reasoning", summary=[NS(text="private thought fixture")]),
                      NS(type="message", content=[NS(type="output_text", text=text)])],
              usage=NS(input_tokens=100, output_tokens=60, total_tokens=160,
                       output_tokens_details=NS(reasoning_tokens=20)))


class FakeOpenAIClient:
    def __init__(self, outcomes):
        self.responses = self
        self.outcomes = list(outcomes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def close(self):
        pass


class ProfileAndQuotaTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.args = t.parse_args(["--quota-file", str(self.root / "usage.json")])

    def test_one_selector_applies_all_gemini_profile_defaults(self):
        expected = {"gemini-3.5-flash-lite": (15, 500, 180, 5),
                    "gemini-3.6-flash": (5, 20, 300, 3), "gemini-3.8-flash": (5, 20, 300, 3)}
        for model, values in expected.items():
            with self.subTest(model=model), patch.object(t, "MODEL", model):
                args = t.parse_args([])
                self.assertEqual((args.rpm, args.rpd, args.timeout, args.attempts), values)
                self.assertEqual(args.provider, "gemini")
                self.assertEqual(args.temperature, 1.0)
                if model == "gemini-3.5-flash-lite":
                    self.assertEqual(t.generation_config(args)["thinking_config"], {"thinking_level": "HIGH"})
                else:
                    self.assertNotIn("thinking_config", t.generation_config(args))
        args = t.parse_args(["--model", "gemini-3.8-flash"])
        self.assertEqual((args.rpm, args.rpd), (5, 20))

    def test_at_selects_full_strong_profile_and_validates_explicit_overrides(self):
        args = t.parse_args(["E4268@", "--model", "gpt-6-astra"])
        self.assertEqual(args.model, "gemini-3.8-flash")
        self.assertEqual(args.provider, "gemini")
        self.assertEqual((args.rpm, args.rpd, args.timeout, args.attempts), (5, 20, 300, 3))
        self.assertEqual(args.retry_base, 15)
        self.assertEqual(args.quota_timezone, "America/Los_Angeles")
        self.assertEqual(args.temperature, 1.0)
        self.assertEqual(args.thinking_levels, ("low", "medium", "high"))
        args = t.parse_args(["E4268@", "--temperature", "0.4", "--attempts", "1", "--timeout", "350"])
        self.assertEqual((args.temperature, args.attempts, args.timeout), (0.4, 1, 350))
        for options in (["--thinking-level", "minimal"], ["--reasoning-effort", "high"]):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                t.parse_args(["E4268@", *options])

    def test_supported_profile_temperatures_default_to_one_with_explicit_overrides(self):
        for model, profile in t.MODEL_PROFILES.items():
            with self.subTest(model=model):
                args = t.parse_args(["--model", model])
                config = t.generation_config(args)
                if profile.supports_temperature:
                    self.assertEqual(config["temperature"], 1.0)
                    self.assertEqual(t.parse_args(["--model", model, "--temperature", "0.4"]).temperature, 0.4)
                else:
                    self.assertNotIn("temperature", config)
                self.assertNotIn("temperature", t.generation_config(
                    t.parse_args(["--model", model, "--temperature", "auto"])))

    def test_explicit_overrides_and_new_profile_keep_own_provider_settings(self):
        model = "another-vision-model"
        profile = t.ModelProfile("openai", 2, 11, temperature=None, reasoning_effort="low", quota_timezone="UTC")
        with patch.dict(t.MODEL_PROFILES, {model: profile}):
            args = t.parse_args(["--model", model, "--rpm", "1", "--rpd", "7", "--timeout", "90"])
        self.assertEqual((args.provider, args.rpm, args.rpd, args.timeout), ("openai", 1, 7, 90))
        config = t.generation_config(args)
        self.assertEqual(config["reasoning"], {"effort": "low"})
        self.assertNotIn("temperature", config)
        self.assertNotIn("response_mime_type", config)
        self.assertIsNone(t.parse_args(["--rpd", "0"]).rpd)

    def test_unknown_model_and_incompatible_options_fail_locally(self):
        for options in (["--model", "unconfigured-model"], ["--rpd", "-1"], ["--rpm", "0"],
                        ["--model", "gemini-3.8-flash", "--thinking-level", "minimal"],
                        ["--reasoning-effort", "low"], ["--image-detail", "original"],
                        ["--model", "gpt-5.6-luna", "--thinking-level", "low"]):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    t.parse_args(options)
        config = t.generation_config(t.parse_args(["--model", "gemini-3.8-flash", "--thinking-level", "low"]))
        self.assertEqual(config["thinking_config"], {"thinking_level": "LOW"})

    def test_list_models_needs_no_key_or_dataset_and_writes_nothing(self):
        with patch.object(t, "load_api_key") as key, patch.object(t, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.main(["--list-models"]), 0)
        key.assert_not_called()
        run.assert_not_called()
        self.assertIn("gemini-3.8-flash: gemini; 5 RPM; 20 local RPD", output.getvalue())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_daily_count_survives_restart_and_is_separate_for_each_model(self):
        self.args.rpd = 2
        quota = t.DailyQuota(self.args)
        self.assertEqual(quota.update(), 1)
        self.assertEqual(t.DailyQuota(self.args).update(), 2)
        with self.assertRaises(t.QuotaReached):
            t.DailyQuota(self.args).update()
        self.args.model = "gemini-3.8-flash"
        self.assertEqual(t.DailyQuota(self.args).update(), 1)
        self.args.provider = "openai"
        self.assertEqual(t.DailyQuota(self.args).update(), 1)
        state = json.loads(Path(self.args.quota_file).read_text())
        self.assertEqual(len(state["models"]), 3)

    def test_pacific_reset_uses_midnight_with_summer_and_winter_offsets(self):
        self.args.rpd = 1
        for month, reset_hour in ((9, 7), (1, 8)):
            with self.subTest(month=month):
                self.args.quota_file = str(self.root / f"{month}.json")
                now = datetime(2026, month, 21, reset_hour - 1, 59, 59, tzinfo=timezone.utc)
                quota = t.DailyQuota(self.args, now=lambda: now)
                self.assertEqual(quota.update(), 1)
                with self.assertRaises(t.QuotaReached):
                    quota.update()
                now = datetime(2026, month, 21, reset_hour, tzinfo=timezone.utc)
                self.assertEqual(quota.update(), 1)

    def test_provider_daily_stop_persists_until_reset(self):
        now = datetime(2026, 9, 21, 18, tzinfo=timezone.utc)
        quota = t.DailyQuota(self.args, now=lambda: now)
        quota.update()
        quota.update(exhaust=True)
        with self.assertRaises(t.QuotaReached):
            t.DailyQuota(self.args, now=lambda: now).update()
        now = datetime(2026, 9, 22, 7, tzinfo=timezone.utc)
        self.assertEqual(quota.update(), 1)

    def test_damaged_counter_is_preserved_not_reset(self):
        path = Path(self.args.quota_file)
        for data in ('{broken', '{"version":99,"models":{}}',
                     '{"version":1,"models":{"x":{"date":"2026-09-21","attempts":-1,"exhausted":false}}}'):
            with self.subTest(data=data):
                path.write_text(data)
                with self.assertRaisesRegex(RuntimeError, "damaged"):
                    t.DailyQuota(self.args).update()
                self.assertEqual(path.read_text(), data)


class DatasetTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.family = self.root / "Family" / "Accipitridae"
        self.folder = self.family / "Accipiter_gentilis" / "JPEG"
        self.folder.mkdir(parents=True)
        self.csv = self.root / "master.csv"
        self.write_csv(["E4268", "E4927", "E186", "E187", "E001"])
        self.card_image("Accipiter_gentilis_E4268(B).jpg", "blue")
        self.card_image("Accipiter_gentilis_E4268(A).jpg", "red")
        self.card_image("Accipiter_gentilis_E4927.jpg", "green")
        self.args = t.parse_args(["Accipiter_gentilis", "--csv", str(self.csv), "--base-dir", str(self.root / "Family"),
                                  "--quota-file", str(self.root / "usage.json")])
        self.quiet = contextlib.redirect_stdout(io.StringIO())
        self.quiet.__enter__()
        self.addCleanup(self.quiet.__exit__, None, None, None)

    def write_csv(self, enums, extra=None):
        headers = ["catalogNumber", "Scientific Name", "Family", "Collector", "locality"]
        with self.csv.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=headers)
            writer.writeheader()
            for enum in enums:
                writer.writerow({"catalogNumber": enum, "Scientific Name": "Accipiter gentilis",
                                 "Family": "Accipitridae", "Collector": "Reference Collector",
                                 "locality": "Reference Locality"})
            if extra:
                writer.writerow(extra)

    def card_image(self, name, color="red"):
        path = self.folder / name
        with Image.new("RGB", (64, 40), color) as image:
            image.save(path, "JPEG")
        return path

    def db(self):
        return t.load_database(self.csv)

    def cards(self, allowed=None):
        return t.discover_cards(self.folder, allowed)[0]

    def engine(self, outcomes=()):
        clock = Clock()
        client = FakeClient(outcomes, clock)
        return t.Transcriber(self.args, client=client, clock=clock.time, sleep=clock.sleep), client, clock

    def use_profile(self, model, *options):
        self.args = t.parse_args(["Accipiter_gentilis", "--model", model, "--csv", str(self.csv),
                                  "--base-dir", str(self.root / "Family"),
                                  "--quota-file", str(self.root / "usage.json"), *options])

    def snapshot(self, include_usage=True):
        return {str(path.relative_to(self.root)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.root.rglob("*") if path.is_file()
                and (include_usage or not path.name.startswith("usage.json"))}

    def test_default_csv_is_drive_export_independent_of_launch_directory(self):
        with patch.object(Path, "cwd", return_value=self.root):
            self.assertEqual(t.parse_args([]).csv,
                r"G:\My Drive\Egg Slip Scanning\EggSlipReorganizationProject_FULL.xlsx - Full List.csv")
            self.assertEqual(Path(t.parse_args(["--csv", str(self.csv)]).csv), self.csv)

    def test_missing_csv_fields_case_blank_omission_and_remarks_cutoff(self):
        headers = ("Verify,,Family,genus,specificEpithet,infraspecificEpithet,Scientific Name,"
                   "Howard & Moore ,CatalogNumberText,CatalogNumberNumeric,Sequence No.,"
                   "previousIdentifications,Individual Count,catalogNumber,SORT by number,Scan Link,"
                   "Transcribed,Binder,country,stateProvince,county,locality,Accession No.,T No.,Sex,"
                   "Life Stage,Age Comment,Sex comments,Preparations,Disposition,RelatedCatalogedItems,"
                   "OtherCatalogNumbers,year,month,date collected m/d/y,MonthCollected,Collector,field No.,"
                   "Field Notes,continent,waterBody,Elev.,verbatimCoordinates,Decimal Latitude,Decimal Long.,"
                   "Datum,coordinateUncertaintyInMeters,georeferencedDate,georeferenceBy,georeferenceProtocol,"
                   "Georeference Sources,Georeference Remarks,typeStatus,Order,Subfamily,Remarks,"
                   "institutionCode,collectionCode,basisOfRecord,Date modified,island group,island").split(",")
        row = {name: f"value-{i}" for i, name in enumerate(headers)}
        row.update({"catalogNumber": "E001", "Scientific Name": "Accipiter gentilis", "Family": "Accipitridae",
                    "year": "1893", "month": "5", "date collected m/d/y": "30", "MonthCollected": "May",
                    "Sex": "  ", "Individual Count": "0", "Field Notes": "First line\nSecond line"})
        with self.csv.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader(); writer.writerow(row)
        block = t.missing_output_block("E001", self.db().by_enum["E001"])
        selected = [0, 1, 2, 6, 11, 12, 13, *range(18, 32), 34, 36, 37, 38, 55]
        expected = ["Case" if i == 1 else headers[i] for i in selected if headers[i] != "Sex"]
        actual = [line.split(":", 1)[0] for line in block.splitlines()[1:] if ":" in line]
        self.assertEqual(actual, expected)
        self.assertIn("CM001 (MISSING)", block)
        self.assertIn("Case: value-1", block)
        self.assertIn("Individual Count: 0", block)
        self.assertIn("date collected m/d/y: May 30, 1893", block)
        self.assertIn("Field Notes: First line\nSecond line", block)
        self.assertTrue(block.endswith("\n\n\n"))
        self.assertNotIn("basisOfRecord", block)
        self.assertNotIn("STATUS:", block)

    def test_missing_dates_preserve_partial_unusual_and_conflicting_values(self):
        cases = [(("1924", "6", "", "Jun"), "June 1924"),
                 (("1924", "", "", ""), "1924"),
                 (("", "6", "2", "Jun"), "June 2"),
                 (("", "", "", ""), ""),
                 (("1903", "4", "31", "Apr"), "April 31, 1903"),
                 (("1924", "", "", "June"), "June 1924"),
                 (("1924", "5", "2", "Jun"),
                  "year: 1924; month: 5; date collected m/d/y: 2; MonthCollected: Jun"),
                 (("1924", "", "2", ""), "year: 1924; date collected m/d/y: 2"),
                 (("", "", "", "Collector Unknown"), "MonthCollected: Collector Unknown")]
        for values, expected in cases:
            with self.subTest(values=values):
                row = dict(zip(("year", "month", "date collected m/d/y", "MonthCollected"), values))
                self.assertEqual(t.missing_collection_date(row), expected)

    def test_missing_only_report_needs_no_key_api_quota_or_journal(self):
        self.args.target = "E001"
        self.args.no_csv_hints = True
        before = self.snapshot()
        with patch.object(t, "load_api_key", side_effect=AssertionError("key lookup")), \
                patch.object(t, "Journal", side_effect=AssertionError("cache access")):
            self.assertEqual(t.run(self.args), 0)
        after = self.snapshot()
        self.assertEqual({key: after[key] for key in before}, before)
        added = set(after) - set(before)
        self.assertEqual(len(added), 1)
        report = (self.root / added.pop()).read_text(encoding="utf-8")
        self.assertIn("CM001 (MISSING)", report)
        self.assertIn("Collector: Reference Collector", report)
        self.assertIn("RUN: 0 calls", report)
        self.assertNotIn("CM186", report)

    def test_missing_species_folder_searches_family_and_annotates_shared_slip(self):
        self.write_csv(["E186", "E187", "E001"])
        alternate = self.family / "Buteo" / "Buteo_jamaicensis" / "JPEG"
        alternate.mkdir(parents=True)
        for path in self.folder.iterdir():
            path.unlink()
        self.folder.rmdir()
        self.folder.parent.rmdir()
        for name in ("Buteo_jamaicensis_E186_E187(B).jpg", "Buteo_jamaicensis_E186_E187(A).jpg",
                     "Buteo_jamaicensis_E1.jpg", "Buteo_jamaicensis_Uncatalogued01.jpg"):
            with Image.new("RGB", (64, 40)) as image:
                image.save(alternate / name, "JPEG")
        engine, client, _ = self.engine([response(
            "Species: TEST FIXTURE ONLY\nANNOTATIONS:\nSource annotation\n"
            "BACK OF SLIP: Back text\nTRANSCRIPTION NOTES:")])
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 1)
        report = next(self.family.glob("Accipiter_gentilis_transcriptions_*.txt")).read_text()
        self.assertIn("CM001 (MISSING)", report)
        self.assertIn("CM186=", report)
        self.assertIn("CM187=", report)
        self.assertIn("FILES: Buteo_jamaicensis_E186_E187(A).jpg; Buteo_jamaicensis_E186_E187(B).jpg", report)
        self.assertIn("ANNOTATIONS:\nCollection note (scan location): Found in "
                      "Accipitridae/Buteo/Buteo_jamaicensis/JPEG. The CSV lists Accipiter gentilis "
                      "in Accipitridae.\nSource annotation", report)
        self.assertNotIn("Uncatalogued01", report)
        journal = next(self.family.glob("*_cache.jsonl"))
        self.assertNotIn("Collection note (scan location)", journal.read_text())
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(client.calls, [])
        self.assertTrue(any("STATUS: OK (reused)" in p.read_text() and
                            "Collection note (scan location)" in p.read_text()
                            for p in self.family.glob("*.txt")))

    def test_missing_species_folder_uses_csv_with_no_match_in_its_family(self):
        folder = self.root / "Family" / "OtherFamily" / "Buteo_jamaicensis" / "JPEG"
        folder.mkdir(parents=True)
        path = self.card_image("Buteo_jamaicensis_E001.jpg")
        path.rename(folder / path.name)
        for path in self.folder.iterdir():
            path.unlink()
        self.folder.rmdir()
        self.args.target = "E001"
        with patch.object(t, "load_api_key", side_effect=AssertionError("key lookup")), \
                patch.object(t, "Journal", side_effect=AssertionError("cache access")):
            self.assertEqual(t.run(self.args), 0)
        report = next(self.family.glob("*.txt")).read_text()
        self.assertIn("CM001 (MISSING)", report)
        self.assertIn("RUN: 0 calls", report)

    def test_rejected_or_ambiguous_family_matches_do_not_use_the_csv(self):
        first = self.family / "Buteo_jamaicensis" / "JPEG"
        second = self.family / "Buteo_platypterus" / "JPEG"
        first.mkdir(parents=True)
        second.mkdir(parents=True)
        bad = first / "Buteo_jamaicensis_E001(WRONG).jpg"
        bad.touch()
        self.args.target = "E001"
        for ambiguous in (False, True):
            if ambiguous:
                bad.rename(first / "Buteo_jamaicensis_E001(A).jpg")
                (second / "Buteo_platypterus_E001(B).jpg").touch()
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(t.run(self.args), 1)
            self.assertIn("more than one folder" if ambiguous else "Unrecognized side suffix", output.getvalue())
            self.assertNotIn("MISSING (CSV data)", output.getvalue())
            self.assertFalse(list(self.family.glob("*.txt")))

    def test_unreadable_family_search_is_not_csv_fallback(self):
        self.args.target = "E001"
        with patch.object(t, "family_scan_index", side_effect=PermissionError("access denied")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args), 1)
        self.assertIn("access denied", output.getvalue())
        self.assertFalse(list(self.family.glob("*.txt")))

    def test_missing_records_join_species_report_in_order_before_uncatalogued(self):
        self.card_image("Accipiter_gentilis_Uncatalogued01.jpg")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 3)
        report = next(self.family.glob("*_transcriptions_*.txt")).read_text()
        labels = ["CM001 (MISSING)", "CM186 (MISSING)", "CM187 (MISSING)", "CM4268=", "CM4927=",
                  "ID: Accipiter_gentilis_Uncatalogued01"]
        positions = [report.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        journal = next(self.family.glob("*_cache.jsonl")).read_text()
        self.assertNotIn("MISSING", journal)
        self.assertNotIn('"E001"', journal)

    def test_missing_selection_shared_back_and_rejected_scans_are_not_missing(self):
        self.card_image("Accipiter_gentilis_E186_E187(B).jpg")
        self.card_image("Accipiter_gentilis_E001(WRONG).jpg")
        missing = t.missing_catalogue_numbers(self.folder, self.db(), "Accipiter_gentilis", None)
        self.assertEqual(missing, set())
        self.card_image("Accipiter_gentilis_E4927(A).jpg")
        self.args.target = "E4927"
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(client.calls, [])
        self.assertFalse(list(self.family.glob("*.txt")))

    def test_missing_row_range_excludes_unselected_records(self):
        self.args.target = "4-4"  # E186 only.
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(client.calls, [])
        report = next(self.family.glob("*.txt")).read_text()
        self.assertIn("CM186 (MISSING)", report)
        for excluded in ("CM187", "CM001", "CM4268", "CM4927"):
            self.assertNotIn(excluded, report)

    def test_missing_console_and_dry_run_are_read_only(self):
        before = self.snapshot()
        for target, dry in (("E001*", False), ("E001", True), ("E001!", True)):
            self.args.target, self.args.dry_run = target, dry
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(t.run(self.args), 0)
            self.assertIn("CM001 (MISSING)", output.getvalue())
            self.assertEqual(self.snapshot(), before)

    def test_missing_duplicate_rows_refresh_and_new_scan_is_transcribed(self):
        self.args.target = "E001"
        extra = {"catalogNumber": "E001", "Scientific Name": "Accipiter gentilis", "Family": "Accipitridae",
                 "Collector": "Second Collector"}
        self.write_csv(["E001"], extra)
        self.assertEqual(t.run(self.args), 0)
        report = next(self.family.glob("*.txt")).read_text()
        self.assertEqual(report.count("CM001 (MISSING)"), 2)
        self.assertIn("Collector: Second Collector", report)
        self.write_csv(["E001"], {**extra, "Collector": "Updated Collector"})
        self.assertEqual(t.run(self.args), 0)
        self.assertTrue(any("Updated Collector" in p.read_text() for p in self.family.glob("*.txt")))
        self.card_image("Accipiter_gentilis_E001.jpg")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(list(self.family.glob("*_cache.jsonl"))), 1)

    def test_missing_does_not_fill_entire_catalogue_in_test_mode(self):
        self.args.target = "tests"
        self.args.test_input_dir = str(self.folder)
        self.args.test_output_dir = str(self.root / "test-output")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 2)
        report = next((self.root / "test-output").glob("*.txt")).read_text()
        self.assertNotIn("(MISSING)", report)

    def test_usage_counts_rejected_responses_and_service_retries(self):
        card = self.cards({"E4927"})[0]
        bad, good = response("bad format"), response(transcript())
        for item in (bad, good):
            item.usage_metadata = NS(prompt_token_count=100, candidates_token_count=40,
                                     thoughts_token_count=20, total_token_count=160)
        engine, client, _ = self.engine([FakeAPIError(503), bad, good])
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(engine.requests, 3)
        self.assertEqual(len(result["call_usage"]), 3)
        self.assertIsNone(result["call_usage"][0]["cost_usd"])
        self.assertAlmostEqual(result["call_usage"][1]["cost_usd"], 0.00018)
        self.assertIn("320 known tokens", t.token_usage.summary(engine.call_usage))
        self.assertIn("unknown (1 call(s))", t.token_usage.summary(engine.call_usage))
        self.assertIn("(2/3 calls", t.token_usage.averages(engine.call_usage))

    def test_openai_incomplete_response_usage_is_saved_before_validation(self):
        self.use_profile("gpt-5.6-luna")
        card = self.cards({"E4927"})[0]
        client = FakeOpenAIClient([openai_response("partial", "incomplete", "max_output_tokens")])
        clock = Clock()
        engine = t.Transcriber(self.args, client, clock.time, clock.sleep)
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["text"], "partial")
        call = result["call_usage"][0]
        self.assertEqual(call["usage"]["output"], 40)
        self.assertEqual(call["usage"]["reasoning"], 20)
        self.assertEqual(call["usage"]["total"], 160)
        self.assertAlmostEqual(call["cost_usd"], 0.000092)

    def test_compact_header_and_legacy_cached_usage(self):
        card = self.cards({"E4927"})[0]
        result = dict(status="review", model="gemini-3.5-flash-lite", text="body",
                      warnings=["2 bracketed uncertain reading(s).", "Transcription notes are present."],
                      usage=dict(prompt_token_count=3104, candidates_token_count=812,
                                 thoughts_token_count=441, total_token_count=4357))
        block = t.output_block(card, result, cached=True)
        expected = ("STATUS: REVIEW (reused)\n"
                    "REVIEW: 2 bracketed passage(s)\n"
                    "FILES: Accipiter_gentilis_E4927.jpg\n"
                    "MODEL: gemini-3.5-flash-lite\n"
                    "TOKENS: 3,104 in | 812 out | 441 think | 4,357 total |  unknown\n")
        self.assertIn(expected, block)
        self.assertEqual(block.count("REVIEW:"), 1)
        result["call_usage"] = [dict(usage=dict(input=2864, output=306, reasoning=0, total=3170),
                                     cost_usd=0.0016242)]
        block = t.output_block(card, result)
        self.assertIn("TOKENS: 2,864 in | 306 out | 0 think | 3,170 total |  $0.0016\n", block)
        self.assertNotIn("COST:", block)
        self.assertNotIn("estimated USD", block)
        self.assertTrue(block.endswith("body\n\n\n"))

    def test_visual_review_header_keeps_source_and_report_spacing(self):
        card = self.cards({"E4927"})[0]
        body = "Name: Finch\nANNOTATIONS:\nTRANSCRIPTION NOTES:"
        result = dict(status="ok", text=body)
        block = t.output_block(card, result, review_date="2026-12-28")
        self.assertIn("FILES: Accipiter_gentilis_E4927.jpg\nTranscribed on: 2026-12-28\n", block)
        self.assertNotIn("Program version:", block)
        self.assertTrue(block.endswith("=" * 50 + "\n" + body + "\n\n\n"))
        self.assertNotIn("Transcribed on:", t.output_block(card, result))
        with self.assertRaises(ValueError):
            t.output_block(card, result, cached=True, review_date="2026-12-28")

    def test_shared_field_lines_and_missing_colons_are_accepted_without_retry(self):
        card = self.cards({"E4927"})[0]
        body = ("Name Finch\nNo. of eggs in set 5 Set mark 378 A\n"
                "Identity Sure Incubation fresh\nANNOTATIONS:\nTRANSCRIPTION NOTES:")
        engine, client, _ = self.engine([response(body)])
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], body)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(engine.requests, 1)

    def test_back_field_layout_and_annotation_prose_do_not_trigger_review(self):
        card = self.cards({"E4268"})[0]
        body = ("Name: Finch\nIdentity: Sure\nIncubation: fresh\nANNOTATIONS:\n"
                "Name copied\nIdentity Sure Incubation fresh\nDate yesterday\n"
                "BACK OF SLIP:\nName Finch\nIdentity Sure Incubation fresh\nDate 1/1/20\n"
                "ANNOTATIONS:\nCollected by another person on the reverse\nTRANSCRIPTION NOTES:")
        text, warnings, _ = t.validate_response(response(body), card)
        self.assertEqual(text, body)
        self.assertEqual(warnings, [])

    def test_multiline_measurements_and_unlabelled_narratives_are_accepted(self):
        examples = (
            "Name: Finch\nSet mark: att\n5/36\nMC\nIncubation: Trace of red\none infertile",
            "Name: Finch\nNest: Diameter: Inside: 7 inches; Outside: 24 inches\n"
            "Depth: Inside: 3 inches; Outside: 12 inches\nDate: 25. V. 1935",
            "Nest: 4' up. Incubation unknown to the writer.\n"
            "Identity: Bird on nest\nDate: 25. V. 1935",
            "Collected by a friend on a journey.\nDate uncertain.\nSent to the museum.",
        )
        for narrative in examples:
            with self.subTest(body=narrative):
                body = narrative + "\nANNOTATIONS:\nTRANSCRIPTION NOTES:"
                text, warnings, _ = t.validate_response(response(body), self.cards({"E4927"})[0])
                self.assertEqual(text, body)
                self.assertEqual(warnings, [])

    def test_printed_form_codes_are_preserved_without_review_or_retry(self):
        card = self.cards({"E4927"})[0]
        for code in ("form A291 [3-14-32-1m]", "Form A291 [9-28-33-2m]",
                     "form \u25b2291 [3-14-32-1m]", "FORM 291 [3 - 14 - 32 - 1m]"):
            with self.subTest(code=code):
                body = transcript().replace("ANNOTATIONS:", "ANNOTATIONS:\nBottom margin: " + code)
                engine, client, _ = self.engine([response(body)])
                result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["text"], body)
                self.assertEqual(result["warnings"], [])
                self.assertEqual(len(client.calls), 1)

    def test_form_code_exemption_keeps_genuine_uncertainty_and_other_brackets(self):
        card = self.cards({"E4927"})[0]
        for passage in ("Signature: [illegible]", "form A291 [illegible number]",
                        "form A291 [3-14-32-?m]", "Date: [3-14-32-1m]",
                        "form A291: date [1928]", "form [A291] [3-14-32-1m]"):
            with self.subTest(passage=passage):
                body = transcript().replace("ANNOTATIONS:",
                    "ANNOTATIONS:\nform A291 [3-14-32-1m]\n" + passage)
                text, warnings, _ = t.validate_response(response(body), card)
                count = 2 if passage.startswith("form [A291]") else 1
                self.assertEqual(text, body)
                self.assertEqual(warnings, [f"{count} bracketed passage(s)."])

    def test_bracket_count_does_not_claim_source_brackets_are_uncertainty(self):
        card = self.cards({"E4927"})[0]
        body = transcript().replace("TEST FIXTURE ONLY", "Finch [uncertain]")
        body = body.replace("ANNOTATIONS:", "ANNOTATIONS:\nForm A [123]. Signature [illegible].")
        text, warnings, _ = t.validate_response(response(body), card)
        self.assertEqual(text, body)
        self.assertIn("3 bracketed passage(s).", warnings)
        self.assertNotIn("uncertain reading", t.review_line(warnings))
        self.assertEqual(t.review_line(["2 bracketed uncertain reading(s)."]),
                         "REVIEW: 2 bracketed passage(s)")

    def test_cached_layout_and_form_warnings_are_removed_without_rewriting_history(self):
        path = self.root / "legacy_review.jsonl"
        body = ("Name Finch\nIdentity Sure Incubation fresh\nDate 1/1/20\n"
                "ANNOTATIONS:\nform A291 [3-14-32-1m]\nTRANSCRIPTION NOTES:")
        old_warnings = ["Format: 3 field line(s) may be missing a label colon.",
                        "Format: 1 line(s) may merge separate labelled fields.",
                        "1 bracketed passage(s)."]
        original = dict(key="legacy", cache_version=t.CACHE_VERSION, status="review", text=body,
                        warnings=old_warnings, saved_at=datetime.now(timezone.utc).isoformat(),
                        request_metadata={"script_version": "old", "prompt_sha256": "original"})
        with t.Journal(path) as journal:
            journal.append(original)
            saved = path.read_bytes()
            for _ in range(2):
                result = journal.reusable("legacy")
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["text"], body)
                self.assertEqual(result["warnings"], [])
                self.assertEqual(result["request_metadata"], original["request_metadata"])
            self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(original["warnings"], old_warnings)

    def test_cached_form_exemption_preserves_other_review_reasons_and_notes(self):
        path = self.root / "mixed_review.jsonl"
        body = ("Name [uncertain]\nANNOTATIONS:\nform A291 [3-14-32-1m]\n"
                "TRANSCRIPTION NOTES:\nLower edge obscures the locality.")
        original = dict(key="mixed", cache_version=t.CACHE_VERSION, status="review", text=body,
                        warnings=["2 bracketed uncertain reading(s).", "Transcription notes are present.",
                                  "Missing side.", "Format: unexpected custom issue."],
                        saved_at=datetime.now(timezone.utc).isoformat())
        with t.Journal(path) as journal:
            journal.append(original)
            saved = path.read_bytes()
            result = journal.reusable("mixed")
            self.assertEqual(result["status"], "review")
            self.assertEqual(result["text"], body)
            self.assertCountEqual(result["warnings"], ["1 bracketed passage(s).",
                "Missing side.", "Format: unexpected custom issue."])
            self.assertEqual(journal.reusable("mixed"), result)
            self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(original["warnings"][0], "2 bracketed uncertain reading(s).")

    def test_request_metadata_is_checkpointed_and_preserved_on_reuse(self):
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        path = next(self.family.glob("*_cache.jsonl"))
        before = path.read_bytes()
        entries = [json.loads(line) for line in before.splitlines()]
        cards = {card.base_id: card for card in self.cards()}
        for entry, call in zip(entries, client.calls):
            prompt = prompts.build_prompt(cards[entry["base_id"]], self.db(), True)
            metadata = entry["request_metadata"]
            self.assertEqual(metadata["prompt_sha256"], hashlib.sha256(prompt.encode("utf-8")).hexdigest())
            self.assertEqual(metadata["input_sha256"], entry["key"])
            self.assertEqual(metadata["generation"], call["config"])
            self.assertEqual(metadata["max_edge"], self.args.max_edge)
            self.assertEqual(metadata["csv_hints"], True)
            self.assertNotIn("Reference Collector", json.dumps(metadata))
        with patch.object(t, "SCRIPT_VERSION", "future-build"), patch.object(prompts, "PROMPT_VERSION", "future-label"):
            engine, client, _ = self.engine()
            self.assertEqual(t.run(self.args, engine), 0)
            self.assertEqual(client.calls, [])
        self.assertEqual(path.read_bytes(), before)
        for report in self.family.glob("*_transcriptions_*.txt"):
            body = report.read_text(encoding="utf-8")
            self.assertIn("PROMPT SHA256: " + entries[0]["request_metadata"]["prompt_sha256"], body)
            self.assertIn('"temperature": 1.0', body)
            self.assertIn("MODEL VERSION: offline-fixture", body)
            self.assertNotIn("future-build", body)
            self.assertNotIn("future-label", body)

    def test_sample_failed_result_keeps_provenance_without_a_journal(self):
        self.sample_args()
        self.args.target = "tests"
        engine, client, _ = self.engine([response("incomplete transcription")] * 4)
        with patch.object(t, "Journal", side_effect=AssertionError("test must not touch cache")):
            self.assertEqual(t.run(self.args, engine), 1)
        report = next((self.root / "outputs").glob("*.txt")).read_text(encoding="utf-8")
        self.assertIn("SAVED RESPONSE", report)
        self.assertIn("incomplete transcription", report)
        self.assertEqual(report.count("PROMPT SHA256:"), 2)
        self.assertEqual(report.count("INPUT SHA256:"), 2)
        self.assertEqual(report.count("MODEL VERSION: unavailable"), 2)

    def test_request_metadata_records_provider_image_settings_and_hint_flag(self):
        self.use_profile("gpt-6-astra", "--no-csv-hints", "--max-edge", "1200", "--image-detail", "high")
        metadata = t.request_metadata("source prompt", self.args, "input-hash")
        self.assertEqual(metadata["image_detail"], "high")
        self.assertEqual(metadata["max_edge"], 1200)
        self.assertFalse(metadata["csv_hints"])
        self.assertNotIn("temperature", metadata["generation"])
        result = dict(status="ok", text="body", request_metadata=metadata)
        block = t.output_block(self.cards()[0], result)
        self.assertIn("MODEL VERSION: unavailable", block)
        self.assertNotIn("MODEL VERSION:", t.output_block(self.cards()[0], dict(status="ok", text="body")))

    def test_usage_footer_does_not_charge_reused_cards(self):
        engine, _, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        first = next(self.family.glob("*_transcriptions_*.txt"))
        self.assertIn("RUN: 2 calls | 200 tokens", first.read_text())
        entries = [json.loads(line) for line in next(self.family.glob("*_cache.jsonl")).read_text().splitlines()]
        self.assertEqual(len(entries[0]["call_usage"]), 1)
        second_engine, _, _ = self.engine()
        self.assertEqual(t.run(self.args, second_engine), 0)
        second = next(path for path in self.family.glob("*_transcriptions_*.txt") if path != first)
        self.assertIn("STATUS: OK (reused)", second.read_text())
        self.assertNotIn("COST:", second.read_text())
        self.assertTrue(second.read_text().endswith("RUN: 0 calls | 0 tokens | $0.00\n"))
        self.assertEqual(second_engine.call_usage, [])

    def test_report_footer_counts_only_calls_in_that_file(self):
        handle = io.StringIO()
        calls = [dict(usage=dict(input=10, output=20, reasoning=0, total=30), cost_usd=0.01),
                 dict(usage=dict(input=20, output=40, reasoning=0, total=60), cost_usd=0.02)]
        with patch.object(t, "durable_write", side_effect=lambda stream, text: stream.write(text)):
            t.write_usage_footer(handle, NS(call_usage=calls), 1)
        self.assertTrue(handle.getvalue().endswith("RUN: 1 calls | 60 tokens | $0.02\n"))

    def test_front_back_order_is_deterministic(self):
        card = self.cards({"E4268"})[0]
        self.assertEqual([path.name for path in card.paths],
                         ["Accipiter_gentilis_E4268(A).jpg", "Accipiter_gentilis_E4268(B).jpg"])
        self.assertEqual(card.sections, ("FRONT", "BACK OF SLIP"))

    def test_multi_enum_can_be_selected_by_second_number_once(self):
        self.card_image("Accipiter_gentilis_E186_E187.jpg")
        cards, issues, missing = t.discover_cards(self.folder, {"E187", "E186"})
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].enums, ("E186", "E187"))
        self.assertEqual(issues, [])
        self.assertEqual(missing, set())
        self.assertEqual(len(self.cards({"E187"})), 1)
        self.assertEqual(len(self.cards({"E18"})), 0)

    def test_leading_zero_catalogue_number_is_not_rewritten(self):
        self.card_image("Accipiter_gentilis_E001.jpg")
        card = self.cards({"E001"})[0]
        self.assertEqual(card.enums, ("E001",))
        self.assertIn('"catalogNumber": "E001"', prompts.build_prompt(card, self.db(), True))

    def test_numeric_sides_have_numeric_order_and_gap_warning(self):
        for suffix in (10, 2, 1):
            self.card_image(f"Accipiter_gentilis_E186({suffix}).jpg")
        card = self.cards({"E186"})[0]
        self.assertEqual([path.stem.rsplit("(", 1)[-1] for path in card.paths], ["1)", "2)", "10)"])
        self.assertEqual(card.sections, ("FRONT", "BACK OF SLIP", "BACK OF SLIP 2"))
        self.assertTrue(card.warnings)

    def test_ambiguous_duplicate_front_is_not_submitted(self):
        self.card_image("Accipiter_gentilis_E4268.jpg")
        cards, issues, missing = t.discover_cards(self.folder, {"E4268"})
        self.assertEqual(cards, [])
        self.assertIn("duplicate side", issues[0])
        self.assertEqual(missing, {"E4268"})

    def test_back_only_is_not_labelled_front(self):
        self.card_image("Accipiter_gentilis_E186(B).jpg")
        card = self.cards({"E186"})[0]
        self.assertEqual(card.sections, ("BACK OF SLIP",))
        self.assertIn("Front image is missing", card.warnings[0])

    def test_case_insensitive_jpeg_and_alternate_side_suffixes(self):
        self.card_image("Accipiter_gentilis_E186-B-.JPEG")
        self.card_image("Accipiter_gentilis_E186-A-.JPG")
        self.assertEqual(self.cards({"E186"})[0].sections, ("FRONT", "BACK OF SLIP"))

    def test_bad_filename_is_reported(self):
        self.card_image("Accipiter_gentilis_E187_typo.jpg")
        _, issues, missing = t.discover_cards(self.folder, {"E187"})
        self.assertIn("Unrecognized JPEG filename", issues[0])
        self.assertEqual(missing, {"E187"})

    def test_uncatalogued_examples_pair_and_sort_after_numbered_cards(self):
        for number in (10, 2, 1):
            for side in ("B", "A"):
                self.card_image(f"Falco_mexicanus_Uncatalogued{number:02}({side}).jpg")
        cards, issues, missing = t.discover_cards(self.folder, None)
        self.assertEqual(issues, [])
        self.assertEqual(missing, set())
        self.assertEqual([c.enums for c in cards[:2]], [("E4268",), ("E4927",)])
        unnumbered = cards[2:]
        self.assertEqual([c.base_id for c in unnumbered],
                         [f"Falco_mexicanus_Uncatalogued{n:02}" for n in (1, 2, 10)])
        for card in unnumbered:
            self.assertEqual(card.enums, ())
            self.assertEqual(card.sections, ("FRONT", "BACK OF SLIP"))
            self.assertTrue(card.paths[0].name.endswith("(A).jpg"))
            prompt = prompts.build_prompt(card, self.db(), True)
            self.assertNotIn("CATALOGUE REFERENCE HINTS", prompt)
            self.assertNotIn("Reference Collector", prompt)
            block = t.output_block(card, {"status": "ok", "text": transcript(card.sections)})
            banners = [line for line in block.splitlines() if line.startswith("=") and line.strip("=")]
            self.assertEqual([line.strip("=") for line in banners], [p.name for p in card.paths])
            self.assertNotIn("CM", "\n".join(banners))
            self.assertTrue(block.endswith("\n\n\n"))

    def test_uncatalogued_spelling_variants_and_front_only(self):
        for name in ("Accipiter_gentilis_Uncatalogued.jpg",
                     "Accipiter_gentilis_Uncataloged_02(A).JPEG",
                     "Accipiter_gentilis_Uncataloged_02(B).JPEG",
                     "Accipiter_gentilis_UNCATALOGUED03-A-.jpg",
                     "Accipiter_gentilis_UNCATALOGUED03-B-.jpg"):
            self.card_image(name)
        cards, issues, _ = t.discover_cards(self.folder, None)
        self.assertEqual(issues, [])
        uncatalogued = [card for card in cards if not card.enums]
        self.assertEqual(len(uncatalogued), 3)
        self.assertEqual(sorted(len(c.paths) for c in uncatalogued), [1, 2, 2])
        single = next(card for card in uncatalogued if len(card.paths) == 1)
        self.assertEqual(single.sections, ("FRONT",))
        self.assertEqual(single.warnings, [])

    def test_uncatalogued_duplicate_sides_rejected_and_back_only_warned(self):
        for name in ("Falco_mexicanus_Uncatalogued01.jpg",
                     "Falco_mexicanus_Uncatalogued01(A).jpg",
                     "Falco_mexicanus_Uncatalogued02(B).jpg"):
            self.card_image(name)
        cards, issues, _ = t.discover_cards(self.folder, None)
        uncatalogued = [card for card in cards if not card.enums]
        self.assertEqual(len(uncatalogued), 1)
        self.assertTrue(any("duplicate side" in item for item in issues))
        self.assertEqual(uncatalogued[0].sections, ("BACK OF SLIP",))
        self.assertTrue(any("Front image is missing" in w for w in uncatalogued[0].warnings))

    def test_reported_exchanged_filenames_are_paired_and_discovered(self):
        for name in ("Accipiter_Cooperii_E3024(B)_exchanged.jpg",
                     "Accipiter_Cooperii_E3024(A)_exchanged.jpg",
                     "Accipiter_Cooperii_E4314_exchanged.jpg"):
            self.card_image(name)
        cards, issues, missing = t.discover_cards(self.folder, {"E3024", "E4314"})
        self.assertEqual([card.base_id for card in cards], ["Accipiter_Cooperii_E3024", "Accipiter_Cooperii_E4314"])
        self.assertEqual([card.sections for card in cards], [("FRONT", "BACK OF SLIP"), ("FRONT",)])
        self.assertEqual(issues, [])
        self.assertEqual(missing, set())

    def test_shared_exchanged_card_matches_second_number(self):
        for side in ("B", "A"):
            self.card_image(f"Accipiter_gentilis_E186_E187({side})_EXCHANGED.JPEG")
        card = self.cards({"E187"})[0]
        self.assertEqual(card.enums, ("E186", "E187"))
        self.assertEqual(card.sections, ("FRONT", "BACK OF SLIP"))

    def test_exchanged_tag_cannot_hide_duplicate_front(self):
        self.card_image("Accipiter_gentilis_E4927_exchanged.jpg")
        cards, issues, missing = t.discover_cards(self.folder, {"E4927"})
        self.assertEqual(cards, [])
        self.assertTrue(any("duplicate side" in issue for issue in issues))
        self.assertEqual(missing, {"E4927"})

    def test_csv_row_range_uses_sheet_row_numbers(self):
        targets, console = t.select_targets(self.db(), "2-3")
        self.assertEqual(targets, {"Accipiter_gentilis": {"E4268", "E4927"}})
        self.assertFalse(console)

    def test_species_terminal_period_routes_without_changing_source(self):
        with self.csv.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=["catalogNumber", "Scientific Name", "Family"])
            writer.writeheader()
            for scientific_name in ("Serinus sp.", "Serinus sp"):
                writer.writerow({"catalogNumber": "E2573", "Scientific Name": scientific_name,
                                 "Family": "Fringillidae"})
        original = self.csv.read_bytes()
        db = self.db()
        self.assertEqual(db.families, {"Serinus_sp": {"Fringillidae"}})
        self.assertEqual(t.select_targets(db, "2-3"), ({"Serinus_sp": {"E2573"}}, False))
        self.assertEqual(t.select_targets(db, "E2573"), ({"Serinus_sp": {"E2573"}}, False))
        for target in ("Serinus sp.", "Serinus_sp.", "Serinus sp", "serinus_SP"):
            with self.subTest(target=target):
                self.assertEqual(t.select_targets(db, target), ({"Serinus_sp": None}, False))
        card = t.Card("Serinus_sp_E2573", ("E2573",), (Path("Serinus_sp_E2573.jpg"),), ("FRONT",))
        self.assertIn('"Scientific Name": "Serinus sp."', prompts.build_prompt(card, db, True))
        self.assertEqual(db.by_row[2]["Scientific Name"], "Serinus sp.")
        self.assertEqual(self.csv.read_bytes(), original)

    def test_species_terminal_period_resolves_both_layouts(self):
        self.write_csv([], {"catalogNumber": "E2573", "Scientific Name": "Serinus sp.",
                            "Family": "Fringillidae"})
        db = self.db()
        species = t.enum_species(db, "E2573")
        for nested in (False, True):
            with self.subTest(nested=nested):
                root = self.root / str(nested)
                family = root / "Fringillidae"
                parent = family / "Serinus" if nested else family
                folder = parent / "Serinus_sp" / "JPEG"
                folder.mkdir(parents=True)
                self.assertEqual(t.resolve_folders(root, db, species), (family, folder))

    def test_species_period_normalization_retains_path_validation(self):
        for value in ("Serinus .", "Serinus ..", "Serinus ...", "Serinus sp/.",
                      "Serinus sp\\.", "Serinus sp?.", "Serinus sp:."):
            with self.subTest(value=value), self.assertRaises(ValueError):
                t.species_name(value)
        with self.assertRaises(ValueError):
            t.safe_component("Serinus_sp.")
        self.assertEqual(t.species_name("Accipiter gentilis"), "Accipiter_gentilis")

    def test_invalid_targets_do_not_silently_save_batch(self):
        db = self.db()
        for target in ("", "5-2", "1-3", "Accipiter_gentilis*", "../Accipiter_gentilis", "E999",
                       "Accipiter_gentilis!", "2-3!", "tests!", "E4268*!", "E4268!!", "!", "Accipiter_gentilis@", "2-3@", "tests@",
                       "E4268!@", "E4268@@", "E4268@*", "@"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                t.select_targets(db, target)

    def test_missing_csv_header_fails_before_transcription(self):
        self.csv.write_text("catalogNumber,Family\nE1,Accipitridae\n")
        with self.assertRaisesRegex(ValueError, "Scientific Name"):
            self.db()

    def test_duplicate_records_are_retained_and_conflicts_rejected(self):
        self.write_csv(["E4268"], {"catalogNumber": "E4268", "Scientific Name": "Buteo jamaicensis", "Family": "Accipitridae"})
        db = self.db()
        self.assertEqual(len(db.by_enum["E4268"]), 2)
        with self.assertRaisesRegex(ValueError, "Conflicting species"):
            t.select_targets(db, "E4268")

    def test_nested_genus_layout_and_case_insensitive_paths(self):
        target = self.family / "Accipiter"
        target.mkdir()
        (self.family / "Accipiter_gentilis").rename(target / "accipiter_gentilis")
        family, folder = t.resolve_folders(self.root / "Family", self.db(), "Accipiter_gentilis")
        self.assertEqual(family, self.family)
        self.assertEqual(folder, target / "accipiter_gentilis" / "JPEG")

    def test_two_valid_layouts_are_reported_as_ambiguous(self):
        (self.family / "Accipiter" / "Accipiter_gentilis" / "JPEG").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "found 2"):
            t.resolve_folders(self.root / "Family", self.db(), "Accipiter_gentilis")

    def test_prompt_can_omit_catalogue_hints(self):
        card = self.cards({"E4268"})[0]
        self.assertIn("Reference Collector", prompts.build_prompt(card, self.db(), True))
        self.assertNotIn("Reference Collector", prompts.build_prompt(card, self.db(), False))
        self.assertNotIn("GROUND TRUTH", prompts.build_prompt(card, self.db(), True))

    def test_collector_guidance_matches_csv_exactly_with_case_and_space_normalization(self):
        card = self.cards({"E4268"})[0]
        db = self.db()
        for name, expected in (("Brandt, Herbert W.", True),
                               ("  BRANDT,  Herbert W.  ", True),
                               ("Brandt", False), ("C. M. Brandt", False),
                               ("Brandt, Herbert W.; another collector", False),
                               ("", False), ("Reference Collector", False)):
            with self.subTest(name=name):
                db.by_enum["E4268"][0]["Collector"] = name
                prompt = prompts.build_prompt(card, db, True)
                self.assertEqual("COLLECTOR READING GUIDANCE" in prompt, expected)
                self.assertEqual("known stylized collector signature" in prompt, expected)
        db.by_enum["E4268"][0].pop("Collector")
        self.assertNotIn("COLLECTOR READING GUIDANCE", prompts.build_prompt(card, db, True))

    def test_steinbach_guidance_matches_csv_collector_substring(self):
        card = self.cards({"E4268"})[0]
        db = self.db()
        selected_text = "CSV Collector value for this record contains Steinbach"
        for name, expected in (("Steinbach, Jose", True),
                               ("  STEINBACH,  Jose  ", True),
                               ("Jose Steinbach; assistant collector", True),
                               ("J. Steinbach", True),
                               ("Steinback, Jose", False), ("Jose", False),
                               ("", False), ("Reference Collector", False)):
            with self.subTest(name=name):
                db.by_enum["E4268"][0]["Collector"] = name
                prompt = prompts.build_prompt(card, db, True)
                self.assertEqual(selected_text in prompt, expected)
                self.assertEqual("COLLECTOR READING GUIDANCE" in prompt, expected)

        db.by_enum["E4268"][0]["Collector"] = "Steinbach, Jose"
        prompt = prompts.build_prompt(card, db, False)
        self.assertNotIn(selected_text, prompt)
        self.assertNotIn("CATALOGUE REFERENCE HINTS", prompt)
        self.assertIn("visible collector is Steinbach", prompt)

        shared = t.Card("shared", ("E4268", "E4927"), card.paths, ("FRONT",))
        db.by_enum["E4927"][0]["Collector"] = "Other Collector"
        prompt = prompts.build_prompt(shared, db, True)
        guidance_line = "The " + selected_text
        self.assertIn("For catalogue record(s) E4268:\n" + guidance_line, prompt)
        self.assertNotIn("For catalogue record(s) E4268, E4927:\n" + guidance_line, prompt)
        db.by_enum["E4927"][0]["Collector"] = "Steinbach, Jose"
        prompt = prompts.build_prompt(shared, db, True)
        self.assertIn("For catalogue record(s) E4268, E4927:\n" + guidance_line, prompt)

    def test_steinbach_rule_preserves_german_and_discloses_translation(self):
        card = self.cards({"E4268"})[0]
        db = self.db()
        detail = prompts.COLLECTOR_CONTAINS_PROMPTS["Steinbach"]
        for collector, use_hints, included in (
                ("Steinbach, Jos\u00e9", True, True),
                ("Brandt, Herbert W.", True, False),
                ("", True, False), ("Steinbach, Jos\u00e9", False, False)):
            with self.subTest(collector=collector, use_hints=use_hints):
                db.by_enum["E4268"][0]["Collector"] = collector
                prompt = prompts.build_prompt(card, db, use_hints)
                self.assertEqual(prompt.count(detail), int(included))
                self.assertIn("visible collector is Steinbach", prompt)
                policy = " ".join(prompt.split())
                self.assertIn("preserve the original wording, diacritics, abbreviations and uncertainty first", policy)
                self.assertIn("then immediately add English in parentheses", policy)
                self.assertIn("Disclose each language you actually translated once", policy)
                self.assertIn("Copying existing English alone needs no disclosure", policy)
        for rule in ("inset or pasted notes", "LANGUAGE AND TRANSLATION",
                     "words support German", "visibly conflicting collector",
                     "Keep each passage with its field"):
            with self.subTest(rule=rule):
                self.assertIn(rule, detail)
        self.assertNotIn("Steinbach", prompts.output_requirements(card))
        self.assertNotIn("Steinbach", prompts.format_correction(card, "Missing annotations"))

    def test_no_csv_hints_disables_collector_guidance_too(self):
        card = self.cards({"E4268"})[0]
        db = self.db()
        db.by_enum["E4268"][0]["Collector"] = "Brandt, Herbert W."
        prompt = prompts.build_prompt(card, db, False)
        self.assertNotIn("COLLECTOR READING GUIDANCE", prompt)
        self.assertNotIn("CATALOGUE REFERENCE HINTS", prompt)
        self.assertNotIn("H. W. Brandt", prompt)
        self.assertTrue(prompt.startswith(prompts.BASE_PROMPT))

    def test_shared_collector_guidance_scopes_rules_and_retains_conflicting_hints(self):
        card = t.Card("shared", ("E4268", "E4927", "E001", "E9999"),
                      self.cards({"E4268"})[0].paths, ("FRONT", "BACK OF SLIP"))
        db = self.db()
        db.by_enum["E4268"][0]["Collector"] = "Brandt, Herbert W."
        db.by_enum["E4268"].append(dict(db.by_enum["E4268"][0]))
        db.by_enum["E4268"].append({"Collector": "Other Collector"})
        db.by_enum["E4927"][0]["Collector"] = "Other Collector"
        db.by_enum["E001"][0]["Collector"] = "Brandt, Herbert W."
        with patch.dict(prompts.COLLECTOR_PROMPTS, {"Other Collector": "Other reading guidance."}):
            prompt = prompts.build_prompt(card, db, True)
        self.assertIn("For catalogue record(s) E4268, E001:", prompt)
        self.assertIn("For catalogue record(s) E4268, E4927:", prompt)
        self.assertEqual(prompt.count("known stylized collector signature"), 1)
        self.assertEqual(prompt.count("Other reading guidance."), 1)
        self.assertNotIn("For catalogue record(s) E9999", prompt)
        hints, _ = json.JSONDecoder().raw_decode(
            prompt[prompt.index("\n[", prompt.index("CATALOGUE REFERENCE HINTS")) + 1:])
        self.assertEqual([h["Collector"] for h in hints if h["catalogNumber"] == "E4268"],
                         ["Brandt, Herbert W.", "Brandt, Herbert W.", "Other Collector"])

    def test_uncatalogued_and_unmatched_cards_do_not_borrow_collector_rules(self):
        db = self.db()
        db.by_enum["E4268"][0]["Collector"] = "Brandt, Herbert W."
        for enums in ((), ("E9999",)):
            with self.subTest(enums=enums):
                card = t.Card("unknown", enums, (Path("unknown.jpg"),), ("FRONT",))
                prompt = prompts.build_prompt(card, db, True)
                self.assertNotIn("COLLECTOR READING GUIDANCE", prompt)
                self.assertNotIn("CATALOGUE REFERENCE HINTS", prompt)
                self.assertIn("FRONT ONLY", prompt)

    def test_prompt_module_edits_change_cache_identity_without_changing_image_parts(self):
        card = self.cards({"E4268"})[0]
        db = self.db()
        db.by_enum["E4268"][0]["Collector"] = "Brandt, Herbert W."
        original = prompts.build_prompt(card, db, True)
        key, parts = t.prepare_card(card, original, self.args)
        for setting, value in (("BASE_PROMPT", prompts.BASE_PROMPT + "Additional fidelity rule.\n"),
                               ("COLLECTOR_PROMPTS", {"Brandt, Herbert W.": "Revised signature rule."})):
            with self.subTest(setting=setting), patch.object(prompts, setting, value):
                updated = prompts.build_prompt(card, db, True)
                new_key, new_parts = t.prepare_card(card, updated, self.args)
                self.assertNotEqual(key, new_key)
                self.assertEqual(parts[0]["parts"][1:], new_parts[0]["parts"][1:])
        with patch.dict(prompts.COLLECTOR_PROMPTS, {"Unrelated Collector": "Unused rule."}):
            self.assertEqual(original, prompts.build_prompt(card, db, True))
        self.assertEqual(key, t.prepare_card(card, prompts.build_prompt(card, db, True), self.args)[0])

        db.by_enum["E4268"][0]["Collector"] = "Steinbach, Jose"
        steinbach = prompts.build_prompt(card, db, True)
        steinbach_key = t.prepare_card(card, steinbach, self.args)[0]
        with patch.object(prompts, "COLLECTOR_CONTAINS_PROMPTS",
                          {"Steinbach": "Revised German translation rule."}):
            revised = prompts.build_prompt(card, db, True)
            self.assertNotEqual(steinbach_key, t.prepare_card(card, revised, self.args)[0])

    def test_prompt_rules_preserve_source_errors_symbols_and_entry_boundaries(self):
        # Policy checks protect these reviewed requirements, not model accuracy.
        prompt = " ".join(prompts.BASE_PROMPT.split())
        for rule in ("calendar-impossible dates without correcting them",
                     "female (\u2640) and male (\u2642)", "bracketing doubtful symbols",
                     "Never merge cancelled and surviving text",
                     "Check the next line", "Preserve separate entries and their leading notation",
                     "even on a card with one catalogue number",
                     "A signature address does not establish the collecting locality",
                     "every set-mark component and incubation line",
                     "Preserve source-written brackets", "separate layers",
                     "publisher/printer imprints",
                     "Read A.O.U. codes and egg counts independently, digit by digit",
                     "Keep every visible A.O.U. letter suffix and its case with the code",
                     "Never infer an A.O.U. code or suffix from the species name, filename or catalogue hint",
                     "Read the complete entry from the image again before comparing it with the draft",
                     "a name beside Set Mark is not part of the mark",
                     "Identify separate panels/columns before assigning entries",
                     "Transcribe an unlabelled name area on its own body line",
                     "give the item type, a brief source location and its visible text",
                     "If the medium/type is unclear, use 'Note' or 'Number' with its location rather than guessing",
                     "collectors, dealers, former owners, donors and annotators distinct",
                     "Never invent identities, intentions, historical explanations",
                     "An explicit collection verb is not required",
                     "a specimen-list entry such as 'nest & 5' supports 'Nest collected'",
                     "First locate the supporting source phrase in the supplied image",
                     "A generic COLLECTION OF heading or COLLECTED BY field does not establish which objects were collected",
                     "nest location, materials, construction, measurements or detailed observation does not "
                     "establish that the nest itself was collected",
                     "A nest description and a separate statement about eggs collected do not "
                     "establish collection of the nest, even when adjacent",
                     "Preserve negation, uncertainty and explicitly associated reference numbers/prefixes",
                     "A printed but empty field takes '-'", "a blank day remains absent",
                     "an outside value cannot fill an inside field",
                     "preserve separate measurements on successive lines"):
            with self.subTest(rule=rule):
                self.assertIn(rule, prompt)
        self.assertNotIn("Brandt", prompt)

    def test_prompt_retains_set_mark_and_cancellation_safeguards(self):
        policy = " ".join(prompts.BASE_PROMPT.split())
        for rule in ("Set marks are a high-priority transcription target",
                     "Apply these reading checks to codes/fractions within Set No. too, retaining that printed label",
                     "Keep nearby standalone catalogue stamps separate from the code",
                     "apparently clear typed, printed and stamped marks",
                     "numerator, slash/bar and denominator separately",
                     "A set mark need not be a fraction",
                     "Inspect the entire entry through its final character",
                     "Keep all parts of one mark together on one output line after its label",
                     "without inserting spaces inside a continuous alphanumeric group",
                     "Retain both the main code and an attached addition",
                     "including visible equals signs and source-written brackets",
                     "preserve separate rows and their column associations",
                     "never fill or correct a character to complete an alphabetic/numeric sequence",
                     "Alignment alone does not justify adding an equals sign",
                     "A series retained in the body is not copied again into ANNOTATIONS",
                     "Keep every digit of a multi-digit numerator together",
                     "Trace the handwritten fraction even when it spans a printed rule",
                     "proximity to an Eggs in Set label alone does not make it a separate egg-count entry",
                     "2/3 lower strokes and bases and possible 4 shapes",
                     "distinguish 5 from 3 and narrow or slanted 0 from 1",
                     "Check an 8's two loops and waist against an open 3 or angular 4",
                     "B versus 3/8, and lowercase a, b, c or d versus numerals",
                     "Alphabetic numerators are valid",
                     "retain a slash only when visible as a separate separator",
                     "same hand or typeface on supplied sides",
                     "shape comparisons, never replacement values",
                     "Follow each character's curves, diagonals, loops and crossbars",
                     "keeping fraction bars and separate correction strokes out of its shape",
                     "Knowing that a notation is a set mark does not establish its digits",
                     "The denominator often, but not always, matches the number of eggs in the set",
                     "Agreement alone does not validate either reading",
                     "Never force agreement, copy one value into the other or fill a blank field",
                     "dot-like mark in the numerator position",
                     "Do not assume the numerator is numeric; consider supported letters too",
                     "Read it as 1 only when clearly supported, [1] when defensible but uncertain",
                     "preserve dots elsewhere in a code",
                     "Never use NaN as a transcription placeholder or automatically turn dots into 1",
                     "Only when evidence supports the interpretation",
                     "without assigning a role",
                     "never concatenate attempts or borrow their strokes",
                     "BOTH visual checks",
                     "Trace the suspected mark beyond the affected text",
                     "crosses and deliberately deletes that specific text",
                     "make no cancellation claim, even 'possibly crossed out'",
                     "A stamp overlapping handwriting does not cancel it",
                     "catalogue-number cancellations go once in TRANSCRIPTION NOTES",
                     "put the surviving count and any visible unit in the egg-count field",
                     "Record the crossed-out count once in ANNOTATIONS, identifying that field",
                     "If the replacement or cancellation is uncertain, preserve the readings and uncertainty",
                     "Source-written cancellation statements remain source text"):
            with self.subTest(rule=rule):
                self.assertIn(rule, policy)

    def test_output_skeleton_matches_supplied_sides_and_validator(self):
        for sections in (("FRONT",), ("FRONT", "BACK OF SLIP"),
                         ("BACK OF SLIP",), ("BACK OF SLIP", "BACK OF SLIP 2"),
                         ("FRONT", "BACK OF SLIP", "BACK OF SLIP 2")):
            with self.subTest(sections=sections):
                card = t.Card("layout", ("E1",),
                              tuple(Path(f"side{i}.jpg") for i in range(len(sections))), sections)
                requirements = prompts.output_requirements(card)
                headers = [label for label, _, _ in t.section_headers(requirements)]
                expected = (["ANNOTATIONS"] if "FRONT" in sections else [])
                expected += [section for section in sections if section != "FRONT"]
                self.assertEqual(headers, expected + ["TRANSCRIPTION NOTES"])
                # Render only the skeleton with synthetic content, then check the
                # existing output grammar rather than changing the validator to fit it.
                first_line = "<visible collection" if "FRONT" in sections else "BACK OF SLIP:"
                skeleton = requirements[requirements.index("\n" + first_line) + 1:]
                rendered = re.sub(r"<[^>]+>", "Visible source text", skeleton)
                text, warnings, _ = t.validate_response(response(rendered), card)
                self.assertEqual(text, rendered)
                self.assertEqual(warnings, [])
                self.assertEqual("back's translation or parallel account" in requirements,
                                 "FRONT" in sections and len(sections) > 1)

    def test_final_check_follows_hints_and_is_retained_on_format_retry(self):
        checks = " ".join(prompts.FINAL_CHECKS.split())
        self.assertIn("Compare the source against the draft one field and paragraph at a time", checks)
        self.assertIn("directly from the image, character by character", checks)
        self.assertIn("omit unsupported flags", checks)
        self.assertIn("including any code and inline fraction, on one output line", checks)
        self.assertIn("Preserve series rows, faint additions, equals signs and source brackets", checks)
        self.assertIn("Give standalone annotations an item type and brief source location", checks)
        card = self.cards({"E4268"})[0]
        for use_hints in (False, True):
            prompt = prompts.build_prompt(card, self.db(), use_hints)
            self.assertTrue(prompt.endswith(prompts.FINAL_CHECKS))
            self.assertEqual(prompt.count(prompts.FINAL_CHECKS), 1)
        retry = prompts.format_correction(card, "Missing annotations")
        self.assertIn(prompts.FINAL_CHECKS, retry)
        self.assertIn("Transcribe the supplied images again, preserving all visible text", retry)

    def test_prompt_side_requirements_are_shared_by_initial_and_retry_instructions(self):
        card = t.Card("backs", ("E001",), (Path("back.jpg"), Path("back2.jpg")),
                      ("BACK OF SLIP", "BACK OF SLIP 2"), ["Missing front."])
        prompt = prompts.build_prompt(card, t.Database(), True)
        retry = prompts.format_correction(card, "Missing back text.")
        requirements = prompts.output_requirements(card)
        self.assertIn(requirements, prompt)
        self.assertIn(requirements, retry)
        self.assertIn("No front was supplied", prompt)
        self.assertIn("BACK OF SLIP:, BACK OF SLIP 2:", retry)
        self.assertIn("FILE CHECKS: Missing front.", prompt)
        self.assertTrue(retry.startswith("FORMAT CORRECTION FOR THIS RETRY: Missing back text."))

    def test_original_jpeg_bytes_preserved_without_resize(self):
        path = self.cards()[0].paths[0]
        self.assertEqual(t.prepare_image(path, 0), path.read_bytes())

    def test_exif_orientation_and_optional_resize(self):
        path = self.folder / "orientation.jpg"
        with Image.new("RGB", (80, 40), "red") as image:
            exif = image.getexif()
            exif[274] = 6
            image.save(path, "JPEG", exif=exif)
        original = path.read_bytes()
        with Image.open(io.BytesIO(t.prepare_image(path, 0))) as image:
            self.assertEqual(image.size, (40, 80))
        with Image.open(io.BytesIO(t.prepare_image(path, 20))) as image:
            self.assertEqual(image.size, (10, 20))
        self.assertEqual(path.read_bytes(), original)

    def test_fingerprint_changes_for_prompt_model_settings_or_pixels(self):
        card = self.cards({"E4268"})[0]
        prompt = prompts.build_prompt(card, self.db(), True)
        key, _ = t.prepare_card(card, prompt, self.args)
        self.assertEqual(key, t.prepare_card(card, prompt, self.args)[0])
        self.assertNotEqual(key, t.prepare_card(card, prompt + "new", self.args)[0])
        self.args.model = "test-model"
        self.assertNotEqual(key, t.prepare_card(card, prompt, self.args)[0])
        self.args.model = t.MODEL
        self.args.temperature = 0.1
        self.assertNotEqual(key, t.prepare_card(card, prompt, self.args)[0])
        self.args.temperature = t.MODEL_PROFILES[t.MODEL].temperature
        self.card_image(card.paths[0].name, "black")
        self.assertNotEqual(key, t.prepare_card(card, prompt, self.args)[0])

    def test_inline_payload_budget_is_checked_before_api(self):
        card = self.cards()[0]
        with patch.object(t, "MAX_INLINE_REQUEST_BYTES", 10), self.assertRaisesRegex(ValueError, "inline request"):
            t.prepare_card(card, "test", self.args)

    def test_cutoff_blocked_empty_and_missing_back_are_not_success(self):
        card = self.cards({"E4268"})[0]
        bad = [response(transcript(card.sections), "MAX_TOKENS"), response(""),
               response(transcript()), response("ANNOTATIONS:\nBACK OF SLIP:\nTRANSCRIPTION NOTES:"),
               response(transcript(card.sections), "SAFETY")]
        for item in bad:
            with self.subTest(item=item), self.assertRaises(t.ResponseProblem):
                t.validate_response(item, card)

    def test_user_pasted_e15_accepts_multiple_location_annotations(self):
        card = t.Card("Accipiter_Cooperii_E15", ("E15",), (Path("Accipiter_Cooperii_E15.jpg"),), ("FRONT",))
        text, _, _ = t.validate_response(response(PASTED_E15), card)
        self.assertEqual(text, PASTED_E15)

    def test_front_only_prompt_explicitly_requires_zero_backs(self):
        card = self.cards({"E4927"})[0]
        prompt = prompts.build_prompt(card, self.db(), False)
        self.assertIn("1 front image(s), 0 back image(s)", prompt)
        self.assertIn("FRONT ONLY", prompt)

    def test_lone_a_is_front_only_without_missing_back_warning(self):
        self.card_image("Accipiter_gentilis_E187(A).jpg")
        card = self.cards({"E187"})[0]
        self.assertEqual(card.sections, ("FRONT",))
        self.assertEqual(card.warnings, [])
        self.assertIn("FRONT ONLY", prompts.build_prompt(card, self.db(), False))

    def test_front_only_empty_back_templates_are_removed_without_retry(self):
        card = self.cards({"E4927"})[0]
        for marker in ("", "-", "[blank]", "[No back image provided]", "No back supplied."):
            with self.subTest(marker=marker):
                body = "Name: specimen\nANNOTATIONS:\n(top left) 4927\nBACK OF SLIP:\n" + marker + "\nTRANSCRIPTION NOTES:"
                engine, client, _ = self.engine([response(body)])
                result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
                self.assertEqual(result["status"], "review")
                self.assertEqual(len(client.calls), 1)
                self.assertNotIn("BACK OF SLIP", result["text"])
                self.assertIn("(top left) 4927", result["text"])
                self.assertTrue(any("placeholder" in item for item in result["warnings"]))

    def test_unexpected_substantive_back_is_not_silently_discarded(self):
        card = self.cards({"E4927"})[0]
        body = transcript(("BACK OF SLIP",))
        with self.assertRaises(t.ResponseProblem) as caught:
            t.validate_response(response(body), card)
        self.assertIn("TEST FIXTURE BACK", caught.exception.partial)

    def test_annotations_on_front_and_back_preserve_both_sides(self):
        card = self.cards({"E4268"})[0]
        body = ("Name: specimen\nANNOTATIONS:\n(top left) 4268\nBACK OF SLIP:\n"
                "Long back narrative.\nANNOTATIONS:\n(bottom right) marginal text\nTRANSCRIPTION NOTES:")
        engine, client, _ = self.engine([response(body)])
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], body)
        self.assertEqual(len(client.calls), 1)

    def test_repeated_annotations_on_one_side_are_retained_for_review(self):
        card = self.cards({"E4927"})[0]
        body = "Name: specimen\nANNOTATIONS:\n(top left) 4927\nANNOTATIONS:\n(bottom right) stamp\nTRANSCRIPTION NOTES:"
        text, warnings, _ = t.validate_response(response(body), card)
        self.assertEqual(text, body)
        self.assertTrue(any("2 ANNOTATIONS" in item for item in warnings))

    def test_indented_bold_and_crlf_headers_are_recognized(self):
        card = self.cards({"E4268"})[0]
        body = ("Name: specimen\r\n  **ANNOTATIONS:**\r\n(top left) 4268\r\n"
                "  **BACK OF SLIP:**\r\nNarrative.\r\n  ANNOTATIONS:\r\nStamp\r\n  TRANSCRIPTION NOTES:")
        text, warnings, _ = t.validate_response(response(body), card)
        self.assertEqual(text, body)
        self.assertEqual(warnings, [])

    def test_section_prefixed_back_is_accepted_without_retry(self):
        card = self.cards({"E4268"})[0]
        for heading in ("SECTION: BACK OF SLIP", "SECTION: BACK OF SLIP:",
                        "BACK OF SLIP", "**SECTION: BACK OF SLIP**",
                        "## SECTION: BACK OF SLIP", "**SECTION:** BACK OF SLIP"):
            with self.subTest(heading=heading):
                body = ("COLLECTION OF\nH. W. and C. M. BRANDT\nSpecies: Cooper's Hawk\n"
                        "ANNOTATIONS:\nTop left, stamped in red ink: 4936\n\n"
                        + heading + "\nField Data H.W. and C.M. Brandt\nIncub. 1/2 +\n"
                        "ANNOTATIONS:\nBottom numbers: 4/11/14/20\n\nTRANSCRIPTION NOTES:\nNone")
                engine, client, _ = self.engine([response(body)])
                result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["text"], body)
                self.assertEqual(len(client.calls), 1)

    def test_flexible_back_headings_still_reject_missing_empty_duplicate_and_cutoff(self):
        card = self.cards({"E4268"})[0]
        for back in ("", "Data mentions SECTION: BACK OF SLIP in prose.",
                     "BACK OF SLIP has writing on it.",
                     "SECTION: BACK OF SLIP\nANNOTATIONS:\n",
                     "SECTION: BACK OF SLIP\nText\nSECTION: BACK OF SLIP\nMore text"):
            with self.subTest(back=back), self.assertRaises(t.ResponseProblem):
                t.validate_response(response("Front\nANNOTATIONS:\n" + back +
                                             "\nTRANSCRIPTION NOTES:\nNone"), card)
        with self.assertRaisesRegex(t.ResponseProblem, "token limit"):
            t.validate_response(response("Front\nANNOTATIONS:\nSECTION: BACK OF SLIP\n"
                                         "Back text\nTRANSCRIPTION NOTES:\nNone", "MAX_TOKENS"), card)

    def test_numbered_section_back_headings_keep_image_order(self):
        card = t.Card("test", ("E1",), (), ("FRONT", "BACK OF SLIP", "BACK OF SLIP 2"))
        body = ("Front\nANNOTATIONS:\nSECTION: BACK OF SLIP\nFirst back\n"
                "SECTION: BACK OF SLIP 2\nSecond back\nTRANSCRIPTION NOTES:\nNone")
        self.assertEqual(t.validate_response(response(body), card)[0], body)
        wrong_order = body.replace("BACK OF SLIP\n", "BACK OF SLIP 3\n")
        with self.assertRaises(t.ResponseProblem):
            t.validate_response(response(wrong_order), card)

    def test_supplied_blank_back_is_retained(self):
        card = self.cards({"E4268"})[0]
        body = "Name: specimen\nANNOTATIONS:\nBACK OF SLIP:\n[blank]\nTRANSCRIPTION NOTES:"
        text, warnings, _ = t.validate_response(response(body), card)
        self.assertEqual(text, body)
        self.assertEqual(warnings, [])

    def test_transcription_notes_are_preserved_without_review_or_extra_requests(self):
        card = self.cards({"E4927"})[0]
        for notes in ("", "-", "None", "None.", " NONE. ", "N/A", "n/a.",
                      "None of the date is legible.", "None. Lower edge is torn.",
                      "Ink obscures part of the locality.",
                      "German text translated into English in parentheses."):
            with self.subTest(notes=notes):
                body = transcript() + "\n" + notes
                engine, client, _ = self.engine([response(body)])
                result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
                self.assertEqual(result["text"], body.strip())
                self.assertEqual(result["warnings"], [])
                self.assertEqual(result["status"], "ok")
                self.assertEqual(len(client.calls), 1)
                block = t.output_block(card, result)
                self.assertIn(body.strip(), block)
                self.assertNotIn("REVIEW:", block)
        body = transcript() + "\nSignature may read [Brandt?]."
        text, warnings, _ = t.validate_response(response(body), card)
        self.assertEqual(text, body)
        self.assertEqual(warnings, ["1 bracketed passage(s)."])
        self.assertEqual(t.review_line(["Transcription notes are present."]), "")

    def test_cached_notes_review_is_corrected_without_losing_text_or_other_flags(self):
        path = self.root / "old_review_cache.jsonl"
        for notes in ("None.", "Lower edge is torn.",
                      "German text translated into English in parentheses."):
            for other_flags in ([], ["1 bracketed uncertain reading(s)."]):
                with self.subTest(notes=notes, other_flags=other_flags), t.Journal(path) as journal:
                    text = transcript() + "\n" + notes
                    if other_flags:
                        text = text.replace("TEST FIXTURE ONLY", "[uncertain]")
                    original = {"key": "old", "cache_version": t.CACHE_VERSION, "status": "review",
                                "text": text, "warnings": ["Transcription notes are present.", *other_flags],
                                "saved_at": datetime.now(timezone.utc).isoformat(),
                                "request_metadata": t.request_metadata("fixture prompt", self.args, "fixture-input")}
                    journal.append(original)
                    saved = path.read_bytes()
                    entry = journal.reusable("old")
                    self.assertEqual(entry["warnings"], ["1 bracketed passage(s)."] if other_flags else [])
                    self.assertEqual(entry["status"], "review" if other_flags else "ok")
                    self.assertEqual(entry["text"], text)
                    self.assertEqual(entry["request_metadata"], original["request_metadata"])
                    self.assertEqual(path.read_bytes(), saved)
                    self.assertIn("Transcription notes are present.", original["warnings"])
                    block = t.output_block(self.cards({"E4927"})[0], entry, cached=True)
                    self.assertIn("STATUS: " + entry["status"].upper() + " (reused)", block)
                    self.assertNotIn("Notes present", block)

    def test_back_only_response_needs_no_front_annotations(self):
        self.card_image("Accipiter_gentilis_E187(B).jpg")
        card = self.cards({"E187"})[0]
        body = "BACK OF SLIP:\nNarrative on back.\nANNOTATIONS:\n(top right) stamp\nTRANSCRIPTION NOTES:"
        self.assertEqual(t.validate_response(response(body), card)[0], body)

    def test_format_retry_adds_actual_side_instructions_without_mutating_request(self):
        card = self.cards({"E4927"})[0]
        engine, client, _ = self.engine([response(transcript(("BACK OF SLIP",))), response(transcript())])
        _, contents = t.prepare_card(card, "test", self.args)
        original_count = len(contents[0]["parts"])
        result = engine.transcribe(card, contents)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(contents[0]["parts"]), original_count)
        correction = client.calls[1]["contents"][0]["parts"][-1]["text"]
        self.assertIn("FORMAT CORRECTION", correction)
        self.assertIn("0 back image(s)", correction)
        self.assertIn("FRONT ONLY", correction)

    def test_thoughts_excluded_and_uncertainty_flagged(self):
        card = self.cards({"E4268"})[0]
        text = transcript(card.sections).replace("TEST FIXTURE ONLY", "[uncertain]")
        actual, warnings, usage = t.validate_response(response(text, thought="SECRET TEST THOUGHT"), card)
        self.assertNotIn("SECRET TEST THOUGHT", actual)
        self.assertIn("1 bracketed", warnings[0])
        self.assertEqual(usage["total_token_count"], 100)

    def test_reported_latex_is_rejected_without_rewriting_the_response(self):
        card = self.cards({"E4927"})[0]
        examples = (
            r'Incubation $\begin{aligned} & 2 \text { egg } 5 \text { days } \\ & 2 \text { " fresh }\end{aligned}$',
            r'Mark $\frac{5}{4}$ [crossed out: $\frac{5}{7}$]',
            r'Nest Diam. $\frac{24}{12}$',
            r'Depth $\frac{1 \frac{1}{2}}{1}$',
            r'Mark: $5/4$', r'Mark: \(5/4\)', r'Mark: \frac{5}{4}',
        )
        for example in examples:
            with self.subTest(example=example):
                body = example + "\nANNOTATIONS:\nTRANSCRIPTION NOTES:"
                with self.assertRaisesRegex(t.ResponseProblem, "LaTeX") as caught:
                    t.validate_response(response(body), card)
                self.assertTrue(caught.exception.retryable)
                self.assertEqual(caught.exception.partial, body)

    def test_plain_fractions_multiline_fields_and_literal_currency_are_retained(self):
        card = self.cards({"E4927"})[0]
        body = ('Incubation: 2 egg 5 days\n2 " fresh\nSet Mark: 5/4\n'
                'Nest: Diameter: Inside: 12 inches; Outside: 24 inches\n'
                'Depth: Inside: 1 inches; Outside: 1 1/2 inches\n'
                'Price: $2 and $3\nSpecies: { Falco mexicanus\nPrairie Falcon\n'
                'ANNOTATIONS:\nTRANSCRIPTION NOTES:')
        actual, warnings, _ = t.validate_response(response(body), card)
        self.assertEqual(actual, body)
        self.assertEqual(warnings, [])

    def test_latex_retry_is_bounded_and_requests_plain_text(self):
        card = self.cards({"E4927"})[0]
        bad = r'Nest Diam. $\frac{24}{12}$' + "\nANNOTATIONS:\nTRANSCRIPTION NOTES:"
        good = 'Nest Diam.: 24/12\nANNOTATIONS:\nTRANSCRIPTION NOTES:'
        _, contents = t.prepare_card(card, "test", self.args)
        for second, expected in ((good, "ok"), (bad, "failed")):
            with self.subTest(expected=expected):
                engine, client, _ = self.engine([response(bad), response(second)])
                result = engine.transcribe(card, contents)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["text"], second)
                self.assertEqual(len(client.calls), 2)
                correction = client.calls[1]["contents"][0]["parts"][-1]["text"]
                self.assertIn("LaTeX", correction)
                self.assertIn("plain text", correction)
                self.assertEqual(len(contents[0]["parts"]), 3)

    def test_server_retry_hint_and_every_attempt_are_paced(self):
        error = FakeAPIError(429, {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "12.5s"}]}})
        engine, client, clock = self.engine([error])
        card = self.cards()[0]
        _, contents = t.prepare_card(card, "test", self.args)
        result = engine.transcribe(card, contents)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(client.calls), 2)
        self.assertGreaterEqual(client.starts[1] - client.starts[0], 12.5)
        self.assertEqual(t.retry_delay(error), 12.5)

    def test_rate_limiter_paces_fast_successes_without_post_call_delay(self):
        engine, client, clock = self.engine()
        for card in self.cards():
            _, contents = t.prepare_card(card, "test", self.args)
            engine.transcribe(card, contents)
        self.assertEqual(client.starts, [0, 4.1])
        self.assertEqual(clock.now, 4.1)

    def test_401_is_fatal_without_retries(self):
        engine, client, _ = self.engine([FakeAPIError(401)])
        card = self.cards()[0]
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertTrue(result["fatal"])
        self.assertEqual(len(client.calls), 1)

    def test_retry_limit_has_no_final_unneeded_backoff(self):
        self.args.attempts = 2
        engine, client, clock = self.engine([FakeAPIError(503), FakeAPIError(503)])
        card = self.cards()[0]
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(clock.delays), 1)
        self.assertTrue(result["fatal"])

    def test_service_stop_prints_totals_with_reused_review_and_fresh_ok(self):
        self.args.target = "E4268"
        review = transcript(self.cards({"E4268"})[0].sections).replace("TEST FIXTURE ONLY", "[unclear]")
        self.assertEqual(t.run(self.args, self.engine([response(review)])[0]), 0)
        self.write_csv(["E4268", "E4927", "E5000", "E6000"])
        self.card_image("Accipiter_gentilis_E5000.jpg")
        self.card_image("Accipiter_gentilis_E6000.jpg")
        self.args.target = "Accipiter_gentilis"
        engine, client, _ = self.engine(
            [response(transcript()), *[FakeAPIError(503) for _ in range(self.args.attempts)]])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args, engine), 1)
        console = output.getvalue()
        self.assertIn("Stopped: Repeated rate-limit/network/server errors", console)
        self.assertEqual(console.count("Stopped in "), 1)
        self.assertNotIn("Finished in ", console)
        self.assertIn("2 completed (1 OK, 1 needing review); 1 new, 1 reused, 1 failed (E5000), 0 paused", console)
        self.assertIn("6 API attempt(s).", console)
        self.assertEqual(len(client.calls), 6)
        self.assertTrue(client.closed)
        entries = [json.loads(line) for line in next(self.family.glob("*_cache.jsonl")).read_text().splitlines()]
        self.assertEqual([entry["status"] for entry in entries], ["review", "ok", "failed"])
        self.assertFalse(any("E6000" in entry["base_id"] for entry in entries))

    def test_service_stop_on_first_test_card_prints_zero_completed(self):
        self.sample_args()
        engine, client, _ = self.engine([FakeAPIError(503) for _ in range(self.args.attempts)])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args, engine), 1)
        console = output.getvalue()
        self.assertEqual(console.count("Stopped in "), 1)
        self.assertIn("0 completed (0 OK, 0 needing review); 0 new, 0 reused, 1 failed (E4268), 0 paused", console)
        report = next((self.root / "outputs").glob("*.txt")).read_text()
        self.assertIn("TEST STOPPED:", report)
        self.assertNotIn("TEST FINISHED:", report)
        self.assertIn(f"RUN: {self.args.attempts} calls", report)
        self.assertTrue(client.closed)

    def test_finished_summary_identifies_failed_shared_and_uncatalogued_cards(self):
        self.card_image("Accipiter_gentilis_E001_E187.jpg")
        for side in ("A", "B"):
            self.card_image(f"Accipiter_gentilis_Uncatalogued01({side}).jpg")
        self.args.attempts = 1
        engine, client, _ = self.engine([response("incomplete fixture") for _ in range(4)])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args, engine), 1)
        summary = next(line for line in output.getvalue().splitlines() if line.startswith("Finished in "))
        self.assertIn("0 completed (0 OK, 0 needing review)", summary)
        self.assertIn("4 failed (E001/E187, E4268, E4927, "
                      "Accipiter_gentilis_Uncatalogued01(A).jpg; "
                      "Accipiter_gentilis_Uncatalogued01(B).jpg), 0 paused", summary)
        self.assertEqual(len(client.calls), 4)
        engine, client, _ = self.engine()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args, engine), 0)
        summary = next(line for line in output.getvalue().splitlines() if line.startswith("Finished in "))
        self.assertIn("4 completed", summary)
        self.assertIn("0 failed, 0 paused", summary)
        self.assertEqual(len(client.calls), 4)

    def test_empty_response_gets_one_retry_and_incomplete_result_stays_failed(self):
        engine, client, _ = self.engine([response(""), response("partial")])
        card = self.cards()[0]
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["text"], "partial")
        self.assertEqual(len(client.calls), 2)

    def test_dry_run_is_read_only_and_makes_no_requests(self):
        before = self.snapshot()
        self.args.dry_run = True
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(client.calls, [])
        self.assertEqual(self.snapshot(), before)

    def test_successful_run_reuses_results_and_changed_image_refreshes_one_card(self):
        engine, client, _ = self.engine()
        source_before = {str(path): path.read_bytes() for path in self.folder.iterdir()}
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 2)
        engine2, client2, _ = self.engine()
        self.assertEqual(t.run(self.args, engine2), 0)
        self.assertEqual(len(client2.calls), 0)
        for name, data in source_before.items():
            self.assertEqual(Path(name).read_bytes(), data)
        self.card_image("Accipiter_gentilis_E4927.jpg", "purple")
        engine3, client3, _ = self.engine()
        self.assertEqual(t.run(self.args, engine3), 0)
        self.assertEqual(len(client3.calls), 1)
        self.assertEqual(len(list(self.family.glob("*_transcriptions_*.txt"))), 3)

    def test_batch_appends_uncatalogued_groups_and_reuses_them(self):
        for number in (2, 1):
            for side in ("B", "A"):
                self.card_image(f"Accipiter_gentilis_Uncatalogued{number:02}({side}).jpg")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 4)
        report = next(self.family.glob("*_transcriptions_*.txt")).read_text()
        self.assertLess(report.index("ID: Accipiter_gentilis_E4927"),
                        report.index("ID: Accipiter_gentilis_Uncatalogued01"))
        self.assertLess(report.index("ID: Accipiter_gentilis_Uncatalogued01"),
                        report.index("ID: Accipiter_gentilis_Uncatalogued02"))
        self.assertEqual(report.count("STATUS: OK"), 4)
        self.assertNotIn("FILE CHECK:", report)
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 0)
        self.card_image("Accipiter_gentilis_Uncatalogued01(B).jpg", "purple")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 1)

    def test_row_range_includes_uncatalogued_but_single_enum_does_not(self):
        self.card_image("Accipiter_gentilis_Uncatalogued01.jpg")
        self.args.target = "2-2"  # E4268 only, plus this folder's uncatalogued slip.
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 2)
        report = next(self.family.glob("*_transcriptions_*.txt")).read_text()
        self.assertIn("ID: Accipiter_gentilis_Uncatalogued01", report)
        self.assertNotIn("ID: Accipiter_gentilis_E4927", report)
        self.args.force = True
        for target in ("E4268", "E4268*", "E4268!"):
            with self.subTest(target=target):
                self.args.target = target
                engine, client, _ = self.engine()
                self.assertEqual(t.run(self.args, engine), 0)
                self.assertEqual(len(client.calls), 1)
                submitted = str(client.calls[0]["contents"])
                self.assertNotIn("IMAGE: Accipiter_gentilis_Uncatalogued", submitted)

    def test_uncatalogued_dry_run_is_read_only_and_reports_no_invented_number(self):
        self.card_image("Accipiter_gentilis_Uncatalogued01.jpg")
        self.args.dry_run = True
        before = self.snapshot()
        engine, client, _ = self.engine()
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            self.assertEqual(t.run(self.args, engine), 0)
        self.assertIn("Uncatalogued (filename header)", captured.getvalue())
        self.assertIn("3 card group(s)", captured.getvalue())
        self.assertEqual(client.calls, [])
        self.assertEqual(self.snapshot(), before)

    def test_force_refreshes_completed_cards(self):
        t.run(self.args, self.engine()[0])
        self.args.force = True
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 2)

    def test_console_star_is_fresh_and_does_not_write_even_when_cache_exists(self):
        t.run(self.args, self.engine()[0])
        before = self.snapshot(include_usage=False)
        usage_before = json.loads((self.root / "usage.json").read_text())
        self.args.target = "E4268*"
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(self.snapshot(include_usage=False), before)
        usage_after = json.loads((self.root / "usage.json").read_text())
        key = self.args.provider + "/" + self.args.model
        self.assertEqual(usage_after["models"][key]["attempts"], usage_before["models"][key]["attempts"] + 1)

    def test_bang_interactive_is_fresh_prints_and_saves_without_touching_cache(self):
        engine, _, _ = self.engine()
        engine.quota.now = lambda: datetime(2026, 10, 5, 10, 45, tzinfo=timezone.utc)
        t.run(self.args, engine)
        before = self.snapshot(include_usage=False)
        usage_before = json.loads((self.root / "usage.json").read_text())
        self.args.target = None
        for number in (1, 2):
            engine, client, _ = self.engine()
            with patch("builtins.input", return_value=" e4268! "), patch.object(t, "datetime") as clock, \
                    patch.object(t, "Journal", side_effect=AssertionError("cache access")), \
                    contextlib.redirect_stdout(io.StringIO()) as captured:
                clock.now.return_value = datetime(2026, 10, 5, 10, 45, tzinfo=timezone.utc)
                self.assertEqual(t.run(self.args, engine), 0)
            self.assertEqual(len(client.calls), 1)
            suffix = "" if number == 1 else "_2"
            report = self.family / f"E4268_g35fl_Accipiter_gentilis_20261005_1045{suffix}.txt"
            saved = report.read_text(encoding="utf-8")
            self.assertIn("STATUS: OK", saved)
            self.assertIn("TEST FIXTURE BACK", saved)
            self.assertIn("TOKENS:", saved)
            self.assertIn("RUN:", saved)
            self.assertIn("TEST FIXTURE BACK", captured.getvalue())
            self.assertIn("ID: Accipiter_gentilis_E4268", captured.getvalue())
            self.assertNotIn("(reused)", saved)
            self.assertNotIn("ID: Accipiter_gentilis_E4927", saved)
            submitted = str(client.calls[0]["contents"])
            self.assertLess(submitted.index("E4268(A).jpg"), submitted.index("E4268(B).jpg"))
        after = self.snapshot(include_usage=False)
        self.assertEqual({key: after[key] for key in before}, before)
        self.assertEqual(len(set(after) - set(before)), 2)
        usage_after = json.loads((self.root / "usage.json").read_text())
        key = self.args.provider + "/" + self.args.model
        self.assertEqual(usage_after["models"][key]["attempts"], usage_before["models"][key]["attempts"] + 2)

    def test_bang_shared_slip_preserves_requested_number_and_all_sides(self):
        self.card_image("Accipiter_gentilis_E187_E001(B).jpg")
        self.card_image("Accipiter_gentilis_E187_E001(A).jpg")
        self.card_image("Accipiter_gentilis_Uncatalogued01.jpg")
        self.args.target = " e001! "
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 1)
        report = next(self.family.glob("E001_g35fl_Accipiter_gentilis_*.txt")).read_text()
        self.assertIn("CM187", report)
        self.assertIn("CM001", report)
        self.assertNotIn("Uncatalogued", report)
        self.assertEqual(len(list(self.family.glob("*_cache.jsonl"))), 0)

    def test_bang_dry_run_and_console_conflict_spend_no_requests(self):
        self.args.target = "E4268!"
        before = self.snapshot()
        self.args.dry_run = True
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(client.calls, [])
        self.assertEqual(self.snapshot(), before)
        self.args.dry_run = False
        self.args.console_only = True
        engine, client, _ = self.engine()
        with self.assertRaisesRegex(ValueError, "--console-only"):
            t.run(self.args, engine)
        self.assertEqual(client.calls, [])
        self.assertEqual(self.snapshot(), before)

    def test_bang_saves_failed_response_text_and_prints_it(self):
        self.args.target = "E4927!"
        engine, client, _ = self.engine([response("partial reading", "MAX_TOKENS")])
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(len(client.calls), 1)
        report = next(self.family.glob("E4927_g35fl_Accipiter_gentilis_*.txt")).read_text()
        for output in (report, captured.getvalue()):
            self.assertIn("STATUS: FAILED", output)
            self.assertIn("partial reading", output)
            self.assertIn("SAVED RESPONSE", output)
        self.assertEqual(len(list(self.family.glob("*_cache.jsonl"))), 0)

    def test_bang_opens_report_before_spending_requests(self):
        self.args.target = "E4927!"
        engine, client, _ = self.engine()
        with patch.object(t, "open_output_report", side_effect=OSError("disk unavailable")), \
                self.assertRaisesRegex(OSError, "disk unavailable"):
            t.run(self.args, engine)
        self.assertEqual(client.calls, [])
        self.assertEqual(len(list(self.family.glob("*_cache.jsonl"))), 0)

    def test_at_interactive_switches_before_engine_and_keeps_cached_work(self):
        t.run(self.args, self.engine()[0])
        before = self.snapshot(include_usage=False)
        self.args.target = None
        transcriber = t.Transcriber
        for number in (1, 2):
            client = FakeClient()
            engines = []
            clock = Clock()
            def make_engine(effective_args):
                engine = transcriber(effective_args, client=client, clock=clock.time, sleep=clock.sleep)
                engines.append(engine)
                return engine
            with patch("builtins.input", return_value=" e4268@ "), \
                    patch.object(t, "Transcriber", side_effect=make_engine), \
                    patch.object(t, "Journal", side_effect=AssertionError("cache access")), \
                    patch.object(t, "datetime") as wall_clock, contextlib.redirect_stdout(io.StringIO()) as captured:
                wall_clock.now.return_value = datetime(2026, 10, 5, 10, 45, tzinfo=timezone.utc)
                self.assertEqual(t.run(self.args), 0)
            engine = engines[0]
            self.assertEqual((engine.args.model, engine.quota.key, engine.quota.limit),
                             ("gemini-3.8-flash", "gemini/gemini-3.8-flash", 20))
            self.assertEqual((engine.args.rpm, engine.args.attempts, engine.args.retry_base), (5, 3, 15))
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(client.calls[0]["model"], "gemini-3.8-flash")
            submitted = str(client.calls[0]["contents"])
            self.assertLess(submitted.index("E4268(A).jpg"), submitted.index("E4268(B).jpg"))
            self.assertEqual(self.args.model, "gemini-3.5-flash-lite")
            suffix = "" if number == 1 else "_2"
            saved = (self.family / f"E4268_g38f_Accipiter_gentilis_20261005_1045{suffix}.txt").read_text()
            for output in (saved, captured.getvalue()):
                self.assertIn("MODEL: gemini-3.8-flash", output)
                self.assertIn("TEST FIXTURE BACK", output)
                self.assertNotIn("(reused)", output)
        after = self.snapshot(include_usage=False)
        self.assertEqual({key: after[key] for key in before}, before)
        self.assertEqual(len(set(after) - set(before)), 2)
        usage = json.loads((self.root / "usage.json").read_text())["models"]
        self.assertEqual(usage["gemini/gemini-3.8-flash"]["attempts"], 2)
        self.assertEqual(usage["gemini/gemini-3.5-flash-lite"]["attempts"], 2)

    def test_at_counts_retry_against_existing_twenty_attempt_cap(self):
        self.args = t.parse_args(["E4927@", "--csv", str(self.csv),
                                  "--base-dir", str(self.root / "Family"),
                                  "--quota-file", str(self.root / "usage.json")])
        quota = t.DailyQuota(self.args)
        for _ in range(19):
            quota.update()
        engine, client, _ = self.engine([FakeAPIError(503)])
        self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(engine.requests, 1)
        usage = json.loads((self.root / "usage.json").read_text())["models"]
        self.assertEqual(usage["gemini/gemini-3.8-flash"]["attempts"], 20)
        self.assertNotIn("gemini/gemini-3.5-flash-lite", usage)
        saved = next(self.family.glob("E4927_g38f_Accipiter_gentilis_*.txt")).read_text()
        self.assertIn("STATUS: PAUSED", saved)
        self.assertFalse(list(self.family.glob("*_cache.jsonl")))
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(client.calls, [])

    def test_at_dry_run_and_console_conflict_are_read_only(self):
        self.args.target = "E4268@"
        self.args.dry_run = True
        before = self.snapshot()
        self.assertEqual(t.run(self.args), 0)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.args.model, "gemini-3.5-flash-lite")
        self.args.console_only = True
        with self.assertRaisesRegex(ValueError, "--console-only"):
            t.run(self.args)
        self.assertEqual(self.snapshot(), before)

    def test_failed_result_is_retried_on_next_run(self):
        self.args.target = "E4927"
        engine, _, _ = self.engine([response("partial", "MAX_TOKENS")])
        self.assertEqual(t.run(self.args, engine), 1)
        engine2, client2, _ = self.engine()
        self.assertEqual(t.run(self.args, engine2), 0)
        self.assertEqual(len(client2.calls), 1)

    def test_authentication_error_stops_the_batch_after_first_card(self):
        engine, client, _ = self.engine([FakeAPIError(403)])
        self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(len(client.calls), 1)
        journal = next(self.family.glob("*_cache.jsonl"))
        self.assertEqual(json.loads(journal.read_text())["status"], "failed")

    def test_minute_filenames_preserve_same_minute_outputs(self):
        with patch.object(t, "datetime") as clock:
            clock.now.return_value = datetime(2026, 9, 16, 8, 25, 50, 289529)
            first, handle = t.open_output_report(self.family, "Accipiter_cooperii_transcriptions")
            with handle:
                handle.write("first run")
            second, handle = t.open_output_report(self.family, "Accipiter_cooperii_transcriptions")
            with handle:
                handle.write("second run")
        self.assertEqual(first.name, "Accipiter_cooperii_transcriptions_20260916_0825.txt")
        self.assertEqual(second.name, "Accipiter_cooperii_transcriptions_20260916_0825_2.txt")
        self.assertEqual(first.read_text(), "first run")
        self.assertEqual(second.read_text(), "second run")

    def test_bad_jpeg_does_not_reach_api(self):
        self.args.target = "E4927"
        (self.folder / "Accipiter_gentilis_E4927.jpg").write_bytes(b"not a jpeg")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(client.calls, [])

    def test_output_failure_after_checkpoint_does_not_repeat_paid_request(self):
        self.args.target = "E4927"
        engine, client, _ = self.engine()
        with patch.object(t, "durable_write", side_effect=OSError("simulated disk failure")), self.assertRaises(OSError):
            t.run(self.args, engine)
        self.assertEqual(len(client.calls), 1)
        engine2, client2, _ = self.engine()
        self.assertEqual(t.run(self.args, engine2), 0)
        self.assertEqual(client2.calls, [])

    def test_cache_reuse_expires_by_entry_timestamp_without_erasing_history(self):
        now = datetime(2026, 9, 23, 15, tzinfo=timezone.utc)
        path = self.root / "age_cache.jsonl"
        base = {"key": "age", "cache_version": t.CACHE_VERSION, "status": "ok",
                "text": "saved text", "warnings": []}
        with t.Journal(path, now=lambda: now) as journal:
            for hours, usable in ((47, True), (48, True), (49, False), (-1, False)):
                with self.subTest(hours=hours):
                    entry = {**base, "saved_at": (now - t.timedelta(hours=hours)).isoformat()}
                    journal.append(entry)
                    self.assertEqual(journal.reusable("age") is not None, usable)
            for stamp in (None, "invalid", "2026-09-23T14:00:00"):
                with self.subTest(stamp=stamp):
                    entry = {**base, "saved_at": stamp}
                    journal.append(entry)
                    self.assertIsNone(journal.reusable("age"))
            journal.append({**base, "saved_at": now.isoformat(), "status": "failed"})
            self.assertIsNone(journal.reusable("age"))
        self.assertEqual(len(path.read_text().splitlines()), 8)

    def test_expired_cache_triggers_fresh_request_and_preserves_old_entry(self):
        self.args.target = "E4927"
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        journal_path = next(self.family.glob("*_cache.jsonl"))
        entry = json.loads(journal_path.read_text().splitlines()[0])
        entry["saved_at"] = (datetime.now(timezone.utc) - t.timedelta(hours=49)).isoformat()
        journal_path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        engine2, client2, _ = self.engine()
        self.assertEqual(t.run(self.args, engine2), 0)
        self.assertEqual(len(client2.calls), 1)
        lines = journal_path.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["saved_at"], entry["saved_at"])
        engine3, client3, _ = self.engine()
        self.assertEqual(t.run(self.args, engine3), 0)
        self.assertEqual(client3.calls, [])
        if os.name == "nt":
            self.assertEqual(list(self.root.rglob("*.lock")), [])

    def test_windows_removes_legacy_lock_files_on_acquisition(self):
        if os.name != "nt":
            self.skipTest("Windows named mutex cleanup")
        path = self.root / "legacy.lock"
        path.write_bytes(b"0")
        with t.species_lock(path):
            self.assertFalse(path.exists())
        self.assertFalse(path.exists())

    def test_journal_recovers_from_partial_line_and_never_reuses_failure(self):
        path = self.root / "journal.jsonl"
        good = {"key": "good", "cache_version": t.CACHE_VERSION, "status": "ok",
                "text": "saved text", "warnings": [], "saved_at": datetime.now(timezone.utc).isoformat()}
        path.write_bytes((json.dumps(good) + '\n{"key":"broken"').encode())
        with t.Journal(path) as journal:
            self.assertEqual(journal.reusable("good"), good)
            journal.append({**good, "key": "next"})
        with t.Journal(path) as journal:
            self.assertIsNotNone(journal.reusable("good"))
            self.assertIsNotNone(journal.reusable("next"))
            journal.append({**good, "status": "failed"})
            self.assertIsNone(journal.reusable("good"))

    def test_second_species_lock_is_rejected(self):
        path = self.root / "lock"
        with t.species_lock(path):
            if os.name == "nt":
                # Windows mutexes are reentrant in one thread; use another thread.
                from concurrent.futures import ThreadPoolExecutor
                def compete():
                    with t.species_lock(path):
                        pass
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(compete)
                    with self.assertRaises(RuntimeError):
                        future.result()
            else:
                with self.assertRaises(RuntimeError):
                    with t.species_lock(path):
                        pass
        with t.species_lock(path):
            pass
        if os.name == "nt":
            self.assertFalse(path.exists())

    def test_actual_sdk_serializes_images_and_parses_errors_offline(self):
        try:
            from google import genai
            from google.genai import errors
            import httpx
        except ImportError:
            self.skipTest("Install google-genai for the SDK transport test")
        captured = []

        def handler(request):
            payload = json.loads(request.content)
            captured.append(payload)
            if len(captured) == 1:
                return httpx.Response(429, json={"error": {"code": 429, "message": "offline fixture", "status": "RESOURCE_EXHAUSTED",
                                                          "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}})
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
                {"text": transcript(("FRONT", "BACK OF SLIP"))}]}}], "usageMetadata": {"totalTokenCount": 50}})

        clock = Clock()
        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        async_http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addCleanup(lambda: asyncio.run(async_http_client.aclose()))
        client = genai.Client(api_key="offline-dummy-key", http_options={
            "httpx_client": http_client, "httpx_async_client": async_http_client,
            "retry_options": {"attempts": 1}, "timeout": 180000})
        self.addCleanup(client.close)
        engine = t.Transcriber(self.args, client=client, clock=clock.time, sleep=clock.sleep)
        card = self.cards({"E4268"})[0]
        _, contents = t.prepare_card(card, prompts.build_prompt(card, self.db(), True), self.args)
        result = engine.transcribe(card, contents)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(captured), 2)
        parts = captured[-1]["contents"][0]["parts"]
        self.assertEqual(len([part for part in parts if "inlineData" in part]), 2)
        self.assertIn("SECTION: FRONT", parts[1]["text"])
        self.assertIn("SECTION: BACK OF SLIP", parts[3]["text"])
        self.assertEqual(captured[-1]["generationConfig"]["temperature"], 1.0)
        self.assertGreaterEqual(clock.now, 7)
        self.assertEqual(t.retry_delay(errors.APIError(429, {"error": {"details": [{"retryDelay": "9s"}]}})), 9)

    def test_low_quota_profile_paces_successes_and_retries(self):
        self.use_profile("gemini-3.8-flash")
        engine, client, clock = self.engine()
        for card in self.cards():
            engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(client.starts, [0, 12.1])
        engine, client, clock = self.engine([FakeAPIError(503)])
        card = self.cards()[0]
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(client.starts[1] - client.starts[0], 15)

    def test_pacing_changes_reuse_cache_and_switching_back_restores_model_results(self):
        self.assertEqual(t.run(self.args, self.engine()[0]), 0)
        self.args.rpm, self.args.rpd, self.args.timeout, self.args.attempts = 1, 600, 400, 1
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(client.calls, [])
        self.use_profile("gemini-3.8-flash")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 2)
        self.use_profile("gemini-3.5-flash-lite")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(client.calls, [])
        counts = json.loads((self.root / "usage.json").read_text())["models"]
        self.assertEqual(counts["gemini/gemini-3.5-flash-lite"]["attempts"], 2)
        self.assertEqual(counts["gemini/gemini-3.8-flash"]["attempts"], 2)

    def test_daily_cap_pauses_next_card_and_restart_reuses_completed_work(self):
        self.args.rpd = 1
        engine, client, _ = self.engine()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args, engine), 1)
        self.assertIn("1 completed (1 OK, 0 needing review); 1 new, 0 reused, 0 failed, 1 paused", output.getvalue())
        self.assertEqual(output.getvalue().count("Stopped in "), 1)
        self.assertEqual(len(client.calls), 1)
        report = next(self.family.glob("*_transcriptions_*.txt")).read_text()
        self.assertIn("STATUS: OK", report)
        self.assertIn("STATUS: PAUSED", report)
        self.assertNotIn("STATUS: FAILED", report)
        self.assertIn("MODEL: gemini-3.5-flash-lite", report)
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(client.calls, [])
        self.args.rpd = 2
        engine, client, _ = self.engine()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args, engine), 0)
        self.assertIn("2 completed (2 OK, 0 needing review); 1 new, 1 reused, 0 failed, 0 paused", output.getvalue())
        self.assertEqual(output.getvalue().count("Finished in "), 1)
        self.assertEqual(len(client.calls), 1)

    def test_format_retry_consumes_daily_budget_and_keeps_saved_response(self):
        self.args.rpd = 1
        card = self.cards()[0]
        partial = "Name: unfinished format fixture"
        engine, client, _ = self.engine([response(partial)])
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["text"], partial)
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(len(client.calls), 1)

    def test_daily_api_quota_stops_without_retry_and_remains_blocked_on_restart(self):
        error = FakeAPIError(429, {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                   "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}})
        for label in ("generate_requests_per_model_per_day", "generate_requests_per_day_per_model",
                      "GenerateRequestsPerDayPerProjectPerModel-FreeTier"):
            self.assertEqual(t.quota_error_kind(FakeAPIError(429, {"quotaId": label})), "daily")
        self.assertEqual(t.quota_error_kind(FakeAPIError(429, {"error": {"code": "quota_exceeded"}})), "daily")
        engine, client, clock = self.engine([error])
        card = self.cards()[0]
        contents = t.prepare_card(card, "test", self.args)[1]
        result = engine.transcribe(card, contents)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(clock.delays, [])
        engine, client, _ = self.engine()
        self.assertEqual(engine.transcribe(card, contents)["status"], "paused")
        self.assertEqual(client.calls, [])

    def test_long_server_wait_pauses_instead_of_retrying_early(self):
        engine, client, clock = self.engine([FakeAPIError(429, headers={"Retry-After": "3600"})])
        card = self.cards()[0]
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "paused")
        self.assertIn("3600s", result["stop_reason"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(clock.delays, [])

    def test_counter_write_failure_prevents_api_request(self):
        engine, client, _ = self.engine()
        card = self.cards()[0]
        with patch.object(t.DailyQuota, "_write", side_effect=OSError("disk fixture")):
            with self.assertRaisesRegex(RuntimeError, "no API request was sent"):
                engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(client.calls, [])

    def test_openai_keeps_image_order_plain_text_usage_and_completion_checks(self):
        self.use_profile("gpt-5.6-luna")
        card = self.cards({"E4268"})[0]
        text = transcript(card.sections)
        client = FakeOpenAIClient([openai_response(text)])
        clock = Clock()
        engine = t.Transcriber(self.args, client, clock.time, clock.sleep)
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], text)
        self.assertEqual(result["usage"], {"prompt_token_count": 100, "candidates_token_count": 40,
                                         "thoughts_token_count": 20, "total_token_count": 160})
        payload = client.calls[0]
        self.assertEqual(payload["temperature"], 1.0)
        self.assertNotIn("thinking_config", payload)
        self.assertFalse(payload["store"])
        parts = payload["input"][0]["content"]
        self.assertIn("SECTION: FRONT", parts[1]["text"])
        self.assertIn("SECTION: BACK OF SLIP", parts[3]["text"])
        for index, image_part in enumerate((parts[2], parts[4])):
            self.assertEqual(image_part["detail"], "original")
            self.assertEqual(t.base64.b64decode(image_part["image_url"].split(",", 1)[1]), card.paths[index].read_bytes())
        for status, reason in (("incomplete", "max_output_tokens"), ("failed", None), (None, None)):
            with self.subTest(status=status), self.assertRaises(t.ResponseProblem) as caught:
                t.normalize_openai_response(openai_response(text, status=status, reason=reason))
            self.assertEqual(caught.exception.partial, text)
        refused = openai_response(text)
        refused.output[1].content.append(NS(type="refusal", refusal="fixture"))
        with self.assertRaisesRegex(t.ResponseProblem, "declined"):
            t.normalize_openai_response(refused)

    def test_openai_format_retry_uses_original_images_and_billing_quota_is_not_retried(self):
        self.use_profile("gpt-5.6-luna")
        card = self.cards()[0]
        client = FakeOpenAIClient([openai_response("bad format"), openai_response(transcript(card.sections))])
        clock = Clock()
        engine = t.Transcriber(self.args, client, clock.time, clock.sleep)
        self.assertEqual(engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])["status"], "ok")
        self.assertIn("FORMAT CORRECTION", client.calls[1]["input"][0]["content"][-1]["text"])
        self.assertEqual(client.calls[0]["input"][0]["content"][2], client.calls[1]["input"][0]["content"][2])
        client = FakeOpenAIClient([FakeAPIError(429, {"error": {"code": "insufficient_quota"}})])
        engine = t.Transcriber(self.args, client, clock.time, clock.sleep)
        result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "paused")
        self.assertIn("billing", result["stop_reason"])
        self.assertEqual(len(client.calls), 1)

    def test_actual_openai_sdk_serializes_request_and_counts_its_own_retries_offline(self):
        for model in ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "gpt-6-astra"):
            with self.subTest(model=model):
                self.check_openai_sdk_transport(model)

    def check_openai_sdk_transport(self, model):
        try:
            import openai
            from openai import _base_client
        except ImportError:
            self.skipTest("Install openai for the SDK transport test")
        # Current SDK uses httpx2; older supported SDKs use httpx.
        http = getattr(_base_client, "httpx2", None) or _base_client.httpx
        self.use_profile(model)
        card = self.cards({"E4268"})[0]
        captured = []

        def handler(request):
            captured.append(request)
            if len(captured) == 1:
                return http.Response(429, headers={"Retry-After": "1"}, json={
                    "error": {"message": "offline rate limit", "type": "rate_limit_error", "code": "rate_limit_exceeded"}})
            return http.Response(200, json={"id": "resp_offline", "object": "response", "created_at": 1,
                "model": model, "status": "completed", "error": None, "incomplete_details": None,
                "output": [{"type": "message", "id": "msg_offline", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": transcript(card.sections), "annotations": []}]}],
                "usage": {"input_tokens": 100, "output_tokens": 60, "total_tokens": 160,
                          "output_tokens_details": {"reasoning_tokens": 20}}})

        http_client = http.Client(transport=http.MockTransport(handler))
        self.addCleanup(http_client.close)
        constructor = openai.OpenAI
        options = []

        def factory(**kwargs):
            options.append(kwargs.copy())
            return constructor(**kwargs, http_client=http_client)

        clock = Clock()
        with patch.object(openai, "OpenAI", side_effect=factory), \
                patch.object(t, "load_api_key", return_value="offline-openai-token"), \
                patch.dict(os.environ, {"OPENAI_BASE_URL": "https://wrong.invalid"}):
            engine = t.Transcriber(self.args, clock=clock.time, sleep=clock.sleep)
            self.addCleanup(engine.close)
            result = engine.transcribe(card, t.prepare_card(card, "test", self.args)[1])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(captured), 2)
        self.assertEqual(engine.requests, 2)
        self.assertGreaterEqual(clock.now, 60)
        self.assertEqual(options[0]["max_retries"], 0)
        self.assertEqual(options[0]["timeout"], 300)
        self.assertEqual(captured[0].url.host, "api.openai.com")
        self.assertEqual(captured[0].url.path, "/v1/responses")
        self.assertEqual(captured[0].headers["authorization"], "Bearer offline-openai-token")
        body = json.loads(captured[-1].content)
        self.assertEqual(body["model"], model)
        if t.MODEL_PROFILES[model].supports_temperature:
            self.assertEqual(body["temperature"], 1.0)
        else:
            self.assertNotIn("temperature", body)
        self.assertFalse(body["store"])
        self.assertEqual(len([part for part in body["input"][0]["content"] if part["type"] == "input_image"]), 2)


    def sample_args(self, *options):
        self.args = t.parse_args(["tests", "--csv", str(self.csv), "--base-dir", str(self.root / "no-Family"),
                                 "--test-input-dir", str(self.folder), "--test-output-dir", str(self.root / "outputs"),
                                 "--quota-file", str(self.root / "usage.json"), *options])
        return self.args

    def test_sample_default_paths_ignore_family_and_launch_directory(self):
        with patch.object(Path, "cwd", return_value=self.root):
            args = t.parse_args(["tests", "--base-dir", str(self.root / "elsewhere")])
        script = Path(t.__file__).resolve().parent
        self.assertEqual(Path(args.test_input_dir), script / "tests" / "inputs")
        self.assertEqual(Path(args.test_output_dir), script / "tests" / "outputs")

    def test_sample_mixed_ten_cards_eighteen_images_in_one_report(self):
        self.folder = self.root / "samples"
        self.folder.mkdir()
        specimens = [("Accipiter_cooperii", "E905", 1), ("Aphelocoma_californica", "E1191", 2),
                     ("Aphelocoma_californica", "E3835", 2), ("Accipiter_cooperii", "E4933", 2),
                     ("Accipiter_cooperii", "E4934", 2), ("Falco_mexicanus", "E5175", 2),
                     ("Aphelocoma_californica", "E7249", 2), ("Aphelocoma_ultramarina", "E7298", 1),
                     ("Aphelocoma_ultramarina", "E7301", 1), ("Psarocolius_bifasciatus", "E10001", 3)]
        self.write_csv([enum for _, enum, _ in specimens])
        for species, enum, sides in specimens:
            for side in reversed(range(sides)):
                suffix = f"({chr(65 + side)})" if sides > 1 else ""
                self.card_image(f"{species}_{enum}{suffix}.jpg")
        self.sample_args()
        before = {path: path.read_bytes() for path in self.folder.iterdir()}
        engine, client, _ = self.engine()
        with patch.object(t, "resolve_folders", side_effect=AssertionError("production routing")),                 patch.object(t, "Journal", side_effect=AssertionError("cache access")):
            self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 10)
        self.assertEqual(sum(sum("inline_data" in part for part in call["contents"][0]["parts"])
                             for call in client.calls), 18)
        last_labels = [part["text"] for part in client.calls[-1]["contents"][0]["parts"] if "text" in part][1:]
        self.assertTrue(last_labels[0].endswith("SECTION: FRONT"))
        self.assertTrue(last_labels[1].endswith("SECTION: BACK OF SLIP"))
        self.assertTrue(last_labels[2].endswith("SECTION: BACK OF SLIP 2"))
        reports = list((self.root / "outputs").glob("*.txt"))
        self.assertEqual(len(reports), 1)
        text = reports[0].read_text()
        self.assertIn("CARDS: 10; IMAGES: 18", text)
        self.assertEqual(text.count("STATUS: OK"), 10)
        self.assertIn("TEST FINISHED: 10 new", text)
        self.assertEqual(before, {path: path.read_bytes() for path in self.folder.iterdir()})

    def test_sample_repeated_runs_ignore_matching_production_cache(self):
        fixed = datetime(2026, 9, 22, 14, 25, tzinfo=timezone.utc)
        with patch.object(t, "datetime") as dt:
            dt.now.return_value = fixed
            self.assertEqual(t.run(self.args, self.engine()[0]), 0)
            production = {path: path.read_bytes() for path in self.family.glob("*") if path.is_file()}
            self.sample_args("--temperature", "0.1")
            with patch.object(t, "Journal", side_effect=AssertionError("cache access")):
                for _ in range(2):
                    engine, client, _ = self.engine()
                    self.assertEqual(t.run(self.args, engine), 0)
                    self.assertEqual(len(client.calls), 2)
        reports = sorted((self.root / "outputs").glob("*.txt"))
        self.assertEqual({p.name for p in reports}, {"test_20260922_1425_g3.5-f-l_t0.1.txt",
                                                    "test_20260922_1425_2_g3.5-f-l_t0.1.txt"})
        self.assertEqual(production, {path: path.read_bytes() for path in production})
        for report in reports:
            self.assertNotIn("(reused)", report.read_text())
            self.assertEqual(report.read_text().count("STATUS: OK"), 2)
        self.assertEqual(json.loads(Path(self.args.quota_file).read_text())["models"]["gemini/" + self.args.model]["attempts"], 6)

    def test_sample_temperatures_tags_and_cli_precedence(self):
        for model, tag in (("gemini-3.5-flash-lite", "g3.5-f-l"), ("gemini-3.8-flash", "g3.8f")):
            for temp in (0.1, 1.0):
                self.sample_args("--model", model, "--temperature", str(temp))
                engine, client, _ = self.engine()
                with patch.object(t, "TEST_TEMPERATURE", 0.7):
                    self.assertEqual(t.run(self.args, engine), 0)
                self.assertEqual([call["config"]["temperature"] for call in client.calls], [temp, temp])
                self.assertEqual(len(list((self.root / "outputs").glob(f"*_{tag}_t{temp}.txt"))), 1)
        with patch.object(t, "TEST_TEMPERATURE", 0.7):
            self.assertEqual(t.parse_args([]).temperature, 1.0)
            self.sample_args()
            t.configure_test_run(self.args)
            self.assertEqual(self.args.temperature, 0.7)
            self.sample_args("--temperature", "auto")
            t.configure_test_run(self.args)
            self.assertNotIn("temperature", t.generation_config(self.args))

    def test_sample_interactive_aliases_and_dry_run_are_read_only(self):
        for target in ("tests", " TeStS ", "test"):
            self.sample_args("--dry-run")
            self.args.target = None
            before = self.snapshot()
            engine, client, _ = self.engine()
            with patch("builtins.input", return_value=target):
                self.assertEqual(t.run(self.args, engine), 0)
            self.assertEqual(client.calls, [])
            self.assertEqual(self.snapshot(), before)

    def test_sample_empty_missing_and_invalid_settings_spend_nothing(self):
        for dry in (True, False):
            self.sample_args()
            self.args.test_input_dir = str(self.root / f"empty-{dry}")
            self.args.dry_run = dry
            engine, client, _ = self.engine()
            self.assertEqual(t.run(self.args, engine), 1)
            self.assertEqual(client.calls, [])
            self.assertFalse((self.root / "outputs").exists())
            self.assertEqual(Path(self.args.test_input_dir).exists(), not dry)
        for options in (["--console-only"], ["--test-output-dir", str(self.folder)]):
            self.sample_args(*options)
            engine, client, _ = self.engine()
            with self.assertRaises(ValueError):
                t.run(self.args, engine)
            self.assertEqual(client.calls, [])
        for temp in (float("nan"), float("inf"), -0.1, 2.1):
            self.sample_args()
            with patch.object(t, "TEST_TEMPERATURE", temp), self.assertRaises(ValueError):
                t.run(self.args, self.engine()[0])

    def test_sample_missing_csv_shared_number_and_uncatalogued_last(self):
        self.card_image("Other_species_E001_E999(B).jpg")
        self.card_image("Other_species_E001_E999(A).jpg")
        self.card_image("Other_species_Uncatalogued(B).jpg")
        self.sample_args()
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 4)
        text = next((self.root / "outputs").glob("*.txt")).read_text()
        self.assertIn("No CSV record for: E999", text)
        self.assertIn("CM001", text)
        self.assertIn("CM999", text)
        self.assertIn("Front image is missing", text)
        self.assertGreater(text.index("ID: Other_species_Uncatalogued"), text.index("ID: Accipiter_gentilis_E4927"))
        self.assertEqual(text.count("STATUS: REVIEW"), 2)

    def test_sample_quota_stop_and_restart_preserve_report(self):
        self.sample_args("--rpd", "1")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 1)
        self.assertEqual(len(client.calls), 1)
        report = next((self.root / "outputs").glob("*.txt"))
        first = report.read_bytes()
        self.assertIn(b"STATUS: OK", first)
        self.assertIn(b"STATUS: PAUSED", first)
        self.assertIn(b"TEST STOPPED:", first)
        self.assertNotIn(b"TEST FINISHED:", first)
        self.sample_args("--rpd", "10")
        engine, client, _ = self.engine()
        self.assertEqual(t.run(self.args, engine), 0)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(report.read_bytes(), first)

    def test_sample_interruption_keeps_completed_output_and_closes_client(self):
        self.sample_args()
        engine, client, _ = self.engine([response(transcript(self.cards()[0].sections)), KeyboardInterrupt()])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(t.run(self.args, engine), 130)
        self.assertIn("1 completed (1 OK, 0 needing review); 1 new, 0 reused, 0 failed, 0 paused", output.getvalue())
        self.assertEqual(output.getvalue().count("Interrupted in "), 1)
        self.assertNotIn("Finished in ", output.getvalue())
        text = next((self.root / "outputs").glob("*.txt")).read_text()
        self.assertIn("STATUS: OK", text)
        self.assertNotIn("TEST FINISHED", text)
        self.assertIn("RUN: 2 calls | 100 known tokens", text)
        self.assertIn("unknown (2 call(s))", text)
        self.assertTrue(client.closed)


    def test_sample_failed_response_text_is_retained(self):
        self.sample_args("--attempts", "1")
        engine, client, _ = self.engine([response("Failed fixture text"), response(transcript())])
        self.assertEqual(t.run(self.args, engine), 1)
        text = next((self.root / "outputs").glob("*.txt")).read_text()
        self.assertIn("STATUS: FAILED", text)
        self.assertIn("SAVED RESPONSE", text)
        self.assertIn("Failed fixture text", text)
        self.assertIn("TEST FINISHED: 1 new", text)
        self.assertEqual(len(client.calls), 2)

    def test_sample_report_must_open_before_requests(self):
        self.sample_args()
        engine, client, _ = self.engine()
        with patch.object(t, "open_output_report", side_effect=OSError("fixture write failure")):
            with self.assertRaises(OSError):
                t.run(self.args, engine)
        self.assertEqual(client.calls, [])
        self.assertTrue(client.closed)

    def test_sample_openai_profiles_send_independent_requests(self):
        for model in ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "gpt-6-astra"):
            self.sample_args("--model", model, "--temperature", "auto")
            for _ in range(2):
                clock = Clock()
                client = FakeOpenAIClient([openai_response(transcript(card.sections)) for card in self.cards()])
                engine = t.Transcriber(self.args, client, clock.time, clock.sleep)
                with patch.object(t, "Journal", side_effect=AssertionError("cache access")):
                    self.assertEqual(t.run(self.args, engine), 0)
                self.assertEqual(len(client.calls), 2)
                for call in client.calls:
                    self.assertEqual(call["model"], model)
                    self.assertNotIn("previous_response_id", call)
                    self.assertNotIn("conversation", call)
                    self.assertNotIn("temperature", call)
                    self.assertFalse(call["store"])
            self.assertEqual(len(list((self.root / "outputs").glob(f"*_{model}_tauto.txt"))), 2)
        self.sample_args("--model", "gpt-6-astra")
        t.configure_test_run(self.args)
        self.assertIsNone(self.args.temperature)
        self.assertIsNone(t.parse_args(["--model", "gpt-6-astra"]).temperature)
        for model, options in (("gpt-6-astra", ["--temperature", "0.1"]),
                               ("gpt-6-astra", ["--reasoning-effort", "none"]),
                               ("gpt-5.6-sol", ["--reasoning-effort", "minimal"])):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                t.parse_args(["--model", model, *options])
        for model in ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol"):
            for temp in (0.1, 1.0):
                self.sample_args("--model", model, "--temperature", str(temp), "--reasoning-effort", "none")
                t.configure_test_run(self.args)
                config = t.generation_config(self.args)
                self.assertEqual(config["temperature"], temp)
                self.assertEqual(config["reasoning"], {"effort": "none"})

    def test_supplied_scans_preserve_pixels_and_pair_correctly(self):
        location = os.environ.get("EGG_SLIP_SAMPLE_DIR")
        if not location:
            self.skipTest("Set EGG_SLIP_SAMPLE_DIR to run supplied-scan verification")
        # Later conversations can add other photographs to the attachment folder.
        paths = sorted(Path(location).glob("*Accipiter_gentilis*.jpg"))
        self.assertEqual(len(paths), 3)
        for path in paths:
            name = path.name
            if name.startswith(("02-", "03-", "04-")):
                name = name[3:]
            name = name.replace("-A-", "(A)").replace("-B-", "(B)")
            (self.folder / name).write_bytes(path.read_bytes())
        cards = self.cards({"E4927", "E4268"})
        self.assertEqual(len(cards), 2)
        self.assertEqual(sum(len(card.paths) for card in cards), 3)
        for card in cards:
            for path in card.paths:
                self.assertEqual(t.prepare_image(path, 0), path.read_bytes())
            key, contents = t.prepare_card(card, prompts.build_prompt(card, self.db(), True), self.args)
            self.assertEqual(len(key), 64)
            self.assertEqual(len(contents[0]["parts"]), 1 + 2 * len(card.paths))


class TokenUsageTest(unittest.TestCase):
    def test_cached_input_and_reasoning_are_not_double_counted(self):
        raw = openai_response("test")
        raw.usage.input_tokens_details = NS(cached_tokens=80)
        usage = t.token_usage.read_usage(raw, "openai")
        self.assertEqual(usage["input"], 100)
        self.assertEqual(usage["billed_output"], 60)
        self.assertAlmostEqual(t.token_usage.estimate(usage, "gpt-5.6-luna"), 0.0000776)
        gemini = NS(usage_metadata=NS(prompt_token_count=100, candidates_token_count=40,
                     thoughts_token_count=20, total_token_count=160, cached_content_token_count=80))
        usage = t.token_usage.read_usage(gemini, "gemini")
        self.assertAlmostEqual(t.token_usage.estimate(usage, "gemini-3.5-flash-lite"), 0.0001584)

    def test_missing_usage_unknown_rates_and_empty_run(self):
        usage = t.token_usage.read_usage(None, "gemini")
        self.assertIsNone(t.token_usage.estimate(usage, "gemini-3.5-flash-lite"))
        self.assertIn("unknown in", t.token_usage.tokens_line(usage))
        self.assertEqual(t.token_usage.summary([]), "RUN: 0 calls | 0 tokens | $0.00")
        self.assertIn("unavailable", t.token_usage.averages([]))
        usage = t.token_usage.read_usage(openai_response("x"), "openai")
        self.assertIsNone(t.token_usage.estimate(usage, "new-model"))

    def test_dated_prices_and_long_context(self):
        from datetime import date
        usage = dict(input=300000, cached=100000, billed_output=100)
        self.assertAlmostEqual(t.token_usage.estimate(usage, "gpt-6-astra"), 4.2075)
        self.assertIsNone(t.token_usage.estimate(usage, "gpt-5.6-sol", date(2026, 11, 22)))
        before = t.token_usage.estimate(usage, "gemini-3.8-flash", date(2026, 12, 31))
        after = t.token_usage.estimate(usage, "gemini-3.8-flash", date(2027, 1, 1))
        self.assertEqual(after, before * 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
