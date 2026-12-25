#!/usr/bin/env python3
import subprocess
import time
import threading
import os
import sys
import signal
import re
from pathlib import Path
import logging

try:
    from Xlib import display as _xlib_display
    _X11_AVAILABLE = True
except Exception:
    _X11_AVAILABLE = False

# 窗口黑名单（「窗口标记」方案）：禁止指定应用/窗口取词。
# .venv 无 gi 绑定，黑名单模块以子进程方式跑系统 python3 查询 at-spi，
# 正常 Take 取词流程下模块级导入与首次查询都不应失败。
try:
    from services import window_blocklist
except Exception:
    window_blocklist = None

CACHE_DIR = Path.home() / ".cache" / "word-capture"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
LAST_WORD_FILE = CACHE_DIR / "last_word.txt"
PID_FILE = CACHE_DIR / "service.pid"

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(str(CACHE_DIR / "service.log")),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


def check_dependencies():
    """检查依赖工具是否安装"""
    dependencies = ["xdotool", "xclip"]
    missing = []
    for dep in dependencies:
        try:
            subprocess.run([dep, "--version"], capture_output=True, timeout=1)
        except (subprocess.SubprocessError, FileNotFoundError):
            missing.append(dep)
    if missing:
        logger.error(f"缺少依赖工具: {', '.join(missing)}")
        logger.error("请安装这些工具: sudo apt install xdotool xclip")
        return False
    return True


def is_mouse_left_pressed():
    """查询全局指针左键当前是否处于按下状态（跨应用，无需 X 事件循环）。

    选词发生在别的应用里，这里用 XQueryPointer 读指针按钮掩码
    （Button1Mask = 1<<8 = 0x100），可精确判断用户是否还在拖选。
    """
    if not _X11_AVAILABLE:
        return False
    try:
        d = _xlib_display.Display()
        root = d.screen().root
        state = root.query_pointer().state
        d.close()
        return bool(state & 0x100)  # Button1Mask = 1 << 8
    except Exception as e:
        logger.debug(f"查询指针按钮状态失败: {e}")
        return False


def is_keyboard_pressed():
    """查询全局键盘当前是否有任意按键处于按下状态（XQueryKeymap）。

    打字场景保护用：轮询瞬间若检测到按键被按下，说明用户正在键盘输入，
    此时悬停取词的「模拟双击造选区」与「PRIMARY 被输入法/应用填充」都
    不该被当成一次取词动作。轮询间隙也可能漏检连击，故由调用方配合
    keyboard_guard_window 的短窗口记忆兜底。
    """
    if not _X11_AVAILABLE:
        return False
    try:
        d = _xlib_display.Display()
        keymap = d.query_keymap()  # 32 字节，256 键 × 1bit
        d.close()
        return any(keymap)
    except Exception as e:
        logger.debug(f"查询键盘状态失败: {e}")
        return False


def get_word_under_mouse():
    """获取鼠标位置和窗口信息"""
    window_name = ""
    try:
        result = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowname"],
            capture_output=True, text=True, timeout=1
        )
        window_name = result.stdout.strip() if result.returncode == 0 else ""
    except Exception as e:
        logger.debug(f"获取窗口名称失败: {e}")

    try:
        result = subprocess.run(
            ["xdotool", "getmouselocation", "--shell"],
            capture_output=True, text=True, timeout=1
        )
        if result.returncode == 0:
            lines = result.stdout.strip().split('\n')
            x = y = None
            for line in lines:
                if line.startswith('X='):
                    x = int(line.split('=')[1])
                elif line.startswith('Y='):
                    y = int(line.split('=')[1])
            if x is not None and y is not None:
                return x, y, window_name
    except Exception as e:
        logger.debug(f"获取鼠标位置失败: {e}")
    
    return None


def get_selected_text(service_instance=None):
    """获取选中文本（仅读 PRIMARY，不读剪贴板）。

    ADR-0001：PRIMARY 读不到时不再回退读剪贴板，避免把陈旧剪贴板
    内容（如用户刚粘贴的问题）误判为当前选中。宁可漏词也不翻译错词。
    """
    return get_selected_text_primary()


