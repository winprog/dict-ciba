#!/usr/bin/env python3
"""at-spi 查询「当前活动窗口」（供取词服务的窗口黑名单使用）。

必须用系统 python3 运行（.venv 无 gi 绑定）。输出单行 JSON：
  {"windows": [{"app": 应用名, "title": 窗口标题, "role": 角色}, ...]}
只包含下 StateType.ACTIVE 的真实活动窗口（gnome-shell Main stage 无
ACTIVE 状态，自然被排除）。失败/无活动窗口时输出 {"windows": []}，
绝不让错误信息混入 JSON 流。
"""
import json
import sys

try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
except Exception as e:
    print(json.dumps({"error": f"gi 导入失败: {e}"}, ensure_ascii=False))
    sys.exit(0)


def main():
    result = {"windows": [], "error": None}
    try:
        desk = Atspi.get_desktop(0)
        n = desk.get_child_count()
        for i in range(n):
            app = desk.get_child_at_index(i)
            try:
                aname = app.get_name() or ""
            except Exception:
                aname = ""
            for j in range(app.get_child_count()):
                w = app.get_child_at_index(j)
                try:
                    ss = w.get_state_set()
                    if ss.contains(Atspi.StateType.ACTIVE):
                        wname = ""
                        try:
                            wname = w.get_name() or ""
                        except Exception:
                            pass
                        role = ""
                        try:
                            role = w.get_role_name() or ""
                        except Exception:
                            pass
                        result["windows"].append({
                            "app": aname, "title": wname, "role": role,
                        })
                except Exception:
                    continue
    except Exception as e:
        result["error"] = f"at-spi 查询失败: {e}"
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()