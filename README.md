# 任推邦 · B站 / 知乎评论推广自动化脚本

## 12 月 19 日更新 · 知乎作品直评

- 选择知乎，点「按今日余量」只填入可新增数量。已确认和待核对都会占用当天额度。比如已确认 3 条且无待核对时，本次最多再发 7 条。建议先勾选干跑预览。
- 知乎按最新发布搜索，优先核对近期相关内容。每批默认 3 个关键词、最多检查 12 个作品。命中后仍有缺口会换未用过的词补充，每类最多 4 批，单选类别只搜索该组关键词。B 站默认每类 1 批。达到目标、跨日、手动停止、账号或访问受限、无法确认发布结果时停止。连续 3 次搜索未读到作品或连续 3 次无法核对评论区也会停止。
- 知乎网推渠道型和团队痕迹型遇到明确的拉新项目、推广渠道问题、网盘或 AI 拉新内容，在原类别直接评论该作品，不要求团队身份或作者主页证据。是否有团队及批量信息只影响话术。只有收入数字、泛社群拉新或游戏结算不够。普通工具、网盘教程只回复明确询问推广或变现的人。
- 「截图补验」只复查待核对评论，不会发评论。老作品须在发评前取得近 7 天已有评论的截图，绿色框标出原评论，红框标出本人评论。取证失败的记录不进清单。
- 「今日回填」可复制链接、核对原图和标记已回填。只在任推邦项目页实际完成提交后再标记。标记可撤销，仅保存在本机。程序无法得知此前已在站外提交的记录，首次使用时需自行核对。
- 遇到 ERR_CERT_AUTHORITY_INVALID 时，本次任务停止，请核对系统时间、代理和网络。程序不会关闭证书验证。登录、访问被拒或频率限制需要在平台处理后再运行。当天 10 条是上限，无法保证每轮都有足量合格作品。
- 兼容原有配置。「zhihu」下可选新增配置项 `"max_search_rounds": 4`、`"newest_first": true`，均为内置默认值。

## 0. 图形界面版（推荐）与 exe

直接双击运行：`dist\任推邦评论助手\任推邦评论助手.exe`（必须保留同目录的 `_internal` 文件夹和 `config.json`）。

界面操作顺序：

1. 首次点「登录 B站」「登录 知乎」，在弹出浏览器里扫码，完成后日志显示 `登录状态: OK`。
2. 顶部仪表盘展示 B站 / 知乎今日进度、待核对和可新增数量；右侧快捷工具提供「取证截图」「回填清单」「配置文件」「跳过名单」（可批量粘贴链接跳过）。
3. 选择平台（B站 / 知乎 / B站+知乎）、场景类别（动态读取 `config.json`）、本次上限；先勾选「干跑模式」点「▶ 干跑预览（不发布）」检查命中日志。
4. 取消干跑，再点「▶ 正式发布」正式发布；运行中可点「■ 停止任务」（支持秒停中断等待）或「今日状态」，运行日志自动归档至 `output/logs/`。
5. 发布完成后点「取证截图」「回填清单」，到任推邦项目页完成当天回填。
6. 首次使用或换机器后可点「环境自检」，自动启动一次 Chromium 并输出自检结果（临时目录会自动清理）。

配置 `config.json` 就在 exe 同目录，可点界面里的「配置文件」直接改；数据库 `data/state.db`、截图 `output/evidence`、回填清单 `output/manifests`、登录态 `profiles/` 都生成在 exe 同目录下，整个文件夹可整体拷贝。

重新打包 exe（PowerShell 5.1 或 PowerShell 7 均可，脚本已带 UTF-8 BOM）：

```powershell
cd C:\Users\Administrator\Desktop\dsh-work
powershell -NoProfile -ExecutionPolicy Bypass -File .\build_exe.ps1
```

打包产物：`dist\任推邦评论助手\任推邦评论助手.exe`（PyInstaller onedir + `--collect-all playwright`，已内置 Playwright Node 驱动；Chromium 浏览器使用 `%LOCALAPPDATA%\ms-playwright` 下已安装的版本，换机器需要把该目录一起拷过去或在该机执行 `python -m playwright install chromium`）。

## 1. 安装

```powershell
cd C:\Users\Administrator\Desktop\dsh-work
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## 2. 首次登录（两个平台各一次）

```powershell
python main.py login --platform bilibili
python main.py login --platform zhihu
```

弹出的 Chromium 窗口里手动完成扫码/验证码登录即可，脚本检测到 Cookie 后自动保存到 `profiles/bilibili`、`profiles/zhihu`，以后不用再登。**不要删除 `profiles/` 目录**，也不要把它发给别人。

## 3. 先空跑确认筛选与话术

```powershell
python main.py run --platform bilibili --dry-run --limit 3
python main.py run --platform zhihu --dry-run --limit 3
```

`--dry-run` 只搜索、筛选并打印命中的作品、模板和拟评论，不发布、不写库。建议先确认 4 个类别的命中情况。

## 4. 正式执行

```powershell
# B站单平台，本次最多 3 条
python main.py run --platform bilibili --limit 3

