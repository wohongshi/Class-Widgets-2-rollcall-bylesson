# SPDX-FileCopyrightText: 2026 Kryon
#
# SPDX-License-Identifier: MIT
"""
随机点名（Class Widgets 2 版）
=============================

交互流程：
1. 桌面浮窗小按钮（只显示"点名"，大小/位置可自定义，可拖动）
   - 左键点击 → 弹出人数菜单（1 / 3 / 5 名）
   - 右键点击 → 快捷菜单（隐藏按钮 / 打开设置）
2. 选择人数后的表现形式（可在设置页切换）：
   - 结果窗口：名字随机滚动后定格（多人纵列，可拖动/缩放，支持"提前结束"）
   - 灵动通知：顶部胶囊从屏幕上方滑入，播报后自动收起
3. "点击后隐藏"可选：适合把按钮当快捷键用的场景

名单：
- 主程序"设置 → 插件 → 随机点名"导入 .txt / .docx，也可在设置页手动增删
- 每行一个名字；支持"1.小明 / (3)王五 / 第5名 张三"式序号自动去除
- 抽取策略：默认洗牌队列不重复（取完自动重洗）；开启"概率抽点"后按每人权重加权抽取

分课名单（2.2.0 起）：
- 设置页「名单范围」可以打开「每节课用各自的名单」：这节课导入谁，就只有这节课点谁
- 分组方式二选一：按课节（同一门课的不同节次各算一份）/ 按科目（同科目所有课时共用一份）
- 没配专属名单的课自动回退到默认名单，绝不会出现"某个课点不出人"
- 同时只能有一份在编辑：设置页会给正在编辑的那份标出处于哪节课
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
import zipfile
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QPoint, QUrl, Signal, Slot, Property, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine

from ClassWidgets.SDK import CW2Plugin, ConfigBaseModel, PluginAPI


class RollConfig(ConfigBaseModel):
    """插件配置（由主程序持久化）。

    必须继承 SDK 的 ConfigBaseModel，而不是 pydantic 的裸 BaseModel：
    主程序在注册时会调用模型的 _bind_runtime_context 注入变更回调，
    裸 BaseModel 没有这个方法，注册会失败，配置就完全不会被保存，
    表现为「改了开关/时长，重启后又被重置」。
    """

    window_visible: bool = True    # 按钮显示开关
    button_width: int = 52         # 按钮宽度
    button_height: int = 40        # 按钮高度
    animation_seconds: int = 3     # 点名滚动动画时长（秒）
    float_mode: bool = True        # 浮窗模式：半透明 + 悬浮阴影 + 自由定位
    click_hide: bool = False       # 点击按钮后自动隐藏（再次点击需从设置页恢复）
    no_repeat: bool = True         # 一轮之内不重复抽到同一人
    luck_enabled: bool = False     # 概率抽点：按每人权重加权抽取
    mode: str = "roll"             # roll=结果窗口点名, notify=灵动通知
    notify_duration: int = 4       # 灵动通知停留时长（秒）
    notify_tip_dismissed: bool = False  # 设置页里「播报可以关掉」那条提示是否已被关掉
    service: str = ""              # ""=还没选(首次使用要引导) | builtin=随机点名 | secrandom=SecRandom
    secrandom_action: str = "roll_call"   # secrandom:// 后面的动作名；点到的人不对就改这里
    secrandom_version: str = ""    # ""=自动识别 | 2=SecRandom 2 代 | 3=SecRandom 3 代
    secrandom_path: str = ""       # 旧版的全局位置；升级时会被搬进每一代自己的格子里
    secrandom_paths: dict = {}     # 每一代自己的位置：{"2": …, "3": …}，互不影响
    # 分课名单
    roster_scope: str = "global"   # global=所有课共用一份名单 | lesson=每节课各自一份
    lesson_group_by: str = "entry"  # entry=按课节分 | subject=按科目分


def _load_secrandom_service():
    """惰性载入 SecRandom 服务模块。

    单独做成模块、并用 try 包住：万一它缺失或报错，也只是第二种服务不可用，
    随机点名照常工作，不会把整个插件拖垮。
    """
    try:
        import secrandom_service as _sr  # type: ignore

        return _sr
    except Exception as e:
        logger.warning(f"[rollcall] 载入 SecRandom 服务失败: {e}")
        return None


def _data_dir() -> Path:
    """插件用户数据目录：<主程序根>/configs/plugins/<插件ID>。

    不能写进插件自己的目录：覆盖更新会把 plugins/<插件ID>/ 整个替换掉，
    .roll_*.json 跟着消失，用户就得重新导入名单、重新配权重。
    configs/ 归主程序管，更新插件不会动它（com.kryon.automations 就是这么存的）。
    """
    try:
        d = Path(__file__).resolve().parent.parent.parent / "configs" / "plugins" / "com.rollcall"
        d.mkdir(parents=True, exist_ok=True)
        return d
    except Exception:
        return Path(__file__).resolve().parent


def _data_file(name: str) -> Path:
    """数据文件路径；顺带把旧版写在插件目录里的同名文件迁移一次。"""
    old = Path(__file__).resolve().parent / name
    new = _data_dir() / name
    try:
        if old.exists() and not new.exists():
            new.parent.mkdir(parents=True, exist_ok=True)
            new.write_bytes(old.read_bytes())
    except Exception:
        pass
    return new


# 序号前缀：1. / 1、 / 1） / (1) / 1． / [1] / 第3名 / 5 张三
# 纯数字后必须带标点或空格才算序号，避免把"3班"这类姓名误当序号删除
_ORDER_PREFIX = re.compile(
    r"^\s*(?:\(\d+\)|\[\d+\]|\d+\s*[.．、:：)）]\s*|\d+\s+(?=\S)|第\s*\d+\s*名)\s*"
)

# 行内分隔符：逗号 / 顿号 / 分号 / 制表符 / 连续空格（兼容一行多个名字）
_INLINE_SPLIT = re.compile(r"[,，、;；\t]+|\s{2,}")


def _clean_line(line: str) -> str:
    """去除行首序号（1.小明 → 小明）与首尾空白。"""
    line = line.strip()
    if not line:
        return ""
    m = _ORDER_PREFIX.match(line)
    if m:
        line = line[m.end():].strip()
    return line


def _read_text(path: Path) -> str:
    """读取文本文件：utf-8-sig / utf-8 / utf-16 / gbk 依次尝试。"""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gbk"):
        try:
            return path.read_text(encoding=enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return ""


def _read_docx_text(path: Path) -> str:
    """轻量解析 docx（zip 内的 word/document.xml），按段落还原为多行文本。"""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
    paras = re.findall(r"<w:p\b[^>]*>.*?</w:p>", xml, re.S)
    lines = []
    for p in paras:
        # 软换行 <w:br/> 转成含换行的伪文本节点，避免同一段落内多个名字被拼成一个
        p = re.sub(r"<w:br\s*/?>", "<w:t>\\n</w:t>", p)
        text = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, re.S))
        if text:
            lines.append(text)
    return "\n".join(lines)


def _extract_names(content: str) -> list[str]:
    """按行提取名单：去序号、过滤空行与 # 注释行，兼容一行多个名字。"""
    names = []
    for line in content.splitlines():
        line = _clean_line(line)
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in _INLINE_SPLIT.split(line) if p.strip()]
        names.extend(parts if parts else [line])
    return names


