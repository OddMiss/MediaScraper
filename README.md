# Telegram 媒体下载机器人

一个运行在 Windows 本机的 Telegram 群聊机器人。它会自动识别普通群消息中的链接，将支持的链接按出现顺序串行下载到本地。

> 注意：请只保存你拥有权利下载的公开内容，并遵守各平台规则与适用法律。

当前已接入：

- 小红书视频：`xiaohongshu.com`、`xhslink.com`、`xhslink.cn`
- 抖音视频：`douyin.com`、`v.douyin.com`、`iesdouyin.com`
- 抖音用户主页作品批量下载：`www.douyin.com/user/...`（需要本机一次性登录）
- 皮皮虾视频：`pipix.com`、`h5.pipix.com`、`pipixia.com`
- TikTok 视频：`tiktok.com`、`vm.tiktok.com`、`vt.tiktok.com`、`tiktokv.com`
- X（Twitter）视频：`x.com`、`twitter.com`（含其子域名）
- 网易云音乐单曲与公开歌单：`music.163.com`
- IN音乐网单曲：`inmp3.com/song/<歌曲编号>`
- B站视频：`bilibili.com`、`b23.tv`、`bilibili.tv`（支持普通视频页、分享链接和带 BV 号的合集页）

机器人完成消息会标注实际使用的获取源。

项目采用来源插件架构，后续可扩展图文、视频、音频或文字内容，不需要改动 Telegram 消息处理与下载队列。

## 工作方式

```text
Telegram 群消息
  → 提取全部 HTTP(S) 链接
  → 找到支持该域名的来源插件
  → 进入全局串行队列
  → 解析媒体并下载到 ./downloads
  → 在群内汇报每个文件的结果
```

同一条消息中的多个链接、不同用户发送的链接，都会按队列顺序依次处理，避免同时下载导致网络、平台或磁盘压力过大。

每个成功下载的原始链接会写入 `downloads/index.json`，其中包含平台名称、下载时间和生成的文件相对路径。同一链接再次出现时，机器人会跳过下载并在结果中提示，避免重复保存；仅在文件完整保存成功后才会写入索引。

每个**新增下载的视频**还会获得一个独有的 `V-XXXXXXXXXX` 视频 ID，并记录在 `downloads/video_index.json`。已有下载不会被补录 ID；原本就是 MP3 或其他音频格式的下载也不会生成 ID。

## 安装与启动

要求：Windows、Python 3.11 或更新版本。FFmpeg 仅为可选的 `/mp3` 辅助功能提供转换能力；没有 FFmpeg 时，所有正常下载功能照常运行。

1. 获取项目并进入目录：

   ```powershell
   git clone https://github.com/<你的用户名>/VideoScraper.git
   cd VideoScraper
   ```

2. 安装依赖：

   ```powershell
   python -m pip install -r requirements.txt
   ```

3. 将 `.env.example` 复制为 `.env`，填入 Telegram BotFather 提供的 token：

   ```env
   TELEGRAM_BOT_TOKEN=替换为你的机器人Token
   ```

   可选：仅允许指定用户使用机器人。

   ```env
   ALLOWED_USER_IDS=123456789,987654321
   ```

   留空或不设置 `ALLOWED_USER_IDS` 即不限制用户。

   如需启用 B站的 TapSave 第三备用源，可额外设置自己的 TapSave OpenAPI Key；未配置不影响 B站默认下载与 ParseDock 备用下载：

   ```env
   TAPSAVE_API_KEY=替换为你的TapSaveAPIKey
   ```

4. 启动：

   ```powershell
   .\videoscraper.bat
   ```

   `videoscraper.bat` 会启动机器人主程序；关闭该窗口即可停止服务。若 Python 因异常退出，启动器会自动重启，并从本地任务队列恢复未完成的普通媒体链接下载。

媒体固定保存到项目目录下的 `downloads` 文件夹，无需配置绝对路径。

