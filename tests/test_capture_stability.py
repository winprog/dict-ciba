"""取词服务跨轮稳定选区判定的单元测试。

背景：Foliate 等 GTK4 原生 Wayland 应用下，X11 的 is_mouse_left_pressed
拿不到按键状态，无法用"左键是否按住"防拖选到一半就触发。改为要求
PRIMARY 选区在连续多个轮询周期内完全一致才认定拖选结束。
"""
from services.word_capture_service import WordCaptureService


def make_service(stability_rounds=2):
    svc = WordCaptureService()
    svc.stability_rounds = stability_rounds
    svc._reset_selection_candidate()
    return svc


def test_new_selection_needs_multiple_stable_rounds():
    """新选区首次出现不能立即判定稳定，需连续多轮一致。"""
    svc = make_service(stability_rounds=2)
    assert svc._selection_is_stable("the cat") is False
    assert svc._selection_is_stable("the cat") is True


def test_changing_selection_never_stabilizes():
    """拖选中 PRIMARY 每次轮询都在变，跨轮稳定必须持续不达标。"""
    svc = make_service(stability_rounds=2)
    # 模拟持续拖选：同一候选内容各轮都在变化，绝不连续两轮相同
    assert svc._selection_is_stable("th") is False
    assert svc._selection_is_stable("the") is False
    assert svc._selection_is_stable("the ") is False
    assert svc._selection_is_stable("the c") is False
    assert svc._selection_is_stable("the ca") is False
    assert svc._selection_is_stable("the cat") is False


def test_stability_rounds_customizable():
    """stability_rounds 可调：更大阈值需要更多稳定轮次。"""
    svc = make_service(stability_rounds=3)
    assert svc._selection_is_stable("word") is False
    assert svc._selection_is_stable("word") is False
    assert svc._selection_is_stable("word") is True


def test_reset_clears_pending_candidate():
    """选区取消后重置候选，新选区重新累计稳定轮次。"""
    svc = make_service(stability_rounds=2)
    svc._selection_is_stable("word")  # candidate="word", rounds=1
    svc._reset_selection_candidate()
    # 重置后重新累计，不能继承旧候选的已稳定轮次
    assert svc._selection_is_stable("word") is False
    assert svc._selection_is_stable("word") is True


def test_switch_selection_restarts_accumulation():
    """选区文本切换时，稳定轮次重新从该新文本累计。"""
    svc = make_service(stability_rounds=2)
    svc._selection_is_stable("first")  # rounds=1
    svc._selection_is_stable("second")  # 换了文本 → 候选切换，rounds=1
    assert svc._selection_is_stable("second") is True