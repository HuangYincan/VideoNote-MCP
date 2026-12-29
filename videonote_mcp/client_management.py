"""Enable/disable user-level VideoNote registrations without losing settings."""
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from videonote_mcp.mcp_clients import (
    Client,
    ConfigError,
    backup,
    check_unchanged,
    clients,
    plugin_enabled,
    read_config,
    save_document,
)
from videonote_mcp.setup_i18n import tr
from videonote_mcp.terminal_ui import (
    active_dashboard,
    checkbox,
    confirm,
    header,
    menu_action,
    menu_item,
    message,
    select,
)
from videonote_mcp.terminal_ui import field as ui_field

CARD_STATUS = {
    "enabled": "已启用", "disabled": "已停用", "new": "未接入",
    "plugin": "插件管理", "conflict": "名称冲突", "error": "配置待检查", "blocked": "策略限制",
}


@dataclass
class Registration:
    client: Client
    raw: bytes | None
    document: dict
    name: str
    status: str
    entry: dict | None = None
    archive_raw: bytes | None = None
    enablement_raw: bytes | None = None
    enablement: dict = field(default_factory=dict)

    @property
    def display_status(self) -> str:
        """Keep a policy restriction distinct from a reversible user toggle."""
        if self.status in ("new", "disabled") and self.client.policy_blocked(self.name, self.document):
            return "blocked"
        return self.status


@dataclass
class UninstallPlan:
    registration: Registration
    archive_raw: bytes | None


def archive_client(client: Client, config: Path) -> Client:
    return Client("cursor", config / "client_registrations" / f"{client.key}.json")


def inspect_registration(client: Client, config: Path) -> Registration:
    raw, document = read_config(client)
    result = Registration(client, raw, document, "videonote", "new")
    result.enablement_raw, result.enablement = client.read_enablement()
    if plugin_enabled(client, document):
        result.status = "plugin"
        return result
    servers = client.servers(document)
    aliases = [name for name, entry in servers.items() if client.is_videonote(entry)]
    if len(aliases) > 1:
        raise ConfigError(tr("{0} 已有多份 VideoNote 注册；请先手动核对", client.name))
    if "videonote" in servers and "videonote" not in aliases:
        result.status = "conflict"
        return result
    if aliases:
        result.name = aliases[0]
        result.entry = servers[result.name]
        result.status = "enabled" if client.is_enabled(result.entry, document, result.enablement) else "disabled"
        return result
    archive_raw, archive = read_config(archive_client(client, config))
    result.archive_raw = archive_raw
    if archive_raw is not None:
        if (archive.get("path") != str(client.path.absolute())
                or not isinstance(archive.get("name"), str) or not archive["name"]
                or not client.is_videonote(archive.get("entry"))):
            raise ConfigError(tr("{0} 的禁用存档与当前配置不匹配；保留原文件", client.name))
        result.name, result.entry = archive["name"], archive["entry"]
        result.status = "conflict" if result.name in servers else "disabled"
    return result


