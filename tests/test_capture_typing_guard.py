"""取词服务「打字场景反干扰」保护的单元测试。

背景：取词模式下用户打字时容易误触发取词识别——
1. 悬停取词把鼠标静止当"悬停阅读"，随后 get_word_at_position 会对
   鼠标位置做模拟双击/Ctrl+C，真实点击输入框干扰输入；
2. 输入法/应用可能临时把字符填入 PRIMARY，被当成"用户主动选词"。
修复：键盘有按键活动（含最后一次按键后 keyboard_guard_window 秒）时，
取词判定全部让路。
"""
import services.word_capture_service as wcs
from services.word_capture_service import WordCaptureService


def make_service(keyboard_guard_window=2.0):
    svc = WordCaptureService()
    svc.keyboard_guard_window = keyboard_guard_window
    svc._last_keyboard_activity = 0.0
    return svc


class TestKeyboardRecentlyActive:
    def test_ignored_when_no_x11(self, monkeypatch):
        """xlib 不可用时 is_keyboard_pressed 返回 False，视为无键盘活动。"""
        monkeypatch.setattr(wcs, "_X11_AVAILABLE", False)
        assert wcs.is_keyboard_pressed() is False

    def test_detects_pressed_key(self, monkeypatch):
        """keymap 有任一按键按下即为 True。"""
        monkeypatch.setattr(wcs, "_X11_AVAILABLE", True)

        def fake_display():
            class D:
                def query_keymap(self):
                    return [0] * 31 + [1]  # 第 32 字节最低位设置
                def close(self):
                    pass
            return D()
        monkeypatch.setattr(wcs._xlib_display, "Display", fake_display)
        assert wcs.is_keyboard_pressed() is True

    def test_false_when_no_key(self, monkeypatch):
        """keymap 全零（无按键）返回 False。"""
        monkeypatch.setattr(wcs, "_X11_AVAILABLE", True)

        def fake_display():
            class D:
                def query_keymap(self):
                    return [0] * 32
                def close(self):
                    pass
            return D()
        monkeypatch.setattr(wcs._xlib_display, "Display", fake_display)
        assert wcs.is_keyboard_pressed() is False

    def test_recently_active_true_within_window(self, monkeypatch):
        """按键命中后，守卫窗口内后续轮次仍视为打字中。"""
        svc = make_service(keyboard_guard_window=2.0)
        now = [1000.0]
        monkeypatch.setattr(wcs.time, "time", lambda: now[0])
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: True)
        assert svc._keyboard_recently_active() is True
        # 1 秒后仍未按键，但落在守卫窗口内 → 继续保持让路
        now[0] += 1.0
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: False)
        assert svc._keyboard_recently_active() is True

    def test_inactive_after_window(self, monkeypatch):
        """超过守卫窗口后不再让路。"""
        svc = make_service(keyboard_guard_window=2.0)
        now = [1000.0]
        monkeypatch.setattr(wcs.time, "time", lambda: now[0])
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: True)
        svc._keyboard_recently_active()  # 记录按键活动
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: False)
        now[0] += 2.1
        assert svc._keyboard_recently_active() is False


class TestHoverTypingGuard:
    def test_true_while_typing_resets_stationary(self, monkeypatch):
        """打字时悬停取词让路，并清零鼠标静止计数。"""
        svc = make_service()
        svc._mouse_stationary_count = 4
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: True)
        assert svc._hover_typing_guard() is True
        assert svc._mouse_stationary_count == 0

    def test_false_when_idle(self, monkeypatch):
        """无键盘活动时悬停取词照常。"""
        svc = make_service()
        svc._mouse_stationary_count = 4
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: False)
        monkeypatch.setattr(wcs.time, "time", lambda: 2000.0)
        monkeypatch.setattr(svc, "_last_keyboard_activity", 0.0)
        assert svc._hover_typing_guard() is False
        assert svc._mouse_stationary_count == 4