def get_selected_text_primary():
    """安全获取PRIMARY选择（鼠标选中文本），不干扰剪贴板"""
    try:
        # 使用xclip获取PRIMARY选择
        result = subprocess.run(
            ["xclip", "-selection", "primary", "-o"],
            capture_output=True, text=True, timeout=1
        )
        if result.returncode == 0:
            text = result.stdout.strip()
            if text and len(text) < 2000:
                if any(ord(c) < 32 and c not in '\n\t' for c in text):
                    return None
                return text
    except Exception as e:
        logger.debug(f"获取PRIMARY选择失败: {e}")
    
    return None


def get_word_at_position(x, y):
    """获取鼠标位置的单词（安全版，使用PRIMARY选择）"""
    # 首先尝试直接获取PRIMARY选择（不干扰剪贴板）
    selected_text = get_selected_text_primary()
    if selected_text:
        logger.debug(f"通过PRIMARY选择获取文本: '{selected_text}'")
        return selected_text
    
    # 如果PRIMARY选择为空，使用备用方案（尽量避免使用Ctrl+C）
    logger.debug("PRIMARY选择为空，使用备用方案")
    current_clipboard = ""
    should_restore_clipboard = True
    
    try:
        # 先保存当前剪贴板内容
        try:
            result = subprocess.run(
                ["xclip", "-selection", "clipboard", "-o"],
                capture_output=True, text=True, timeout=1
            )
            if result.returncode == 0:
                current_clipboard = result.stdout
        except Exception as e:
            logger.debug(f"保存剪贴板失败: {e}")

        # 模拟鼠标双击选中单词（比单击更可靠）
        subprocess.run(
            ["xdotool", "mousemove", str(x), str(y), "click", "--repeat", "2", "1"],
            capture_output=True, text=True, timeout=1
        )
        time.sleep(0.1)  # 等待选中生效
        
        # 现在尝试获取PRIMARY选择（双击后应该有选中文本）
        selected_text = get_selected_text_primary()
        if selected_text:
            logger.debug(f"双击后通过PRIMARY选择获取文本: '{selected_text}'")
            should_restore_clipboard = False
            return selected_text
        
        # 如果PRIMARY选择仍然为空，才使用Ctrl+C（最后手段）
        logger.debug("PRIMARY选择仍然为空，使用Ctrl+C备用方案")
        subprocess.run(
            ["xdotool", "key", "ctrl+c"],
            capture_output=True, text=True, timeout=1
        )
        time.sleep(0.1)
        
        # 获取剪贴板内容
        result = subprocess.run(
            ["xclip", "-selection", "clipboard", "-o"],
            capture_output=True, text=True, timeout=1
        )
        
        if result.returncode == 0:
            text = result.stdout.strip()
            if not text or len(text) > 2000:
                return None
            if any(ord(c) < 32 and c not in '\n\t' for c in text):
                return None
            
            should_restore_clipboard = False
            return text
    except Exception as e:
        logger.debug(f"获取鼠标位置单词失败: {e}")
    finally:
        # 只有在使用Ctrl+C时才需要恢复剪贴板
        if should_restore_clipboard and current_clipboard:
            try:
                subprocess.run(
                    ["xclip", "-selection", "clipboard", "-i"],
                    input=current_clipboard, text=True, timeout=1
                )
                logger.debug("恢复剪贴板内容")
            except Exception as e:
                logger.debug(f"恢复剪贴板失败: {e}")
    
    return None


