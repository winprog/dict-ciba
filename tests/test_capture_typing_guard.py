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


class TestPrimaryChangeGuard:
    """PRIMARY 打字特征守卫（XQueryKeymap 在 Wayland 原生会话失效时的兜底）。"""

    def test_below_threshold_no_guard(self, monkeypatch):
        """滑窗内仅一次变更（真实双击选词特征）不注入键盘守卫。"""
        svc = make_service(keyboard_guard_window=2.0)
        now = [1000.0]
        monkeypatch.setattr(wcs.time, "time", lambda: now[0])
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: False)
        svc._record_primary_change()
        assert svc._last_keyboard_activity == 0.0
        assert svc._keyboard_recently_active() is False

    def test_threshold_engages_guard(self, monkeypatch):
        """连续两次变更（打字特征）→ 注入守卫窗口，让取词让路。"""
        svc = make_service(keyboard_guard_window=2.0)
        now = [1000.0]
        monkeypatch.setattr(wcs.time, "time", lambda: now[0])
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: False)
        svc._record_primary_change()  # 变更 1
        svc._record_primary_change()  # 变更 2 → 达阈值
        assert svc._last_keyboard_activity == 1000.0
        assert svc._keyboard_recently_active() is True
        # 守卫窗口内保持让路
        now[0] += 1.0
        assert svc._keyboard_recently_active() is True
        # 超出守卫窗口后恢复
        now[0] += 2.0
        assert svc._keyboard_recently_active() is False

    def test_window_prunes_stale_changes(self, monkeypatch):
        """滑窗外的旧变更被清理，不参与频率统计。"""
        svc = make_service(keyboard_guard_window=2.0)
        svc.primary_change_window = 3.0
        now = [1000.0]
        monkeypatch.setattr(wcs.time, "time", lambda: now[0])
        svc._record_primary_change()  # t=1000
        now[0] += 4.0                 # 超出滑窗
        svc._record_primary_change()  # 旧变更被清除 → 仍只计 1 次
        assert len(svc._primary_change_times) == 1
        assert svc._last_keyboard_activity == 0.0

    def test_close_changes_accumulate(self, monkeypatch):
        """滑窗内多次变更累计并持续刷新守卫。"""
        svc = make_service(keyboard_guard_window=2.0)
        svc.primary_change_window = 3.0
        now = [1000.0]
        monkeypatch.setattr(wcs.time, "time", lambda: now[0])
        svc._record_primary_change()  # t=1000
        now[0] += 0.5
        svc._record_primary_change()  # t=1000.5 → 达阈值
        now[0] += 0.5
        svc._record_primary_change()  # t=1001 → 刷新守卫
        assert svc._last_keyboard_activity == 1001.0


class TestNoiseWordFilter:
    """最小长度过滤：单字符几乎不可能是"主动选词"。"""

    def test_single_char_is_noise(self):
        svc = make_service()
        assert svc._is_noise_word("w") is True
        assert svc._is_noise_word("a") is True

    def test_real_word_passes(self):
        svc = make_service()
        assert svc._is_noise_word("hello") is False
        assert svc._is_noise_word("word!") is False  # 清理后 "word" 达标

    def test_empty_not_noise(self):
        """空值/空串走现有"无选区"分支，不算噪声词。"""
        svc = make_service()
        assert svc._is_noise_word(None) is False
        assert svc._is_noise_word("") is False
        assert svc._is_noise_word("?!") is True      # 清理后为空 < 2


class TestMonitorLoopTypingSuppression:
    """监控循环集成：Wayland 原生下 Chat 框打字不误取，真实选词不受影响。"""

    def _run_loop(self, monkeypatch, svc, samples, times, clock):
        """按样本序列驱动监控循环，返回回调触发记录 [(词, 触发时刻)]。"""
        state = {"i": 0}

        def fake_get_selected_text(instance=None):
            i = state["i"]
            state["i"] += 1
            if i < len(samples):
                clock["t"] = times[i]
                return samples[i]
            svc.running = False  # 样本耗尽 → 结束循环
            return None

        monkeypatch.setattr(wcs, "get_selected_text", fake_get_selected_text)
        monkeypatch.setattr(wcs, "get_word_under_mouse", lambda: None)
        monkeypatch.setattr(wcs, "is_keyboard_pressed", lambda: False)
        monkeypatch.setattr(wcs, "is_mouse_left_pressed", lambda: False)
        monkeypatch.setattr(wcs.time, "sleep", lambda s: None)
        monkeypatch.setattr(wcs.time, "time", lambda: clock["t"])
        # 本组测试聚焦打字守卫，不验证窗口黑名单：打桩为放行，
        # 避免宿主机当前活动窗口（如黑名单内的 VS Code）干扰模拟。
        monkeypatch.setattr(svc, "_window_blocked", lambda: False)

        calls = []
        svc.set_callback(lambda w, *a: calls.append((w, clock["t"])))
        svc.running = True  # _monitor_loop 以 running 为循环条件
        svc._monitor_loop()
        return calls

    def test_loop_ignores_stable_single_char(self, monkeypatch):
        """Chat 框敲出的单字符 'w' 即使稳定多轮也绝不触发。"""
        svc = make_service(keyboard_guard_window=2.0)
        svc.stability_rounds = 2
        samples = [None, "w", "w", "w", "w", "w"]
        times = [1000.0, 1000.5, 1001.0, 1001.5, 1002.0, 1002.5]
        calls = self._run_loop(monkeypatch, svc, samples, times, {"t": 1000.0})
        assert calls == []

    def test_loop_delays_typed_word_until_quiet(self, monkeypatch):
        """打字期不触发；停止打字并过守卫窗口+稳定判定后才捕获。"""
        svc = make_service(keyboard_guard_window=2.0)
        svc.stability_rounds = 2
        samples = [None,
                   "h", "he", "hel", "hell", "hello",
                   "hello", "hello", "hello", "hello", "hello", "hello", "hello"]
        times = [1000.0,
                 1000.5, 1001.0, 1001.5, 1002.0, 1002.5,
                 1003.0, 1003.5, 1004.0, 1004.5, 1005.0, 1005.5, 1006.0]
        calls = self._run_loop(monkeypatch, svc, samples, times, {"t": 1000.0})
        # 最后变更 t=1002.5，守卫至 1004.5 结束，再加 2 轮稳定(1s) → 最早触发 1005.0
        assert calls, "停止打字后的稳定词仍应最终被捕获"
        assert calls[0][0] == "hello"
        assert calls[0][1] >= 1005.0

    def test_loop_captures_real_selection_promptly(self, monkeypatch):
        """真实双击选词（单次变更后稳定）仍按原有节奏快速触发。"""
        svc = make_service(keyboard_guard_window=2.0)
        svc.stability_rounds = 2
        samples = [None, "hello", "hello", "hello", "hello"]
        times = [1000.0, 1000.5, 1001.0, 1001.5, 1002.0]
        calls = self._run_loop(monkeypatch, svc, samples, times, {"t": 1000.0})
        assert calls == [("hello", 1001.0)]