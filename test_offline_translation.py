import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import offline_translation as offline
import translator


class OfflineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        paths = patch('translator.readerconfig.data_dir', return_value=Path(directory.name))
        paths.start()
        self.addCleanup(paths.stop)

    def test_offline_upgrade_keeps_previous_api_details(self):
        translator._settings_path().write_text(json.dumps({
            'provider': 'custom', 'model': 'previous', 'api_base': 'https://example.com/v1',
            'encrypted_key': 'kept'}))
        public = translator.get_settings()
        self.assertEqual(public['provider'], 'local')
        self.assertEqual(public['model'], 'previous')
        self.assertTrue(public['key_configured'])
        self.assertNotIn('encrypted_key', public)
        self.assertEqual(translator.save_settings({'provider': 'custom'})['provider'], 'custom')

    def test_doc_glossary_and_no_remote_fallback(self):
        translator.save_settings({'glossary': [
            {'source': 'Geist', 'target': '精神', 'from_lang': 'de', 'to_lang': 'zh-TW'},
            {'source': 'Geist', 'target': '心靈', 'from_lang': 'de', 'to_lang': 'zh-TW', 'doc_id': 7}]})
        with patch.object(offline, 'translate', return_value='心靈') as infer:
            self.assertEqual(translator.translate('Geist', 'de', 'zh-TW', 7)['translated'], '心靈')
            self.assertEqual(infer.call_args.args[4], [('Geist', '心靈')])
            translator.translate_document_segment('Geist', 'de', 'zh-TW', 8)
            self.assertEqual(infer.call_args.args[4], [('Geist', '精神')])
        with patch.object(offline, 'translate', side_effect=offline.ModelError('未就绪')), patch.object(translator, '_translate_cached') as cloud:
            with self.assertRaises(translator.TranslationError):
                translator.translate('Buch', 'de', 'en')
            cloud.assert_not_called()

    def test_book_profile_stable_for_other_books_and_changes_for_own_terms(self):
        before = translator.document_profile('en', 'de', 7)
        translator.save_settings({'glossary': [{'source': 'mind', 'target': 'Geist', 'doc_id': 8}]})
        self.assertEqual(before, translator.document_profile('en', 'de', 7))
        self.assertNotEqual(before, translator.document_profile('en', 'de', 8))

    def test_splitting_preserves_letters_and_auto_source(self):
        original = 'Das Bewusstsein. ' * 270
        chunks = list(offline.split_text(original))
        self.assertGreater(len(chunks), 1)
        self.assertEqual(''.join(''.join(chunks).split()), ''.join(original.split()))
        with patch.object(offline, 'translate', return_value='文本'):
            self.assertEqual(translator.translate('Text', 'auto', 'zh-CN')['translated'], '文本')


if __name__ == '__main__':
    unittest.main()
