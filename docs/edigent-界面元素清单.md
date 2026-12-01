# Edigent 界面元素登记表（从 guide-map.json 导出）

共 218 组 / 872 条。字段：分组 | 名字 | 在哪 | 干什么 | 选择器。


## home
- [data-home]
- ＋（工程列表）
- 顶栏左边，工程标签页最后面的「＋」
- 回到工程列表：导入视频新建工程、打开别的工程、批量包装/导出

## proj_tabs
- #projTabs, .proj-tabs
- 工程标签页
- 顶栏左边
- 同时开着的几个工程，点一下切过去，× 关掉

## project
- #projectName
- 工程名
- 顶栏左边
- 现在这个工程的名字

## undo
- #undoBtn
- ↶ 上一步
- 顶栏右边
- 撤销（Ctrl+Z）

## redo
- #redoBtn
- ↷ 下一步
- 顶栏右边
- 重做（Ctrl+Y）

## history
- #historyBtn
- 历史
- 顶栏右边
- 每一步改动的列表，点哪步回到哪步

## versions
- #verBtn
- 版本
- 顶栏右边，历史右边
- 手动存版本、回到某个版本

## jobs
- #jobsBtn
- 任务
- 顶栏右边
- 后台在跑的 AI 包装、导出、识别台词

## canvas
- #canvasBtn
- 画布比例
- 画面下面那一条的右边
- 横屏/竖屏/方形，留边黑色或模糊、完整放进还是铺满

## quality
- #qualitySel
- 预览清晰度
- 画面下面那一条的右边
- 预览用 480/720/1080，不影响导出

## account
- #accountBtn
- 账号
- 顶栏右边
- 登录、看积分、充值；点开有账号设置（头像、用户名）

## lang
- #langBtn
- 中 / EN
- 顶栏右边
- 切换中英文界面

## settings
- #settingsBtn
- ⚙ 设置
- 顶栏右边，导出左边
- 账号、记忆、快捷键、渲染、通用设置

## export
- #exportBtn
- 导出
- 顶栏最右边的紫色按钮
- 把成片导出成视频文件

## tab_ai
- .stab[data-st="ai"]
- AI 助手
- 左边栏最上面第一个标签
- 跟 AI 聊天

## tab_assets
- .stab[data-st="assets"]
- 素材
- 左边栏最上面第二个标签
- 导入的图片、视频、音频

## tab_refs
- .stab[data-st="refs"]
- 参考
- 左边栏最上面第三个标签
- 美术包装参考（PDF、图片）和 AI 总结的风格

## chat
- #chatInput
- 输入框
- 左边栏最下面
- 打字跟 AI 说；打 @ 出一个紫色空框、鼠标变紫，直接去点素材库、参考、时间线上的片段，或在预览画面上点一下 / 拖框（打标记），点到的东西变成紫色小框跟着这句话发给 AI

## mic
- #micBtn
- 说话
- AI 助手输入框下面，第一个按钮
- 点一下开始说，再点一下结束

## attach
- .attach-btn
- 上传
- AI 助手输入框下面，第二个按钮（说话后面）
- 上传图片、视频、音频给 AI（会放进素材库，同时在输入框光标处变成一个框，跟你的话连在一起）；传一条爆款视频让 AI 照着一比一复刻也行

## point
- #chatInput
- 指给 AI 看（＠ 框）
- AI 助手输入框里
- 想让 AI 看哪个，都变成输入框里的紫色圆角框，跟着这句话发出去：① 时间线 / 画面上选中的东西、框好的入出点，自动出现在最前面；② 打 ＠ 再去点素材库、参考、时间线片段，或在预览画面上点一下 / 拖个框（@标记①、@圈选②）；③ 按「说话」时在画面上点、圈，也会变成框；④ 上传、Ctrl+V 粘贴、拖进来的文件，在光标处变成框。退格或点框上的 × 删掉 = 这次不发给 AI

## send
- #sendBtn
- 发送
- 左边栏最下面右边
- 把输入框里的话发给 AI

## asset_add
- #asAdd
- 导入素材
- 左边栏「素材」页最上面
- 导入图片、视频、音频到素材库

## ref_add
- #rfAdd
- 添加美术包装参考
- 左边栏「参考」页最上面
- 加 PDF/图片做包装参考，AI 会读完总结风格

## ref_video
- #rfVid
- ＋ 视频复刻（导入一段参考视频）
- 左上角「参考」页，「添加美术包装参考」下面
- 导入一段做好的视频当参考：AI 一帧帧看它的花字、贴纸、特效、转场、镜头和音效节奏，整理成「复刻说明」，之后照这个做法给用户的片子做包装（学做法，不照搬文字和画面）

