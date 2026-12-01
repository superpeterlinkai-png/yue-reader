import unittest
from unittest.mock import MagicMock, patch

import requests

import translator


class TranslatorTests(unittest.TestCase):
    def setUp(self):
        translator._translate_cached.cache_clear()
        settings = patch('translator._read_settings', return_value={'provider': 'mymemory'})
        settings.start()
        self.addCleanup(settings.stop)

    def response(self, translated="译文", status=200, details="", http_status=200):
        response = MagicMock()
        response.status_code = http_status
        response.json.return_value = {
            "responseStatus": status,
            "responseDetails": details,
            "responseData": {"translatedText": translated},
        }
        return response

    def test_utf8_byte_limit_and_no_lost_nonspace_text(self):
        text = ("这是经验与认知的区分。" * 70) + "😀" * 60
        segments = translator.split_segments(text)
        self.assertGreater(len(segments), 1)
        self.assertTrue(all(len(s.encode("utf-8")) <= 500 for s, _ in segments))
        self.assertEqual("".join(s for s, _ in segments), text)

    def test_paragraphs_are_separate_queries(self):
        self.assertEqual(translator.split_segments("First paragraph.\n\nSecond paragraph."),
                         [("First paragraph.", "\n\n"), ("Second paragraph.", "\n\n")])

    @patch("translator.requests.Session")
    def test_only_requested_text_sent_with_explicit_languages_and_cached(self, session_type):
        session = session_type.return_value.__enter__.return_value
        session.get.return_value = self.response("学习需要阅读。")
        result = translator.translate("Learning requires reading.", "en", "zh-CN")
        self.assertEqual(result["translated"], "学习需要阅读。")
        self.assertEqual(result["provider"], "MyMemory（在线）")
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], translator.ENDPOINT)
        self.assertEqual(kwargs["params"], {"q": "Learning requires reading.", "langpair": "en|zh-CN", "mt": 1})
        self.assertFalse(kwargs["allow_redirects"])
        translator.translate("Learning requires reading.", "en", "zh-CN")
        self.assertEqual(session.get.call_count, 1)

    @patch("translator.requests.Session")
    def test_validation_does_not_use_network(self, session_type):
        for text, source in [("", "en"), ("x" * 1501, "en"), ("test", "auto"), ("x\x00", "en")]:
            with self.assertRaises(translator.TranslationError):
                translator.translate(text, source)
        self.assertEqual(translator.translate("hello", "en", "en")["translated"], "hello")
        session_type.assert_not_called()

    def test_request_budget(self):
        with self.assertRaises(translator.TranslationError) as caught:
            translator.split_segments("\n\n".join(["one"] * 17))
        self.assertEqual(caught.exception.code, "too_many_segments")

    def test_quota_not_returned_as_translation(self):
        response = self.response("MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY.", 403)
        with self.assertRaises(translator.TranslationError) as caught:
            translator._parse_response(response)
        self.assertEqual(caught.exception.code, "quota_exceeded")
        self.assertEqual(caught.exception.http_status, 429)

    def test_invalid_and_empty_provider_response(self):
        for response in [self.response(""), self.response("x", http_status=503)]:
            with self.assertRaises(translator.TranslationError):
                translator._parse_response(response)

    @patch("translator.requests.Session")
    def test_timeout_is_clear_and_request_not_retried(self, session_type):
        session = session_type.return_value.__enter__.return_value
        session.get.side_effect = requests.Timeout()
        with self.assertRaises(translator.TranslationError) as caught:
            translator.translate("A short sentence.")
        self.assertEqual(caught.exception.code, "timeout")
        self.assertEqual(session.get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
