"""pytest 公共环境。

让数据库与日志写入临时目录，避免测试污染仓库 data/ logs/；
配置文件仍指向项目真实 config/，保证“三个 YAML 可解析”是真实验收。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="mnr-phase0-test-"))

os.environ.setdefault("MNR_DATABASE_PATH", str(_TMP_ROOT / "market-test.db"))
os.environ.setdefault("MNR_LOG_DIR", str(_TMP_ROOT / "logs"))
os.environ.setdefault(
    "MNR_CONFIG_DIR",
    str(Path(__file__).resolve().parents[2] / "config"),
)