class WordCaptureService:
    def __init__(self, poll_interval=0.5, mouse_check_interval=5, enable_mouse_hover=True):
        self.running = False
        self.stopping = False
        self.last_word = ""
        self.last_captured_word = ""
        self.last_mouse_pos = None
        self.callback = None
        self.poll_interval = poll_interval
        self.mouse_check_interval = mouse_check_interval
        self.enable_mouse_hover = enable_mouse_hover  # 是否启用鼠标悬停取词
        self._mouse_stationary_count = 0
        self._user_copy_time = 0  # 记录用户复制操作的时间
        self._last_clipboard_check = 0  # 上次检查剪贴板的时间
        # 跨轮稳定选区判定：Wayland 原生窗口（如 Foliate）上 X11 的
        # XQueryPointer 拿不到按键状态，无法用"左键是否按住"防拖选中途触发，
        # 改为要求选区文本在连续多个轮询周期内完全一致才认为是一次完整选择。
        self.stability_rounds = 2  # 连续几轮 PRIMARY 完全相同才触发（0.5s/轮）
        self._selection_candidate = None
        self._selection_candidate_rounds = 0
        # 键盘活动保护：打字时手不动鼠标，悬停取词易把"静止视为悬停阅读"
        # 而触发 get_word_at_position 的模拟双击造选区，还会把输入法/应用
        # 填入 PRIMARY 的字符误当新选词。记录最近一次按键时间，在其后
        # keyboard_guard_window 秒内让取词判定全部让路，避开这些干扰源。
        self.keyboard_guard_window = 2.0  # 秒；最后一次按键后的保护时长
        self._last_keyboard_activity = 0.0
        # PRIMARY 打字特征守卫：X11 XQueryKeymap 在 Wayland 原生会话（如
        # --ozone-platform=wayland 的 VS Code）里恒返回 False，is_keyboard_pressed
        # 形同虚设。改用 PRIMARY 本身的行为特征兜底——输入框/输入法打字会让
        # PRIMARY 内容逐字符重写（高频变化），真实"双击选词"只在选中瞬间变化
        # 一次。滑窗内变更频率达到阈值即视为正在打字，注入 keyboard_guard_window
        # 窗口让取词判定全部让路。
        self.primary_change_window = 3.0   # 秒；统计 PRIMARY 变更频率的滑窗
        self.primary_change_threshold = 2  # 滑窗内变更次数达到该值判定为打字
        self._primary_change_times = []    # 滑窗内的 PRIMARY 变更时间戳
        self._last_primary_sample = None   # 上一轮 PRIMARY 采样值，用于检测变化
        # 最小取词长度：输入框敲出的单字符（如 "w"）几乎不可能是"主动选词"，
        # 直接过滤，避免经跨轮稳定后误触发翻译。
        self.min_word_length = 2
        # 窗口黑名单拦截（「窗口标记」方案）：命中黑名单的活动窗口内不取词。
        # at-spi 查询必须起系统 python3 子进程（.venv 无 gi 绑定），耗时可达
        # 数百毫秒，绝不允许出现在取词热路径上——否则每次选词都会卡住弹窗。
        # 因此窗口身份由后台守护线程周期预取，主循环只读内存缓存。
        self._blocklist = window_blocklist.get_blocklist() if window_blocklist else None
        self._blocklist_win_cache = None  # (app, title, blocked, ts) 由后台线程写入
        self._blocklist_probe_interval = 2.0  # 秒；后台线程探测周期
        self._blocklist_stale_ttl = 8.0       # 秒；缓存超过该时龄即视为失效并放行
        # at-spi 查询失败/无活动窗口时是否放行：宁可漏拦截也不阻断正常取词。
        self.blocklist_check_timeout = 5.0

    def _keyboard_recently_active(self):
        """键盘当前是否处于活动状态（含最后一次按键后的短窗口）。

        每次查询前先刷新记忆时间；用「更新时间戳 + 窗口比较」兼顾
        轮询间隙漏检连击的情况：只要守卫窗口内有任意一次检测到按键，
        其后的轮次一律视为仍在打字，直到超过 keyboard_guard_window。
        """
        if is_keyboard_pressed():
            self._last_keyboard_activity = time.time()
        return time.time() - self._last_keyboard_activity < self.keyboard_guard_window

    def _hover_typing_guard(self):
        """打字期间悬停取词让路：返回 True 表示本轮悬停取词应跳过。

        打字时鼠标静止不代表"悬停阅读"，此时调用 get_word_at_position
        可能触发它对鼠标位置做模拟双击/Ctrl+C，真实点击会干扰正在输入
        的控件（失焦/选中文字）。清零静止计数，避免打字结束后立刻弹。
        """
        if self._keyboard_recently_active():
            self._mouse_stationary_count = 0
            return True
        return False

    def _record_primary_change(self):
        """记录一次 PRIMARY 内容变化，滑窗内频率达到阈值即判定正在打字。

        Wayland 原生会话下 is_keyboard_pressed 恒为 False，键盘保护失效，
        改为观察 PRIMARY 本身的行为特征：输入框/输入法打字会让 PRIMARY 内容
        逐字符重写（高频变化），真实"双击选词"只在选中瞬间变化一次。判定打字
        后更新 _last_keyboard_activity，使 _keyboard_recently_active 在
        keyboard_guard_window 秒内让所有取词判定让路。
        """
        now = time.time()
        self._primary_change_times.append(now)
        cutoff = now - self.primary_change_window
        while self._primary_change_times and self._primary_change_times[0] < cutoff:
            self._primary_change_times.pop(0)
        if len(self._primary_change_times) >= self.primary_change_threshold:
            self._last_keyboard_activity = now

    def _is_noise_word(self, selected):
        """选区是否为应忽略的噪声词（返回 True 表示跳过）。

        单字符（如输入框敲出的 "w"）几乎不可能是"主动选词"，在跨轮稳定
        判定之前直接拦截。
        """
        cleaned = self._clean_word(selected)
        return bool(selected) and len(cleaned) < self.min_word_length

    def _blocklist_probe_once(self):
        """执行一次窗口身份探测并刷新缓存。

        供后台线程（_blocklist_probe_loop）与测试直接调用。查询失败、
        无活动窗口、黑名单不可用时写入"未阻止"结果（放行），确保
        查询故障不阻断正常取词。
        """
        if not self._blocklist:
            self._blocklist_win_cache = (None, None, False, time.time())
            return False
        try:
            win = window_blocklist.get_active_window(
                timeout=self.blocklist_check_timeout)
        except Exception:
            win = None
        now = time.time()
        if not win:
            # 查不到活动窗口：写入"未阻止"，避免旧缓存长期残留
            self._blocklist_win_cache = (None, None, False, now)
            return False
        app = win.get("app") or ""
        title = win.get("title") or ""
        try:
            blocked = bool(self._blocklist.is_blocked(app, title))
        except Exception:
            blocked = False
        self._blocklist_win_cache = (app, title, blocked, now)
        if blocked:
            logger.debug(f"窗口黑名单拦截: app={app!r} title={title!r}")
        return blocked

    def _blocklist_probe_loop(self):
        """后台守护线程：周期性探测活动窗口身份，刷新黑名单缓存。

        取词主循环的热路径上绝不调用 at-spi 子进程——窗口身份查询由
        本线程每 _blocklist_probe_interval 秒预取一次，写入内存缓存。
        守护线程不阻塞取词；切换窗口后最多延迟一个探测周期才生效，
        黑名单只负责"不该取词的窗口"，这点延迟代价完全可接受。
        """
        if not self._blocklist:
            return
        while self.running:
            try:
                self._blocklist_probe_once()
            except Exception:
                logger.debug("窗口黑名单探测异常", exc_info=True)
            time.sleep(self._blocklist_probe_interval)

    def _window_blocked(self):
        """当前活动窗口是否被用户标记为「禁止取词」。

        只读后台线程缓存的内存结果，**绝不**在取词热路径上起 at-spi
        子进程（每次 Python 启动+gi 导入可能耗时数百毫秒，会拖慢弹窗）。
        实现要点：
        - 窗口身份由后台线程周期预取并写入 _blocklist_win_cache；
        - 缓存缺失/过于陈旧视为未命中（放行），确保查询故障或
          后台线程未就绪也不阻断正常取词。
        """
        if not self._blocklist:
            return False
        cached = self._blocklist_win_cache
        if not cached:
            return False
        now = time.time()
        if now - cached[3] >= self._blocklist_stale_ttl:
            return False
        return cached[2]

    def start(self):
        if self.running:
            logger.info("服务已经在运行")
            return
        
        if not check_dependencies():
            logger.error("依赖检查失败，服务启动失败")
            return
        
        self.stopping = False
        
        try:
            with open(PID_FILE, 'w') as f:
                f.write(str(os.getpid()))
        except Exception as e:
            logger.error(f"创建PID文件失败: {e}")
            return
        
        self.running = True
        thread = threading.Thread(target=self._monitor_loop, daemon=True)
        thread.start()
        # 窗口黑名单后台预取线程：窗口身份探测与取词热路径解耦，
        # 守护线程随服务停止而退出，不额外管理生命周期。
        if self._blocklist:
            threading.Thread(
                target=self._blocklist_probe_loop, daemon=True).start()
        logger.info(f"单词捕获服务已启动 (PID: {os.getpid()})")

    def stop(self):
        self.running = False
        self.stopping = True
        try:
            if PID_FILE.exists():
                PID_FILE.unlink()
        except Exception as e:
            logger.error(f"删除PID文件失败: {e}")
        logger.info("单词捕获服务已停止")

    def _clean_word(self, text):
        """清理单词前后的标点符号"""
        if not text:
            return text
            
        # 中英文标点符号
        punctuation_chars = '.,!?;:"\'`，。！？；："\'（）【】《》<>[]{}()'
        
        # 清理开头的标点符号
        while text and text[0] in punctuation_chars:
            text = text[1:]
        
        # 清理结尾的标点符号
        while text and text[-1] in punctuation_chars:
            text = text[:-1]
        
        return text.strip()
    
    def _reset_selection_candidate(self):
        """清空跨轮稳定候选，重新累计稳定窗口。"""
        self._selection_candidate = None
        self._selection_candidate_rounds = 0

    def _selection_is_stable(self, selected):
        """跨轮稳定判定：选区文本须连续多轮保持一致才算稳定。

        Wayland 原生窗口（Foliate 等）下 is_mouse_left_pressed 不可用，
        只能靠"选区内容在连续多个轮询周期内都不变"来判断拖选已结束。
        返回 True 表示该选区已稳定达到阈值，可安全触发。
        """
        if selected == self._selection_candidate:
            self._selection_candidate_rounds += 1
        else:
            self._selection_candidate = selected
            self._selection_candidate_rounds = 1
        return self._selection_candidate_rounds >= self.stability_rounds
    
    def set_callback(self, callback):
        self.callback = callback

    def _monitor_loop(self):
        """优化的监控循环，减少抖动和冲突"""
        last_trigger_time = 0
        trigger_cooldown = 0.3  # 300ms冷却时间

        # 启动基准：PRIMARY 是持久的，先读当前值当作上次词，
        # 避免遗留的旧选中被误判为「新词」而在刚启动就触发翻译。
        _baseline = get_selected_text(self)
        self._last_primary_sample = _baseline
        if _baseline:
            self.last_word = _baseline
            self.last_captured_word = _baseline
            logger.debug(f"启动基准 PRIMARY: {_baseline!r}")

        while self.running:
            try:
                if self.stopping:
                    time.sleep(0.1)
                    continue
                
                current_time = time.time()
                
                # 检查冷却时间
                if current_time - last_trigger_time < trigger_cooldown:
                    time.sleep(self.poll_interval)
                    continue
                
                # 优先检查选中文本（用户主动操作）
                selected = get_selected_text(self)
                # PRIMARY 逐轮采样：内容相对上一轮不同即记录一次变更。
                # 输入框/输入法打字会连续改写 PRIMARY（打字特征），由
                # _record_primary_change 在滑窗频率达标后注入键盘守卫窗口，
                # 兜底 Wayland 原生会话下 XQueryKeymap 失效的问题。
                if selected is not None:
                    if selected != self._last_primary_sample:
                        self._record_primary_change()
                    self._last_primary_sample = selected
                else:
                    self._last_primary_sample = None

                if selected and selected != self.last_word and not self.stopping:
                    # 打字保护：正在键盘输入时，只靠 PRIMARY 的变化不足以
                    # 断定是"用户主动选词"（输入法/应用可能临时把字符填入
                    # PRIMARY）。此时让路，避免把打字误当取词。
                    if self._keyboard_recently_active():
                        self._reset_selection_candidate()
                        time.sleep(self.poll_interval)
                        continue
                    # 左键仍按住则视为正在拖选（仅 X11 下可靠；Wayland
                    # 原生窗口上该检测恒为 False，由下方跨轮稳定兜底）。
                    if is_mouse_left_pressed():
                        self._reset_selection_candidate()
                        time.sleep(self.poll_interval)
                        continue
                    # 最小长度过滤：单字符（输入框敲出的 "w" 等）几乎不可能
                    # 是"主动选词"，无需等待跨轮稳定即可判定为噪声跳过，并
                    # 记入 last_word 防止同值在后续轮次反复走完整判定。
                    if self._is_noise_word(selected):
                        self.last_word = selected
                        self.last_captured_word = selected
                        logger.debug(f"过滤过短选区 len={len(selected)}: {selected!r}")
                        time.sleep(self.poll_interval)
                        continue
                    # 跨轮稳定：选区须在连续多轮轮询周期内保持不变，才认定
                    # 拖选已结束。毫秒级双读在拖选中途易拿到同一快照误判，
                    # 拖选时 PRIMARY 跨 0.5s 轮次必然变化，天然不达标。
                    if not self._selection_is_stable(selected):
                        # 连续轮次仍不相等 → 拖选还在进行或选区继续变化，
                        # 保持候选累计，等待实际稳定。
                        time.sleep(self.poll_interval)
                        continue
                    self._reset_selection_candidate()

                    # 更严格的重复检测：清理标点后比较
                    cleaned_selected = self._clean_word(selected)
                    cleaned_last = self._clean_word(self.last_captured_word)
                    if cleaned_selected and cleaned_selected == cleaned_last:
                        time.sleep(self.poll_interval)
                        continue

                    # 窗口黑名单拦截：选区已稳定且非重复，即将触发取词。
                    # 「窗口标记」方案——用户标记过的应用/窗口（如 VS Code
                    # 的 Trae Chat 对话框）内的任何选中都禁止取词。这是对
                    # 打字频率守卫的确定性兜底：输入框把字符填入 PRIMARY 时
                    # 可能躲过频率判定，但活动窗口本身在黑名单里就必然命中。
                    if self._window_blocked():
                        self.last_word = selected
                        self.last_captured_word = selected
                        time.sleep(self.poll_interval)
                        continue
                    
                    # 更新状态并触发回调
                    self.last_word = selected
                    self.last_captured_word = selected
                    last_trigger_time = current_time
                    logger.debug(f"[DEBUG-cap] 稳定选中 len={len(selected)}: {selected!r}")
                    logger.debug(f"选中文本触发回调: '{selected}'")
                    
                    if self.callback:
                        try:
                            # 获取鼠标位置并传递给回调
                            mouse_info = get_word_under_mouse()
                            if mouse_info:
                                mouse_x, mouse_y, _ = mouse_info
                                # 尝试调用带位置参数的回调
                                try:
                                    self.callback(selected, mouse_x, mouse_y)
                                except TypeError:
                                    # 如果参数不匹配，回退到单参数调用
                                    self.callback(selected)
                            else:
                                self.callback(selected)
                        except Exception as e:
                            logger.error(f"回调执行失败: {e}")
                    else:
                        self._default_handler(selected)
                    
                    # 处理选中文本后跳过鼠标悬停检查，避免冲突
                    time.sleep(self.poll_interval)
                    continue
                else:
                    # 无新选区（PRIMARY 为空或与已触发文本相同）：
                    # 清空跨轮候选，避免上一次拖选的稳定计数残留到下一次。
                    self._reset_selection_candidate()
                
                # 检查鼠标位置变化（被动取词）- 仅在启用时执行
                if self.enable_mouse_hover:
                    # 打字保护：键盘输入时跳过悬停取词。打字时鼠标静止
                    # 极容易被当成"悬停阅读"，进而触发 get_word_at_position
                    # 的模拟双击/Ctrl+C 对输入框进行真实点击（干扰输入）。
                    if self._hover_typing_guard():
                        time.sleep(self.poll_interval)
                        continue
                    mouse_info = get_word_under_mouse()
                    if mouse_info:
                        x, y, window_name = mouse_info
                        
                        # 检查鼠标是否静止
                        if self.last_mouse_pos and self.last_mouse_pos == (x, y):
                            self._mouse_stationary_count += 1
                        else:
                            self._mouse_stationary_count = 0
                        
                        self.last_mouse_pos = (x, y)
                        
                        # 如果鼠标静止时间超过阈值，尝试获取单词
                        if self._mouse_stationary_count >= self.mouse_check_interval:
                            # 窗口黑名单拦截：用户标记过的应用/窗口内禁止
                            # 悬停取词。必须抢在 get_word_at_position 之前，
                            # 否则它会对该窗口做模拟双击/Ctrl+C 的真实点击，
                            # 直接干扰用户视线内的窗口（如 Trae Chat 输入框）。
                            if self._window_blocked():
                                self._mouse_stationary_count = 0
                                self.last_word = "(blocked)"
                                self.last_captured_word = "(blocked)"
                                time.sleep(self.poll_interval)
                                continue
                            # 使用安全的PRIMARY选择获取单词
                            selected = get_word_at_position(x, y)
                            
                            if selected and selected != self.last_word and not self.stopping:
                                # 最小长度过滤：模拟双击可能拿到单字符噪声，
                                # 与主动选词分支一致，直接跳过。
                                if self._is_noise_word(selected):
                                    self.last_word = selected
                                    self.last_captured_word = selected
                                    time.sleep(self.poll_interval)
                                    continue
                                # 清理标点后比较
                                cleaned_selected = self._clean_word(selected)
                                cleaned_last = self._clean_word(self.last_captured_word)
                                if cleaned_selected and cleaned_selected == cleaned_last:
                                    time.sleep(self.poll_interval)
                                    continue
                                
                                # 更新状态并触发回调
                                self.last_word = selected
                                self.last_captured_word = selected
                                last_trigger_time = current_time
                                logger.debug(f"鼠标悬停触发回调: '{selected}'")
                                
                                if self.callback:
                                    try:
                                        self.callback(selected, x, y)
                                    except TypeError:
                                        self.callback(selected)
                                else:
                                    self._default_handler(selected)
                
                time.sleep(self.poll_interval)
                
            except Exception as e:
                logger.error(f"监控循环异常: {e}")
                time.sleep(self.poll_interval)

    def _default_handler(self, word):
        """默认处理函数"""
        logger.info(f"捕获到单词: {word}")
        
        # 保存到缓存文件
        try:
            with open(LAST_WORD_FILE, 'w') as f:
                f.write(word)
        except Exception as e:
            logger.error(f"保存单词到缓存文件失败: {e}")


