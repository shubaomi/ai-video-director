# AI Video Director

一个给 Codex 使用的视频导演 Skill。说出想拍什么，由 Codex 先构思作品，再决定直接创作、设计动效、生成角色表演或混合制作。自带 Python 命令行工具，默认离线，不依赖其他 Skill。

例如「做一条关于晚风的视频」。观众可以从窗帘鼓起、纸页翻动和风声渐近感受到风，不一定要调用视频服务。如果要拍两个人在风里合力收帆，就需要看清动作怎样配合。**按表达需要选技术，而不是套用上次的模板。** 模型和工具更新后可直接尝试新方法，先验证最难的部分，再决定是否用在整片。

> 例：一颗松果从木凳上滚下来。怎么让人看出下面的苔藓很软？镜头要拍到它落下、苔藓压低、松果轻轻弹起并停住。只把静态图往前推，不能算完成了这个动作。

## 能做什么

| 你的任务 | 导演的处理 |
| --- | --- |
| 只有故事或脚本 | 拆解镜头、表演、道具归属和前后状态，列出还缺什么 |
| 写实短片或实拍感宣传片 | [关键运动默认用视频模型](references/direction.md#写实镜头试拍与验收)，先试最难的镜头；已有定稿图优先图生视频。需实际可用且获准的模型，内置文字队列不传图 |
| 本地程序动画、图解与风格化宣传 | 按[动作和风格](references/program-animation.md)定制画面与声音，可把程序逐帧输出交给本地编码器。不需要视频服务或指定绘图库 |
| 用原作做电影概念预告 | [选择叙事与动画方式](references/story-trailer.md)，在[本地工程](references/local.md)绑定首尾帧和造型参考。可验证 WebP、PNG 和 JPEG 输入；不自动传图或调用图生视频模型 |
| 一句话创作新片 | [直接创作](references/local.md)：让宿主模型实际制作画面、动画与声音，不必先派单。已有合格整片可以不拆镜、不转码 |
| 自动审片、混合制作 | [自动导演](references/studio.md)：Codex 看实际画面并决定选用或返工；本地创作镜头不进入供应商队列 |
| 需要外部虚构镜头 | 可在匿名 Wan 与智谱 CogVideoX-Flash 之间筛选免费候选，逐镜授权后才提交 |
| 需要多镜派单或继续免费续拍 | [有限重试与跨平台调度](references/queue.md)：免费额度不足时顺延到允许的渠道，保护原单与已锁场景 |
| 已经有生成视频 | 校验原片、时长、权利与选片状态。完整合格的单片优先原样复制 |
| 新配乐、环境声与动作音效 | 由宿主 [Sound 插件分轨生成](references/direction.md#配乐与音效如何配合)，按实际起音和画面剪混、回听。需可用插件，离线 CLI 不生成声音 |
| 需要换轨、字幕或多镜连接 | 优先保留视频流；烧字、裁剪等需要时再渲染，保留时间轴和文字旁车 |
| 给实录项目补镜 | 只交约定镜头和交接清单，不接管实录时间轴 |
| 只改封面或发布文案 | 引用已交付母版，不重新渲染或上传 |

这不是本地视频模型，也不会自动购买算力。**收到视频 ≠ 表演通过 ≠ 已批准交付。** 真实模型可能改变服饰、视线或人物外形。程序能核对时间戳和文件摘要，不能代替人看完整动作或判断相似度。

## 安装和使用

准备 Python 3.12+ 和可从 PATH 调用的 FFmpeg、ffprobe（需 libx264、libass；烧录中文需本机有可用中文字形）。离线操作只需 Python 标准库。可选的 HF 个人免费联网模式另需同一 Python 环境里的 huggingface_hub、httpx 和已有的本机个人登录。

安装到个人 Codex 技能目录时，选择一个尚不存在的目标。以下以 PowerShell 为例：

```powershell
$homeDir = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME ".codex" }
$skill = Join-Path $homeDir "skills/ai-video-director"
git clone https://github.com/shubaomi/ai-video-director.git $skill
Set-Location $skill
```

只想用命令行也可直接克隆到普通开发目录。重新打开 Codex 会话后，可尝试：

> $ai-video-director 帮我设计一个无对白的奇幻短片。先列镜头、动作和相邻接点，不要联网。

> $ai-video-director 从指定的本地童话读本和入选画稿做一条整部作品预告，给第一次接触它的人看，先别揭晓结局。

参见[原作与预告](references/story-trailer.md)。由宿主读取获准的作品库、核对原文及画面并创作，不需要预设目录格式或另装漫画工具。
>
> $ai-video-director 把我这部短片自动做到本地审看版。允许内部审片和有限返工，只用已经授权的免费通道。不自动发布。
>
> $ai-video-director 我已有三条生成片。先核对每镜素材、动作和缺失情节，给我一份能否组装的判断。

全自动模式由 **Codex 与本地脚本共同执行**。脚本单独运行会在需要视觉判断时返回 `screen`；不调用其他付费视觉模型。可选跨日恢复依赖宿主定时能力、对应工程的明确授权与有效登录。没有可用宿主不会自行唤醒。联调采用模拟云端和真实本地编解码，不承诺远端成功或所有镜头一次通过。

直接制作由宿主执行，能否生成特定画面、视频或音乐取决于当前可用工具与授权。CLI 不会凭题目渲染作品；`plan` 的 `create_local` 列出需宿主创作的本地镜头。旧工程不用改字段；升级后未完成的自动任务先按 [P01](references/studio.md) 核对实现指纹和原单，不强行恢复。

### 两分钟离线体验（仅演示外部镜头预览）

在仓库根目录运行，示例工程建在仓库**外**。若同名工程已存在，换一个新路径，不要删除旧工程。

```sh
python -B -X utf8 scripts/director.py ../pine-demo init pine --example
python -B -X utf8 scripts/director.py ../pine-demo plan
python -B -X utf8 scripts/shot.py ../pine-demo S01
```

第二步返回 `review` 和待补镜头 `S01`；第三步返回 `dry_run`、公开提示、接收方、参数与请求摘要。**这三步不会发单，也不会生成 MP4。** 正式项目省略 `--example`，由 Skill 根据委托填写分镜，不把示例当成成片。

### 从素材到交付

1. **导入**：`python -B -X utf8 scripts/director.py PROJECT import FILE --rights licensed`。按实际权利选 licensed 或 owned。项目保存哈希校验副本，原文件不改动。
2. **审片**：把返回的资产写入对应分镜，先记 received。实速看完整动作，慢看手、眼神和接点。确认后才把 `plan` 返回的对应 `selection_keys` 值填入该镜 `selection`，记录依据并标记 selected；更换素材或裁切范围须重审。
3. **制作**：对同一工程运行 `plan`，确认齐备后运行 `build`。候选位于 `versions/<指纹>/`，修改后不覆盖旧片。
4. **交付**：作者明确批准具体版本后，按[项目与验收合同](references/local.md)记录复核结论，运行 `deliver`。交付位于 `deliveries/<指纹>/`。批准记录不是数字签名，务必核对实际授权。

## 联网与隐私

在 Skill 根目录运行 `python -I -B -X utf8 scripts/daily/channels.py PROJECT` 查看本地候选，加 `--check` 只读联查 HF 与 Kaggle。既有本机登录有效时不必再打开浏览器。新场可比较渠道，旧场不因额度用尽换模型。

Kaggle 需另有已登录的官方 CLI，GPU 配额按小时，非每日视频次数。已做过本地请求构造与模拟回收，未验证云端模型运行。Flow 使用官方网页生成，脚本只登记和回收，不读取 Cookie，不将网页点数当 API 余额。见[命令和边界](references/channels.md)。

- [手动续拍](references/daily.md)：`python -I -B -X utf8 scripts/daily/wan.py PROJECT` 仅在本地列出候选、被挡原因和未导入的待审文件。明确启动后才联网，单次串行，余量不足即停。无定时器，不轮换账号或切换付费模型。
- [免费路由](references/free-routing.md)：`python -B -X utf8 scripts/shot.py PROJECT S01 --route-free` 仅离线推荐；`--check-free` 另查公开部署或官方价格，不带密钥或提示词。新场可用 `auto-free` 询价；确定具体型号后才可按摘要发单。结果未知先查原单，不跨平台重试。[模拟路由](references/simulation.md)另用于本地测试。
- 可选智谱通道固定 [CogVideoX-Flash 免费型号](https://docs.bigmodel.cn/cn/guide/start/pricing.md)，需本机已有的 `ZHIPUAI_API_KEY`、独立核实的账户零支出保护和逐镜授权。已验证公开价格读取并模拟异步闭环，未经真实账号出片验证。不同型号、水印和时长不视为等价。仅做内部测试。
- [匿名 Wan](references/zerogpu.md) 依赖第三方社区 Space，可能限流、变更或停机。先核对 [ZeroGPU 当前政策](https://huggingface.co/docs/hub/spaces-zerogpu)、部署、授权与服务端免费限制。估算耗时不是可用余额。没有付费后备路径。
- 不要发送未公开故事、人物身份、文件路径、密钥或他人的私有内容。项目、媒体、生成账本和审片记录放在仓库外。不要分享整个工程目录。
- 商用或公开作品前，自行确认素材、音乐、字体、服务及模型许可。工具不会代为发布。

## 验证与维护

```sh
python -B -X utf8 -m unittest discover -s tests -v
```

测试使用临时合成媒体和模拟网络响应，无须登录，也不会消耗在线额度。通过测试不代表远端当前可用或生成效果已获认可。

入口：[SKILL.md](SKILL.md) · [表演与连续性](references/direction.md) · [工程格式](references/local.md) · [真实接口](references/zerogpu.md) · [离线路由](references/simulation.md)

仓库使用文件白名单。新增源码时同步检查 `.gitignore`，不要强制添加项目文件、请求回执或真实媒体。