## ref_video_go
- .vref-go
- 一比一复刻
- 「参考」页里参考视频那张卡片下面（AI 整理完复刻说明后出现）
- 照参考视频的逐条清单尽量还原成一样：每个花字、图形、特效出现的时刻（对到说同一句话的时候）、位置、大小、样子都照它；没有素材就把画面整条重做

## ref_video_style
- .vref-go2
- 参考风格做
- 「参考」页里参考视频那张卡片下面，「一比一复刻」旁边
- 只学参考视频的感觉（字体、配色、节奏、动效），内容和位置按用户这条自己的来

## stage
- #stageWrap
- 画面
- 中间
- 预览画面；点画面上的花字/贴纸就选中它

## step_back
- #stepBack
- 上一帧
- 画面下面中间，播放键左边
- 往回一帧

## play
- #playBtn
- ▶ 播放
- 画面下面正中
- 播放/暂停（空格）

## step_fwd
- #stepFwd
- ⏭ 下一帧
- 画面下面
- 往后一帧

## fullscreen
- #fullBtn
- 全屏
- 画面下面那一条的最右边
- 全屏预览（Ctrl+Shift+F）

## timecode
- #tcNow2
- 时间码
- 画面下面那一条的最左边
- 现在在哪 / 一共多长（时:分:秒:帧）

## props
- #props
- 属性栏
- 右边栏
- 选中什么就显示什么的设置

## retranscribe
- #pRetr
- 重新识别台词
- 右边栏（什么都没选中时）
- 重新识别整条的台词

## speed_slider
- #spSlider
- 变速滑块
- 右边栏（选中原片片段）
- 常规变速

## speed_num
- #spNum
- 变速倍数
- 右边栏（选中原片片段）
- 直接输入几倍速

## reverse
- #spRev
- ⏪ 倒放
- 右边栏（选中原片片段）
- 这一段倒着放

## freeze_here
- #spFreeze
- ⏸ 在播放头定格
- 右边栏（选中原片片段）
- 在播放头位置定格

## freeze_dur
- #spFreezeDur
- 定格秒数
- 右边栏（选中原片片段），定格按钮旁边
- 定格多少秒

## pos_reset
- [data-vp="reset"]
- 恢复原位
- 右边栏（选中原片片段）画面位置那一块
- 画面位置大小恢复默认

## voice_vol
- #pVol [data-vv]
- 音量
- 右边栏（选中原片片段）「音频」那一块
- 调播放头这里的原声音量：这段没有关键帧就整段一起变，在关键帧上就改这个点，不在点上就在播放头新加一个点

## level_sounds
- #pLevel
- 统一音效音量
- 右边栏（什么都没选中时的工程信息里，有音效才出现）
- 按人耳听感重算所有音效的音量，不会小到听不见、也不会盖住人声；手动调过的不动，能退回

## seg_voice_mute
- [data-segvol="mute"]
- 这一段原声静音
- 右边栏（选中原片片段），「调原声音量」下面
- 只把选中这段原片的人声静音（旁边「恢复」放回来）

## clip_volume
- [data-cg]
- 素材的声音（音量滑块）
- 右边栏（选中素材库放进来的视频片段，B-roll / 画中画）
- 拖动调这段素材自己的声音大小，拖到最左就是静音

## clip_mute
- [data-mute]
- 这段素材静音
- 右边栏（选中素材片段），音量滑块下面
- 一键把这段素材的声音关掉 / 放出来

## clip_mute_all
- [data-ma="1"]
- 把选中素材都静音
- 右边栏（同时选中好几个片段时）；时间线上右键片段的菜单里也有
- 把选中的几段素材一起静音（旁边按钮一起放出声音）

## lock_layer
- #pLock
- 锁定
- 右边栏最下面（选中图层）
- 锁住这个图层，AI 不会动它（Ctrl+L）

## hide_layer
- #pHide
- 隐藏
- 右边栏最下面（选中图层）
- 先不显示这个图层

## dup_layer
- #pDup
- 复制一个
- 右边栏最下面（选中图层）
- 复制一份（Ctrl+D）

## del_layer
- #pDel
- 删除
- 右边栏最下面（选中图层）
- 删掉这个图层

## ask_draw
- #pAskDraw
- 让 AI 改这个（输入框）
- 右边栏（选中 AI 画的特效）
- 写一句想怎么改

## ask_draw_go
- #pAskDrawGo
- 让 AI 改这个
- 右边栏（选中 AI 画的特效）
- 把上面那句交给 AI 改

