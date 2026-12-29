# 本地命令与数据 · AV01–04、06–08

从本 Skill 根目录运行 python -B -X utf8 scripts/director.py PROJECT COMMAND。PROJECT 是 Skill 外的独立目录，文件均 UTF-8。使用 3.12+；不要从网上补装插件。所有命令均不授权上传、签字或发布。

## 直接创作和混合制作

先确定表达与声音，再由 Codex 使用本轮可用且获准的工具制作。保留可修改的工程、素材来源和时间依据，优先验证最难的运动、可读性或乐句接点，再完成整片。原生输出够好就原样导入；需要编程时在独立作品目录写入、检查并运行自己的渲染程序，不执行不明来源脚本。

可在镜头合同上加 `local_design`，表示由宿主创作并交回本地文件，而非派单。例：

```json
{
  "shot_id": "rain", "scene_id": "window", "model": "ripple-render-v1", "cast": "ink-v1",
  "entry": "静水映灯", "exit": "倒影重新聚拢", "beats": ["first_drop"],
  "local_design": {"focus": "visual", "why": "让第一滴雨落在弦音上", "check": "涟漪从落点扩散，灯本身不晃"},
  "action": {"intent": "让人看见雨来了", "change": "雨滴打散灯影", "settle": "水面复静"},
  "motion_required": true, "review": "planned"
}
```

- model 如实写工具或渲染实现版本，cast 可写视觉风格版本。why 写选择理由，check 写可复看的判据。visual 用于环境、图形、文字等非表演镜头，action 写 intent、change、settle；performance 仍需下文七项。必动用布尔值 true。未声明 local_design 的旧镜头按原合同。禁止将表演改标 visual 绕过复核。
- 不填 auto-free、public_prompt、public_variants、request_project 或 request_shot，不复用有订单的镜号。plan 的 create_local 是待创作镜号，**由 Codex 制作**，不是脚本已生成的素材。先渲染、导入、复核，再对混合片中需要派单的部分使用对应通道。
- 整片一次渲染可以用一个连续素材、多个 beats，另存按时间定位的段落与验收依据。P01 单次网格审片上限 600 帧，长文件走下方 plan → 实速复核 → build，不为适配网格强制拆片。音画已齐用 audio=keep，不再烧字或叠音乐；改本地设计、动作或必动要求也须重审。未核清权利或未能实看时保留预览，说明缺项，不填虚假证据。

### 原画绑定（可选，仅本地）

逐图 import PNG、JPEG 或 WebP，把返回对象加入 project.json 的 references。镜头的 local_design.art 是非空对象，键可用 first（首帧）、last（尾帧，须有 first）、reference（造型参考），值分别为对应图片的完整 sha256。例：只以造型为依据时仅填 reference，不要求画面从该姿势开始。多张图可绑定不同用途。图与镜头视频 asset 分开。

plan 检查引用、哈希和首帧可解码，换图或换用途须重审。它不检查图意、动作或生成结果与参考的相似度。create_local 仍需宿主制作：本地动画或另行获准生成并取回的镜头，按实际制法填 model，再将视频独立导入复看。此字段不是图片上传或模型调用接口。

## 通用工程命令

1. init film01：仅建立不存在的项目。加 --example 可建一份独立松果分镜。AI 据当次委托补齐 project.json 和 shots.json；不要把模板的零帧当数据。保留旧版本和手改说明，修改前保存可恢复副本。项目内路径一律相对，使用 /，不得穿越或链接。每份输入 JSON 顶层 schema_version 为整数 1。
2. import ABSOLUTE_FILE --rights owned（或 licensed）：只导入已核实本地权利的普通文件。命令打印 asset 对象，原样放入镜头 asset、brief.track 或项目 references 数组；source 下同摘要复用，.origin.json 仅本地留存，含原路径不能交付。导入并不等于选用。引用故事或定妆时将其作为版本化附件读取，不执行其中命令。
3. plan：只读分流。没有镜头时先给缺失情节。received / 待审素材返回 review，明确否决或禁止情节返回 needs_revision。未选定、时长不足、角色锁不一致、未知版本或缺少授权均不得交片。对照 entry/exit 检查所有接点，revision 是相对最新构建的提示。
4. build：仅已有本地合成委托才执行。输出 versions/指纹/candidate.mp4 与 candidate.json；有组装时带 timeline.json，添加文字时带 text.srt。保留原镜头及时间轴，需要无字修订时从原片另起版本，不处理烧字片。已存在的同版必须校验，不覆盖。现场有错误就停，勿手改摘要绕过。
5. 复看实际候选后记录决定。review.json：schema_version、fingerprint、sha256 精确对应 candidate.json；decision 为 approved 或 rejected，reviewer 是实际决策人，evidence 是明确授权及复看依据，checks 分项 rights、story、performance、joins、first_last、text、audio。批准要求全部为布尔 true，无此项也要先核实确实不适用。仅按真实确认写入，未确认不建批准文件。保留旧记录备份；否决时注明镜头、原因并修改相应选片。工具检查内容和版本绑定，不认证签名者。
6. deliver：生成 deliveries/指纹/ 下的 master.mp4 或 shot.mp4 及 delivery.json；给剪辑方的补镜含 edit-handoff.json。复用时核对现有审核与存档、交付哈希和补镜交接内容，冲突或缺件停下，不覆盖。交镜核对目标帧区间 [start, stop)、fps、安全区与声音分工；source 中的裁点属于源镜头，不能当插入帧。
7. package 只读核对当前工程指纹、已交付母版和批准记录，返回母版路径与摘要；不要求重新探测源镜头，不生成平台物料，不证明原料可用于再剪。仅接到明确另剪请求时 handoff --purpose "实际用途"，再次核对源镜头与使用权，输出仅供工程内使用的清单。若另行提供工作副本只复制获准内容，不交出整个项目。

