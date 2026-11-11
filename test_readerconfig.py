from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import readerconfig


class ReaderConfigTest(unittest.TestCase):
    def test_default_data_directory_is_user_application_data(self):
        env={k:v for k,v in os.environ.items() if not k.startswith('READER_')}
        env['READER_CONFIG_FILE']=str(Path('missing-local-config.json').resolve())
        with patch.dict(os.environ,env,clear=True):
            self.assertEqual(readerconfig.data_dir(),(readerconfig.app_data_root()/'data').resolve())

    def test_environment_overrides_private_relative_config(self):
        work=Path(__file__).resolve().parent/'.test-work'; work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as temp:
            root=Path(temp)
            config=root/'local-config.json'
            config.write_text(json.dumps({'data_dir':'my-data','tools_manifest':'tools.json'}),encoding='utf-8')
            env={k:v for k,v in os.environ.items() if not k.startswith('READER_')}
            env['READER_CONFIG_FILE']=str(config)
            with patch.dict(os.environ,env,clear=True):
                self.assertEqual(readerconfig.data_dir(),root/'my-data')
                self.assertEqual(readerconfig.tools_manifest(),root/'tools.json')
                with patch.dict(os.environ,{'READER_DATA_DIR':str(root/'override')}):
                    self.assertEqual(readerconfig.data_dir(),root/'override')


if __name__=='__main__': unittest.main(verbosity=2)