class Plugin(CW2Plugin):
    """随机点名：小按钮 + 菜单 + 结果窗口 + 主程序设置页。"""

    configChanged = Signal()
    rosterChanged = Signal()
    serviceChosen = Signal()

    def __init__(self, api: PluginAPI):
        super().__init__(api)
        self._config = RollConfig()
        self._roster: list[str] = []        # 默认名单（所有课共用那份）
        self._weights: dict[str, int] = {}  # 默认名单的权重
        # 分课名单：{分组键: {"label": 显示名, "names": [...], "weights": {...}}}
        # 分组键形如 "entry:<课节id>" / "subject:<科目id>"，老用户没有这个文件就是空表
        self._lessons: dict[str, dict] = {}
        self._edit_key: str | None = None       # 设置页正在编辑哪一份（None=默认名单）
        self._last_lesson_key: str | None = None  # 上一次看到的课节键，用来发现"换课了"
        self._shuffle: dict[str, list[str]] = {}  # 每个作用域自己的洗牌队列
        self._shuffle_idx: dict[str, int] = {}
        self._engine: QQmlApplicationEngine | None = None
        self._windows: list = []
        self._roster_file = _data_file(".roll_roster.json")
        self._weights_file = _data_file(".roll_weights.json")
        self._lessons_file = _data_file(".roll_lessons.json")
        self._pos_file = _data_file(".roll_pos.json")
        self._pos = self._default_pos()
        # 「本节课隐藏」的运行时状态：只收起窗口，不写 window_visible 配置
        self._lesson_hidden = False
        self._lesson_key = None
        self._lesson_timer = QTimer(self)
        self._lesson_timer.setSingleShot(True)
        self._lesson_timer.setInterval(60 * 60 * 1000)  # 兜底：最多隐藏一小时
        self._lesson_timer.timeout.connect(self._restore_from_lesson_hide)
        self._provider = None   # 主程序通知提供者（惰性注册）
        # SecRandom 服务：后台监听它的点名记录（绝不触发它的窗口）
        self._sr = None
        self._sr_baseline = 0.0
        self._sr_timer = QTimer(self)
        self._sr_timer.setInterval(1500)
        self._sr_timer.timeout.connect(self._poll_secrandom)
        self._load_roster()
        self._load_weights()
        self._load_lessons()
        self._load_pos()

    # ── 生命周期 ──────────────────────────────────────────────

    def on_load(self):
        super().on_load()
        try:
            self.api.config.register_plugin_model(self.pid, self._config)
            logger.info("[rollcall] 配置模型注册成功")
        except Exception as e:
            logger.warning(f"[rollcall] 注册配置模型失败: {e}")
        self._register_settings_page()
        # 注册官方灵动通知提供者（与倒计日 com.rinlit.countdowndays 用的是同一套写法：
        # register_provider + 名称 + 图标 + use_system_notify）。
        # 注册过的提供者会出现在「设置 → 通知与时间 → 通知」的「通知推送方」里，
        # 用户可以在那里把「随机点名」的灵动通知单独关掉。
        # 注：get_provider 只是 register_provider 的别名（components.py:89），两者都会注册，
        # 真正的差别是这里补上了 icon 与 use_system_notify。
        try:
            self._provider = self.api.notification.register_provider(
                provider_id=self.pid,
                name="随机点名",
                icon="icon.png",
                use_system_notify=True,
            )
            logger.info(
                "[rollcall] 灵动通知提供者已注册"
                "（可在 设置 → 通知与时间 → 通知 的「通知推送方」里关闭）"
            )
        except Exception as e:
            logger.warning(f"[rollcall] register_provider 失败，回退旧接口: {e}")
            try:
                self._provider = self.api.notification.get_provider(
                    provider_id=self.pid,
                    name="随机点名",
                )
                logger.info("[rollcall] 灵动通知提供者已取回（旧接口）")
            except Exception as e2:
                logger.warning(f"[rollcall] 注册灵动通知提供者失败: {e2}")
                self._provider = None
        # 选了 SecRandom 才后台监听它的点名记录；否则记一行，方便排查「为什么没播报」
        if self._config.service != "secrandom":
            logger.info(f"[rollcall] 点名方式 = {self._config.service or '未选'}"
                        "，不监听 SecRandom 的点名记录")
        if self._config.service == "secrandom":
            self._migrate_secrandom_path()
            self._start_secrandom_watch()
        self._connect_runtime()
        self._sync_lesson_scope(force=True)
        if self._config.window_visible:
            self._create_windows()

    def on_unload(self):
        self._disconnect_runtime()
        self._destroy_windows()
        super().on_unload()

    # ── 设置页 backend（主程序设置页注入 backend）──────────────

    @Slot(result=dict)
    def getConfig(self) -> dict:
        return self._config.model_dump()

    @Slot(result=bool)
    def isInClass(self) -> bool:
        """当前是否在上课，供菜单决定"隐藏"按钮显示与否。

        采取保守策略：**判不出来就返回 True**（照旧显示按钮）。
        只有明确拿到"课间/空闲/放假"这类非上课状态时才隐藏，
        避免按钮在不确定的情况下莫名消失、用户找不回来。
        """
        try:
            st = str(getattr(self.api.runtime, "current_status", "") or "").strip().lower()
        except Exception:
            return True
        if not st:
            return True
        not_class = ("break", "idle", "课间", "休息", "空闲", "放学", "假期", "放假")
        return not any(k in st for k in not_class)

    @Slot(bool)
    def setWindowVisible(self, value: bool) -> None:
        """按钮显示开关（关闭时连同菜单、结果窗口一并隐藏）。"""
        self._config.window_visible = bool(value)
        self._save_config()
        if self._config.window_visible:
            self._create_windows()
        elif self._windows:
            for w in self._windows:
                w.setVisible(False)
        self.configChanged.emit()

    @Slot(int)
    def setButtonWidth(self, value: int) -> None:
        self._config.button_width = max(40, min(160, int(value)))
        self._save_config()
        win = self._find_window("buttonWin")
        if win is not None:
            win.setWidth(self._config.button_width)
        self.configChanged.emit()

    @Slot(int)
    def setButtonHeight(self, value: int) -> None:
        self._config.button_height = max(30, min(100, int(value)))
        self._save_config()
        win = self._find_window("buttonWin")
        if win is not None:
            win.setHeight(self._config.button_height)
        self.configChanged.emit()

    @Slot(int)
    def setAnimationSeconds(self, value: int) -> None:
        """点名滚动动画时长（秒），下次点名生效。"""
        self._config.animation_seconds = max(1, min(10, int(value)))
        self._save_config()
        self.configChanged.emit()

    @Slot(bool)
    def setFloatMode(self, value: bool) -> None:
        """浮窗模式：按钮带悬浮阴影与半透明底，关闭后为纯色实心按钮。"""
        self._config.float_mode = bool(value)
        self._save_config()
        self.configChanged.emit()

    @Slot(bool)
    def setClickHide(self, value: bool) -> None:
        """点击按钮后自动隐藏（可作为一次性快捷入口使用）。"""
        self._config.click_hide = bool(value)
        self._save_config()
        self.configChanged.emit()

    @Slot(bool)
    def setNoRepeat(self, value: bool) -> None:
        self._config.no_repeat = bool(value)
        self._save_config()
        self.configChanged.emit()

    @Slot(bool)
    def setLuckEnabled(self, value: bool) -> None:
        """概率抽点开关（按每人权重加权抽取）。"""
        self._config.luck_enabled = bool(value)
        self._save_config()
        self.configChanged.emit()

    @Slot(str)
    def setMode(self, value: str) -> None:
        """点名表现形式：固定为结果窗口。

        注意：这里的 notify 是**插件自己画的顶部胶囊**，不是主程序的灵动通知，
        所以固定为 roll；要播报一律走主程序的灵动通知（见 _notify）。
        """
        self._config.mode = "roll"
        self._save_config()
        self.configChanged.emit()

    def _button_should_show(self) -> bool:
        """悬浮按钮该不该显示。

        交给 SecRandom 时本插件一个按钮都不露 —— 建窗、切服务、课后恢复
        都要走这一个判断，否则重启后按钮会被重新亮出来。
        """
        return self._config.service != "secrandom" and self._config.window_visible

    @Slot(str)
    def setService(self, value: str) -> None:
        """点名方式：builtin=随机点名, secrandom=交给 SecRandom。"""
        v = str(value).strip()
        self._config.service = v if v in ("builtin", "secrandom") else "builtin"
        self._save_config()
        self.serviceChosen.emit()
        self.configChanged.emit()
        # 选 SecRandom 就用它自己的点名按钮，本插件不再显示任何东西
        btn = self._find_window("buttonWin")
        if btn is not None:
            btn.setVisible(self._button_should_show())
        # 选 SecRandom：后台盯着它的点名记录，读到新记录就用官方灵动通知播报
        if self._config.service == "secrandom":
            self._start_secrandom_watch()
        else:
            self._stop_secrandom_watch()
        logger.info(f"[rollcall] 点名方式 = {self._config.service}")

    @Slot(str)
    def setSecrandomAction(self, value: str) -> None:
        """SecRandom 的动作名（secrandom:// 后面那一段）。"""
        v = str(value).strip().strip("/") or "roll_call"
        self._config.secrandom_action = v
        self._save_config()
        self.configChanged.emit()

    @Slot(int)
    def setNotifyDuration(self, value: int) -> None:
        self._config.notify_duration = max(2, min(15, int(value)))
        self._save_config()
        self.configChanged.emit()

    def _find_window(self, obj_name: str):
        for w in self._windows:
            if w.property("objectName") == obj_name:
                return w
        return None

    # ── 名单：默认名单 + 分课名单 ─────────────────────────────
    #
    # 三层关系，别混：
    #   self._roster / self._weights   默认名单（所有课共用那份，老版本就是它，文件与接口不变）
    #   self._lessons                  分课名单 {分组键: {label, names, weights}}
    #   self._edit_key                 设置页此刻在改哪一份（None=默认名单）
    #
    # 点名吃的是「生效名单」= 本节有专属名单就用它，没有就回退默认名单。
    # 所以给设置页用的 getRoster/getRosterCount 走编辑作用域，
    # 而给结果窗口用的 roster 属性走生效清单，两者可以不是同一份。

    _DEFAULT_SCOPE = "__default__"

    def _scope_id(self, key=None) -> str:
        """作用域标识：None / 空串都归到默认名单。"""
        k = self._edit_key if key is None else key
        return str(k) if k else self._DEFAULT_SCOPE

    def _scope_names(self, sid: str) -> list:
        if sid == self._DEFAULT_SCOPE:
            return list(self._roster)
        return [str(n) for n in ((self._lessons.get(sid) or {}).get("names") or [])]

    def _scope_weights(self, sid: str) -> dict:
        if sid == self._DEFAULT_SCOPE:
            return dict(self._weights)
        raw = (self._lessons.get(sid) or {}).get("weights") or {}
        return {str(k): int(v) for k, v in raw.items() if isinstance(k, str)}

    def _write_scope_names(self, sid: str, names: list) -> None:
        names = [str(n) for n in names if str(n).strip()]
        if sid == self._DEFAULT_SCOPE:
            self._roster = names
            self._weights = {k: v for k, v in self._weights.items() if k in names}
            return
        g = self._lessons.setdefault(sid, self._new_group(sid))
        g["names"] = names
        g["weights"] = {k: v for k, v in (g.get("weights") or {}).items() if k in names}

    def _write_scope_weights(self, sid: str, weights: dict) -> None:
        if sid == self._DEFAULT_SCOPE:
            self._weights = dict(weights)
            return
        g = self._lessons.setdefault(sid, self._new_group(sid))
        g["weights"] = dict(weights)

    def _save_scope(self, sid: str) -> None:
        if sid == self._DEFAULT_SCOPE:
            self._save_roster()
            self._save_weights()
        else:
            self._save_lessons()

    # ── 课节 / 科目 → 分组的键与名字 ──────────────────────────

    def _current_entry(self):
        """当前的运行态课节（dict），拿不到就 None。"""
        try:
            entry = getattr(self.api.runtime, "current_entry", None)
        except Exception:
            return None
        return entry if isinstance(entry, dict) and entry else None

    def _current_subject_name(self) -> str:
        try:
            subj = getattr(self.api.runtime, "current_subject", None)
        except Exception:
            return ""
        if not subj:
            return ""
        if isinstance(subj, dict):
            return str(subj.get("name") or subj.get("simplifiedName") or "").strip()
        return str(getattr(subj, "name", "") or "").strip()

    def _lesson_scope_key(self) -> str | None:
        """当前这节课的分组键；没开分课名单 / 不在课上时返回 None。"""
        if str(self._config.roster_scope) != "lesson":
            return None
        entry = self._current_entry()
        if not entry:
            return None
        if str(self._config.lesson_group_by) == "subject":
            sid = str(entry.get("subjectId") or "").strip()
            if sid:
                return f"subject:{sid}"
        eid = str(entry.get("id") or "").strip()
        return f"entry:{eid}" if eid else None

    def _entry_label(self, entry: dict) -> str:
        """给一份名单起名：星期 + 科目/标题 + 起止时间。"""
        title = (str(entry.get("title") or "").strip()
                 or self._current_subject_name()
                 or str(entry.get("type") or "").strip()
                 or "课程")
        start = str(entry.get("startTime") or "").strip()
        end = str(entry.get("endTime") or "").strip()
        span = f"{start}-{end}" if start and end else (start or end)
        day = ""
        try:
            d = getattr(self.api.runtime, "current_day_of_week", None)
            if isinstance(d, int) and 1 <= d <= 7:
                day = "周" + "一二三四五六日"[d - 1]
            elif isinstance(d, str) and d.strip():
                day = d.strip()
        except Exception:
            day = ""
        return " ".join(p for p in (day, title, span) if p)

    def _default_label(self, key: str) -> str:
        """新分组的默认显示名。"""
        if key.startswith("subject:"):
            name = self._current_subject_name()
            return f"{name}（所有课时共用）" if name else key.split(":", 1)[-1]
        entry = self._current_entry()
        if entry and key == f"entry:{entry.get('id')}":
            return self._entry_label(entry)
        return key.split(":", 1)[-1]

    def _new_group(self, key: str) -> dict:
        return {"label": self._default_label(key), "names": [], "weights": {}}

    def _active_scope_id(self) -> str:
        """点名真正吃的那份名单：本节有专属名单就用它，否则默认名单。"""
        key = self._lesson_scope_key()
        if key and (self._lessons.get(key) or {}).get("names"):
            return key
        return self._DEFAULT_SCOPE

    def _sync_lesson_scope(self, force: bool = False) -> None:
        """换课 / 改设置时把「编辑作用域」跟到当前这节课。

        只在课节真的变了（或 force）时才动，避免运行态每次 tick 都刷一遍设置页。
        """
        key = self._lesson_scope_key()
        changed = force or key != self._last_lesson_key
        self._last_lesson_key = key
        new_edit = key if str(self._config.roster_scope) == "lesson" else None
        if new_edit != self._edit_key:
            self._edit_key = new_edit
            changed = True
        if changed:
            self._reset_shuffle(self._active_scope_id())
            self.rosterChanged.emit()

    # ── 分课名单：设置页接口 ─────────────────────────────────

    @Slot(result=str)
    def getEditScope(self) -> str:
        """设置页正在编辑哪一份（"__default__"=默认名单）。"""
        return self._scope_id()

    @Slot(str)
    def setEditScope(self, key: str) -> None:
        """设置页切换编辑对象；切到「本节课」时第一次编辑自动建一份空名单。"""
        k = str(key or "").strip() or self._DEFAULT_SCOPE
        if k != self._DEFAULT_SCOPE and k not in self._lessons:
            if k != self._lesson_scope_key():
                logger.warning(f"[rollcall] 不认识的名单分组: {k}")
                return
            self._lessons[k] = self._new_group(k)
            self._save_lessons()
        self._edit_key = None if k == self._DEFAULT_SCOPE else k
        self.rosterChanged.emit()

    @Slot(result=list)
    def getScopes(self) -> list:
        """设置页的名单分组列表：默认名单 + 已有分组 +（本节还没建时）本节占位。"""
        active = self._active_scope_id()
        cur = self._scope_id()
        now = self._lesson_scope_key()
        out = [{
            "key": self._DEFAULT_SCOPE,
            "label": "默认名单（所有课共用）",
            "count": len(self._roster),
            "active": active == self._DEFAULT_SCOPE,
            "editing": cur == self._DEFAULT_SCOPE,
            "current": False,
        }]
        if now and now not in self._lessons:
            # 本节还空着：也给个位置，否则设置页看不出「现在编辑的是本节」
            out.append({
                "key": now,
                "label": self._default_label(now) + "（还没建）",
                "count": 0,
                "active": False,
                "editing": cur == now,
                "current": True,
            })
        for k, g in self._lessons.items():
            out.append({
                "key": k,
                "label": str(g.get("label") or self._default_label(k)),
                "count": len(g.get("names") or []),
                "active": k == active,
                "editing": k == cur,
                "current": k == now,
            })
        return out

    @Slot(result=dict)
    def currentLessonInfo(self) -> dict:
        """当前这节课的名单情况，设置页顶部提示用。"""
        entry = self._current_entry()
        key = self._lesson_scope_key()
        active = self._active_scope_id()
        group = self._lessons.get(key) or {} if key else {}
        return {
            "inClass": bool(entry) and str(self._config.roster_scope) == "lesson",
            "scope": str(self._config.roster_scope),
            "groupBy": str(self._config.lesson_group_by),
            "key": key or "",
            "label": str(group.get("label") or ""),
            "count": len(self._scope_names(active)),
            "source": "lesson" if active != self._DEFAULT_SCOPE else "default",
            "hasLessonRoster": bool(group.get("names")),
            "title": self._entry_label(entry) if entry else "",
        }

    @Slot(str)
    def setRosterScope(self, value: str) -> None:
        """global=所有课共用一份名单 / lesson=每节课各自一份。"""
        self._config.roster_scope = "lesson" if str(value) == "lesson" else "global"
        self._save_config()
        self._sync_lesson_scope(force=True)
        self.configChanged.emit()

    @Slot(str)
    def setLessonGroupBy(self, value: str) -> None:
        """entry=按课节分 / subject=同一科目的所有课时共用。"""
        self._config.lesson_group_by = "subject" if str(value) == "subject" else "entry"
        self._save_config()
        self._sync_lesson_scope(force=True)
        self.configChanged.emit()

    @Slot(result=bool)
    def createScopeForCurrent(self) -> bool:
        """给本节课建一份名单；默认名单非空时先抄一份过去（免得空着点不出人）。"""
        key = self._lesson_scope_key()
        if not key:
            return False
        g = self._lessons.setdefault(key, self._new_group(key))
        if not g.get("names") and self._roster:
            g["names"] = list(self._roster)
            g["weights"] = {n: int(self._weights.get(n, 100)) for n in self._roster}
        self._save_lessons()
        self._edit_key = key
        self._reset_shuffle(key)
        self.rosterChanged.emit()
        return True

    @Slot(str)
    def copyDefaultToScope(self, key: str) -> None:
        """把默认名单整份复制到某个分组（通常是当前这节课）。"""
        k = str(key or "").strip()
        if not k or k == self._DEFAULT_SCOPE:
            return
        g = self._lessons.setdefault(k, self._new_group(k))
        g["names"] = list(self._roster)
        g["weights"] = {n: int(self._weights.get(n, 100)) for n in self._roster}
        self._save_lessons()
        self._reset_shuffle(k)
        self.rosterChanged.emit()

    @Slot(str)
    def deleteScope(self, key: str) -> None:
        """删掉一份分课名单，那节课之后回到默认名单。"""
        k = str(key or "").strip()
        if not k or k == self._DEFAULT_SCOPE:
            return
        if self._lessons.pop(k, None) is None:
            return
        self._shuffle.pop(k, None)
        self._shuffle_idx.pop(k, None)
        if self._edit_key == k:
            self._edit_key = None
        self._save_lessons()
        self._reset_shuffle(self._active_scope_id())
        self.rosterChanged.emit()

    @Slot(str, str)
    def renameScope(self, key: str, label: str) -> None:
        """改一份分课名单的显示名（比如把「化学」改成「化学（3）班」）。"""
        k = str(key or "").strip()
        name = str(label or "").strip()
        if not k or not name or k == self._DEFAULT_SCOPE:
            return
        g = self._lessons.get(k)
        if g is None:
            return
        g["label"] = name
        self._save_lessons()
        self.rosterChanged.emit()

    @Slot(str, result=str)
    def scopeLabel(self, key: str) -> str:
        k = str(key or "").strip() or self._DEFAULT_SCOPE
        if k == self._DEFAULT_SCOPE:
            return "默认名单"
        return str((self._lessons.get(k) or {}).get("label") or k)

    # ── 名单编辑（动的是「正在编辑」那一份）───────────────────

    @Slot(str)
    def importRoster(self, path: str) -> None:
        """从 txt / docx 导入名单（自动去序号）。path 可能是 file:/// URL。"""
        local = QUrl(path).toLocalFile() if path else ""
        p = Path(local or path)
        if not p.exists():
            logger.warning(f"[rollcall] 名单文件不存在: {path!r} -> {p}")
            return
        try:
            if p.suffix.lower() == ".docx":
                content = _read_docx_text(p)
            else:
                content = _read_text(p)
            names = _extract_names(content)
        except Exception as e:
            logger.error(f"[rollcall] 解析名单失败: {e}")
            return
        if not names:
            logger.warning(f"[rollcall] 名单解析为空: {path}")
            return
        sid = self._scope_id()
        self._write_scope_names(sid, names)
        self._reset_shuffle(sid)
        self._save_scope(sid)
        self.rosterChanged.emit()
        logger.info(f"[rollcall] 已导入 {len(names)} 个名字 → {self.scopeLabel(sid)}")

    @Slot(str)
    def addName(self, name: str) -> None:
        """在设置页手动添加一个名字（去序号、去重），加进正在编辑的那一份。"""
        cleaned = _clean_line(str(name))
        sid = self._scope_id()
        names = self._scope_names(sid)
        if not cleaned or cleaned in names:
            return
        names.append(cleaned)
        self._write_scope_names(sid, names)
        weights = self._scope_weights(sid)
        weights.setdefault(cleaned, 100)
        self._write_scope_weights(sid, weights)
        self._reset_shuffle(sid)
        self._save_scope(sid)
        self.rosterChanged.emit()

    @Slot(str)
    def removeName(self, name: str) -> None:
        """从正在编辑的名单里删掉某人（同时清理其权重）。"""
        sid = self._scope_id()
        names = self._scope_names(sid)
        if name not in names:
            return
        self._write_scope_names(sid, [n for n in names if n != name])
        weights = self._scope_weights(sid)
        weights.pop(name, None)
        self._write_scope_weights(sid, weights)
        self._reset_shuffle(sid)
        self._save_scope(sid)
        self.rosterChanged.emit()

    @Slot(result=int)
    def getRosterCount(self) -> int:
        return len(self._scope_names(self._scope_id()))

    @Slot(result=list)
    def getRoster(self) -> list:
        return self._scope_names(self._scope_id())

    @Slot(result=dict)
    def getWeights(self) -> dict:
        """返回 {姓名: 权重}，未设置的默认 100（只含正在编辑那份名单里的人）。"""
        sid = self._scope_id()
        names = self._scope_names(sid)
        weights = self._scope_weights(sid)
        return {n: int(weights.get(n, 100)) for n in names}

    @Slot(str, int)
    def setWeight(self, name: str, value: int) -> None:
        """设置某人的抽中权重比例（1 ~ 100，越大越容易被抽到）。"""
        sid = self._scope_id()
        if name not in self._scope_names(sid):
            return
        weights = self._scope_weights(sid)
        weights[name] = max(1, min(100, int(value)))
        self._write_scope_weights(sid, weights)
        self._save_scope(sid)
        self.rosterChanged.emit()

    @Slot()
    def resetWeights(self) -> None:
        """把正在编辑那份名单的权重全部恢复为 100。"""
        sid = self._scope_id()
        self._write_scope_weights(sid, {n: 100 for n in self._scope_names(sid)})
        self._save_scope(sid)
        self.rosterChanged.emit()

    @Slot()
    def clearRoster(self) -> None:
        """清空正在编辑的那份名单（默认名单 / 本节课名单各自独立）。"""
        sid = self._scope_id()
        self._write_scope_names(sid, [])
        self._write_scope_weights(sid, {})
        self._shuffle[sid] = []
        self._shuffle_idx[sid] = 0
        self._save_scope(sid)
        self.rosterChanged.emit()
        logger.info(f"[rollcall] 已清空 {self.scopeLabel(sid)}")

    @Slot(int, result=list)
    def pickBatch(self, count: int) -> list:
        """抽取 count 个名字（用「生效名单」：本节专属名单优先，否则默认名单）。

        - 概率抽点开启：按权重加权、不放回抽取
        - 不重复开启：走洗牌队列（取完自动重洗）
        - 都关闭：纯随机、可能重复
        """
        sid = self._active_scope_id()
        names = self._scope_names(sid)
        if not names:
            return []
        n = max(1, min(10, int(count)))
        if self._config.luck_enabled:
            pool = list(names)
            wmap = self._scope_weights(sid)
            weights = [max(1, min(100, int(wmap.get(x, 100)))) for x in pool]
            out: list[str] = []
            for _ in range(min(n, len(pool))):
                i = random.choices(range(len(pool)), weights=weights, k=1)[0]
                out.append(pool.pop(i))
                weights.pop(i)
            return out
        if not self._config.no_repeat:
            return [random.choice(names) for _ in range(n)]
        # 名单被改过（长度或成员变了）就重洗，避免队列和名单对不上
        queue = self._shuffle.get(sid)
        if not queue or len(queue) != len(names) or set(queue) != set(names):
            self._reset_shuffle(sid)
        out = []
        for _ in range(n):
            queue = self._shuffle.get(sid) or []
            idx = self._shuffle_idx.get(sid, 0)
            if idx >= len(queue):
                self._reset_shuffle(sid)
                queue = self._shuffle.get(sid) or []
                idx = 0
            if not queue:
                break
            out.append(queue[idx])
            self._shuffle_idx[sid] = idx + 1
        return out

    # ── 跨窗口桥接（按钮 → 结果窗口）─────────────────────────

    rollRequested = Signal(int)
    stopRequested = Signal()

    @Slot(int)
    def requestRoll(self, count: int) -> None:
        """菜单选择人数后启动结果窗口/灵动通知滚动点名。"""
        if self._config.click_hide:
            # 只收起按钮本身：结果窗口/灵动通知仍要显示
            btn = self._find_window("buttonWin")
            if btn is not None:
                btn.setVisible(False)
        n = max(1, min(5, int(count)))
        # 选 SecRandom 时本插件的按钮是隐藏的，正常走不到这里；
        # 就算走到也绝不调用 SecRandom —— 那会弹出它自己的点名窗口。
        if self._config.service == "secrandom":
            return
        self.rollRequested.emit(n)

    @Slot()
    def stopRoll(self) -> None:
        """提前结束滚动动画（结果窗口的"提前结束"按钮）。"""
        self.stopRequested.emit()

    @Slot()
    def hideButton(self) -> None:
        """隐藏悬浮按钮（右键菜单 / 点击后隐藏共用）。"""
        self.setWindowVisible(False)

    # ── 本节课隐藏 ────────────────────────────────────────────

    @Slot()
    def hideForLesson(self) -> None:
        """本节课隐藏：按钮立刻收起，本节下课后自动恢复显示。

        只收起窗口、不改 window_visible 配置，所以既不会「永久消失」，
        也不会让主程序重启后按钮不出现；另有超时兜底，保证一定找得回来。
        """
        self._lesson_key = self._entry_key()
        self._lesson_hidden = True
        btn = self._find_window("buttonWin")
        if btn is not None:
            btn.setVisible(False)
        self._lesson_timer.start()

    def _entry_key(self):
        """当前这一节课程的标识；空闲时段返回 None。"""
        try:
            entry = getattr(self.api.runtime, "current_entry", None)
            if not entry:
                return None
            return f"{entry.get('id')}|{entry.get('endTime')}"
        except Exception:
            return None

    def _restore_from_lesson_hide(self) -> None:
        """恢复被「本节课隐藏」收起的按钮（也用作超时兜底）。"""
        self._lesson_timer.stop()
        self._lesson_hidden = False
        self._lesson_key = None
        if not self._button_should_show():
            return
        btn = self._find_window("buttonWin")
        if btn is not None:
            btn.setVisible(True)

    def _on_runtime_tick(self, *_args) -> None:
        """运行态变化：换课时同步名单作用域，顺带恢复「本节课隐藏」的按钮。"""
        self._sync_lesson_scope()
        if not self._lesson_hidden:
            return
        if self._entry_key() != self._lesson_key:
            self._restore_from_lesson_hide()

    def _connect_runtime(self) -> None:
        """监听主程序日程变化，用于「本节课隐藏」的自动恢复。"""
        try:
            rt = getattr(self.api, "runtime", None)
            if rt is None:
                return
            for name in ("updated", "entryChanged", "statusChanged"):
                sig = getattr(rt, name, None)
                if sig is not None:
                    sig.connect(self._on_runtime_tick)
        except Exception as e:
            logger.warning(f"[rollcall] 连接日程信号失败: {e}")

    def _disconnect_runtime(self) -> None:
        try:
            rt = getattr(self.api, "runtime", None)
            if rt is None:
                return
            for name in ("updated", "entryChanged", "statusChanged"):
                sig = getattr(rt, name, None)
                if sig is None:
                    continue
                try:
                    sig.disconnect(self._on_runtime_tick)
                except Exception:
                    pass
        except Exception:
            pass

    @Slot(result=bool)
    def openSettings(self) -> bool:
        """尝试打开主程序内的插件设置页。

        当前 SDK 只提供 register/unregister，没有 open，因此这里按名称探测；
        任何一步失败都返回 False，由 QML 降级显示按钮内置的快捷设置面板。
        """
        ui = getattr(self.api, "ui", None)
        for name in ("open_settings_page", "openSettingsPage", "show_settings_page"):
            fn = getattr(ui, name, None)
            if not callable(fn):
                continue
            try:
                fn(self.pid)
                return True
            except TypeError:
                try:
                    fn()
                    return True
                except Exception as e:
                    logger.warning(f"[rollcall] 打开设置页失败({name}): {e}")
            except Exception as e:
                logger.warning(f"[rollcall] 打开设置页失败({name}): {e}")
        logger.info("[rollcall] 主程序暂不支持打开设置页，改用按钮内置面板")
        return False

    # ── 设置页：SecRandom 版本与位置 ─────────────────────────

    @Slot(str)
    def setSecrandomVersion(self, value: str) -> None:
        """选 SecRandom 版本（""=自动识别 / "2" / "3"），选完立刻重新监听。"""
        v = str(value or "").strip()
        self._config.secrandom_version = v if v in ("2", "3") else ""
        self._save_config()
        self._restart_secrandom_watch()
        self.configChanged.emit()

    @Slot(str)
    def setSecrandomPath(self, value: str) -> None:
        """手动指定**当前这一代**的主程序或目录（空串＝回到自动扫描）。

        位置按代分开存：在 SecRandom 2 里选的位置不会影响 SecRandom 3。
        """
        p = str(value or "").strip()
        v = str(self._config.secrandom_version or "")
        if v in ("2", "3"):
            paths = dict(self._config.secrandom_paths or {})
            if p:
                paths[v] = p
            else:
                paths.pop(v, None)
            self._config.secrandom_paths = paths
        else:
            self._config.secrandom_path = p
        self._save_config()
        self._restart_secrandom_watch()
        self.configChanged.emit()

    @Slot(result=str)
    def currentSecrandomPath(self) -> str:
        """设置页显示用：当前这一代自己的位置（空串＝自动扫描）。"""
        return self._sr_path()

    def _sr_path(self) -> str:
        """当前这一代的位置；只有旧版全局位置时兜底用它。"""
        v = str(self._config.secrandom_version or "")
        if v in ("2", "3"):
            return str((self._config.secrandom_paths or {}).get(v) or "")
        return str(self._config.secrandom_path or "")

    def _migrate_secrandom_path(self) -> None:
        """旧版只有一个全局位置：搬进当前这一代自己的格子，两代从此互不影响。"""
        legacy = str(self._config.secrandom_path or "").strip()
        v = str(self._config.secrandom_version or "")
        if not legacy or v not in ("2", "3"):
            return
        paths = dict(self._config.secrandom_paths or {})
        if paths.get(v):
            return
        paths[v] = legacy
        self._config.secrandom_paths = paths
        self._config.secrandom_path = ""
        self._save_config()
        logger.info(f"[rollcall] 旧的 SecRandom 位置已归到 {v} 代")

    @Slot(result=str)
    def secrandomInfo(self) -> str:
        """设置页显示用：现在用哪一代、扫到装在哪。"""
        sr = _load_secrandom_service()
        if sr is None:
            return "SecRandom 服务模块没能载入"
        try:
            sr.set_target(self._config.secrandom_version, self._sr_path())
            return sr.target_summary()
        except Exception as e:
            logger.warning(f"[rollcall] 探测 SecRandom 失败: {e}")
            return f"探测失败：{e}"

    @Slot(result=str)
    def rescanSecrandom(self) -> str:
        """重新扫描一遍（清掉缓存），返回新的说明文字。"""
        sr = _load_secrandom_service()
        if sr is None:
            return "SecRandom 服务模块没能载入"
        try:
            sr.set_target(self._config.secrandom_version, self._sr_path())
            sr.installs(refresh=True)
            return sr.target_summary()
        except Exception as e:
            logger.warning(f"[rollcall] 重新扫描 SecRandom 失败: {e}")
            return f"探测失败：{e}"

    # ── 第二种点名方式：SecRandom（只听不触发）───────────────

    def _apply_secrandom_target(self) -> None:
        """把「用哪一代、装在哪」告诉 SecRandom 服务模块。"""
        sr = getattr(self, "_sr", None)
        if sr is None:
            return
        try:
            sr.set_target(self._config.secrandom_version, self._sr_path())
        except Exception as e:
            logger.warning(f"[rollcall] 应用 SecRandom 目标失败: {e}")

    def _start_secrandom_watch(self) -> None:
        """开始后台监听 SecRandom 的点名记录。

        不触发 SecRandom、不弹它自己的点名窗口 —— 用户用 SecRandom 自己的
        按钮点名，这边发现新记录后，用 ClassWidgets2 的官方灵动通知播报。
        """
        sr = _load_secrandom_service()
        if sr is None:
            logger.warning("[rollcall] 载入 SecRandom 服务失败，无法监听")
            return
        self._sr = sr
        self._apply_secrandom_target()
        try:
            cur = sr.read_last_pick()
        except Exception as e:
            logger.warning(f"[rollcall] 读取 SecRandom 记录失败: {e}")
            cur = None
        self._sr_baseline = cur.time if cur else 0.0
        self._sr_timer.start()
        logger.info("[rollcall] 已开始监听 SecRandom 点名记录"
                    f"（基线 {self._sr_baseline}）")

    def _restart_secrandom_watch(self) -> None:
        """改了版本/位置就重新开始监听，顺带重建基线，免得把旧记录播报出去。"""
        if self._config.service != "secrandom":
            return
        self._stop_secrandom_watch()
        self._start_secrandom_watch()

    def _stop_secrandom_watch(self) -> None:
        self._sr_timer.stop()
        logger.info("[rollcall] 已停止监听 SecRandom")

    def _poll_secrandom(self) -> None:
        """定时看 SecRandom 的记录；用官方灵动通知播报这次点到的所有人。"""
        sr = self._sr
        if sr is None:
            return
        try:
            picks = sr.read_last_picks()
        except Exception as e:
            logger.warning(f"[rollcall] 读取 SecRandom 记录失败: {e}")
            return
        if not picks:
            return
        # 一次抽多人时这些记录的时间戳完全相同，取其中最大的作为这次的时间
        newest = max(p.time for p in picks)
        if newest <= self._sr_baseline:
            return
        self._sr_baseline = newest
        names = [p.name for p in picks if p.name]
        if not names:
            return
        logger.info("[rollcall] SecRandom 新点名 %d 人: %s" % (len(names), "、".join(names)))
        self._notify("随机点名", "、".join(names))

    # ── 结果播报：交给官方灵动通知组件 ──────────────────────

    @Slot("QVariantList")
    def onPicked(self, names) -> None:
        """随机点名结果窗口定格后回传名字，交给官方灵动通知播报。"""
        self._on_pick(list(names or []))

    def _on_pick(self, names: list) -> None:
        """点名出结果后，直接调官方灵动通知播报（不自己建窗口）。"""
        names = [str(n) for n in (names or []) if str(n).strip()]
        if not names:
            self._notify("随机点名", "名单为空，请先导入名单")
            return
        self._notify("随机点名", "、".join(names))

    def _get_notify_provider(self):
        """返回 on_load 里已注册的官方通知提供者。"""
        return getattr(self, "_provider", None)

    def _notifications_suppressed(self) -> bool:
        """用户在「设置 → 通知与时间 → 通知」的「通知推送方」里把「随机点名」关掉了吗。

        读不到配置时不拦（照常播报），免得主程序接口变化导致点名彻底没声音。
        """
        provider = self._get_notify_provider()
        if provider is None:
            return True
        try:
            cfg = provider.get_config()
        except Exception:
            return False
        if not getattr(cfg, "enabled", True):
            return True
        return not getattr(cfg, "use_app_notify", True) and not getattr(cfg, "use_system_notify", False)

    def _notify(self, title: str, message: str) -> None:
        """调官方灵动通知组件显示（与 com.reminder 完全一致：关键字参数）。"""
        provider = self._get_notify_provider()
        if provider is None:
            logger.warning("[rollcall] 灵动通知提供者不可用，未发送")
            return
        if self._notifications_suppressed():
            logger.info("[rollcall] 已在「通知推送方」关掉「随机点名」的播报，跳过")
            return
        duration = max(3000, int(self._config.notify_duration) * 1000)
        # 灵动通知是挂在主程序小组件层上的：那一层隐藏着的时候通知没有落脚点，
        # 所以播报前先临时恢复显示，等播报完毕再还原成原先的隐藏状态。
        revealed = self._reveal_for_notify()
        try:
            provider.push(
                level=0,  # NotificationLevel.INFO，与 com.reminder 相同
                title=title,
                message=message,
                duration=duration,
                closable=True,
            )
            logger.info("[rollcall] 灵动通知已发送（官方组件）")
        except Exception as e:
            logger.warning(f"[rollcall] 发送灵动通知失败: {e}")
        if revealed:
            # 多留 400ms，等通知收起动画走完再还原
            QTimer.singleShot(duration + 400, self._restore_after_notify)

    # ── 小组件层显隐（主程序的「隐藏小组件」开关）────────────────

    def _global_config(self):
        """主程序的全局配置对象；不同版本挂在不同的属性上，逐个试。"""
        holders = [self.api]
        app = getattr(self.api, "_app", None)
        if app is not None:
            holders.append(app)
        for owner in holders:
            for name in ("globalconfig", "config"):
                obj = getattr(owner, name, None)
                if obj is not None and hasattr(obj, "configs"):
                    return obj
        return None

    def _widget_layer_hidden(self):
        """小组件层当前是否隐藏；读不到返回 None。"""
        cfg = self._global_config()
        if cfg is None:
            return None
        try:
            return bool(cfg.configs.interactions.hide.state)
        except Exception:
            return None

    def _set_widget_layer_hidden(self, hidden: bool) -> bool:
        """改小组件层的隐藏开关并落盘（不落盘窗口属性不会真正生效）。"""
        cfg = self._global_config()
        if cfg is None:
            return False
        try:
            cfg.configs.interactions.hide.state = bool(hidden)
            save = getattr(cfg, "save", None)
            if callable(save):
                save()
            return True
        except Exception as e:
            logger.warning(f"[rollcall] 改写「隐藏小组件」失败: {e}")
            return False

    def _reveal_widget_layer(self) -> bool:
        """小组件层隐藏时临时把它恢复显示，返回是否是我们动过它。"""
        if self._widget_layer_hidden() is not True:
            return False
        if not self._set_widget_layer_hidden(False):
            return False
        self._layer_restored = True
        logger.info("[rollcall] 小组件层原是隐藏的，已临时恢复显示供灵动通知落脚")
        return True

    def _restore_widget_layer(self) -> None:
        """播报完毕，把小组件层还原成原先的隐藏状态。"""
        if not getattr(self, "_layer_restored", False):
            return
        self._layer_restored = False
        if self._widget_layer_hidden() is False:
            self._set_widget_layer_hidden(True)
            logger.info("[rollcall] 已还原小组件层的隐藏状态")

    # ── 本插件按钮的临时显隐 ────────────────────────────────

    def _reveal_for_notify(self) -> bool:
        """播报前把该露出来的都露出来，返回是否动过（动过就得负责还原）。"""
        restored = self._reveal_widget_layer()
        if self._reveal_button():
            restored = True
        return restored

    def _reveal_button(self) -> bool:
        """随机点名时，被收起（点击后隐藏 / 本节课隐藏）的按钮临时露出来。

        选 SecRandom 时本插件的按钮按设计就该是关的，不在这里唤醒它。
        """
        if self._config.service == "secrandom" or not self._config.window_visible:
            return False
        btn = self._find_window("buttonWin")
        if btn is None or btn.isVisible():
            return False
        btn.setVisible(True)
        logger.info("[rollcall] 临时显示按钮窗口")
        return True

    def _hide_button_again(self) -> None:
        """把临时露出来的按钮收回原先的隐藏状态。"""
        if not (self._lesson_hidden or self._config.click_hide):
            # 当初隐藏它的理由已经不在了（比如这节已经下课并自动恢复），保持现状
            return
        btn = self._find_window("buttonWin")
        if btn is not None and btn.isVisible():
            btn.setVisible(False)
            logger.info("[rollcall] 已还原按钮原先的隐藏状态")

    def _restore_after_notify(self) -> None:
        """播报完毕的统一还原入口。"""
        self._restore_widget_layer()
        self._hide_button_again()

    # ── 窗口可读属性 ─────────────────────────────────────────

    @Slot()
    def dismissNotifyTip(self) -> None:
        """设置页那条「播报可在通知推送方里关掉」的提示，看过后自己关掉，之后不再显示。"""
        self._config.notify_tip_dismissed = True
        self._save_config()
        self.configChanged.emit()

    def _get_window_visible(self) -> bool:
        return self._config.window_visible

    windowVisible = Property(bool, _get_window_visible, notify=configChanged)

    def _get_button_width(self) -> int:
        return self._config.button_width

    buttonWidth = Property(int, _get_button_width, notify=configChanged)

    def _get_button_height(self) -> int:
        return self._config.button_height

    buttonHeight = Property(int, _get_button_height, notify=configChanged)

    def _get_animation_seconds(self) -> int:
        return self._config.animation_seconds

    animationSeconds = Property(int, _get_animation_seconds, notify=configChanged)

    def _get_float_mode(self) -> bool:
        return self._config.float_mode

    floatMode = Property(bool, _get_float_mode, notify=configChanged)

    def _get_click_hide(self) -> bool:
        return self._config.click_hide

    clickHide = Property(bool, _get_click_hide, notify=configChanged)

    def _get_luck_enabled(self) -> bool:
        return self._config.luck_enabled

    luckEnabled = Property(bool, _get_luck_enabled, notify=configChanged)

    def _get_mode(self) -> str:
        return self._config.mode

    mode = Property(str, _get_mode, notify=configChanged)

    def _get_notify_duration(self) -> int:
        return self._config.notify_duration

    notifyDuration = Property(int, _get_notify_duration, notify=configChanged)

    def _get_service(self) -> str:
        return self._config.service

    service = Property(str, _get_service, notify=configChanged)

    def _get_service_name(self) -> str:
        """给 UI 显示的中文名。"""
        return "SecRandom" if self._config.service == "secrandom" else "随机点名"

    serviceName = Property(str, _get_service_name, notify=configChanged)

    def _get_needs_service_choice(self) -> bool:
        """还没选过点名方式 → 首次使用要弹选择栏。"""
        return self._config.service not in ("builtin", "secrandom")

    needsServiceChoice = Property(bool, _get_needs_service_choice,
                                  notify=configChanged)

    def _get_secrandom_action(self) -> str:
        return self._config.secrandom_action

    secrandomAction = Property(str, _get_secrandom_action, notify=configChanged)

    def _get_roster(self) -> list:
        """生效名单：结果窗口滚动用（本节专属名单优先，否则默认名单）。"""
        return self._scope_names(self._active_scope_id())

    roster = Property("QVariantList", _get_roster, notify=rosterChanged)

    # ── 悬浮窗口（按钮 / 菜单 / 结果，同一引擎）────────────────

    def _create_windows(self) -> None:
        if self._engine is not None:
            # 引擎已存在：只切换可见性，避免重复加载 QML
            for w in self._windows:
                w.setVisible(w.property("objectName") == "buttonWin"
                            and self._button_should_show())
            btn = self._find_window("buttonWin")
            if btn is not None:
                self._apply_window_pos(btn, self._pos["button_x"], self._pos["button_y"])
            return
        try:
            engine = QQmlApplicationEngine()
            engine.addImportPath(str(Path(sys.executable).parent / "src" / "qml"))
            engine.rootContext().setContextProperty("backend", self)
            qml_dir = Path(__file__).resolve().parent / "qml"
            for name in ("rollcall-button.qml", "rollcall-result.qml"):
                engine.load(QUrl.fromLocalFile(str(qml_dir / name)))
            loaded = len(engine.rootObjects())
            if loaded < 2:
                logger.error(f"[rollcall] 悬浮窗 QML 加载不完整：{loaded}/2")
                engine.deleteLater()
                self._engine = None
                return
            self._engine = engine
            self._windows = list(engine.rootObjects())
            for w in self._windows:
                if w.property("objectName") == "buttonWin":
                    w.setWidth(self._config.button_width)
                    w.setHeight(self._config.button_height)
                    self._apply_window_pos(w, self._pos["button_x"], self._pos["button_y"])
                    w.setVisible(self._button_should_show())
                elif w.property("objectName") == "resultWin":
                    self._apply_window_pos(w, self._pos["result_x"], self._pos["result_y"])
                    w.setVisible(False)
                else:
                    w.setVisible(False)
            logger.info(f"[rollcall] 悬浮窗已创建（{len(self._windows)} 个）")
        except Exception as e:
            logger.error(f"[rollcall] 创建悬浮窗失败: {e}")
            if engine is not None:
                engine.deleteLater()
            self._engine = None

    def _virtual_geometry(self):
        """返回所有屏幕的联合可用区域；失败时退回主屏。"""
        screens = QGuiApplication.screens()
        if not screens:
            return QGuiApplication.primaryScreen().availableGeometry()
        geo = screens[0].availableGeometry()
        for s in screens[1:]:
            geo = geo.united(s.availableGeometry())
        return geo

    @Slot(int, int, result=dict)
    def screenBounds(self, x: int, y: int) -> dict:
        """返回坐标 (x, y) 所在屏幕的可用区域。

        菜单定位用它来翻转/夹取位置：QML 的 Screen 附加属性在多屏和
        不同 Qt 版本下并不一致（availableGeometry / availableVirtualGeometry
        在部分版本上不存在），交给 Python 侧最稳。
        """
        try:
            screen = QGuiApplication.screenAt(QPoint(int(x), int(y)))
            if screen is None:
                screen = QGuiApplication.primaryScreen()
            geo = screen.availableGeometry()
            return {"x": geo.left(), "y": geo.top(), "w": geo.width(), "h": geo.height()}
        except Exception:
            return {"x": 0, "y": 0, "w": 0, "h": 0}

    def _apply_window_pos(self, win, x: int, y: int) -> None:
        """设置窗口位置并把位置限制在**所有屏幕**的联合区域内。

        使用虚拟桌面范围而非主屏，多显示器下按钮不会被强行拽回主屏。
        """
        try:
            geo = self._virtual_geometry()
            w = max(40, int(win.width()))
            h = max(30, int(win.height()))
            x = max(geo.left(), min(int(x), geo.right() - 8))
            y = max(geo.top(), min(int(y), geo.bottom() - 8))
            # 至少保证标题区（按钮本身）大部分可见
            x = min(x, geo.right() - min(w, 24))
            y = min(y, geo.bottom() - min(h, 16))
            win.setPosition(x, y)
        except Exception as e:
            logger.warning(f"[rollcall] 恢复窗口位置失败: {e}")

    @Slot(str, int, int)
    def saveWindowPos(self, name: str, x: int, y: int) -> None:
        """拖动结束后由 QML 防抖调用。

        QML 负责跟手，越界修正放在这里：用 QGuiApplication 的屏幕联合区域，
        多显示器下比 QML 的 Screen attached property 可靠。窗口不会被拖出屏幕。
        """
        win = self._find_window(name)
        if win is not None:
            self._apply_window_pos(win, int(x), int(y))
            x, y = int(win.x()), int(win.y())
        if name == "buttonWin":
            self._pos["button_x"], self._pos["button_y"] = int(x), int(y)
        elif name == "resultWin":
            self._pos["result_x"], self._pos["result_y"] = int(x), int(y)
        else:
            return
        self._save_pos()

    @Slot()
    def closeResult(self) -> None:
        """关闭点名结果窗口，不影响按钮与其它窗口。

        供其它插件调用（如自动化的「关闭点名窗口」行动）。
        """
        res = self._find_window("resultWin")
        if res is not None:
            res.setVisible(False)

    @Slot()
    def resetWindowPos(self):
        """把点名按钮重置回桌面中心（结果窗口一并回到默认位置）。"""
        self._pos = self._default_pos()
        btn = self._find_window("buttonWin")
        if btn is not None:
            self._apply_window_pos(btn, self._pos["button_x"], self._pos["button_y"])
        res = self._find_window("resultWin")
        if res is not None:
            self._apply_window_pos(res, self._pos["result_x"], self._pos["result_y"])
        self._save_pos()
        self.configChanged.emit()

    def _default_pos(self) -> dict:
        """初始位置：屏幕中心（按钮 52x40、结果窗口 420x300）。"""
        try:
            geo = QGuiApplication.primaryScreen().availableGeometry()
            return {
                "button_x": geo.left() + (geo.width() - 52) // 2,
                "button_y": geo.top() + (geo.height() - 40) // 2,
                "result_x": geo.left() + (geo.width() - 420) // 2,
                "result_y": geo.top() + (geo.height() - 300) // 2,
            }
        except Exception:
            return {"button_x": 100, "button_y": 100, "result_x": 200, "result_y": 150}

    def _load_pos(self) -> None:
        """读取独立位置文件（窗口位置不依赖主程序配置模型）。"""
        try:
            if self._pos_file.exists():
                data = json.loads(self._pos_file.read_text(encoding="utf-8"))
                for k in self._pos:
                    if k in data and isinstance(data[k], int):
                        self._pos[k] = data[k]
        except Exception:
            pass

    def _save_pos(self) -> None:
        try:
            self._pos_file.write_text(
                json.dumps(self._pos, ensure_ascii=False), encoding="utf-8"
            )
        except Exception as e:
            logger.warning(f"[rollcall] 保存窗口位置失败: {e}")

    def _destroy_windows(self) -> None:
        if self._engine is not None:
            try:
                self._engine.deleteLater()
            except Exception:
                pass
            self._engine = None
            self._windows = []

    # ── 持久化 ───────────────────────────────────────────────

    def _reset_shuffle(self, sid: str | None = None) -> None:
        """重洗某个作用域的队列；不传就用生效名单那一份。"""
        sid = sid or self._active_scope_id()
        queue = self._scope_names(sid)
        random.shuffle(queue)
        self._shuffle[sid] = queue
        self._shuffle_idx[sid] = 0

    def _save_config(self) -> None:
        try:
            self.api.config.save()
        except Exception as e:
            logger.warning(f"[rollcall] 保存配置失败: {e}")

    def _load_roster(self) -> None:
        try:
            if self._roster_file.exists():
                data = json.loads(self._roster_file.read_text(encoding="utf-8"))
                # 只接受非空字符串，避免损坏数据产生空项/非字符串项
                self._roster = [n.strip() for n in (data or [])
                                if isinstance(n, str) and n.strip()]
                self._reset_shuffle(self._DEFAULT_SCOPE)
        except Exception:
            self._roster = []

    def _save_roster(self) -> None:
        try:
            self._roster_file.write_text(
                json.dumps(self._roster, ensure_ascii=False), encoding="utf-8"
            )
        except Exception as e:
            logger.warning(f"[rollcall] 保存名单失败: {e}")

    def _load_weights(self) -> None:
        """读取权重文件；只保留仍在名单中且为数字的权重，并钳到 1 ~ 100。"""
        try:
            if self._weights_file.exists():
                data = json.loads(self._weights_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._weights = {
                        k: max(1, min(100, int(v))) for k, v in data.items()
                        if isinstance(k, str) and isinstance(v, (int, float))
                    }
        except Exception:
            self._weights = {}

    def _save_weights(self) -> None:
        try:
            self._weights_file.write_text(
                json.dumps(self._weights, ensure_ascii=False), encoding="utf-8"
            )
        except Exception as e:
            logger.warning(f"[rollcall] 保存权重失败: {e}")

    def _load_lessons(self) -> None:
        """读取分课名单；坏数据一律当没有，绝不影响默认名单。"""
        try:
            if not self._lessons_file.exists():
                return
            data = json.loads(self._lessons_file.read_text(encoding="utf-8"))
            groups = data.get("groups") if isinstance(data, dict) else None
            if not isinstance(groups, dict):
                return
            clean: dict[str, dict] = {}
            for k, g in groups.items():
                if not isinstance(k, str) or not k or not isinstance(g, dict):
                    continue
                names = [str(n).strip() for n in (g.get("names") or [])
                         if isinstance(n, str) and str(n).strip()]
                raw_w = g.get("weights") or {}
                weights = {str(kk): max(1, min(100, int(vv)))
                           for kk, vv in raw_w.items()
                           if isinstance(kk, str) and isinstance(vv, (int, float))
                           and kk in names}
                clean[k] = {
                    "label": str(g.get("label") or "").strip() or k,
                    "names": names,
                    "weights": weights,
                }
            self._lessons = clean
            logger.info(f"[rollcall] 已载入 {len(clean)} 份分课名单")
        except Exception as e:
            logger.warning(f"[rollcall] 读取分课名单失败: {e}")
            self._lessons = {}

    def _save_lessons(self) -> None:
        try:
            self._lessons_file.write_text(
                json.dumps({"version": 1, "groups": self._lessons},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            logger.warning(f"[rollcall] 保存分课名单失败: {e}")

    # ── 设置页 ───────────────────────────────────────────────

    def _register_settings_page(self) -> None:
        try:
            self.api.ui.register_settings_page(
                qml_path=str(Path(__file__).resolve().parent / "qml" / "settings.qml"),
                title="随机点名",
                icon="ic_fluent_alert_20_regular",
            )
            logger.info("[rollcall] 设置页注册成功")
        except Exception as e:
            logger.warning(f"[rollcall] 注册设置页失败: {e}")
