"""Local configuration. User paths and settings never belong in the source tree."""
from pathlib import Path
import json
import os
import sys


def app_data_root():
    if os.name=='nt':
        base=Path(os.environ.get('LOCALAPPDATA',Path.home()/'AppData'/'Local'))
    elif sys.platform=='darwin':
        base=Path.home()/'Library'/'Application Support'
    else:
        base=Path(os.environ.get('XDG_DATA_HOME',Path.home()/'.local'/'share'))
    return base/'YueReader'


def _config_file():
    if os.environ.get('READER_CONFIG_FILE'):
        return Path(os.environ['READER_CONFIG_FILE']).expanduser().resolve()
    launch_root=Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent
    alongside=launch_root/'local-config.json'
    return alongside if alongside.is_file() else app_data_root()/'local-config.json'


def _configured_path(env_name,key,default):
    if os.environ.get(env_name):
        return Path(os.environ[env_name]).expanduser().resolve()
    config_file=_config_file()
    try:
        values=json.loads(config_file.read_text(encoding='utf-8-sig'))
        value=values.get(key)
        if value:
            path=Path(str(value)).expanduser()
            return (path if path.is_absolute() else config_file.parent/path).resolve()
    except (OSError,ValueError,TypeError):
        pass
    return Path(default).resolve()


def data_dir():
    return _configured_path('READER_DATA_DIR','data_dir',app_data_root()/'data')


def tools_manifest():
    return _configured_path('READER_TOOLS_MANIFEST','tools_manifest',app_data_root()/'tools.json')