## retrack
- #pTrack
- 重新跟踪
- 右边栏（选中贴着人的图层）
- 重新跟踪人物

## untrack
- #pUntrack
- 不跟了
- 右边栏（选中贴着人的图层）
- 不再跟着人走，固定在屏幕上

## fade_in
- #pFadeIn
- ◢ 淡入
- 右边栏（选中音效）
- 开头淡入

## fade_out
- #pFadeOut
- 淡出 ◣
- 右边栏（选中音效）
- 结尾淡出

## fade_sec
- #pFadeSec
- 淡入淡出秒数
- 右边栏（选中音效）
- 淡入淡出多长

## sfx_listen
- #pListen
- ▶ 试听
- 右边栏（选中音效）
- 听一下这个音效

## sfx_swap_desc
- #pSwapDesc
- 想要什么声音（输入框）
- 右边栏（选中音效）
- 写想换成什么声音

## sfx_swap
- #pSwap
- 让 AI 换一个
- 右边栏（选中音效）
- 让 AI 按上面的描述换音效，会给几个候选

## vol_point_add
- #vpKf
- ◆（关键帧）
- 右边栏音量那一行最右边（选中原片片段或音效）
- 在播放头加一个音量关键帧；已经在关键帧上时再点就删掉它

## vol_points_clear
- #vpKfClear
- 去掉这段的关键帧
- 右边栏音量那一块下面
- 去掉这个片段上所有音量关键帧

## timeline
- #timeline
- 时间线
- 最下面
- 所有轨道和片段

## playhead
- #playhead
- 播放头
- 时间线上那条竖线
- 现在播到的位置

## ruler
- #ruler
- 时间刻度
- 时间线最上面一条
- 点哪里播放头跳到哪里

## tool_select
- [data-tool="select"]
- 选择工具
- 时间线工具栏最左边第一个图标
- 选择工具（V）

## razor
- [data-tool="razor"]
- 分割工具（剪刀）
- 时间线工具栏最左边第二个图标
- 分割工具，点片段哪里就从哪里切开（C）

## split
- [data-act="split"]
- ✄ 分割
- 时间线工具栏
- 在播放头处分割（Ctrl+B）

## delete
- [data-act="delete"]
- 🗑 删除
- 时间线工具栏
- 删除选中的片段（Delete）

## tl_undo
- [data-act="undo"]
- ↶ 上一步（时间线）
- 时间线工具栏中间
- 撤销

## tl_redo
- [data-act="redo"]
- ↷ 下一步（时间线）
- 时间线工具栏中间
- 重做

## in
- [data-act="in"]
- [ 入点
- 时间线工具栏
- 在播放头打入点（I）

## out
- [data-act="out"]
- ] 出点
- 时间线工具栏
- 在播放头打出点（O）

## io_clear
- #ioClear
- ✕ 清除入出点
- 时间线工具栏，入点出点后面
- 清掉入点出点（Alt+X）

## marker
- [data-act="marker"]
- ⚑ 标记
- 时间线工具栏
- 在播放头打标记（M）

## snap
- #snapBtn, [data-act="snap"]
- 自动吸附
- 时间线工具栏右边，磁铁图标
- 拖片段时自动贴齐别的片段、播放头、标记点（N）

## subs
- [data-act="subs"]
- 字幕
- 时间线工具栏右边，「字」
- 把识别的台词做成字幕

## keys
- [data-act="keys"]
- 快捷键
- 时间线工具栏右边，键盘图标
- 看所有快捷键

## zoom
- #zoomSlider
- 时间线缩放
- 时间线工具栏最右边的滑块
- 时间线放大缩小

## range_ai
- #rangeAi
- 交给 AI
- 时间线上，打了入点出点那一段上面
- 只让 AI 改这一段

## track_hide
- [data-hide]
- ◉ 显示/隐藏轨道
- 时间线左边每条轨道名字后面
- 隐藏整条轨道

## track_lock
- [data-lock]
- 🔓 锁轨道
- 时间线左边每条轨道名字后面
- 锁住整条轨道，AI 不会动

## modal_close
- #mOk, #mClose
- 关闭
- 弹窗右下角 / 右上角 ✕
- 关掉弹窗

## set_account
- #modal .tab[data-tab="account"]
- 设置·账号
- 设置窗口左边第一个
- 登录、头像和用户名、积分、兑换码、本机 Claude（团队测试者）