def set_enabled(registration: Registration, enabled: bool, config: Path) -> Path | None:
    """Apply a reviewed snapshot. JSON targets archive before removing an entry."""
    client = registration.client
    check_unchanged(client.path, registration.raw)
    fresh = inspect_registration(client, config)
    if (fresh.status, fresh.name, fresh.entry, fresh.archive_raw, fresh.enablement_raw) != (
            registration.status, registration.name, registration.entry, registration.archive_raw, registration.enablement_raw):
        raise ConfigError(tr("Agent 接入状态已变化，请重新选择"))
    if registration.status not in ("enabled", "disabled"):
        raise ConfigError(tr("此注册不能自动管理；请先安装或在 Agent 中处理插件/冲突"))
    if enabled == (registration.status == "enabled"):
        return None
    if enabled and client.policy_blocked(registration.name, registration.document):
        raise ConfigError(tr("Gemini CLI 的 mcp.allowed / excluded 阻止此注册；请先在 Agent 中调整"))
    if client.key == "gemini-cli" and registration.name in client.servers(registration.document):
        target = client.enablement_client()
        check_unchanged(target.path, registration.enablement_raw)
        document = dict(registration.enablement)
        name = registration.name.lower().strip()
        if enabled:
            document.pop(name, None)
        else:
            document[name] = {"enabled": False}
        saved = save_document(target, registration.enablement_raw, document)
        if inspect_registration(client, config).status != ("enabled" if enabled else "disabled"):
            raise ConfigError(tr("{0} 启用状态回读未通过；备份：{1}", client.name, saved))
        return saved
    if client.spec.enabled_key and registration.name in client.servers(registration.document):
        document = client.editable_document(registration.raw, registration.document)
        client.toggle_native(document, registration.name, enabled)
    else:
        # Read a fresh document so changing it does not mutate the UI snapshot.
        _, document = read_config(client)
        servers = client.servers(document, create=True)
        archive_target = archive_client(client, config)
        if enabled:
            check_unchanged(archive_target.path, registration.archive_raw)
            if registration.name in servers:
                raise ConfigError(tr("原注册名称已被占用；保留当前配置"))
            servers[registration.name] = registration.entry
        else:
            archive_raw, _ = read_config(archive_target)
            archive = {"path": str(client.path.absolute()), "name": registration.name,
                       "entry": registration.entry}
            # Secure atomic storage completes before touching the active config.
            save_document(archive_target, archive_raw, archive)
            del servers[registration.name]
    saved = save_document(client, registration.raw, document)
    if inspect_registration(client, config).status != ("enabled" if enabled else "disabled"):
        raise ConfigError(tr("{0} 设置回读未通过；备份：{1}", client.name, saved))
    return saved


def prepare_uninstall(registration: Registration, config: Path) -> UninstallPlan:
    """Snapshot both the live config and any recovery archive before consent."""
    client = registration.client
    check_unchanged(client.path, registration.raw)
    fresh = inspect_registration(client, config)
    if (fresh.status, fresh.name, fresh.entry, fresh.archive_raw, fresh.enablement_raw) != (
            registration.status, registration.name, registration.entry, registration.archive_raw, registration.enablement_raw):
        raise ConfigError(tr("Agent 接入状态已变化，请重新选择"))
    if fresh.status not in ("enabled", "disabled", "new"):
        raise ConfigError(tr("仅卸载独立用户级注册；插件或名称冲突请在 Agent 中处理"))
    raw, archive = read_config(archive_client(client, config))
    if raw is not None and (archive.get("path") != str(client.path.absolute())
                            or not isinstance(archive.get("name"), str) or not archive["name"]
                            or not client.is_videonote(archive.get("entry"))):
        raise ConfigError(tr("{0} 的禁用存档与当前配置不匹配；保留原文件", client.name))
    return UninstallPlan(registration, raw)


def uninstall(plan: UninstallPlan, config: Path) -> tuple[Path | None, Path | None]:
    """Remove only the reviewed registration and recovery archive, with backups."""
    registration, client = plan.registration, plan.registration.client
    fresh = prepare_uninstall(registration, config)
    if fresh.archive_raw != plan.archive_raw:
        raise ConfigError(tr("禁用存档在选择后发生变化；请重新选择"))
    archive = archive_client(client, config)
    check_unchanged(archive.path, plan.archive_raw)
    archive_backup = backup(archive.path, plan.archive_raw)
    saved = None
    if registration.name in client.servers(registration.document):
        document = client.editable_document(registration.raw, registration.document)
        if client.key == "grok-build":
            client.toggle_native(document, registration.name, True)
        del client.servers(document)[registration.name]
        saved = save_document(client, registration.raw, document)
    raw, document = read_config(client)
    if any(client.is_videonote(entry) for entry in client.servers(document).values()):
        raise ConfigError(tr("{0} 注册移除后回读未通过；备份：{1}", client.name, saved))
    check_unchanged(client.path, raw)
    check_unchanged(archive.path, plan.archive_raw)
    enablement_target = client.enablement_client()
    if enablement_target:
        check_unchanged(enablement_target.path, registration.enablement_raw)
        name = registration.name.lower().strip()
        if name in registration.enablement:
            enablement = dict(registration.enablement)
            del enablement[name]
            try:
                save_document(enablement_target, registration.enablement_raw, enablement)
            except (ConfigError, OSError) as exc:
                raise ConfigError(tr("{0} 用户级注册已移除，但启用状态清理失败；请核对 {1}。原注册备份：{2}", client.name, enablement_target.path, saved)) from exc
    if plan.archive_raw is not None:
        try:
            archive.path.unlink()
        except OSError as exc:
            raise ConfigError(tr("{0} 用户级注册已移除，但禁用存档删除失败；请重试卸载。存档备份：{1}", client.name, archive_backup)) from exc
    if inspect_registration(client, config).status != "new":
        raise ConfigError(tr("{0} 卸载后状态核对未通过；请重新检查", client.name))
    return saved, archive_backup