def main():
    """主函数"""
    service = WordCaptureService()
    
    def signal_handler(signum, frame):
        logger.info("收到信号，停止服务")
        service.stop()
        sys.exit(0)
    
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    try:
        service.start()
        logger.info("服务已启动，按Ctrl+C停止")
        
        # 保持主线程运行
        while service.running:
            time.sleep(1)
            
    except KeyboardInterrupt:
        logger.info("用户中断，停止服务")
        service.stop()
    except Exception as e:
        logger.error(f"服务异常: {e}")
        service.stop()


# 为dictionary_gui.py提供的接口函数
_service_instance = None


def get_service():
    """获取服务实例（单例模式）"""
    global _service_instance
    if _service_instance is None:
        _service_instance = WordCaptureService()
    return _service_instance


def start_service(enable_mouse_hover=True):
    """启动取词服务"""
    service = get_service()
    service.enable_mouse_hover = enable_mouse_hover
    service.start()


def stop_service():
    """停止取词服务。

    保留单例实例（不置 None）：实例上绑定的 capture 回调（GUI 侧在
    CaptureController 构造时通过 on_capture 绑定）必须跨「停止→再启动」
    存活，否则重新构建的新实例没有回调，取词后无法回传结果。
    """
    global _service_instance
    if _service_instance and _service_instance.running:
        _service_instance.stop()


def on_capture(callback):
    """设置单词捕获回调函数"""
    service = get_service()
    service.set_callback(callback)


if __name__ == "__main__":
    main()