## set_abilities
- #modal .tab[data-tab="abilities"]
- 设置·AI 能力
- 设置窗口左边第二个
- 主 agent 能选哪些模型；能力列表：每项能力由谁来做（内置功能、本地模型、主 agent、外部模型）、花钱前要不要先问、给某项能力添加模型

## set_memory
- #modal .tab[data-tab="memory"]
- 设置·记忆
- 设置窗口左边第三个
- AI 记住的偏好，能改能删

## set_keys
- #modal .tab[data-tab="keys"]
- 设置·快捷键
- 设置窗口左边第三个
- 快捷键列表

## set_render
- #modal .tab[data-tab="render"]
- 设置·渲染
- 设置窗口左边第四个
- 导出用哪块显卡

## set_general
- #modal .tab[data-tab="general"]
- 设置·通用
- 设置窗口左边第五个
- 语言、预览清晰度、提示音

## cloud_url
- #acUrl
- 云端地址
- 设置·账号页
- 填云端服务地址

## cloud_connect
- #acConn
- 连接
- 设置·账号页，云端地址后面
- 连上云端

## mem_add
- [data-add="personal"]
- 手动加一条（所有工程）
- 设置·记忆页，上面一组
- 加一条所有工程都照做的偏好

## mem_add_project
- [data-add="project"]
- 手动加一条（这个工程）
- 设置·记忆页，下面一组
- 加一条只对这个工程的偏好

## gen_lang
- #modal [data-k="lang"]
- 语言
- 设置·通用页
- 界面语言

## gen_quality
- #modal [data-k="q"]
- 预览清晰度
- 设置·通用页
- 预览清晰度

## gen_cues
- #modal [data-k="cues"]
- 提示音
- 设置·通用页
- AI 做完时的提示音开关

## exp_name
- #modal [data-k="name"]
- 文件名
- 导出窗口第一行
- 导出的文件叫什么

## exp_pick
- #exPick
- 更改…（保存位置）
- 导出窗口，保存位置后面
- 换保存的文件夹

## exp_open_dir
- #exOpenDir
- 打开（文件夹）
- 导出窗口，保存位置后面
- 打开保存的文件夹

## exp_fmt
- #modal [data-k="fmt"]
- 格式
- 导出窗口
- MP4 / 带透明通道等

## exp_res
- #modal [data-k="res"]
- 分辨率
- 导出窗口
- 720p / 1080p / 4K

## exp_quality
- #modal [data-k="quality"]
- 画质
- 导出窗口
- 高 / 中 / 低

## exp_range
- #modal [data-k="rng"]
- 导出范围
- 导出窗口
- 整条，或者只导入点出点那一段

## exp_speed
- #modal [data-k="speed"]
- 倍速（AI 后台实况）
- 导出窗口下面的「导出 AI 后台实况」那一块
- AI 后台实况快放几倍（默认 4 倍：原片 1 分钟 → 15 秒）

## exp_rp_go
- #exRpGo
- 导出 AI 后台实况
- 导出窗口下面紫色边框那一块
- 把 AI 剪这条视频的过程导出成一段快放视频，不消耗积分

## exp_rp_demo
- #exRpDemo
- 看样片（AI 后台实况）
- 导出窗口下面「导出 AI 后台实况」那一块
- 在这块里展开播放一段 AI 后台实况的样片，看导出来大概什么样

## exp_go
- #eGo
- 开始导出
- 导出窗口右下角
- 开始导出（在后台跑，进度在「任务」里）

## exp_replay
- #exReplay
- 导出 AI 后台实况
- 导出窗口，成片导出完成后
- 顺手把 AI 剪这条视频的过程导出成一段快放视频，不消耗积分

## ver_save
- #vSave
- 把现在这样存成一个版本
- 版本窗口最上面
- 存一个版本

## home_import
- #hImport
- ＋ 新建工程
- 工程列表页最上面
- 直接建一个空白工程并打开（时间线、素材、参考都是空的），之后自己导入素材 / 参考 / 录音，或者直接跟 AI 说要做什么

## home_all
- #hAll
- 全选
- 工程列表页
- 选中所有工程，好批量包装/导出

## imp_video
- #imV
- 选择视频…
- 导入窗口第一块
- 选要导入的视频（可多选）

## imp_ref
- #imR
- 选择参考…
- 导入窗口第二块
- 选美术包装参考（PDF、图片）

## imp_asset
- #imA
- 选择素材…
- 导入窗口第三块
- 选素材（贴图、视频、音乐音效）

## imp_back
- #imBack
- ← 返回
- 导入窗口右下角
- 不导了，返回

## imp_go
- #imGo
- 开始导入
- 导入窗口右下角
- 开始导入