def manage_uninstall(registrations: list[Registration], config: Path, inq=None) -> bool | None:
    plans = []
    for item in registrations:
        if item.status not in ("enabled", "disabled"):
            continue
        try:
            plans.append(prepare_uninstall(item, config))
        except (ConfigError, OSError) as exc:
            message(tr("{0}：{1}", item.client.name, exc), "error")
    if not plans:
        message(tr("没有可卸载的独立用户级注册。"), "muted")
        return
    selected = checkbox(tr("选择要移除接入的 Agent"), [
        {"name": f"{plan.registration.client.name} — {tr(CARD_STATUS[plan.registration.status])}",
         "value": plan.registration.client.key, "enabled": False} for plan in plans], inq=inq)
    chosen = [plan for plan in plans if plan.registration.client.key in selected]
    if not chosen:
        message(tr("未选择 Agent，接入保持不变。"), "muted")
        return
    return _remove_selected(chosen, config, inq)


def _remove_selected(chosen: list[UninstallPlan], config: Path, inq):
    target = chosen[0].registration.client.name if len(chosen) == 1 else tr("这 {0} 个 Agent", len(chosen))
    if len(chosen) > 1:
        message(tr("、").join(plan.registration.client.name for plan in chosen))
    message(tr("将删除接入配置和恢复存档，保留 VideoNote 程序、模型和笔记。"), "muted")
    if not confirm(tr("从 {0} 移除 VideoNote？", target), inq=inq):
        return False
    for plan in chosen:
        fresh = prepare_uninstall(plan.registration, config)
        if fresh.archive_raw != plan.archive_raw:
            raise ConfigError(tr("禁用存档在选择后发生变化；请重新选择"))
    for plan in chosen:
        try:
            saved, archive_saved = uninstall(plan, config)
            message(tr("✓ 已从 {0} 移除 VideoNote 接入", plan.registration.client.name), "success")
            for path in (saved, archive_saved):
                if path:
                    ui_field(tr("原配置备份"), path, role="muted")
        except (ConfigError, OSError) as exc:
            message(tr("{0}：{1}", plan.registration.client.name, exc), "error")
    message(tr("请重启对应 Agent 或重新连接 MCP。"))
    return True


def _can_toggle(item: Registration) -> bool:
    return item.display_status in ("enabled", "disabled")


def manage_enabled(registrations: list[Registration], config: Path, inq=None) -> bool | None:
    managed = [item for item in registrations if _can_toggle(item)]
    if not managed:
        message(tr("没有可切换的接入，请先选择 Agent 接入 VideoNote。"), "muted")
        return
    choices = [{"name": f"{item.client.name} — {tr(CARD_STATUS[item.status])}", "value": item.client.key,
                "enabled": item.status == "enabled"} for item in managed]
    selected = checkbox(tr("勾选启用，取消勾选停用"), choices, inq=inq)
    changes = [(item, item.client.key in selected) for item in managed
               if (item.client.key in selected) != (item.status == "enabled")]
    if not changes:
        message(tr("启用状态未变化。"), "muted")
        return
    return _toggle_selected(changes, config, inq)


