# 点歌唱歌（astrbot_plugin_sing）

直接说「唱一首晴天」，机器人就会去网上找这首歌，截一段，用 RVC 换成自己的音色，跟伴奏混回去，然后把 mp3 发到聊天里。

搜索、下载、人声分离、换声、混音都由配套的 **sing-service** 完成，它跑在有显卡的机器上；插件这边只负责收命令、催进度、把结果发回聊天。

## 它跟语音插件的关系

- **TTS-RVC 语音回复插件**：把文字回复读出来，是"说话"。
- **语音发送（voice_sender）**：负责自动把回复转成语音、管语音/文字开关。
- **点歌唱歌（本插件）**：负责"唱"，产出的是带伴奏的歌曲片段。

三个可以一起装：日常聊天发语音，想听歌就 `/点歌`。音色默认从 TTS-RVC 插件里读，两个插件配一次就够。

## 安装

### 1. 先跑起唱歌服务（有显卡的那台机器）

服务在 [sing-service](https://github.com/2121687933/sing-service) 里，需要：

- Python + `fastapi`、`uvicorn`（TTS-RVC 那套 venv 里就有）
- `rvc-next`（RVC 音色转换，要下好 `hubert`、`rmvpe`、`separation-vocals` 三份模型）
- `ffmpeg` 在 PATH 里

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 9881
```

起来后 `curl http://127.0.0.1:9881/health` 应该返回 `{"ok":true,...}`。

### 2. 让 AstrBot 能访问到它

如果 AstrBot 在别的机器或 Docker 里，用 SSH 反向隧道把 9881 送到 AstrBot 那边的 docker0 网关：

```bash
ssh -N -R 172.17.0.1:9881:127.0.0.1:9881 root@你的服务器
```

（这台机器上已经有同样的隧道脚本在跑，9880 给 TTS-RVC，9881 给唱歌。）

### 3. 装插件

把整个目录放进 `data/plugins/astrbot_plugin_sing/`，重启 AstrBot，在面板里确认插件是启用状态。

配置里 `service_url` 留空就用默认的 `http://172.17.0.1:9881`；如果服务和 AstrBot 在同一台机器，填 `http://127.0.0.1:9881`。

## 命令

| 指令 | 说明 |
| --- | --- |
| `唱一首<歌名>` | 点一首歌，唱好了发语音过来（不用斜杠，歌名前加不加空格都行） |
| `点歌<歌名>` | 旧写法，同样能用 |
| `点歌列表` | 最近唱过的歌 |
| `唱歌配置` | 服务地址、音色、时长、服务状态 |
| `唱歌帮助` | 帮助 |

直接说「唱一首晴天」就行；带上歌手名更容易搜到对的版本，比如「唱一首 周杰伦 晴天」。

### 指定唱哪一段

把时间写在歌名后面：

- `唱一首 晴天 0:30-1:10` —— 从 30 秒唱到 1 分 10 秒
- `唱一首 晴天 1:20` —— 从 1 分 20 秒开始唱一段
- `唱一首 晴天 45秒` —— 只唱 45 秒（从默认位置起）
- `唱一首 晴天 开头` / `副歌` / `结尾` —— 从对应位置开始

不写就按配置里的 `clip_seconds` 和 `clip_ratio` 来（默认副歌位置、40 秒）。

### 音乐平台

服务端会把网易云、JOOX、酷我、酷狗、汽水音乐五个平台一起搜，结果轮流展示，挑最像的那首；某个平台拿不到播放地址会自动换下一首候选。汽水音乐搜的是公开目录，内容以翻唱、纯音等 UGC 为主，不一定有原唱。

## 配置

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | true | 总开关 |
| `service_url` | `""` | 唱歌服务地址，留空用 `http://172.17.0.1:9881` |
| `voice` | `""` | RVC 音色 id，留空读 TTS-RVC 插件的配置，再不行用 `xilian` |
| `pitch` | 0 | 变调（半音）。原曲男声想用女声唱可以试 `12`，反过来 `-12` |
| `clip_seconds` | 40 | 每首唱多长（秒） |
| `clip_ratio` | 0.3 | 从整首的哪个位置开始，0 是开头，0.3 大概是副歌 |
| `timeout` | 900 | 等服务的秒数 |
| `admin_only` | true | 只让管理员点歌 |
| `allowed_users` | `[]` | 额外放行的用户 |
| `allowed_groups` | `[]` | 额外放行的群 |
| `rate_limit_per_min` | 3 | 每分钟点几首，0 不限 |
| `keep_records` | 100 | 本地留多少首唱过的 |

## 它怎么唱

1. 搜歌：`/search` 从多个平台拿候选，按歌名和歌手打分挑最像的那首
2. 下载：拿播放地址，下载 mp3
3. 截取：`ffmpeg` 从 `clip_ratio` 的位置切 `clip_seconds` 秒
4. 分离：`rvc-next separate` 分出人声和伴奏
5. 换声：`rvc-next convert` 把人声换成 `voice` 指定的音色
6. 混音：人声和伴奏合回一条，转 128k mp3
7. 发送：插件收下 mp3 发到群/私聊

第一首大概一两分钟，服务端会缓存结果，同一首歌第二次点秒回。

## 排错

**「没搜到这首歌」**：换个写法，加歌手名，或者试试别的关键词。一些歌因为版权在某些源里搜不到原唱，会返回翻唱版本。

**「连不上唱歌服务」**：先看那台机器上 `curl http://127.0.0.1:9881/health`，再看隧道 `ss -lntp | grep 9881`，最后在 AstrBot 的容器里 `curl http://172.17.0.1:9881/health`。

**「唱歌失败：RVC 失败…asset_missing」**：唱歌服务缺模型，去 RVC 目录下 `rvc-next assets download hubert rmvpe separation-vocals --source hf-mirror`。

**唱出来音调不对**：调 `pitch`。男声原曲换女声一般要 `+12`，有些歌要 `+7` 或 `+5`，多试几次。

**命令发了没反应**：确认插件在面板里是启用状态，并且不是被别的插件抢了 `/点歌`。

## 目录

```
astrbot_plugin_sing/
├── main.py              # 命令、权限、后台任务、发送
├── singkit/
│   ├── client.py        # 唱歌服务的 HTTP 客户端
│   ├── segment.py       # 「唱一首XXX」和片段参数的解析
│   └── store.py         # 唱过的歌的记录
├── metadata.yaml
├── _conf_schema.json
├── selfcheck.py         # 离线自检（不装 AstrBot 也能跑）
└── smoke_test.py        # 冒烟测试（用假桩跑通命令）
```

## 测试

```bash
py -3 selfcheck.py     # 21 项，离线
py -3 smoke_test.py    # 19 项，带 AstrBot 桩
```

## License

MIT