## acc_email
- #acEmail
- 邮箱
- 设置·账号页（没登录时）
- 填登录用的邮箱

## acc_send
- #acSend
- 获取验证码
- 设置·账号页，邮箱后面
- 给邮箱发验证码

## acc_code
- #acCode
- 验证码
- 设置·账号页
- 填邮箱收到的 6 位验证码

## acc_login
- #acGo
- 登录
- 设置·账号页，验证码后面
- 登录账号

## acc_switch
- #acSw
- 切换账号
- 设置·账号页（登录后）
- 换一个账号登录

## acc_logout
- #acOut
- 退出登录
- 设置·账号页（登录后）
- 退出当前账号

## lock_all
- #pLockAll
- 全部锁定
- 右边栏（同时选中好几个片段）
- 把选中的都锁住

## unlock_all
- #pUnlockAll
- 全部解锁
- 右边栏（同时选中好几个片段）
- 把选中的都解锁

## del_all
- #pDelAll
- 全部删除
- 右边栏（同时选中好几个片段）
- 删掉选中的所有片段

## exp_cancel
- #exCancel
- 取消（导出）
- 导出窗口 / 任务列表里正在导出的那条
- 停止导出

## subs_edit
- #pSubsEdit
- 改字幕文字…
- 右边栏（选中字幕）
- 逐句改字幕的字

## subs_redo
- #pSubsRedo
- 按台词重新生成
- 右边栏（选中字幕）
- 按识别的台词重新生成字幕

## speed_range_only
- #spRange
- 只改入点出点这一段
- 右边栏（选中原片片段、打了入点出点时）
- 变速只作用在入点出点之间

## ref_prev
- #rvP
- ‹ 上一页
- 看美术参考的窗口左边
- 参考的上一页

## ref_next
- #rvN
- › 下一页
- 看美术参考的窗口右边
- 参考的下一页

## home_batch_export
- #hbExp
- 批量导出
- 工程列表页，勾选了工程后上面出现
- 把勾选的工程一起导出

## home_batch_delete
- #hbDel
- 删除选中
- 工程列表页，勾选了工程后上面出现
- 删掉勾选的工程

## time_bar
- #pTbar
- 时长条
- 右边栏「时间」下面（选中花字、贴纸、特效）
- 拖两头把这段拉长缩短（整体变快变慢，入场出场都在），拖中间挪位置，点空白处跳到那一刻；要剪掉一截用时间线上的剪刀

## time_len
- [data-k=len]
- 时长
- 右边栏「时间」，时长条下面
- 直接输入这段要多长（秒），效果按比例变快变慢

## speed_reset
- #pSpeed1
- 恢复原速
- 右边栏「时间」，拉长缩短过才出现
- 把这段变回原本的长度和速度

## layout
- #layoutBtn
- 布局
- 预览下面播放器底栏，「画布」按钮旁边
- 换窗口排列：自动（竖屏画布自动用竖排）、标准、预览在左、预览在右、竖排·预览在右、竖排·预览在左

## asset_use
- #asUse
- 加到时间线（播放头位置）
- 素材库里点一个素材后弹出的预览窗口
- 把正在预览的素材放到播放头的位置

## down_retry
- #dbRetry
- 重试（连接服务）
- 所有服务地址都连不上时，窗口顶上的橙色提示条
- 重新连接 Edigent 服务

## down_site
- #dbSite
- 前往官网下载最新版本
- 所有服务地址都连不上时，窗口顶上的橙色提示条
- 打开官网（有备用地址）下载安装最新版

## vol_kf_prev
- #vpKfPrev
- ‹（上一个关键帧）
- 右边栏音量那一行，◆ 左边
- 播放头跳到上一个音量关键帧

## vol_kf_next
- #vpKfNext
- ›（下一个关键帧）
- 右边栏音量那一行，◆ 右边
- 播放头跳到下一个音量关键帧

## vol_fade_in
- [data-fi]
- 淡入时长
- 右边栏音量下面（选中原片片段或音效）
- 片段开头的声音从无慢慢变大，几秒

## vol_fade_out
- [data-fo]
- 淡出时长
- 右边栏淡入下面
- 片段结尾的声音慢慢变小到无，几秒

## vol_line
- #tracks .clip.sel canvas.cenv
- 音量线（片段上的白线）
- 时间线上选中的片段底部（音效是整块）
- 上下拖白线调整段音量；双击白线加 ◆ 关键帧，拖 ◆ 调那一点，双击 ◆ 删掉

## redeem_code
- #acRcode
- 兑换码输入框
- 右上角账号窗口（已登录）
- 输入在淘宝店买的会员兑换码