def _toggle_selected(changes, config: Path, inq):
    if len(changes) == 1:
        item, enabled = changes[0]
        question = tr("在 {0} 中{1} VideoNote？", item.client.name, tr('启用') if enabled else tr('停用'))
        if not enabled:
            message(tr("保留接入配置，稍后可以重新启用。"), "muted")
    else:
        for item, enabled in changes:
            ui_field(item.client.name, tr("启用") if enabled else tr("停用"), role="success" if enabled else "warning")
        question = tr("应用这 {0} 项变更？", len(changes))
    if not confirm(question, inq=inq):
        return False
    # Validate every selected snapshot before beginning any writes.
    for item, _ in changes:
        check_unchanged(item.client.path, item.raw)
    for item, enabled in changes:
        try:
            saved = set_enabled(item, enabled, config)
            message(tr("✓ {0} 已{1} VideoNote", item.client.name, tr('启用') if enabled else tr('停用')), "success")
            if saved:
                ui_field(tr("原配置备份"), saved, role="muted")
        except (ConfigError, OSError) as exc:
            message(tr("{0}：{1}", item.client.name, exc), "error")
    message(tr("请重启对应 Agent 或重新连接 MCP。"))
    return True


def _install_agents(selected, inq, *, update=False):
    from videonote_mcp.installer import main

    if not selected:
        return False
    if len(selected) == 1:
        name = selected[0].name
        question = tr("更新 {0} 的 VideoNote 接入？", name) if update else tr("为 {0} 接入 VideoNote？", name)
    else:
        message(tr("、").join(client.name for client in selected))
        question = tr("为这 {0} 个 Agent 接入或更新 VideoNote？", len(selected))
    message(tr("保留现有转写设置，本次不下载模型。"), "muted")
    if not confirm(question, inq=inq):
        return False
    args = ["--yes", "--replace", "--asr", "keep", "--no-download"]
    for client in selected:
        args.extend(["--client", client.key])
    if main(args):
        message(tr("⚠ 有接入未完成，请查看上方提示。"), "warning")
    return True


def _return_to_menu(inq, title=None):
    if title is None:
        title = tr("操作结果")
    try:
        select(title, [menu_action(tr("返回"), "back")], "back", inq=inq)
    except KeyboardInterrupt:
        pass


def _can_install(item: Registration) -> bool:
    if item.display_status not in ("enabled", "new"):
        return False
    return item.client.key != "claude-code" or bool(item.client.cli)


