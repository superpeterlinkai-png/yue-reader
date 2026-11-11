import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,MagicMock
import translator
from secret_store import protect_secret,unprotect_secret


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.patch=patch('translator.readerconfig.data_dir',return_value=Path(self.temp.name));self.patch.start()
    def tearDown(self):self.patch.stop();self.temp.cleanup()
    def test_no_key_exposed_and_unsafe_base_rejected(self):
        self.assertEqual(translator.get_settings()['provider'],'mymemory')
        for base in ['http://remote.example/v1','https://key@example.org/v1','https://example.org/v1?key=secret']:
            with self.assertRaises(translator.TranslationError):translator.save_settings({'provider':'custom','api_base':base,'model':'test'})
    @unittest.skipUnless(os.name=='nt','Windows DPAPI test')
    def test_dpapi_roundtrip_and_saved_key_not_plaintext(self):
        secret='unit-test-value-only'
        encrypted=protect_secret(secret)
        self.assertEqual(unprotect_secret(encrypted),secret)
        result=translator.save_settings({'provider':'custom','api_base':'https://example.org/v1','model':'test','api_key':secret})
        self.assertTrue(result['key_configured']);self.assertNotIn(secret,str(result))
        self.assertNotIn(secret,translator._settings_path().read_text())
        translator.save_settings({'provider':'mymemory','clear_key':True})
        self.assertFalse(translator.get_settings()['key_configured'])
    @patch('translator.requests.post')
    def test_custom_sends_selected_text_only_without_redirects(self,post):
        translator.save_settings({'provider':'custom','api_base':'http://127.0.0.1:1234/v1','model':'local-model'})
        response=MagicMock(status_code=200);response.json.return_value={'choices':[{'message':{'content':'译文'}}]};post.return_value=response
        result=translator.translate('A chosen passage.','en','zh-CN')
        self.assertEqual(result['translated'],'译文')
        args,kwargs=post.call_args
        self.assertEqual(args[0],'http://127.0.0.1:1234/v1/chat/completions')
        self.assertEqual(kwargs['json']['messages'][1]['content'],'A chosen passage.')
        self.assertFalse(kwargs['allow_redirects'])

if __name__=='__main__':unittest.main()