## 日志

每次启动会在项目目录的 `logs` 文件夹创建一个新的 UTF-8 日志文件，名称为启动时间戳（例如 `20261007_111639_123456.log`）。日志同时显示在启动窗口中。

Python 业务日志会记录：

- 机器人启动、停止、下载目录、已注册来源及访问控制是否开启；
- 收到消息后的链接总数、白名单命中数、无效链接数及未授权访问；
- 批次进入队列、开始处理、每条链接处理完成或失败；
- URL 被路由到哪个来源插件；
- HelloTik / SaveTik / X-Twitter-Downloader / 网易云音乐解析请求与结果摘要（媒体数量、是否取得标题）；
- 文件下载开始、HTTP 状态、声明大小、实际写入字节数、保存的文件名；
- 解析、网络或本地写入异常的错误信息与 Python 堆栈。

为避免泄露凭据，Telegram Bot API 的 HTTP 请求日志被限制为警告级别；日志不会输出机器人 token。大型媒体下载若遇到临时断线，会保留 `.part` 文件并最多自动断点续传 3 次；CDN 不支持续传时会安全地从头重下。只有重试全部失败后才删除 `.part` 临时文件并尝试备用来源。

如果 VPN 或代理短暂断开，Telegram 轮询会自动重试；包括启动时首次连接 Telegram 失败的情况。此类 `NetworkError` 仅以警告写入日志，不会输出完整异常堆栈。健康检测每 30 秒执行一次，但正常执行不会写入日志；仅异常或自动重建会记录警告。

下载进度和结果消息发送失败时，机器人会短暂重试；即使状态消息仍不可发送，下载任务也会继续执行，网络恢复后会尝试补发最终结果。

若代理异常导致 Telegram 的后台轮询任务卡住或持续连接失败（进程仍在但机器人不响应），健康检测会在两分钟没有成功的轮询请求后自动重建 Telegram 应用与连接。人工关闭启动窗口不会触发自动重启。

## 群内使用

直接在群里发送带链接的普通消息，不需要命令前缀：

```text
这两个都下载：
https://xhslink.cn/o/7S02kFsPuJn
https://xhslink.cn/o/67C7RoWf5fZ
```

也可直接粘贴抖音 App 的整段分享文本，机器人会自动抽取其中的链接：

```text
7.64 复制打开抖音，看看【作者的作品】 https://v.douyin.com/39SY8WZGBH8/ :8pm Z@z.te FhO:/ 04/22
```

### 抖音用户主页批量下载

发送抖音用户主页的完整链接，或抖音 App 复制的用户主页分享短链，即可下载该主页当前全部公开作品；它与单视频下载共用同一串行队列。例如：

```text
https://www.douyin.com/user/MS4wLjABAAAA...
# 或用户主页分享短链：
https://v.douyin.com/xxxxxxxxxxx/
```

首次使用前，在当前项目目录完成一次依赖安装：

```powershell
Set-Location D:\AI_Data\VideoScraper
python -m pip install -r requirements.txt
python -m playwright install chromium
```

首次在 Telegram 群内发送主页链接时，如果这台运行机器尚未登录，机器人会提供“手动登录”和“自动打开扫码窗口”两个选项。选择后者会在运行机器打开浏览器，由你自行扫码；登录助手会自动识别成功状态并保存 Cookie，不需要回到终端确认。Cookie 仅保存于本项目已忽略的 `runtime` 目录，不会进入 Git。

也可在本机手动执行以下命令：

```powershell
Set-Location D:\AI_Data\VideoScraper
python douyin_profile_login.py
```

批量任务会将视频保存到 `downloads\douyin_profiles`，使用独立 SQLite 历史记录实现增量下载：以后再次发送同一主页，只会下载新作品。昵称或 `@数字账号` 不能稳定替代主页链接；可改为复制用户主页的完整链接或主页分享短链。任务默认包括置顶作品，不会下载点赞、收藏或付费/受限内容。若 Telegram 显示登录状态失效，重新发送主页链接后按提示重新登录即可。