## redeem_go
- #acRgo
- 兑换
- 右上角账号窗口，兑换码输入框旁边
- 兑换会员兑换码，马上开通

## place_kf
- #pkKf
- ◆（画面关键帧）
- 右边栏（选中视频片段）「位置大小」标题右边
- 在播放头打一个画面关键帧（缩放、位置、旋转）；在关键帧上再点就删掉。打两个不同的关键帧，中间自动过渡 = 推镜头、平移

## place_kf_prev
- #pkPrev
- ‹（上一个画面关键帧）
- 「位置大小」标题右边，◆ 左边
- 播放头跳到上一个画面关键帧

## place_kf_next
- #pkNext
- ›（下一个画面关键帧）
- 「位置大小」标题右边，◆ 右边
- 播放头跳到下一个画面关键帧

## place_scale
- [data-pk=scale]
- 缩放
- 右边栏（选中视频片段）位置大小
- 画面放大缩小（百分比）；有关键帧时改的是播放头这一刻

## tab_trans
- .stab[data-st="trans"]
- 转场
- 左边栏最上面的标签
- 点一个转场，加到离播放头最近的两段片段中间

## tab_filter
- .stab[data-st="filter"]
- 滤镜
- 左边栏最上面的标签
- 点一个滤镜：选中了视频片段就套在那一段上，没选就在时间线上加一条滤镜条

## trans_cell
- [data-trt]
- 转场列表里的一个转场
- 左边栏「转场」页
- 点一下加到接缝上，鼠标停上去能看效果

## filter_cell
- [data-flt]
- 滤镜列表里的一个滤镜
- 左边栏「滤镜」页
- 点一下套上（再点一下去掉）

## meter
- #meterBtn
- 音量表
- 画面下面那一条的左边，时间码旁边
- 点一下打开 / 关掉；播放时显示声音有多大，顶到红色是太响了

## pv_zoom
- #pvZoom
- 预览缩放
- 画面下面那一条的右边
- 适应窗口，或者按成片的实际大小（50%–200%）看

## record
- #recBtn, [data-act="record"]
- 录音
- 时间线工具栏右边，话筒图标
- 从播放头开始录一段话，再点一下结束，录好的放到音频轨

## magnet
- #magnetBtn, [data-act="magnet"]
- 主轨磁吸
- 时间线工具栏右边，两个方块连在一起的图标
- 开着时主轨不留空：片段删了、剪短了，后面的自动往前补

## zoom_out
- #zoomOutBtn
- 时间线缩小
- 时间线工具栏最右边，缩放滑块左边
- 时间线缩小一档（-）

## zoom_in
- #zoomInBtn
- 时间线放大
- 时间线工具栏最右边，缩放滑块右边
- 时间线放大一档（+）

## track_solo
- [data-solo]
- S（独奏）
- 时间线左边每条有声音的轨道头上
- 预览时只听这条轨（导出不受影响）

## trans_block
- .tr-blk
- 转场块
- 时间线上两段片段的接缝处
- 点一下选中，右边能改时长；左右拖改长短；Delete 去掉

## trans_all
- #trAll
- 应用到全部接缝
- 选中转场块后，右边参数面板
- 把这个转场加到所有接缝上

## trans_del
- #trDel
- 去掉转场
- 选中转场块后，右边参数面板
- 删掉这个转场

## filter_hide
- #fHide
- 隐藏滤镜条
- 选中滤镜条后，右边参数面板
- 先不让这条滤镜生效

## filter_del
- #fDel
- 删除滤镜条
- 选中滤镜条后，右边参数面板
- 删掉这条滤镜

## panel_tabs
- .jy-tabs button
- 参数面板的页签
- 右边参数面板最上面
- 选中视频片段：画面 / 音频 / 变速 / 动画 / 调整；选中文字：文本 / 动画；选中贴纸：贴纸 / 动画；选中特效：特效 / 动画

## panel_subs
- .jy-subs button
- 参数面板的小页签
- 右边参数面板页签下面
- 画面：基础 / 抠像 / 蒙版；变速：常规变速 / 曲线变速；动画：入场 / 出场 / 组合（循环）；调整：基础 / HSL / 曲线 / 色轮

## sep_audio
- #jySep
- 分离音频
- 选中视频片段 → 参数面板「音频」页
- 把这段视频的声音拆成单独一条音频；分出来以后能降噪、人声美化、变调、声音分离

