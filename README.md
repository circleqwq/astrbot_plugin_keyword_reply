# astrbot_plugin_keyword_reply

> 在 AstrBot 后台自定义「用户输入什么 → 机器人回什么」。零 token、零延迟。
> 
> 本插件使用了AI编写

[![AstrBot](https://img.shields.io/badge/AstrBot-%3E%3D4.16-blue)](https://astrbot.app)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

## 特性

- **后台可视化配置**：不用改代码，WebUI 里逐条添加规则
- **不消耗 token**：命中规则直接回复，不请求大模型
- **四种匹配方式**：完全一致 / 开头匹配 / 包含即可 / 正则表达式
- **三种回复方式**：普通回复 / 引用回复 / @ 对方
- **防刷屏**：同一用户冷却时间可调
- **自动截断**：命中后不再触发 AI，避免重复回复
- **容错解析**：`=>`、`＝>`、`->`、`→` 都能识别，写错的规则会跳过并告警

## 安装

把 `astrbot_plugin_keyword_reply` 整个文件夹放进 AstrBot 的插件目录：

```
AstrBot/data/plugins/astrbot_plugin_keyword_reply/
├── main.py
├── metadata.yaml
├── _conf_schema.json
├── logo.png
├── LICENSE
└── README.md
```

Docker 部署先确认 data 目录的宿主机映射路径：

```bash
docker inspect astrbot --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\n"}}{{end}}'
```

拷贝完成后重启：

```bash
docker restart astrbot
```

也可以在 WebUI **插件 → 安装** 里直接填 GitHub 仓库地址安装。

## 配置

WebUI → **插件** → 「关键词回复」→ 齿轮图标。

| 配置项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| 启用关键词回复 | bool | 开 | 总开关 |
| 回复规则 | list | 示例三条 | 每条格式 `触发词=>回复内容` |
| 匹配方式 | select | 完全一致 | 完全一致 / 开头匹配 / 包含即可 / 正则 |
| 忽略英文大小写 | bool | 开 | — |
| 回复方式 | select | 普通回复 | 普通 / 引用 / @对方 |
| 同一用户冷却时间 | int | 0 | 秒，0 表示不限 |
| 命中后不再交给 AI | bool | 开 | 开启后省 token |
| 输出调试日志 | bool | 关 | 排查问题时打开 |

规则示例：

```
/1=>你好，我是洛天依
/2=>今天也要开开心心的！
/菜单=>可用指令：\n/1 打招呼\n/2 鼓励
```

- 回复内容里的 `\n` 表示换行（配置框里直接敲回车会断成两条规则）
- 以 `#` 开头的行视为注释

## 工作原理

1. 监听所有消息（`EventMessageType.ALL`）
2. 取 `event.message_str` 并去除首尾空白
3. 按配置的匹配方式依次比对规则表；同时兼容「带唤醒前缀」与「不带前缀」两种写法
4. 命中后调用 `event.stop_event()` 截断后续处理，再发出预设回复

## 常见问题

**发了没反应？**

打开「输出调试日志」，看日志里有没有 `[关键词回复] 收到：...`：

- 没有 → 消息没到插件，检查唤醒前缀和机器人在线状态
- 有但没回复 → 检查规则格式（缺少分隔符会被跳过，日志里有 warning）

**规则写 `/1` 还是 `1`？**

取决于 AstrBot 的唤醒前缀设置。插件两种形式都会尝试，规则里写哪个都能命中，只要和实际发送内容对得上。

**改规则要重启吗？**

不用，保存并关闭即生效。插件每次收到消息都会重新读取配置。

## 目录结构

```
astrbot_plugin_keyword_reply/
├── main.py             # 插件主逻辑
├── _conf_schema.json   # WebUI 配置表单定义
├── metadata.yaml       # 插件元数据
├── logo.png            # 插件图标（256x256）
├── LICENSE
└── README.md
```

## License

[MIT](LICENSE)
