""""窗口标记「禁止取词」拦截的单元测试。

覆盖取词服务中 _window_blocked 的三大行为：
1. 命中黑名单（应用名/标题子串）时返回 True，阻断取词；
2. 未命中/黑名单不可用/查询失败时放行（返回 False），不阻断正常取词；
3. 活动窗口身份短时缓存：窗口未切换时复用结果，不反复起子进程。
"""
import services.word_capture_service as wcs
from services.word_capture_service import WordCaptureService


class FakeBlocklist:
    """黑名单桩：只按预置数据判定，不落盘。"""

    def __init__(self, apps=(), titles=()):
        self._apps = list(apps)
        self._titles = list(titles)

    def is_blocked(self, app, title=""):
        if app and app in self._apps:
            return True
        if title:
            tl = title.lower()
            for k in self._titles:
                if k.lower() in tl:
                    return True
        return False


def make_service():
    svc = WordCaptureService()
    svc._blocklist = FakeBlocklist(apps=("code",), titles=("Visual Studio Code",))
    svc._blocklist_win_cache = None
    svc.blocklist_check_timeout = 5.0
    return svc


class TestWindowBlocked:
    def test_blocked_by_app(self, monkeypatch):
        """活动窗口应用名精确命中黑名单 → 阻断。"""
        svc = make_service()
        monkeypatch.setattr(
            wcs.window_blocklist, "get_active_window",
            lambda timeout=5.0: {"app": "code", "title": "... - Visual Studio Code", "role": "frame"},
        )
        assert svc._window_blocked() is True

    def test_blocked_by_title_keyword(self, monkeypatch):
        """窗口标题含黑名单关键词 → 阻断。"""
        svc = make_service()
        monkeypatch.setattr(
            wcs.window_blocklist, "get_active_window",
            lambda timeout=5.0: {"app": "unknown", "title": "Trae Chat - Visual Studio Code", "role": "frame"},
        )
        assert svc._window_blocked() is True

    def test_not_blocked_normal_window(self, monkeypatch):
        """非黑名单窗口不阻断。"""
        svc = make_service()
        monkeypatch.setattr(
            wcs.window_blocklist, "get_active_window",
            lambda timeout=5.0: {"app": "evince", "title": "some.pdf", "role": "frame"},
        )
        assert svc._window_blocked() is False

    def test_query_failure_releases(self, monkeypatch):
        """at-spi 查询失败/无活动窗口 → 放行。"""
        svc = make_service()
        monkeypatch.setattr(
            wcs.window_blocklist, "get_active_window",
            lambda timeout=5.0: None,
        )
        assert svc._window_blocked() is False

    def test_blocklist_unavailable_releases(self, monkeypatch):
        """黑名单模块不可用（window_blocklist=None）→ 放行。"""
        svc = make_service()
        svc._blocklist = None
        assert svc._window_blocked() is False

    def test_cache_reuses_result(self, monkeypatch):
        """活动窗口身份缓存：TTL 内复用上次结果，不重复起子进程。"""
        svc = make_service()
        calls = {"n": 0}

        def fake_query(timeout=5.0):
            calls["n"] += 1
            return {"app": "code", "title": "x - Visual Studio Code", "role": "frame"}

        monkeypatch.setattr(wcs.window_blocklist, "get_active_window", fake_query)
        # 第一次查询
        assert svc._window_blocked() is True
        # 第二次（缓存命中）不应再次查询
        assert svc._window_blocked() is True
        assert calls["n"] == 1

    def test_cache_expires(self, monkeypatch):
        """超过 TTL 后重新查询。"""
        svc = make_service()
        calls = {"n": 0}

        def fake_query(timeout=5.0):
            calls["n"] += 1
            return {"app": "evince", "title": "some.pdf", "role": "frame"}

        monkeypatch.setattr(wcs.window_blocklist, "get_active_window", fake_query)
        now = [1000.0]
        monkeypatch.setattr(wcs.time, "time", lambda: now[0])
        svc._window_blocked()
        assert calls["n"] == 1
        now[0] += svc._blocklist_cache_ttl + 0.1
        svc._window_blocked()
        assert calls["n"] == 2


