import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DATA_DIR", _tmp)
os.environ.setdefault("DB_PATH", os.path.join(_tmp, "test.db"))
os.environ.setdefault("APP_PASSWORD", "pw-test")
os.environ.setdefault("SECRET_KEY", "k")