X（Twitter）帖文链接也可以直接发送，例如：

```text
https://x.com/xixikawaii/status/2109512571388858616?s=20
```

网易云音乐支持单曲和公开歌单链接，例如：

```text
https://music.163.com/song?id=28708061
https://music.163.com/playlist?id=17974257275
```

IN音乐网单曲页也可以直接发送，例如：

```text
https://inmp3.com/song/7964301
```

B站可直接发送分享链接或网页地址，例如：

```text
https://www.bilibili.com/video/BV1kF411f7xK/?share_source=copy_web
https://www.bilibili.com/list/ml51456881?oid=274374791&bvid=BV1kF411f7xK
```

默认使用 B站公开播放接口取得含音频的渐进式 MP4；不可用时自动尝试 ParseDock，再尝试已配置 API Key 的 TapSave OpenAPI。完成消息会显示本次实际获取源；若使用备用源，也会附带切换提示。B站多分 P 链接可保留 `?p=2` 等页码参数。需要登录、高画质 DASH 轨道或源站只返回分段媒体的内容可能无法直接保存为单个 MP4。

大体积 B站视频的 CDN 连接可能中途断开。机器人会保留 `.part` 断点文件，在同一下载子进程内重试；多次仍失败时会重新启动该子进程并继续同一官方 CDN，不会因临时断流删除已经下载的数据或立即依赖 ParseDock。只有连接持续无法恢复时，才向群聊报告失败。

新下载的视频完成后，会显示可点击复制的视频 ID，例如：

```text
✓ 示例视频.mp4
  视频 ID：`V-A1B2C3D4E5`
```

在同一个群聊中发送以下命令即可提取 MP3：

```text
/mp3 V-A1B2C3D4E5
```

MP3 会保存到视频同一目录，并使用相同文件名（例如 `示例视频.mp4` → `示例视频.mp3`）。成功转换后会写入 `downloads/mp3_convert_index.json`；重复请求同一 ID 时会直接跳过并返回已有文件。仅带 ID 的新增视频可转换，旧下载和原生音频均不在此功能范围内。若同目录中已有同名 MP3，机器人不会覆盖它。

若电脑缺少 FFmpeg，`/mp3` 只会提示安装选项，不会自动下载、安装或阻塞普通下载：

```text
/ffmpeg self   # 返回官方安装链接与检查方式
/ffmpeg auto   # 仅在你明确发送后，通过 Windows winget 安装 FFmpeg
```

自动安装完成后需重启 `videoscraper.bat`，让新进程读取更新后的系统路径。MP3 转换与 FFmpeg 安装使用独立辅助队列，不会等待或占用视频下载队列。