def _agent_detail(client: Client, config: Path, inq):
    """Act on one Agent. Re-read its registration after each edit."""
    current = None
    title = tr("Agent 管理 · {0}", client.name)
    while True:
        header(tr("配置向导"), title)
        try:
            item = inspect_registration(client, config)
            status = item.display_status
        except (ConfigError, OSError) as exc:
            message(f"⚠ {exc}", "warning")
            ui_field(tr("配置文件"), client.path)
            _return_to_menu(inq, tr("配置待检查"))
            return

        ui_field("VideoNote", tr(CARD_STATUS[status]))
        choices = []
        if item.status == "plugin":
            message(tr("由插件管理。请在 Agent 的插件设置中调整 VideoNote。"), "muted")
        elif item.status == "conflict":
            message(tr("⚠ 同名配置已被占用，请先核对配置文件。"), "warning")
        elif status == "blocked":
            message(tr("⚠ 请先在 Gemini CLI 的 MCP 设置中允许 VideoNote。"), "warning")
        elif client.key == "claude-code" and not client.cli:
            message(tr("⚠ 未找到 claude 命令，安装或更新接入需要 Claude Code CLI。"), "warning")
        elif not client.installed:
            message(tr("未检测到程序。请确认本机已安装此 Agent，并核对配置位置。"), "warning")
            ui_field(tr("配置文件"), client.path)

        if _can_install(item):
            label = tr("接入 VideoNote") if item.status == "new" else tr("更新接入")
            detail = tr("连接到此 Agent") if item.status == "new" else tr("更新启动配置")
            choices.append(menu_item(label, "install", detail, hint=tr("验证 MCP 连接后写入配置，保留转写设置。")))
        if status == "disabled":
            choices.append(menu_item(tr("启用"), "enable", tr("恢复原有设置"), hint=tr("在此 Agent 中重新使用 VideoNote。")))
        if status == "enabled":
            choices.append(menu_item(tr("停用"), "disable", tr("保留设置，可恢复"), hint=tr("暂停此 Agent 中的 VideoNote，其他 Agent 不受影响。")))
        if choices:
            choices.append(menu_action(tr("配置详情"), "details", hint=tr("查看发现方式、配置位置和服务名称。")))
        else:
            choices.append(menu_item(tr("配置详情"), "details", tr("查看来源和路径")))
        if item.status in ("enabled", "disabled"):
            choices.append(menu_action(tr("移除接入"), "remove", warning=True,
                                       hint=tr("删除注册和存档，保留程序、笔记和模型。")))
        choices.append(menu_action(tr("返回"), "back", hint=tr("返回 Agent 列表。")))
        if current in ("enable", "disable") and _can_toggle(item):
            current = "disable" if item.status == "enabled" else "enable"
        if current not in {choice["value"] for choice in choices}:
            current = None
        try:
            action = select(tr("选择操作"), choices, current, inq=inq)
        except KeyboardInterrupt:
            return
        if action == "back":
            return
        current = action
        header(tr("配置向导"), title)
        try:
            if action == "details":
                source = {"cli": tr("命令行"), "app": tr("桌面应用"), "config": tr("仅发现配置文件")}
                ui_field(tr("发现方式"), source.get(client.detected_by, tr("手动选择")))
                ui_field(tr("配置文件"), client.path)
                if item.status in ("enabled", "disabled"):
                    ui_field(tr("服务名称"), item.name)
                ui_field(tr("接入状态"), tr(CARD_STATUS[status]))
                message(tr("状态来自本机配置。连接是否生效可在 Agent 中调用 health_check 核对。"), "muted")
                _return_to_menu(inq, tr("配置详情"))
                continue
            if action == "install" and _can_install(item):
                applied = _install_agents([client], inq, update=item.status == "enabled")
            elif action in ("enable", "disable") and _can_toggle(item):
                applied = _toggle_selected([(item, action == "enable")], config, inq)
            elif action == "remove":
                applied = _remove_selected([prepare_uninstall(item, config)], config, inq)
            else:
                continue
            if not applied:
                continue
        except KeyboardInterrupt:
            continue
        except (ConfigError, OSError) as exc:
            message(f"✗ {exc}", "error")
        _return_to_menu(inq)


def _batch(registrations, config, inq):
    header(tr("配置向导"), tr("Agent 管理 · 批量管理"))
    actions = []
    if any(_can_install(item) for item in registrations):
        actions.append(menu_item(tr("安装与更新"), "install"))
    if any(_can_toggle(item) for item in registrations):
        actions.append(menu_item(tr("启用与停用"), "manage"))
    if any(item.status in ("enabled", "disabled") for item in registrations):
        actions.append(menu_action(tr("移除接入"), "remove", warning=True, hint=tr("选择要移除的 Agent，确认后删除接入配置。")))
    action = select(tr("选择操作"), [*actions, menu_action(tr("返回"), "back")], inq=inq)
    if action == "back":
        return
    if action == "manage":
        if manage_enabled(registrations, config, inq) is False:
            return
    elif action == "remove":
        if manage_uninstall(registrations, config, inq) is False:
            return
    elif action == "install":
        from videonote_mcp.installer import choose_clients

        selected = choose_clients([item.client for item in registrations if _can_install(item)],
                                  inq=inq, title=tr("配置向导"))
        update = any(item.client in selected and item.status == "enabled" for item in registrations)
        if not _install_agents(selected, inq, update=update):
            return
    _return_to_menu(inq)


