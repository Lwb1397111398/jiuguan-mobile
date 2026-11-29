# -*- coding: utf-8 -*-
"""HTTPS 根证书落稳定位置（修打包版「TLS CA certificate bundle, invalid path」）。

根因（2026-11-29 老板截图实测）：build.bat 打的 PyInstaller 单文件 EXE 每次启动
把 certifi 的 cacert.pem 解压到 ``%TEMP%\\_MEIxxxx\\certifi\\cacert.pem``；api.py
的 requests 走 verify=True 默认值，**每次请求**都会去读这个临时目录里的证书。
系统「存储感知 / 磁盘清理」或杀毒/管家类软件定期清 %TEMP% 时，会把正在运行的
EXE 的 _MEI 目录一并删掉（程序本体不在 Temp，界面上毫无异常），之后所有 HTTPS
请求报「Could not find a suitable TLS CA certificate bundle, invalid path:
...Temp\\_MEI...」，重启重新解压一份才恢复——即老板遇到的「时常出现、必须重启
才能用」。

修法（启动时做一次 + 请求层自愈）：
- :func:`refresh`：把证书复制到应用数据目录 ``<数据目录>/ca-bundle.pem``
  （%APPDATA% 不在清理工具的 Temp 名单里），并设 SSL_CERT_FILE /
  REQUESTS_CA_BUNDLE 指向它——requests 在每次请求时重读 REQUESTS_CA_BUNDLE，
  从此不再依赖 _MEI 临时目录（certifi 被删也无所谓）。
- :func:`refresh(force=True)`：数据目录里的证书后来又被删时，从解压目录重新
  落地一次；api.py 的请求封装撞到 :func:`is_bundle_error` 就调用它并重发一次。
- 只在打包版（sys.frozen）生效：开发版 certifi 在 site-packages 路径稳定；
  手机版（Flet）不是 PyInstaller 冻结环境，同样不进这条链。

嵌入/重排（embedding.py / rerank.py）走标准库 urllib，证书用 Windows 系统证书
库，不依赖 certifi，不受此问题影响——本模块只为 requests 的 api.py 服务。
"""
import os
import shutil
import sys
import threading

# requests 认 REQUESTS_CA_BUNDLE（优先）与 CURL_CA_BUNDLE；SSL_CERT_FILE 管其他
# 读默认证书路径的调用方（顺手接管，无害）。
ENV_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
_TARGET_NAME = "ca-bundle.pem"


def is_bundle_error(exc: BaseException) -> bool:
    """requests「证书包文件不存在」的专属报错判据。

    该错误由 requests/adapters 以**裸 OSError** 抛出（不是 RequestException 子类），
    所以调用方 ``except requests.RequestException`` 接不住，只会掉进
    ``except Exception`` 被误标成「响应解析失败」。按报错原文判据识别。
    """
    return "TLS CA certificate bundle" in str(exc)


def _source_bundle() -> str | None:
    """解压目录里的证书源：_MEI/certifi/cacert.pem 优先，回退 certifi.where()。"""
    meipass = getattr(sys, "_MEIPASS", "") or ""
    cand = os.path.join(meipass, "certifi", "cacert.pem") if meipass else ""
    if cand and os.path.isfile(cand):
        return cand
    try:
        import certifi
        p = certifi.where()
        return p if p and os.path.isfile(p) else None
    except Exception:
        return None


def _target_path() -> str | None:
    """证书应落地的稳定位置：应用数据目录下 ca-bundle.pem。"""
    try:
        from .paths import app_data_dir
        return os.path.join(app_data_dir(), _TARGET_NAME)
    except Exception:
        return None


def refresh(force: bool = False) -> str | None:
    """把证书落到应用数据目录并接管环境变量；返回落地路径，失败返回 None。

    绝不抛异常（不能因它挡启动）；环境变量每次请求都被 requests 重读，
    所以这里改完立即对后续所有请求生效。
    """
    if not getattr(sys, "frozen", False):
        return None
    src = _source_bundle()
    target = _target_path()
    if not src or not target:
        return None
    try:
        if (force or not os.path.isfile(target)
                or os.path.getsize(target) != os.path.getsize(src)):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            # 带线程号命名临时文件：并发自愈各自落各的，os.replace 原子换名
            tmp = "%s.tmp%d" % (target, threading.get_ident())
            shutil.copyfile(src, tmp)
            os.replace(tmp, target)
    except Exception:
        return None
    for k in ENV_KEYS:
        os.environ[k] = target
    return target