class TestDefaultBlacklist:
    def test_first_run_injects_defaults(self, tmp_path):
        """首次启动（无配置文件）自动写入内置默认黑名单（VS Code）。"""
        from services.window_blocklist import (
            WindowBlocklist, DEFAULT_APPS, DEFAULT_TITLES,
        )

        p = tmp_path / "bl.json"
        bl = WindowBlocklist(path=str(p))
        assert bl.list_apps() == DEFAULT_APPS
        assert bl.list_titles() == DEFAULT_TITLES

    def test_user_removal_persists(self, tmp_path):
        """用户删掉默认项后，不得被默认值再次覆盖。"""
        from services.window_blocklist import WindowBlocklist

        p = tmp_path / "bl.json"
        bl = WindowBlocklist(path=str(p))
        for app in list(bl.list_apps()):
            bl.remove("apps", app)
        for kw in list(bl.list_titles()):
            bl.remove("titles", kw)
        assert bl.list_apps() == []
        assert bl.list_titles() == []
        assert bl.is_empty() is True
        # 重新加载（文件已 initialized）→ 仍为空，默认值不回来
        bl2 = WindowBlocklist(path=str(p))
        assert bl2.list_apps() == []
        assert bl2.list_titles() == []
        assert bl2.is_empty() is True

    def test_legacy_file_without_flag_is_initialized(self, tmp_path):
        """旧格式（无 initialized 标志）应被升级：注入默认并打标。"""
        import json as _json
        from services.window_blocklist import WindowBlocklist

        p = tmp_path / "bl.json"
        p.write_text(_json.dumps({"apps": [], "titles": []}), encoding="utf-8")
        bl = WindowBlocklist(path=str(p))
        app = bl.list_apps()
        assert "code" in app
        raw = _json.loads(p.read_text(encoding="utf-8"))
        assert raw.get("initialized") is True


class TestBlocklistMatching:
    def test_app_exact_and_title_substring(self, tmp_path):
        """应用名精确 + 标题子串双维度匹配。"""
        from services.window_blocklist import WindowBlocklist

        bl = WindowBlocklist(path=str(tmp_path / "bl.json"))
        bl.add_app("code")
        bl.add_title("Visual Studio Code")
        assert bl.is_blocked("code", "anything") is True
        assert bl.is_blocked("Code", "anything") is False  # 大小写敏感（应用名）
        assert bl.is_blocked("app", "look - Visual Studio Code") is True
        assert bl.is_blocked("app", "look - visual studio CODE") is True  # 标题忽略大小写
        assert bl.is_blocked("app", "look") is False

    def test_persistence_roundtrip(self, tmp_path):
        """JSON 持久化往返一致。"""
        from services.window_blocklist import WindowBlocklist

        p = str(tmp_path / "bl.json")
        bl = WindowBlocklist(path=p)
        bl.add_app("code")
        bl.add_title("Visual Studio Code")
        bl2 = WindowBlocklist(path=p)
        assert bl2.list_apps() == ["code"]
        assert bl2.list_titles() == ["Visual Studio Code"]

        bl2.remove("apps", "code")
        assert bl2.list_apps() == []
        bl3 = WindowBlocklist(path=p)
        assert bl3.list_apps() == []

    def test_corrupt_file_loads_default(self, tmp_path):
        """损坏的 JSON 视为未初始化：注入默认黑名单而非空列表。"""
        from services.window_blocklist import WindowBlocklist

        p = tmp_path / "bl.json"
        p.write_text("{ not json", encoding="utf-8")
        bl = WindowBlocklist(path=p)
        assert bl.list_apps() == ["code"]
        assert bl.list_titles() == ["Visual Studio Code"]