def _agent_card(client, status):
    label = tr(CARD_STATUS[status])
    if not client.installed:
        label = tr("仅配置 · ") + label
    hint = {
        "enabled": tr("已写入此 Agent 的配置。按 Enter 管理接入。"),
        "disabled": tr("按 Enter 恢复或移除接入。"),
        "new": tr("按 Enter 查看如何接入 VideoNote。"),
        "plugin": tr("由插件管理。按 Enter 查看说明。"),
        "conflict": tr("同名配置已被占用。按 Enter 查看详情。"),
        "error": tr("无法读取或确定配置。按 Enter 查看原因。"),
        "blocked": tr("当前 Agent 限制了接入。按 Enter 查看原因。"),
    }[status]
    if not client.installed:
        hint = tr("只找到配置，未检测到程序。按 Enter 查看详情。")
    card = menu_item(client.name, client.key, label, hint=hint)
    if active_dashboard():
        card["status"] = status
    return card


def wizard(config: Path, inq=None) -> None:
    current = None
    while True:
        header(tr("配置向导"), tr("Agent 管理"))
        available = clients(sys.platform, Path.home(), dict(os.environ))
        registrations, visible, manual = [], [], []
        for client in available:
            try:
                item = inspect_registration(client, config)
                # Validate access rules before offering write actions.
                status = item.display_status
            except (ConfigError, OSError):
                visible.append((client, "error"))
                continue
            if client.detected or item.status != "new":
                registrations.append(item)
                visible.append((client, status))
            else:
                manual.append(client)

        # Keep the order stable as an Agent is enabled or disabled.
        visible.sort(key=lambda pair: not pair[0].installed)
        count = sum(client.installed for client, _ in visible)
        enabled = sum(client.installed and status == "enabled" for client, status in visible)
        if visible:
            summary = tr("检测到 {0} 个 Agent  ·  已启用 {1}", count, enabled)
            if len(visible) > count:
                summary += tr("  ·  仅配置 {0}", len(visible) - count)
            message(summary, "muted")
        else:
            message(tr("暂未检测到支持的 Agent。可手动添加，或安装后重新检测。"), "muted")

        choices = [_agent_card(client, status) for client, status in visible]
        tools = []
        if manual:
            tools.append(menu_action(tr("手动添加"), "manual", hint=tr("找不到常用的 Agent？从支持列表中选择。")))
        if sum(item.status in ("enabled", "disabled") or _can_install(item) for item in registrations) >= 2:
            tools.append(menu_action(tr("批量管理"), "batch", hint=tr("为多个 Agent 一起安装、启停或移除接入。")))
        refresh_hint = tr("已重新检测，列表已更新。") if current == "refresh" else tr("重新查找本机程序并读取接入状态。")
        tools += [menu_action(tr("重新检测"), "refresh", hint=refresh_hint),
                  menu_action(tr("返回"), "back")]
        choices.extend(tools)
        if current not in {choice["value"] for choice in choices}:
            current = None
        try:
            choice = select(tr("Agent 管理"), choices, current, inq=inq)
        except (EOFError, KeyboardInterrupt):
            return
        if choice == "back":
            return
        current = choice
        try:
            if choice == "refresh":
                continue
            if choice == "batch":
                _batch(registrations, config, inq)
                continue
            if choice == "manual":
                header(tr("配置向导"), tr("Agent 管理 · 手动添加"))
                message(tr("仅选择你已安装的 Agent。确认接入后才会修改配置。"), "muted")
                choice = select(tr("选择 Agent"), [menu_item(c.name, c.key) for c in manual]
                                + [menu_action(tr("返回"), "back")], inq=inq)
                if choice == "back":
                    continue
            client = next((c for c in available if c.key == choice), None)
            if client:
                _agent_detail(client, config, inq)
                if current != "manual" or client.path.is_file():
                    current = client.key
        except KeyboardInterrupt:
            continue
        except (ConfigError, OSError) as exc:
            message(f"✗ {exc}", "error")
            _return_to_menu(inq)