# 知乎指定场景，本次最多 2 条
python main.py run --platform zhihu --category c4_tool --limit 2

# 两个平台依次跑，每平台本次最多 5 条
python main.py run --platform all --limit 5
```

脚本自动遵守：每平台每天最多 10 条（B站 10 + 知乎 10 = 20），同一作品只做一次，同一账号同一作品不重复评。建议分时段跑（例如上午、下午、晚上各一批），脚本内置每条之间的 8–20 秒随机间隔。

### 4.1 关键词轮换（不再每轮搜同一批词）

- 每个平台的 `c1_wangtui` / `c2_team` / `c3_cheat` / `c4_tool` 都有独立的 `keywords` 池；默认配置里 网推渠道型 12 个词、工具推广咨询型 14 个词、其余每类 10 个词，可直接在 `config.json` 增删。
- 每轮只从当前类别的池里取 `filter.keywords_per_run` 个词（默认 3 个），优先取**从未用过**的词，其次是**最久没用过**的词；同一轮内不会重复。只有正式运行且该词搜索成功才记一次使用，使用次数和上次使用时间按 `(平台, 类别, 关键词)` 存入 `data/state.db` 的 `keyword_usage` 表。
- 池子全部用过一轮后会自然回到最早用过的词；想保持新鲜度，直接往对应 `keywords` 追加新词即可，无需清库。旧的单个 `keyword` 字段仅在 `keywords` 为空时兜底。
- `--dry-run` / 干跑只验证本次选中的词，不消耗轮换次数、不写冷却记录，所以连续干跑看到的是同一批待用词；首次正式运行后下一轮才顺延到后续关键词。

### 4.2 评论区预检与冷却（减少回填撞车）

- 通过硬性门槛后，发评前会读取评论区（默认按 `filter.reply_scan_pages: 2` 拉取最新/热门共 2 页，每页约 20 条；B站为最新评论优先，知乎读取对应回答或文章的内嵌评论区或独立评论弹窗，识别回复对象和时间）。命中以下任一情况就跳过该作品，日志分别标记 `own_comment` / `competitor`：
  - **自己账号已经评过**：评论作者 ID 等于当前登录账号；
  - **同行已经占楼**：任意已抓取评论包含 `filter.competitor_markers` 中的词，默认 `["任推邦", "任推帮"]`。这是子串匹配，宁可多跳过也不去撞已推广的楼层；如误伤过多可改词表，设为 `[]` 可关闭同行词检测（自己账号检测仍保留）。
- 因已有自己/同行评论、活跃度不够或命中排除词而被筛掉时，正式运行会把作品记入 `checked_works` 冷却表；同一平台在 `filter.recheck_days` 天（默认 3 天）内不再重复打开该作品，日志归入「冷却期跳过」。超过冷却期后允许重新检查，因为评论区会变化。
- 已由本脚本发布过的作品、以及 `block` 加入的跳过名单属于永久去重，不受冷却影响。
- 预检依赖实际抓取到的评论页：超过抓取深度的旧评论、被平台折叠/仅登录可见的评论可能看不到，不能保证 100% 排除所有已占楼作品。数据库升级是自动的，不需要删除原有 `data/state.db`。

## 5. 当天回填

- 每次发布后立即生成取证图：`output/evidence/{日期}_{两位序号}_{平台}_{作品ID}.png`（序号与当日回填清单的「序号」列一一对应），内容为作品发布时间区域截图 + 评论区你的评论截图，并**自动用醒目红框圈出你的评论**，不添加顶部信息栏和底部文字栏。
- 每次发布后按平台分别更新当日回填清单：`output/manifests/回填清单_B站_YYYY-MM-DD.xlsx` 与 `output/manifests/回填清单_知乎_YYYY-MM-DD.xlsx`（WPS / 腾讯文档 / Excel 可直接打开，工作表 `Sheet1`），固定 4 列：`报备唯一标识(姓名)`（默认 B站=`冰岛`、知乎=`谭斌`，可在 `config.json` 对应平台下的 `reporter_name` 修改）、`作品链接`（可点击超链接）、`评论截图`（默认使用 Excel 单锚点图片，可设置 `"manifest_image_mode": "cell"` 切换到 WPS 的 DISPIMG 格式，亦可在 `config.json` 中通过 `"manifest_image_mode": "two_cell"` 切换为双单元格锚点浮动图）、`评论日期`（`YYYY-MM-DD`）；若文件正被占用会自动降级写入 `回填清单_{平台}_YYYY-MM-DD_最新.xlsx`。
- 打开任推邦项目页 → 底部「提交回填」→ 从清单复制作品链接 + 上传对应截图（必须当天完成）。
- 后台统一显示「审核中」，审核通过后按 T+7（周末/节假日顺延）出数据；结算前删评不结算，结算后还要再留满一个自然月。

```powershell
python main.py status          # 查看今日已发条数、最近记录、清单路径
python main.py manifest --date 2026-12-16