只有音乐使用 `歌手 - 歌曲名` 作为文件名，视频及其他媒体继续使用各平台原有的作品标题或后备命名规则。歌单以歌单名称创建子文件夹，例如 `downloads/流言侦探/恩雅NYA - 仪式.mp3`。实际扩展名按音频格式确定。网易云只提供试听时，会以歌手和歌名搜索 [IN音乐网](https://inmp3.com/)；仅在歌名、歌手均精确一致、详情页也核对一致时才下载 MP3。同名合唱、翻唱、现场等版本不作为匹配；若有多个合格结果，只选搜索排序最靠前的一条。未找到精确匹配时仍跳过，并在回复中说明；歌单会汇报跳过数量。IN音乐网的公开单曲页也可直接下载。歌单若因网络等错误中断，重新发送链接会继续处理，已保存的同名曲目不会重复下载。

机器人会回复处理进度与下载结果。为使机器人能收到普通群消息，请将其设为群管理员；否则 Telegram 的群隐私模式可能只转发命令消息。

链接采用白名单机制。当前仅允许上述已接入平台的域名；不在白名单内的链接会被提示为无效。白名单会随已注册的平台插件自动更新。

若平台没有返回作品标题，机器人会尝试使用同一行分享文本中、链接前最后一个 `【…】` 的内容作为文件名。例如抖音分享文本中的 `【青岛大军车行～军哥的作品】` 会保存为 `青岛大军车行～军哥的作品.mp4`；没有此类提示时才使用北京时间戳。

## 项目结构

```text
bot.py                 Telegram 消息入口、权限校验、全局串行队列
url_tools.py           从普通文本提取并去重 HTTP(S) 链接
source_registry.py     按 URL 选择已注册的平台插件
source_catalog.py      单链接来源插件的统一注册表
media_types.py         插件通用接口与视频/音频/图片/文字结果类型
media_worker.py        独立子进程：实际解析并下载一个普通媒体链接
media_worker_client.py 主机器人调用子进程、自动重试并保留诊断记录
storage.py             安全命名、同名避让、通用流式保存
download_index.py      已成功下载链接的持久化去重索引
video_index.py         新下载视频的短 ID 与文件映射
mp3_converter.py       通过本机 FFmpeg 提取 MP3 音频
mp3_convert_index.py   视频到 MP3 的成功转换去重索引
ffmpeg_installer.py    用户明确请求后通过 winget 安装 FFmpeg
downloader.py          旧版单一小红书调用接口的兼容入口
xiaohongshu_source.py  小红书来源插件
douyin_source.py        抖音来源插件
pipixia_source.py       皮皮虾来源插件
tiktok_source.py        TikTok 来源插件
x_twitter_source.py     X（Twitter）来源插件
x_twitter_client.py     X-Twitter-Downloader 网页解析客户端
netease_music_source.py 网易云音乐来源插件
netease_client.py       网易云音乐网页解析客户端
inmp3_client.py         试听歌曲的精确匹配与 MP3 播放地址解析客户端
inmp3_source.py         IN音乐网单曲来源插件
bilibili_client.py      B站公开播放接口、ParseDock 与 TapSave 备用解析客户端
bilibili_source.py      B站来源插件
savetik_client.py       SaveTik 网页解析客户端
hellotik_client.py     HelloTik 多平台解析协议客户端
videoscraper.bat       Windows 启动入口
.env.example           可公开提交的配置模板
requirements.txt       运行依赖
requirements-dev.txt   开发与测试依赖
tests/                 无需网络与真实 Token 的单元测试
downloads/             本地下载结果（运行时自动创建）
downloads/index.json   已成功下载的链接、平台、时间及文件名索引
logs/                  每次启动生成一个时间戳日志文件
runtime/media_workers/ 每个下载子进程的请求、结果和诊断日志（本地运行数据）
```

## 开发与提交

开发环境可安装测试依赖并执行本地校验：

```powershell
python -m pip install -r requirements-dev.txt
python -m compileall -q .
python -m pytest
```

新增平台的接入约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 新增平台接入

每个平台实现一个来源插件，并在 `bot.py` 的 `SOURCES` 中注册。插件必须满足两个方法：

- `matches(url) -> bool`：判断该插件是否支持此链接。
- `download(url, destination, title_hint=None) -> list[DownloadedMedia]`：下载一个或多个产物，返回统一的结果列表。`title_hint` 是消息中链接前的 `【…】` 文本，可在平台没有标题时作为文件名后备。

### 最小视频插件示例

新建 `example_source.py`：

```python
from pathlib import Path
from urllib.parse import urlparse

from media_types import DownloadedMedia, MediaKind
from storage import available_path, stream_to_file


class ExampleSource:
    name = "example"

    def matches(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == "example.com" or host.endswith(".example.com")

    def download(
        self, url: str, destination: Path, title_hint: str | None = None
    ) -> list[DownloadedMedia]:
        # 在此调用目标平台允许的解析方式，取得标题与媒体 URL。
        title = "示例视频"
        media_url = "https://cdn.example.com/video.mp4"
        target = available_path(destination, title, ".mp4")
        stream_to_file(media_url, target)
        return [DownloadedMedia(MediaKind.VIDEO, target, title, url)]
```

然后在 `bot.py` 注册：

```python
from example_source import ExampleSource

SOURCES = SourceRegistry([
    XiaohongshuSource(),
    ExampleSource(),
])
```

机器人会自动识别 `example.com` 链接并进入现有串行队列。

### 图文与文字内容

一个插件可以返回多个结果，所以图文笔记可依次返回多张图片与视频，歌单可返回多首 `MediaKind.AUDIO`；纯文字可先将内容写入 `.txt`，再返回 `MediaKind.TEXT`：

```python
return [
    DownloadedMedia(MediaKind.IMAGE, image_path, title, url),
    DownloadedMedia(MediaKind.IMAGE, second_image_path, title, url),
    DownloadedMedia(MediaKind.TEXT, article_path, title, url),
]
```

文件名统一交由 `storage.available_path()` 生成。它会清理 Windows 非法字符、标题为空时使用北京时间戳，并在重名时自动追加序号。

## 当前平台实现

小红书、抖音与皮皮虾来源插件通过 `hellotik_client.py` 解析公开分享链接；TikTok 来源插件通过 `savetik_client.py` 调用 SaveTik 网页的公开解析接口；X（Twitter）来源插件通过 `x_twitter_client.py` 调用 X-Twitter-Downloader 的 `/api/parse-video` 接口。B站插件按 Bili23-Downloader 所使用的公开播放流程获取含音频的 MP4；主流程不可用时使用 ParseDock 网页的公开任务接口，最后才使用需自行配置 Key 的 TapSave OpenAPI。解析后的视频 CDN 地址会保存至本地。TikTok 支持完整作品链接及 `vm.tiktok.com`、`vt.tiktok.com` 等短链。X（Twitter）若返回多档画质，会为每个视频选择最高分辨率的 MP4。

网易云音乐插件将 [netease-cloud-music-dl](https://github.com/codezjx/netease-cloud-music-dl) 的公开网页解析流程改造为独立客户端，沿用其 MIT 许可。它无需登录，优先下载网易云提供的完整音频；试听专用歌曲才尝试 IN音乐网备用来源。IN音乐网也支持直接发送公开单曲页。两种方式都使用网页公开的歌曲元数据和播放地址，不需要单独配置。网页结构、播放地址或音乐版权与可用性变化时，备用下载也可能失效。

HelloTik 网页协议可能更新；若出现“未取得解析票据”或解密错误，需要更新 `hellotik_client.py` 内的当前协议字段。

请只下载你有权保存的内容。已支持平台的链接会被发送给对应的解析服务。


## 常见问题

- **机器人不回应普通链接**：确认机器人是群管理员，并确认本机 `videoscraper.bat` 正在运行。
- **提示已有机器人进程正在运行**：同一 Token 只能有一个轮询实例。关闭旧的命令行窗口或结束对应的 `python.exe` 后，再重新启动一次即可。
- **提示暂不支持该来源**：该域名尚未注册来源插件。
- **下载完成但找不到文件**：在项目根目录的 `downloads` 中查看；机器人最后一条状态消息也会给出保存目录。
- **`/mp3` 提示未找到 ID**：请使用新增视频下载完成消息中的 ID；旧文件和原生音频没有 ID。
- **`/mp3` 提示未找到 FFmpeg**：安装 FFmpeg 并确认在命令行运行 `ffmpeg -version` 有输出，然后重启机器人。
- **是否会自动安装 FFmpeg**：不会。缺少 FFmpeg 时可以在群中选择 `/ffmpeg self` 获取手动安装说明，或明确发送 `/ffmpeg auto` 后才会调用 Windows winget。
