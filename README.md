# UP 主粉丝监测

在 AstrBot 中跟踪 B 站 UP 主的粉丝数，将变动推送到 QQ 官方机器人的普通群聊或 QQ 私聊。WebUI 的「粉丝监测」页面可维护订阅、查看趋势和排查推送故障。

![粉丝监测管理页（模拟数据）](preview.png)

## 安装

1. 使用 **AstrBot 4.26.0 或以上**，并在「机器人」中启用 QQ 官方机器人。支持 WebSocket（`qq_official`）和 Webhook（`qq_official_webhook`）。本插件是以 [astrbot_plugin_upfanswatcher](https://github.com/laopanmemz/astrbot_plugin_upfanswatcher) 的功能为基础所开发的插件，新版插件使用单独的名称，可以先在旧插件的配置仍保留时停用旧插件。
2. 从 [GitHub Releases](https://github.com/pysgmy/astrbot_plugin_biliupfans/releases/latest) 下载 `astrbot_plugin_biliupfans.zip`，在 AstrBot WebUI 的「插件」页上传并启用。也可以在同一页面按仓库 URL 安装，填写 [本仓库地址](https://github.com/pysgmy/astrbot_plugin_biliupfans)。
3. 在目标普通 QQ 群中 @机器人发送 `/fanwatch here`，或在 QQ 私聊中直接发送。可附会话备注，例如 `/fanwatch here 观测群`。指令需由 AstrBot 配置中的管理员执行。群聊需要在手机 QQ 的群机器人设置中开启「机器人主动在群聊内发言」。私聊需要开启 QQ 消息列表单聊并由目标用户允许机器人主动消息。
4. 在 AstrBot WebUI 打开「插件详情 → 粉丝监测」，添加订阅，填写 UP 主数字 UID 并选中已登记的 QQ 会话。可以用「测试推送」发一条真实消息。页面报告 QQ API 是否接受请求，最终送达可在 QQ 会话内确认。

机器人接入与群权限设置见 [AstrBot 的 QQ 官方机器人 WebSocket 文档](https://docs.astrbot.app/platform/qqofficial/websockets.html) 和 [Webhook 文档](https://docs.astrbot.app/platform/qqofficial/webhook.html)。手动创建的机器人还应按 QQ 开放平台的要求设置出口 IP 白名单或沙箱成员。

## 管理订阅与数据

- **粉丝趋势** 支持按 UP 主查看 24 小时、7 天、30 天、90 天或全部已保留的记录。「全部」不受 90 天显示范围限制，但不恢复已清理的采样点。悬停或用方向键查看采样点。使用北京时间。数据从第一次成功采样开始积累，大范围密集数据为绘图抽取代表时间点。
- **订阅管理** 支持同一 UID 发往多个会话，并分别设置采样间隔与推送策略。支持编辑、暂停、恢复、删除和测试推送。
- **首次采样** 自动建立发送基线。默认在粉丝数增加或减少时发送。开启「无变化也推送」后，后续正常采样都会推送。「立即采样」只写入趋势历史，定时推送仍按订阅自身的对比基线运行。
- **重试与排查** 每条订阅有独立的发送队列。页面显示待推送条数、最近一次定时发送的确认时间和最近失败原因。暂时失败会退避重试，暂停或删除会清除该订阅的待发送消息，恢复时重新建立基线。QQ 请求超时后若服务端已经收取，重试可能产生重复消息。
- **导出 CSV** 按当前 UP 主和时间范围导出原始采样点（北京时间、粉丝数），不受图表抽样限制，可用 Excel 或其他工具绘图。
- **导入 CSV** 先选定已订阅的 UP 主，再上传 UTF-8 CSV。表头示例为 `北京时间,粉丝数`，也支持 `timestamp,followers` 和旧平台的「时间,粉丝」列；额外的变化值列会被忽略。采样可以不等间隔。时间支持 ISO 格式或 10/13 位 Unix 时间戳；没有时区时按北京时间。可另附 UID 列校验目标。同一时间的已有记录不会被覆盖，不触发通知。单次不超过 1 MiB 或 50000 条；需要永久保留旧数据时请先将保留天数设为 `0`。
- **插件配置** 提供聊天新增时的默认采样间隔（默认 60 分钟）和历史保留天数（默认 90 天）。设为 `0` 时不自动清理历史；设为 30 至 365 时定期清理超期采样点。订阅与历史保存在 `data/plugin_data/astrbot_plugin_biliupfans/fans.sqlite3`。重新安装前可以在插件停用后备份此文件。

## QQ 聊天指令

以下命令均限 AstrBot 管理员使用，群内需按该机器人的 QQ 唤醒方式发送。

| 指令 | 用途 |
| --- | --- |
| `/fanwatch here [会话备注]` | 登记当前群或私聊，使其出现在后台会话选择器 |
| `/fanwatch add <UID> [分钟] [true/false]` | 向当前会话添加订阅，最后一项控制无变化时的推送 |
| `/fanwatch list` | 查看当前会话的订阅和最新粉丝数 |
| `/fanwatch test <UID>` | 发送一次实际的 QQ 官方主动消息，和定时推送走同一通道 |
| `/fanwatch remove <UID>` | 删除当前会话的对应订阅 |
| `/fanwatch migrate` | 从旧版标准配置导入与当前 QQ 会话匹配的项目 |
| `/fanwatch help` | 查看指令 |

迁移读取 `data/config/astrbot_plugin_upfanswatcher_config.json`，兼容列表和以 JSON 文本保存的列表，保留 UID、间隔和无变化推送选项。匹配使用当前会话的 OpenID，支持旧版以适配器类型和新版以实例 ID 为前缀的会话地址。旧版的内存粉丝数没有历史可导入。多个目标会话需分别执行迁移。

## 常见问题

| 现象 | 检查 |
| --- | --- |
| 下拉列表里没有目标会话 | 在该会话发送 `/fanwatch here` 后刷新页面。若提示权限不足，在当前 QQ 会话执行 `/sid`，将返回的 UID 加到 AstrBot 管理员列表。群聊和私聊里看到的 UID 可能不同。 |
| 测试报 `40034105` 或 HTTP 403 | 检查机器人在该会话的主动发言权限、QQ 平台上的沙箱或审核状态和 IP 白名单。 |
| 手动采样显示 B 站限流 | 插件会暂停向 B 站请求约 5 分钟。若经常触发，可增加间隔并降低多个 UP 主的采样频率。 |
| 旧订阅迁移为 0 条 | 确认正在旧配置所对应的 QQ 会话内操作。旧的 OneBot QQ 号或群号需在 QQ 官方机器人会话中重新登记和添加。 |

## 许可证

本项目采用 GNU Affero General Public License v3.0（`AGPL-3.0-only`）。[完整许可证正文](LICENSE)