# 把以前在任推邦已提交过的作品链接加入本地跳过名单（支持单条或每行一链接的 txt）
python main.py block --platform bilibili --url "https://www.bilibili.com/video/BVxxxxxxxxxx/"
python main.py block --platform zhihu --file submitted_zhihu.txt
```

## 6. 四类场景

| 方向 | 作品或评论要求 | 内容 |
|---|---|---|
| 网推渠道型 | 知乎明确讨论拉新业务即可直评，B站另查作者主页 | 找项目、有效条件、结算和回填 |
| 团队痕迹型 | 知乎有具体拉新业务即可直接评论作品。B站仍要求团队迹象与多人或批量数据 | 批量执行、分工和对账 |
| 被坑经历型 | 拉新项目涉及扣量、不结算或跑路。只回复具体投诉者，跳过作者 | 中性说明如何留证、复核和查看回填规则 |
| 工具求取型 | 作品是 AI 工具或网盘教程。只回复主动询问推广、佣金、拉新或变现者。求下载或求链接不足以通过 | 回答推广渠道和计费条件 |

搜索词只用于发现候选，最终依据是作品和评论。程序按本地文字规则筛选，不分析视频画面。排除已有本人或同行评论、已提交作品、跳过名单和含排除词的作品。回复跳过本人、作者、无 ID 或无法确认身份的对象。所有评论必须体现「任推邦」，不承诺收益。

作品近 14 天发布，或有近 7 天已存在的新评论且能截图。截图核对后更新当天清单。正式发布受网络、账号权限和平台审核影响，干跑结果只代表候选。关键词按使用时间轮换，单次任务内同类别不重复检查同一作品。日志列出检查数、主要跳过原因、已确认、待核对和剩余额度。

## 7. 关键文件

| 文件 | 作用 |
|---|---|
| `gui.py` | Tkinter 现代仪表盘界面（进度条、登录、干跑/运行、秒停、跳过名单弹窗、彩色日志与落盘、环境自检） |
| `build_exe.ps1` | PyInstaller 打包脚本，产出 `dist\任推邦评论助手\` |
| `config.json` | 四类关键词池 `keywords`、每轮取词数、同行标记、冷却天数、门槛天数、每日上限、延时、排除词 |
| `rlb/bilibili.py` | B站：搜索(pubdate 排序)、view/reply API 取数、`/x/v2/reply/add` 发评、DOM 回退、红框取证截图 |
| `rlb/zhihu.py` | 知乎：搜索、`js-initialData` 解析、comment_v5 游标分页取评/发评、DOM 回退、红框取证截图 |
| `rlb/textgen.py` | 4 类场景话术模板与轮换 |
| `rlb/selection.py` | 搜索页预筛、日期排序、跨词去重、候补和分词统计 |
| `rlb/store.py` | SQLite 去重、关键词轮换用量、作品检查冷却、每日计数、回填清单 Excel（4 列报备格式 + 内嵌截图）导出 |
| `rlb/evidence.py` | Pillow 拼图与单条评论红框标注 |
| `data/state.db` | 已做作品与评论记录、`keyword_usage` 关键词用量、`checked_works` 冷却记录 |
| `output/evidence/` | 取证截图 |
| `output/manifests/` | 当日回填清单 Excel（`.xlsx`） |

## 8. 维护

两平台共用 `rlb/runner.py` 的批次与额度管理、`rlb/workflow.py` 的作品检查和取证流程。作品判断在 `rlb/relevance.py`，时间和评论可见性在 `rlb/proof.py`，知乎页面读取在 `rlb/zhihu_page.py`，回填标记在 `rlb/reporting.py`。

知乎提交新回复时，父评论 ID 仅作为回复对象。收到 ID 后按对应回答或文章核对页面上的 ID、文字和时间。B 站核对本人账号、文字和时间。可见截图仅证明登录账号当时看得见。若提交结果不明、没有取得 ID，请按日志链接核对，不要重复提交。已取得 ID 但截图未通过时，点击「截图补验」，补验通过后更新原日期的回填清单。
