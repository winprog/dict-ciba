"""窗口黑名单（禁止取词的应用/窗口）——「窗口标记」方案的落地实现。

背景：Wayland 原生窗口（如 --ozone-platform=wayland 的 VS Code）在 X11 侧
不可见，无法通过 WM_CLASS/WM_NAME 识别真实身份。at-spi 是唯一可靠的
Wayland 原生窗口识别通道（需先启用 org.gnome.desktop.interface
toolkit-accessibility，且本模块作为活跃 AT 客户端连接才能唤醒 Chromium
注册 a11y 树）。取词服务据此拿到「当前活动窗口」的应用名与标题，命中
黑名单则禁止取词。

技术要点：
- .venv 无 gi 绑定，at-spi 查询须以子进程方式跑系统 python3。
- 应用名精确匹配；窗口标题做子串匹配（关键词命中即可）。
- 匹配大前提是「正在标记者/将被拦截的窗口是当前活动窗口」。取词触发
  点在用户选中文本（PRIMARY 变化）的瞬间，活动窗口即用户所在窗口。
"""

import json
import os
import shutil
import subprocess

try:
    from services.logger import get_logger
except Exception:  # 独立运行兜底
    import logging
    get_logger = logging.getLogger

BLOCKLIST_FILE = os.path.expanduser("~/.ciba_window_blocklist.json")

# 默认黑名单（内置「已知问题窗口」）：VS Code 的 Trae Chat 对话框会向
# PRIMARY 填入打字字符导致误取词，且 Wayland 原生窗口只能经 at-spi 识别
# 为 code 应用。用户已明确该窗口是有问题的，故首次启动即自动标记，
# 无需让用户再去手动配置。用户自行增删后以文件内容为准。
DEFAULT_APPS = ["code"]
DEFAULT_TITLES = ["Visual Studio Code"]

_blocklist_instance = None


def get_blocklist():
    """模块级单例：取词服务与 GUI 配置界面共享同一份黑名单数据。"""
    global _blocklist_instance
    if _blocklist_instance is None:
        _blocklist_instance = WindowBlocklist()
    return _blocklist_instance


class WindowBlocklist:
    """禁止取词的应用名/窗口标题关键词列表。

    持久化 JSON：
        {"apps": ["code"], "titles": ["Visual Studio Code"],
         "initialized": true}
    initialized 标志：首次启动写入默认黑名单后置位；此后仅以文件内容为
    准，用户如何增删都不再被默认值覆盖。

    线程安全说明：仅在 GUI 主线程 + 取词服务线程读取，由调用方保证
    读写时序；写入时整体替换，避免并发脏写。
    """

    def __init__(self, path=None):
        self.path = path or BLOCKLIST_FILE
        self._log = get_logger(__name__)
        self._apps = []
        self._titles = []
        self._initialized = False
        self._load()

    # ---- 持久化 ----
    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self._initialized = bool(raw.get("initialized"))
            self._apps = [str(x) for x in (raw.get("apps") or []) if str(x).strip()]
            self._titles = [str(x) for x in (raw.get("titles") or []) if str(x).strip()]
        except Exception:
            # 文件不存在或损坏：视为全新未初始化
            self._apps, self._titles = [], []
            self._initialized = False
        if not self._initialized:
            # 首次启动（无配置文件或未初始化）：写入内置默认黑名单，
            # 让「已知问题窗口」自动生效，无需用户手动标记。
            for app in DEFAULT_APPS:
                if app not in self._apps:
                    self._apps.append(app)
            for kw in DEFAULT_TITLES:
                if kw not in self._titles:
                    self._titles.append(kw)
            self._initialized = True
            self._save()

    def _save(self):
        try:
            data = {"apps": self._apps, "titles": self._titles,
                    "initialized": self._initialized}
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self._log.warning(f"WindowBlocklist 保存失败: {e}")

    # ---- 条目管理 ----
    def add_app(self, app):
        app = str(app).strip()
        if app and app not in self._apps:
            self._apps.append(app)
            self._save()

    def add_title(self, keyword):
        keyword = str(keyword).strip()
        if keyword and keyword not in self._titles:
            self._titles.append(keyword)
            self._save()

    def remove(self, kind, value):
        """kind: "apps" | "titles"。移除后落盘。"""
        if kind == "apps" and value in self._apps:
            self._apps.remove(value)
            self._save()
        elif kind == "titles" and value in self._titles:
            self._titles.remove(value)
            self._save()

    def list_apps(self):
        return list(self._apps)

    def list_titles(self):
        return list(self._titles)

    def is_empty(self):
        return not self._apps and not self._titles

    # ---- 匹配 ----
    def is_blocked(self, app, title=""):
        """命中黑名单返回 True：应用名精确匹配，或标题含任一关键词。"""
        if app and app in self._apps:
            return True
        if title:
            title_l = title.lower()
            for k in self._titles:
                if k.lower() in title_l:
                    return True
        return False


def _find_gi_python():
    """定位可用的（带 gi 的）python3。

    .venv 无 gi，须回退到系统 python3。优先用同一解释器探测；
    失败则依次尝试 shutil.which("python3") 与 /usr/bin/python3。
    探测结果进程内缓存，避免每次黑名单查询重复起子进程验证。
    """
    if _find_gi_python._cached:
        return _find_gi_python._cached
    import sys
    candidates = []
    try:
        candidates.append(sys.executable)  # 当前解释器（GUI 内的 .venv）
    except Exception:
        pass
    which = shutil.which("python3")
    if which:
        candidates.append(which)
    candidates.append("/usr/bin/python3")
    for cand in dict.fromkeys(candidates):  # 去重保序
        try:
            r = subprocess.run(
                [cand, "-c", "import gi, sys; sys.exit(0)"],
                capture_output=True, timeout=5,
            )
            if r.returncode == 0:
                _find_gi_python._cached = cand
                return cand
        except Exception:
            continue
    return None


_find_gi_python._cached = None


def get_active_window(timeout=5.0):
    """查询当前活动窗口。

    返回窗口字典 {"app","title","role"}（首个 ACTIVE 窗口），
    失败/超时/无活动窗口时返回 None——调用方应视为「不进行拦截」，
    宁可漏拦截也不让查询故障阻断正常取词。
    """
    probe = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "atspi_window_probe.py")
    py = _find_gi_python()
    if not py:
        return None
    try:
        r = subprocess.run(
            [py, probe],
            capture_output=True, text=True, timeout=timeout,
        )
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout)
        wins = data.get("windows") or []
        if not wins:
            return None
        return wins[0]
    except Exception:
        return None