## replace_media
- #tracks .clip.sel
- 替换素材
- 时间线上或预览画面里右键一段视频片段、图片、贴纸、特效、自由画或音效 →「替换素材…」
- 先弹出素材库，点一个就换掉，下面也能「从电脑选…」。位置、大小、时长、动画、转场都不变（像剪映的替换）。视频片段只能换视频；图片、贴纸、特效、自由画能换成图片或视频；音效换成音频。花字、字幕是文字，右键里这一项是灰的。也可以选中后跟 AI 说「换成素材库里的 xxx」（＠ 素材或直接描述），或者把素材库里的东西按住 Alt 拖到这一段上

## sp_dur
- #spDur
- 时长
- 选中视频片段 → 参数面板「变速」→ 常规变速
- 直接填变速后的时长，倍数跟着算

## sp_pitch
- #spPitch
- 声音变调
- 选中视频片段 → 参数面板「变速」→ 常规变速
- 开了：变速后声音像磁带一样变尖 / 变沉；关着：音调不变

## font_btn
- [data-fontbtn]
- 字体
- 选中文字 → 参数面板「文本」页
- 打开字体库：一百多套可免费商用的字体，带 ⬇ 的点了才下载

## acc_avatar
- #acAv
- 头像
- 设置·账号页最上面
- 点了选一张图片当头像（自动裁成正方形、缩小）

## acc_avreset
- #acAvReset
- 恢复默认头像
- 设置·账号页右上
- 换回默认的人像头像

## acc_name
- #acName
- 用户名
- 设置·账号页，头像右边
- 改用户名，回车或点别处保存（最多 20 个字）

## acc_license
- #acLcode
- 授权码
- 设置·账号页「授权」（还没授权时）
- 填购买软件或教程套装时拿到的 16 位授权码

## acc_license_go
- #acLgo
- 激活
- 设置·账号页，授权码后面
- 用授权码激活账号（每个授权码有自己的天数，到期前再输码会续上）

## acc_ai_local
- .ac-seg [data-ai="local"]
- 会员额度驱动
- 设置·账号页「AI 引擎」
- 用自己的会员额度：这台电脑上登录好的 Claude Code，或 Gemini 会员（Antigravity 命令行 agy）

## acc_ai_api
- .ac-seg [data-ai="api"]
- API Key 驱动
- 设置·账号页「AI 引擎」
- 用自己填的接口地址 + API Key + 模型名，按用量付费

## acc_api_preset
- #acApre
- 常用接口
- 设置·账号页「AI 连接」选了「API Key 驱动」
- 分「国外」「国内」：Claude 官方、DeepSeek、豆包、智谱、Kimi、千问、MiniMax，选了自动填地址和建议模型

## acc_api_url
- #acAurl
- 接口地址
- 设置·账号页「API Key 驱动」
- Claude 格式的接口地址

## acc_api_key
- #acAkey
- API Key
- 设置·账号页「API Key 驱动」
- 自己的 API Key（只加密存在本机）

## acc_api_model
- #acAmodel
- 模型名
- 设置·账号页「API Key 驱动」
- 要用的模型名，比如 claude-opus-5-5

## acc_api_format
- #acAfmt
- 接口格式
- 设置·账号页「API Key 驱动」
- 自动识别（推荐）/ Claude 格式 / OpenAI 格式。选自动识别时，测试连接或保存时软件两种都试，哪种通了用哪种

## acc_api_list
- #acAlist
- 获取模型列表
- 设置·账号页「API Key 驱动」，模型名旁边
- 问这一家现在有哪些模型，列进模型名下拉框（出了新模型也会自动出现）

## acc_api_save
- #acAsave
- 保存
- 设置·账号页「API Key 驱动」
- 保存接口地址、Key、模型名

## acc_api_test
- #acAtest
- 测试连接
- 设置·账号页「API Key 驱动」
- 发一句很短的话试试接口通不通

## acc_vendor_claude
- .ac-vendor[data-vendor="claude"]
- Claude（Claude Code）
- 设置·账号页「AI 引擎」选了「会员额度驱动」
- 选这一家的会员额度来驱动 AI

## acc_vendor_codex
- .ac-vendor[data-vendor="codex"]
- ChatGPT（Codex，即将支持）
- 设置·账号页「AI 引擎」选了「会员额度驱动」
- 选这一家的会员额度来驱动 AI

## acc_vendor_agy
- .ac-vendor[data-vendor="agy"]
- Gemini（Antigravity 命令行 agy）
- 设置·账号页「AI 引擎」选了「会员额度驱动」
- 选这一家的会员额度来驱动 AI

