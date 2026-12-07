from datetime import date
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from PIL import Image

from plant_care.gemini import AnalysisError, MODEL, SYSTEM, analyze, analysis_context, suggest_photo_note
from plant_care.storage import PlantStore

RESULT = {"summary": "기록을 참고한 제안", "identity": "사진만으로 종류를 확정할 수 없습니다.",
          "observations": ["최근 물주기 기록이 있습니다."],
          "checks": ["흙 상태를 확인하세요."], "care_guide": ["흙 상태를 확인한 뒤 물주기를 판단하세요."],
          "actions": ["흙이 젖었다면 물을 더 주지 마세요."],
          "uncertainty": "사진만으로 흙 수분을 판단할 수 없습니다."}


def response_bytes(result=RESULT, status="completed"):
    return json.dumps({"status": status, "steps": [{"type": "model_output", "content": [
        {"type": "text", "text": json.dumps(result)}]}], "usage": {"total_tokens": 100}}).encode()


class GeminiTests(unittest.TestCase):
    def test_photo_note_sends_one_clean_image_without_plant_history(self):
        image = Image.new("RGB", (20, 20), "green")
        buffer = BytesIO()
        image.save(buffer, "PNG")
        with patch("plant_care.gemini.urlopen") as http:
            http.return_value.__enter__.return_value.read.return_value = response_bytes({"note": "녹색 잎이 보입니다."})
            note = suggest_photo_note("local-test-key", buffer.getvalue())
        self.assertEqual(note, "녹색 잎이 보입니다.")
        http.assert_called_once()
        request = http.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual([item["type"] for item in payload["input"]], ["text", "image"])
        self.assertEqual(payload["input"][1]["mime_type"], "image/jpeg")
        self.assertFalse(payload["store"])
        self.assertEqual(payload["response_format"]["schema"]["required"], ["note"])
        self.assertIn("하루 동안의 광량", payload["system_instruction"])
        self.assertNotIn("local-test-key", request.full_url)

    def test_photo_note_failure_does_not_retry_or_accept_invalid_image(self):
        with patch("plant_care.gemini.urlopen") as http, self.assertRaises(ValueError):
            suggest_photo_note("test-key", b"not an image")
        http.assert_not_called()
        image = Image.new("RGB", (20, 20), "green")
        buffer = BytesIO()
        image.save(buffer, "PNG")
        with patch("plant_care.gemini.urlopen", side_effect=TimeoutError("private details")) as http:
            with self.assertRaises(AnalysisError) as raised:
                suggest_photo_note("test-key", buffer.getvalue())
        self.assertNotIn("private details", str(raised.exception))
        http.assert_called_once()

    def test_completed_watering_is_distinct_from_next_action(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PlantStore(folder)
            plant = store.add_plant('집 식물', species='피라칸다속 추정')
            log_id = store.add_log(plant, 'watering', date.today(), notes='오늘 물을 줬어요')
            log = store.list_logs(plant)[0]
            context = analysis_context(store, plant, '물주기 기록', False, current_record=log)
            self.assertEqual(context['current_record'], {
                'kind': 'watering', 'occurred_on': log['occurred_on'],
                'notes': '오늘 물을 줬어요', 'outcome': 'unrecorded',
            })
            self.assertEqual(context['plant']['species'], '피라칸다속 추정')
            self.assertNotIn('id', context['current_record'])
            self.assertIn('이미 저장한 완료된 관리', SYSTEM)
            self.assertIn('다음 물주기 전에', SYSTEM)
    def test_429_codes_are_distinguished_without_exposing_raw_message_or_retrying(self):
        for code, text in (("rate_limit_exceeded", "분당·초당"), ("quota_exceeded", "일일"), ("too_many_requests", "집중")):
            payload = json.dumps({"error": {"code": code, "message": "private key and project information"}}).encode()
            error = HTTPError("https://example.invalid", 429, "private detail", {"Retry-After": "45"}, BytesIO(payload))
            with self.subTest(code=code), patch("plant_care.gemini.urlopen", side_effect=error) as http:
                with self.assertRaises(AnalysisError) as raised:
                    analyze("test-secret-key", {})
                safe = raised.exception
                self.assertEqual(safe.http_status, 429)
                self.assertEqual(safe.error_code, code)
                self.assertEqual(safe.retry_after_seconds, 45)
                self.assertIn(text, str(safe))
                self.assertNotIn("private", str(safe))
                self.assertNotIn("test-secret-key", str(safe))
                self.assertEqual("45초" in str(safe), code != "quota_exceeded")
                self.assertTrue(error.fp.closed)
                http.assert_called_once()

    def test_unknown_malformed_oversized_429_does_not_guess_daily_or_free_limit(self):
        for payload in (b"invalid", b"[]", b'null', b'{"error":{"code":429,"message":"private secret"}}',
                        b'{"error":{"code":"private secret"}}', b'{"error":{"code":[]}}', b'x' * 65_537):
            for header in ("private secret", "99999999999", "-1", "86401", "Wed, 21 Oct 2026 07:28:00 GMT"):
                error = HTTPError("https://example.invalid", 429, "private detail", {"Retry-After": header}, BytesIO(payload))
                with self.subTest(payload=payload[:30], header=header), patch("plant_care.gemini.urlopen", side_effect=error) as http:
                    with self.assertRaises(AnalysisError) as raised:
                        analyze("test-secret-key", {})
                    self.assertIsNone(raised.exception.error_code)
                    self.assertIsNone(raised.exception.retry_after_seconds)
                    self.assertIn("세부 원인은 확인되지", str(raised.exception))
                    self.assertNotIn("일일 할당량에 도달", str(raised.exception))
                    self.assertNotIn("무료", str(raised.exception))
                    self.assertNotIn("private", str(raised.exception))
                    http.assert_called_once()

    def test_missing_key_never_calls_network(self):
        with patch("plant_care.gemini.urlopen") as http, self.assertRaises(AnalysisError):
            analyze("", {})
        http.assert_not_called()

    def test_request_uses_header_key_photo_structured_output_and_no_server_storage(self):
        image = Image.new("RGB", (20, 20), "green")
        buffer = BytesIO()
        image.save(buffer, "PNG")
        with patch("plant_care.gemini.urlopen") as http:
            http.return_value.__enter__.return_value.read.return_value = response_bytes()
            result, usage = analyze("local-test-key", {"has_photo": True}, buffer.getvalue())
        self.assertEqual(result, RESULT)
        self.assertEqual(usage, {"total_tokens": 100})
        http.assert_called_once()
        request = http.call_args.args[0]
        payload = json.loads(request.data)
        self.assertNotIn("local-test-key", request.full_url)
        self.assertEqual(request.get_header("X-goog-api-key"), "local-test-key")
        self.assertFalse(payload["store"])
        self.assertEqual(payload["model"], MODEL)
        self.assertEqual(payload["generation_config"]["thinking_level"], "minimal")
        self.assertEqual(http.call_args.kwargs["timeout"], 55)
        self.assertEqual(payload["input"][1]["mime_type"], "image/jpeg")
        self.assertEqual(payload["response_format"]["mime_type"], "application/json")

    def test_request_labels_historical_images_before_current_image(self):
        image = Image.new('RGB', (20, 20), 'green')
        buffer = BytesIO()
        image.save(buffer, 'PNG')
        with patch('plant_care.gemini.urlopen') as http:
            http.return_value.__enter__.return_value.read.return_value = response_bytes()
            analyze('test-key', {'photo_source': '이번 기록 · 2026-11-14'}, buffer.getvalue(),
                    previous_photos=[('기록 날짜 2026-11-12', buffer.getvalue()),
                                     ('기록 날짜 2026-11-13', buffer.getvalue())])
        payload = json.loads(http.call_args.args[0].data)
        self.assertEqual([item['type'] for item in payload['input']],
                         ['text', 'text', 'image', 'text', 'image', 'text', 'image'])
        self.assertIn('2026-11-12', payload['input'][1]['text'])
        self.assertIn('2026-11-13', payload['input'][3]['text'])
        self.assertIn('2026-11-14', payload['input'][5]['text'])

    def test_bad_responses_are_rejected(self):
        for raw in (b"invalid", response_bytes({}, "incomplete"), response_bytes({}),
                    response_bytes({**RESULT, "actions": "not a list"}),
                    response_bytes({**RESULT, "summary": ""})):
            with self.subTest(raw=raw), patch("plant_care.gemini.urlopen") as http:
                http.return_value.__enter__.return_value.read.return_value = raw
                with self.assertRaises(AnalysisError):
                    analyze("test-key", {})

    def test_http_errors_hide_response_and_do_not_retry(self):
        for code in (400, 401, 402, 403, 404, 413, 429, 500, 502, 503, 504):
            error = HTTPError("https://example.invalid", code, "secret-error-detail", {}, None)
            with self.subTest(code=code), patch("plant_care.gemini.urlopen", side_effect=error) as http:
                with self.assertRaises(AnalysisError) as raised:
                    analyze("test-key", {})
                self.assertNotIn("secret-error-detail", str(raised.exception))
                self.assertEqual(raised.exception.http_status, code)
                if code == 429:
                    self.assertIn("한도", str(raised.exception))
                if code in (500, 502, 503, 504):
                    self.assertIn(f"HTTP {code}", str(raised.exception))
                http.assert_called_once()

    def test_timeout_and_connection_failure_are_distinguished_without_retry_or_private_details(self):
        for error, expected in ((TimeoutError("private details"), "시간이 초과"),
                                (URLError(TimeoutError("private details")), "시간이 초과"),
                                (URLError("private details"), "앱 서버에서 Gemini에 연결")):
            with self.subTest(error=type(error).__name__), patch("plant_care.gemini.urlopen", side_effect=error) as http:
                with self.assertRaises(AnalysisError) as raised:
                    analyze("test-key", {})
                self.assertIn(expected, str(raised.exception))
                self.assertNotIn("private details", str(raised.exception))
                http.assert_called_once()

    def test_invalid_photo_never_calls_network(self):
        with patch("plant_care.gemini.urlopen") as http, self.assertRaises(ValueError):
            analyze("test-key", {}, b"invalid photo")
        http.assert_not_called()

    def test_existing_records_survive_new_table_and_analysis_persists_with_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PlantStore(folder)
            plant = store.add_plant("몬스테라", notes="처음 상태")
            other = store.add_plant("다른 식물")
            store.add_log(plant, "watering", date.today(), notes="첫 물주기")
            store.add_log(other, "watering", date.today(), notes="다른 식물 메모")
            context = analysis_context(store, plant, "잎이 처져요", False)
            self.assertNotIn("photo_path", json.dumps(context))
            self.assertNotIn("다른 식물 메모", json.dumps(context, ensure_ascii=False))
            store.add_analysis(plant, MODEL, context, RESULT, {"total_tokens": 100})
            store.add_log(plant, "observation", date.today(), notes="나중에 추가한 기록")
            reopened = PlantStore(folder)
            analysis = reopened.list_analyses(plant)[0]
            self.assertEqual(analysis["result"], RESULT)
            self.assertEqual(len(analysis["input"]["recent_care_logs"]), 1)
            self.assertEqual(reopened.list_analyses(other), [])
            self.assertEqual(len(reopened.list_logs(plant)), 2)
            self.assertEqual(reopened.export_plant(plant)["ai_analyses"][0]["usage"]["total_tokens"], 100)
            self.assertNotIn("test-key", Path(reopened.db_path).read_bytes().decode("utf-8", errors="ignore"))