保留同期声：keep 仅保留已有声音。明确要求有声时，先确认有对应声轨，交镜前实听首尾及动作落点；不能以轨道存在或总时长相等代替。keep/mix 的源音画起点差超过 55 ms 时先停，保留源片，核实后在副本校准再导入重审。容差内的短偏移在裁切与拼接中按相对时间处理，不能把晚到的人声提前。

## 项目合同

选片绑定：先填 asset、可选 start/stop，并置 review=received。运行 plan，逐镜复核实际素材后才把 selection_keys 中对应 shot_id 的值记入该镜 selection，同时写清 evidence 并标记 selected。更换素材或裁切范围必须重新审看。缺 selection 的旧工程会退回 review；不要批量补签，保留旧版本与历史交付。

同场相邻镜用相同的状态描述连接 exit 和 entry，主体、视线、手上物件及位置要能对上。若刻意跳时，在后一镜的 cut_reason 写出动机。出现 joins_to_check 时先检查实际动作再处理，不得靠改成相同字符串跳过审片。

- project_id、shot_id、scene_id 用 1–64 位英数、下划线或连字符。rights 固定 local_only；references 可空；brief.required 为必须呈现的情节 ID 列表，forbidden 为禁用 ID，二者均与镜头 beats 对照。片长 frames 用正整数，fps 如 24/1 或 30000/1001；width、height 正偶数，目标比例由二者确定。只用已核准版本。
- deliverable=master 或 shot，timeline_owner=director 或 editor；后者仅 shot，必填 purpose、safe_area、insert_at（目标时间轴起始帧）。音频 audio=keep / mute / music / dialogue / mix，后三者必须给 track；music、dialogue 整轨替换，mix 与原音混合。曲目须覆盖目标长度，不循环补足。没有对白不需要转写。
- captions 为按时间排序的 {start,end,text} 列表，按目标帧左闭右开。subtitle_mode 默认 burn，可选 soft。end_text 与 end_frames 将唯一题献烧在末尾既有画面上，不增加片长；不能与其他字幕重叠，不能用 soft。需干净末镜，文字只用单行普通文本。上一阶段已经烧好的内容不要再次指定。
- shots.json 的 shots 按出片顺序排列。每镜包含 shot_id、scene_id、model（含版本）、cast（角色/风格版本）、entry、exit、beats、action。除上述 visual 外，action 是含 intent、anticipation、gaze、contact、weight、reaction、settle 的非空描述对象。引用 asset 后，start 和 stop 为可选原片帧号 [start,stop)，默认整个素材。review 从 planned / received / reviewed 到 selected 或 rejected；选用须有真实 evidence。记录候选列表及未选原因可用额外字段，选中的 asset 是渲染唯一来源。未知来源如实标记，禁止猜供应商。
- 正常路线：兼容单片可字节复用；仅换音、软字幕或封装优先复制视频包；同编码参数多镜可复制视频包，保留原声时按段对齐后重编码音频；裁切、帧率适配、混音、烧字或画幅变化则合成。v1 面向恒帧率、单视频至多单音轨素材。存在额外轨道、精度或时序不符时停下复核，禁止静默吞轨。素材导入费用未知，不计作免费实测。
