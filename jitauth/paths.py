"""程序的数据目录（配置、日志、浏览器资料）。

源码运行时就是项目根目录；打包成 exe 后是 exe 所在的安装目录。
这样安装后的 config.json / logs 不会跑进 PyInstaller 的临时解压目录。
设置环境变量 ``JIT_HOME`` 可以强制指定，方便离线测试和隔离数据。
"""
from __future__ import annotations

import os
import sys


def resolve_app_dir(*, frozen: bool | None = None, executable: str | None = None,
                    package_file: str | None = None, env_home: str | None = None) -> str:
    """返回可写数据根目录。``package_file`` 指向 ``jitauth`` 包里的任意文件。"""
    if env_home is None:
        env_home = os.environ.get("JIT_HOME")
    if env_home:
        return os.path.abspath(os.path.expanduser(env_home))
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        return os.path.dirname(os.path.abspath(executable or sys.executable))
    if package_file is None:
        package_file = __file__
    return os.path.dirname(os.path.dirname(os.path.abspath(package_file)))


APP_DIR = resolve_app_dir()
LOG_DIR = os.path.join(APP_DIR, "logs")