## acc_member_model
- #acMmodel
- 模型
- 设置·账号页「会员额度驱动」，选了哪家下面
- 换驱动 AI 的模型：清单从云端来（后台能改），选「其他」可以自己填模型名

## acc_member_custom
- #acMcustom
- 自己填模型名
- 设置·账号页「会员额度驱动」模型选了「其他」
- 填任意模型名，点「用这个」

## acc_member_custom_go
- #acMcGo
- 用这个
- 自己填的模型名后面
- 换成自己填的模型

## mentionBar
- #mxPickBar
- @ 点选提示条
- 在 AI 助手输入框里打 @ 之后，窗口最上面中间
- 告诉用户现在可以点要引用的东西；右边有「去素材库」「去参考」「取消」

## mentionGoAssets
- #mxGoAssets
- 去素材库
- @ 点选提示条右边
- 切到素材页去点要引用的素材

## mentionGoRefs
- #mxGoRefs
- 去参考
- @ 点选提示条右边
- 切到参考页去点要引用的包装参考

## mentionCancel
- #mxCancel
- 取消点选
- @ 点选提示条最右边
- 不选了，空框留着，点它可以再选

## imgOfferAdd
- .img-offer [data-act="imgadd"]
- 放进素材库（图片卡片上）
- AI 助手聊天里，AI 上网找到图后摆出来的图片卡片下面
- 把这张网上的图下载进这个工程的素材库（带来源和版权标注）；点图片能看大图

## cutout_asset
- [data-cut="person"]
- 抠出人物 / 抠出主体 / 去掉纯色背景
- 选中图片、素材视频图层 → 参数面板「抠像」；选中素材库里来的视频片段 → 画面 › 抠像
- 把素材里的人（或画像、雕像、产品这类主体，或白底绿幕）抠出来，做一份新的透明素材直接换上，位置大小时间不变，原素材还在素材库，Ctrl+Z 换回去。勾「抠完加白色描边」顺手加白边。也可以跟 AI 说「把素材库里那张 xx 的人抠出来加白边放上去」（AI 用 process_media，没有现成按钮的处理它会用 run_python 自己写代码）

## ab_go_agent
- #abGoAgent
- AI 能力·去换模型
- 设置→AI 能力→主 agent 右边
- 跳到账号页换主 agent 用的模型

## ab_cap
- #abCap
- AI 能力·每轮花钱上限
- 设置→AI 能力→「用外部模型花钱前」那一行
- 选「自动用」时，每轮最多花多少元，超了再问

## ab_doc
- #abDoc
- 添加模型·API 文档网址
- 能力列表里点「＋ 添加模型」弹出的窗口
- 填这家模型的 API 文档网址，主 agent 自己读文档去接

## ab_key
- #abKey
- 添加模型·API Key
- 同上
- 这家模型的 API Key

## ab_name
- #abNm
- 添加模型·名字
- 同上
- 给这个模型起个名字，可不填

## ab_go
- #abGo
- 添加模型·开始接入
- 添加模型窗口下面
- 开始接入：主 agent 读文档、写对接代码、试生成一条（后台还没做）

## ab_cancel
- #abX
- 添加模型·取消
- 添加模型窗口下面
- 关掉添加模型窗口

## acc_dev_ai
- #acDevAi
- AI 用哪个
- 设置·账号页（开发版，没连云端时）
- 选 AI 用 Claude 还是 Gemini（agy）的哪个模型

## ask_input
- #askInput
- 输入框
- 页面中间弹出的确认框里
- 在弹出的确认框里填名字等文字

## ask_cancel
- #askCancel
- 取消
- 页面中间弹出的确认框右下角
- 取消这次操作，关掉确认框

## ask_ok
- #askOk
- 确定
- 页面中间弹出的确认框右下角
- 确认这次操作（删除、改名等）

## lib_sfx_q
- #libQ
- 搜音效
- 素材库「音效」页最上面的搜索框
- 输入关键词（比如 whoosh、鼓掌）在线搜音效

## lib_sfx_go
- #libGo
- 在线搜
- 素材库「音效」页搜索框右边
- 按关键词去网上搜可用的音效

## asset_swap
- #asSwap
- 换成可商用的
- 素材库里点开黄色「授权不确定」的素材，预览窗口下面
- 让 AI 联网找风格接近的可商用素材，时间线上一起换掉

## replace_disk
- #rpDisk
- 从电脑选…
- 右键片段「替换素材」弹窗下面
- 不用素材库里的，直接从电脑里选一个文件来替换

## upd_go
- #updGo
- 立即更新
- 右上角「有新版本」弹窗里
- 下载新版本并自动装好，装完自己重新打开