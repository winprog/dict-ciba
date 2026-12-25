"""窗口黑名单配置弹窗（「窗口标记」方案的操作界面）。

用户通过此弹窗把「当前活动窗口」或手动输入的应用名/标题关键词加入
黑名单，加入后取词服务在对应窗口内停止取词。

设计要点：
- 查询当前活动窗口走子进程（系统 python3 + at-spi），可能数百毫秒，
  因此用后台线程查询、完成后经 root.after 回到 GUI 线程更新显示；
- 数据读写直接操作 services.window_blocklist 的模块级单例，与取词
  服务共享同一份持久化 JSON，列表即时刷新。
"""

from __future__ import annotations

import threading
from tkinter import *
from tkinter import ttk
from tkinter import messagebox
from services.logger import get_logger
from services import window_blocklist as wb
from ui.ui_constants import COLORS, FONTS, PAD

logger = get_logger(__name__)


class BlocklistDialog(Toplevel):
    """窗口黑名单管理弹窗。"""

    def __init__(self, master=None):
        super().__init__(master)
        self.title("窗口取词黑名单")
        self.geometry("520x460")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        self._bl = wb.get_blocklist()
        self._current = None  # 最近一次查询到的活动窗口 {"app","title"}

        self._build()
        self.refresh_lists()
        self._refresh_auto_thread()

    # ---------- 构建 ----------
    def _build(self):
        body = Frame(self, padx=PAD["pad_md"], pady=PAD["pad_md"])
        body.pack(fill=BOTH, expand=True)

        # 说明：VS Code（Trae Chat 对话框）已默认标记
        Label(body, text="VS Code（Trae Chat 对话框）已默认标记为禁止取词；"
                         "若需恢复请在下表中删除对应条目。",
              font=FONTS["caption"], fg=COLORS["warning"],
              anchor="w", justify=LEFT, wraplength=480).pack(fill=X, padx=PAD["pad_s"])

        # 当前活动窗口区
        cur_frame = LabelFrame(body, text="当前活动窗口", font=FONTS["caption"])
        cur_frame.pack(fill=X)

        self.cur_info = Label(cur_frame, text="查询中…",
                              font=FONTS["caption"], fg=COLORS["text_secondary"],
                              anchor="w", justify=LEFT, wraplength=460)
        self.cur_info.pack(fill=X, padx=PAD["pad_md"], pady=PAD["pad_s"])

        btn_row = Frame(cur_frame)
        btn_row.pack(fill=X, padx=PAD["pad_md"], pady=PAD["pad_s"])
        Button(btn_row, text="阻止该应用取词", font=FONTS["caption"],
               bg=COLORS["neutral_bg"], fg=COLORS["text_secondary"],
               command=self._block_current_app).pack(side=LEFT, padx=(0, PAD["pad_md"]))
        Button(btn_row, text="阻止该窗口取词", font=FONTS["caption"],
               bg=COLORS["neutral_bg"], fg=COLORS["text_secondary"],
               command=self._block_current_window).pack(side=LEFT, padx=(0, PAD["pad_md"]))
        Button(btn_row, text="重新查询", font=FONTS["caption"],
               bg=COLORS["neutral_bg"], fg=COLORS["text_secondary"],
               command=self._refresh_auto_thread).pack(side=LEFT)

        # 手动添加区
        add_frame = LabelFrame(body, text="手动添加（应用名精确 / 标题关键词子串）",
                               font=FONTS["caption"])
        add_frame.pack(fill=X, pady=(PAD["pad_md"], 0))

        self.app_entry = self._make_entry_row(add_frame, "应用名（如 code）:", 0)
        self.title_entry = self._make_entry_row(add_frame, "标题关键词（如 Visual Studio Code）:", 1)

        # 已列表区
        lists_row = Frame(body)
        lists_row.pack(fill=BOTH, expand=True, pady=(PAD["pad_md"], 0))

        self._app_list = self._make_listbox(lists_row, "已阻止的应用", 0,
                                            self._remove_selected_app)
        self._title_list = self._make_listbox(lists_row, "已阻止的标题关键词", 1,
                                              self._remove_selected_title)

    def _make_entry_row(self, parent, label, row):
        tf = Frame(parent)
        tf.pack(fill=X, padx=PAD["pad_md"], pady=(PAD["pad_s"], 0))
        Label(tf, text=label, font=FONTS["caption"], fg=COLORS["text_secondary"]).pack(side=LEFT)
        entry = ttk.Entry(tf, font=FONTS["input"])
        entry.pack(side=LEFT, fill=X, expand=True, padx=(PAD["pad_s"], PAD["pad_s"]))
        action_key = "app" if row == 0 else "title"
        Button(tf, text="添加", font=FONTS["caption"],
               bg=COLORS["primary"], fg=COLORS["primary_text_on"],
               command=lambda k=action_key: self._add_manual(k)).pack(side=LEFT)
        return entry

    def _make_listbox(self, parent, title, col, remove_cmd):
        f = Frame(parent)
        f.grid(row=0, column=col, sticky="nsew", padx=(0 if col else PAD["pad_s"], PAD["pad_s"]))
        Label(f, text=title, font=FONTS["caption"], fg=COLORS["text_secondary"]).pack(anchor="w")
        lb = Listbox(f, height=8, font=FONTS["caption"], exportselection=False)
        lb.pack(fill=BOTH, expand=True)
        Button(f, text="删除选中", font=FONTS["caption"],
               bg=COLORS["danger_bg"], fg=COLORS["danger_text"],
               command=remove_cmd).pack(fill=X, pady=(PAD["pad_s"], 0))
        return lb

    # ---------- 数据：当前窗口查询（后台线程） ----------
    def _refresh_auto_thread(self):
        self.cur_info.config(text="查询中…")
        threading.Thread(target=self._query_worker, daemon=True).start()

    def _query_worker(self):
        win = wb.get_active_window(timeout=5.0)
        self.after(0, lambda: self._show_current(win))

    def _show_current(self, win):
        if not win:
            self._current = None
            self.cur_info.config(
                text="未查询到活动窗口（可能 at-spi 不可用或暂时无窗口）"
            )
            return
        self._current = win
        app = win.get("app") or "?"
        title = win.get("title") or "?"
        self.cur_info.config(
            text=f"应用: {app}\n窗口: {title}"
        )

    # ---------- 操作：添加/删除 ----------
    def _block_current_app(self):
        if not self._current:
            messagebox.showwarning("提示", "请先查询到当前活动窗口。", parent=self)
            return
        app = self._current.get("app")
        if not app:
            messagebox.showwarning("提示", "当前窗口无应用名，无法阻止。", parent=self)
            return
        self._bl.add_app(app)
        self.refresh_lists()
        logger.info(f"窗口黑名单：添加应用 {app!r}")

    def _block_current_window(self):
        if not self._current:
            messagebox.showwarning("提示", "请先查询到当前活动窗口。", parent=self)
            return
        title = self._current.get("title")
        if not title:
            messagebox.showwarning("提示", "当前窗口无标题，无法阻止。", parent=self)
            return
        # 标题过长时取固定后缀关键词（如 " - Visual Studio Code"）
        keyword = title
        for sep in (" - ", " — ", " | "):
            if sep in title:
                keyword = title.rsplit(sep, 1)[-1]
                break
        self._bl.add_title(keyword)
        self.refresh_lists()
        logger.info(f"窗口黑名单：添加标题关键词 {keyword!r}")

    def _add_manual(self, kind):
        if kind == "app":
            value = self.app_entry.get().strip()
            if value:
                self._bl.add_app(value)
                self.app_entry.delete(0, END)
        else:
            value = self.title_entry.get().strip()
            if value:
                self._bl.add_title(value)
                self.title_entry.delete(0, END)
        self.refresh_lists()

    def _remove_selected_app(self):
        sel = self._app_list.curselection()
        if sel:
            self._bl.remove("apps", self._app_list.get(sel[0]))
            self.refresh_lists()

    def _remove_selected_title(self):
        sel = self._title_list.curselection()
        if sel:
            self._bl.remove("titles", self._title_list.get(sel[0]))
            self.refresh_lists()

    def refresh_lists(self):
        self._app_list.delete(0, END)
        for app in self._bl.list_apps():
            self._app_list.insert(END, app)
        self._title_list.delete(0, END)
        for kw in self._bl.list_titles():
            self._title_list.insert(END, kw)