# -*- coding: utf-8 -*-
"""分课名单的逻辑测试（不需要 PySide6 / Class Widgets 2 在场）。

用法：python3 tests/test_lesson_roster.py
做法：把 loguru / PySide6 / ClassWidgets.SDK 换成最小桩，只测名单这一层
     （作用域、回退、洗牌、持久化），QML 与窗口不参与。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


# ── 桩 ──────────────────────────────────────────────────────
class _Emitter:
    def __init__(self):
        self._slots = []

    def connect(self, fn):
        self._slots.append(fn)

    def disconnect(self, fn):
        if fn in self._slots:
            self._slots.remove(fn)

    def emit(self, *a):
        for fn in list(self._slots):
            fn(*a)


class _SignalDescriptor:
    def __init__(self):
        self.name = None

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        store = obj.__dict__.setdefault("_signals", {})
        return store.setdefault(self.name, _Emitter())


def _signal(*args, **kwargs):
    return _SignalDescriptor()


def _slot(*a, **k):
    def deco(fn):
        return fn
    return deco


class _Prop:
    def __init__(self, *a, **k):
        pass


class _QTimer:
    def __init__(self, parent=None):
        self.timeout = _Emitter()

    def setSingleShot(self, v):
        pass

    def setInterval(self, v):
        pass

    def start(self, *a):
        pass

    def stop(self):
        pass


class _QUrl:
    def __init__(self, s=""):
        self._s = str(s)

    def toLocalFile(self):
        return self._s[len("file://"):] if self._s.startswith("file://") else self._s


class _QPoint:
    def __init__(self, x=0, y=0):
        self.x, self.y = x, y


class _Geo:
    def left(self): return 0
    def top(self): return 0
    def right(self): return 1919
    def bottom(self): return 1079
    def width(self): return 1920
    def height(self): return 1080
    def united(self, other): return self


class _Screen:
    def availableGeometry(self): return _Geo()


class _QGuiApplication:
    @staticmethod
    def primaryScreen(): return _Screen()

    @staticmethod
    def screenAt(p): return _Screen()

    @staticmethod
    def screens(): return [_Screen()]


class _Engine:
    def addImportPath(self, p): pass
    def rootContext(self): return types.SimpleNamespace(setContextProperty=lambda *a: None)
    def load(self, u): pass
    def rootObjects(self): return []
    def deleteLater(self): pass


class _ConfigBaseModel:
    """够用的 pydantic 替身：类属性当默认值，model_dump 全导出来。"""

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def model_dump(self):
        out = {}
        for cls in reversed(type(self).__mro__):
            for name in getattr(cls, "__annotations__", {}) or {}:
                out[name] = getattr(self, name)
        return out

    def _bind_runtime_context(self, *a, **k):
        return None


class _CW2Plugin:
    def __init__(self, api):
        self.api = api
        self.pid = "com.rollcall"

    def on_load(self):
        pass

    def on_unload(self):
        pass


def install_stubs():
    loguru = types.ModuleType("loguru")
    loguru.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    sys.modules["loguru"] = loguru

    pyside = types.ModuleType("PySide6")
    qtcore = types.ModuleType("PySide6.QtCore")
    qtcore.QPoint, qtcore.QUrl = _QPoint, _QUrl
    qtcore.Signal, qtcore.Slot, qtcore.Property = _signal, _slot, _Prop
    qtcore.QTimer = _QTimer
    qtgui = types.ModuleType("PySide6.QtGui")
    qtgui.QGuiApplication = _QGuiApplication
    qtqml = types.ModuleType("PySide6.QtQml")
    qtqml.QQmlApplicationEngine = _Engine
    sys.modules["PySide6"] = pyside
    sys.modules["PySide6.QtCore"] = qtcore
    sys.modules["PySide6.QtGui"] = qtgui
    sys.modules["PySide6.QtQml"] = qtqml

    cw = types.ModuleType("ClassWidgets")
    sdk = types.ModuleType("ClassWidgets.SDK")
    sdk.CW2Plugin = _CW2Plugin
    sdk.ConfigBaseModel = _ConfigBaseModel
    sdk.PluginAPI = object
    sys.modules["ClassWidgets"] = cw
    sys.modules["ClassWidgets.SDK"] = sdk


# ── 假运行态 ────────────────────────────────────────────────
class FakeRuntime:
    def __init__(self):
        self.current_status = "class"
        self.current_day_of_week = 2       # 周二
        self.current_entry = None
        self.current_subject = None

    def set_lesson(self, eid, subject_id, subject_name, title, start, end):
        self.current_entry = {
            "id": eid, "type": "class", "startTime": start, "endTime": end,
            "subjectId": subject_id, "title": title,
        }
        self.current_subject = {"id": subject_id, "name": subject_name}

    def set_idle(self):
        self.current_entry = None
        self.current_subject = None


class FakeAPI:
    def __init__(self, runtime):
        self.runtime = runtime
        self.config = types.SimpleNamespace(register_plugin_model=lambda *a: None, save=lambda: None)
        self.ui = types.SimpleNamespace(register_settings_page=lambda **k: None)
        self.notification = types.SimpleNamespace(
            register_provider=lambda **k: types.SimpleNamespace(),
            get_provider=lambda **k: types.SimpleNamespace(),
        )


def new_plugin(data_dir: Path, runtime):
    import main as m
    m._data_dir = lambda: data_dir
    m._data_file = lambda name: data_dir / name
    return m.Plugin(FakeAPI(runtime))


CHECKS = []


def check(name, cond, extra=""):
    CHECKS.append((name, bool(cond), extra))
    print(("  ok   " if cond else "  FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def main():
    install_stubs()
    tmp = Path(tempfile.mkdtemp(prefix="rollcall-test-"))
    rt = FakeRuntime()
    try:
        p = new_plugin(tmp, rt)

        # 1) 默认名单：老行为不变
        default_file = tmp / "d.txt"
        default_file.write_text("1.张三\n2.李四\n王五\n", encoding="utf-8")
        p.importRoster(str(default_file))
        check("默认名单导入 3 人", p.getRosterCount() == 3, p.getRoster())
        picks = p.pickBatch(3)
        check("默认名单一轮内不重复", len(picks) == 3 and len(set(picks)) == 3, picks)
        check("默认名单抽的是本班人", set(picks) == {"张三", "李四", "王五"}, picks)

        # 2) 打开分课名单 → 编辑作用域跟到当前科目的那份
        rt.set_lesson("e1", "s-chem", "化学", "化学", "08:00", "08:40")
        p.setRosterScope("lesson")
        check("开分课后编辑作用域=当前科目", p.getEditScope() == "subject:s-chem", p.getEditScope())
        check("还没名单 → 生效名单=默认名单", p.currentLessonInfo()["source"] == "default")
        scope_keys = [s["key"] for s in p.getScopes()]
        check("没建组时列表里也有当前科目占位", "subject:s-chem" in scope_keys, scope_keys)

        # 3) 化学导入了另一批人 → 化学只点这批
        chem_file = tmp / "chem.txt"
        chem_file.write_text("甲\n乙\n", encoding="utf-8")
        p.importRoster(str(chem_file))
        info = p.currentLessonInfo()
        check("化学名单 2 人", info["count"] == 2 and info["source"] == "lesson", info)
        picks = p.pickBatch(2)
        check("化学只点化学的人", set(picks) == {"甲", "乙"}, picks)
        default_scope = [s for s in p.getScopes() if s["key"] == "__default__"][0]
        check("默认名单没被化学导入污染", default_scope["count"] == 3, default_scope)

        # 4) 换到没有名单的科目 → 回退默认名单，不会点不出人
        rt.set_lesson("e2", "s-math", "数学", "数学", "09:00", "09:40")
        p._on_runtime_tick()
        check("换科目后编辑作用域跟到数学", p.getEditScope() == "subject:s-math", p.getEditScope())
        check("数学还没名单 → 回退默认名单", p.currentLessonInfo()["source"] == "default")
        picks = p.pickBatch(3)
        check("回退时点的是默认名单的人", set(picks) <= {"张三", "李四", "王五"}, picks)

        # 5) 空档（不在课上）也要点得动
        rt.set_idle()
        p._on_runtime_tick()
        picks = p.pickBatch(1)
        check("不在课上也能点（用默认名单）", len(picks) == 1, picks)

        # 6) 同科目的另一节（不同条目 id、不同时间）共用同一份名单
        rt.set_lesson("e9", "s-chem", "化学", "化学", "14:00", "14:40")
        p._on_runtime_tick()
        check("同科目别的节次共用同一份", p.getEditScope() == "subject:s-chem", p.getEditScope())
        info = p.currentLessonInfo()
        check("回到化学还是那份 2 人名单", info["count"] == 2 and info["source"] == "lesson", info)

        # 7) 给数学建一份（自动抄默认名单）→ 权重按科目分开
        rt.set_lesson("e2", "s-math", "数学", "数学", "09:00", "09:40")
        p._on_runtime_tick()
        p.createScopeForCurrent()
        info = p.currentLessonInfo()
        check("给这门科目建一份并把默认名单抄过来", info["hasLessonRoster"] and info["count"] == 3, info)
        p.setWeight("张三", 5)
        check("权重只改当前科目", p.getWeights().get("张三") == 5, p.getWeights())
        p.setEditScope("subject:s-chem")
        check("另一个科目的权重不受影响", p.getWeights().get("张三", 100) == 100, p.getWeights())

        # 8) 持久化：重启后分课名单还在，默认名单也没丢
        p._save_lessons()
        data = json.loads((tmp / ".roll_lessons.json").read_text(encoding="utf-8"))
        check("分课名单落盘结构对",
              data["version"] == 1 and "subject:s-chem" in data["groups"]
              and "subject:s-math" in data["groups"], list(data["groups"]))
        rt.set_lesson("e1", "s-chem", "化学", "化学", "08:00", "08:40")
        p2 = new_plugin(tmp, rt)
        p2.setRosterScope("lesson")
        p2._on_runtime_tick()
        check("重启后分课名单还在", p2.currentLessonInfo()["source"] == "lesson", p2.currentLessonInfo())
        default_scope = [s for s in p2.getScopes() if s["key"] == "__default__"][0]
        check("重启后默认名单还在", default_scope["count"] == 3, default_scope)

        # 9) 删掉一份 → 回到默认名单
        p2.deleteScope("subject:s-chem")
        check("删掉化学名单后回退默认", p2.currentLessonInfo()["source"] == "default", p2.currentLessonInfo())

        # 10) 关掉分课名单 → 一律用默认名单
        p2.setRosterScope("global")
        check("关掉分课后一律用默认名单", p2.currentLessonInfo()["source"] == "default")

        # 11) 没有 subjectId 的条目：按课程名兜底，仍是同科目共用一份
        rt2 = FakeRuntime()
        rt2.set_lesson("e5", "", "", "班会", "16:00", "16:40")
        tmp2 = Path(tempfile.mkdtemp(prefix="rollcall-test-"))
        try:
            p3 = new_plugin(tmp2, rt2)
            p3.setRosterScope("lesson")
            check("没有 subjectId 时按课程名兜底", p3.getEditScope() == "subject:name:班会", p3.getEditScope())
            p3.createScopeForCurrent()
            keys3 = [g["key"] for g in p3.getScopes()]
            check("兜底分组也建得出名单组", "subject:name:班会" in keys3, keys3)
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

        # 12) 2.2.0 的 entry: 旧分组读盘时被忽略
        tmp3 = Path(tempfile.mkdtemp(prefix="rollcall-test-"))
        try:
            (tmp3 / ".roll_lessons.json").write_text(json.dumps({
                "version": 1,
                "groups": {
                    "entry:e1": {"label": "周二 化学 08:00-08:40", "names": ["旧"], "weights": {}},
                    "subject:s-chem": {"label": "化学", "names": ["新甲"], "weights": {}},
                },
            }, ensure_ascii=False), encoding="utf-8")
            rt3 = FakeRuntime()
            rt3.set_lesson("e1", "s-chem", "化学", "化学", "08:00", "08:40")
            p4 = new_plugin(tmp3, rt3)
            p4.setRosterScope("lesson")
            keys = [g["key"] for g in p4.getScopes()]
            check("旧的 entry: 分组载入时被丢弃", "entry:e1" not in keys and "subject:s-chem" in keys, keys)
            check("保留的科目分组有人", p4.currentLessonInfo()["count"] == 1, p4.currentLessonInfo())
        finally:
            shutil.rmtree(tmp3, ignore_errors=True)

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [c for c in CHECKS if not c[1]]
    print(f"\n{len(CHECKS) - len(bad)}/{len(CHECKS)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
