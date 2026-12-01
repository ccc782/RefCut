# 第 99 轮 · 只读测试与实测记录

> 环境：Windows / PowerShell / Python 3.12.10 / AMD RX 7650 GRE 4GB
> 仓库：`C:\CLuda\RefCut` · HEAD `44a0554` · 开工时工作区干净
> 所有命令均只读，不改工程、不改缓存。

## 1. 第 97 轮全量回归（含 94/95/96）

```powershell
$env:PYTHONIOENCODING='utf-8'
python -X utf8 scripts\round97\run_all.py
```

实际输出（尾部）：

```text
PASS test_cue_status(97) pass=18 fail=0
PASS test_cache_full_sha(97) pass=9 fail=0
PASS round96_regression pass=88 fail=0
{"ok": true, "pass": 115, "fail": 0, "skip": 0}
```

结论：**115 PASS / 0 FAIL / 0 SKIP**，第 97 轮结论未被破坏。

## 2. 核心自检

```powershell
python -X utf8 app\selftest_core.py
```

实际输出（尾部）：

```text
[10] 持久化
  ✓ 自动保存
  ✓ 可恢复点
  ✓ 恢复数据
  ✓ 备份
[11] 渲染检查
  ✓ 无阻塞问题
====================================================
通过 30/30   用时 2.3s
全部通过，可以出货。
EXIT=0
```

## 3. 第 98 轮人工真值工具自检（合成夹具）

```powershell
python -X utf8 scripts\round98\test_tools.py
```

实际输出（尾部）：

```text
PASS validate_good_and_bad
PASS compare_metrics_and_over80
PASS adjudicate_consensus_review_single
PASS score_exact_metrics_and_exclusions
PASS score_no_scored_exit2
PASS packet_is_blind
total=6 pass=6 fail=0
EXIT=0
```

注意：这是工具公式自检，**不是**人工真值，不参与精度结论。

## 4. 工具注册表计数

```powershell
python -X utf8 -c "import sys; sys.path.insert(0,'app'); import toolcatalog; print(len(toolcatalog.catalog_describe()))"
```

实际输出：`42`

## 5. GPU 任务样本统计（第 93 轮证据复核）

文件：`docs/verification/round93/gpu93-tasks.jsonl`

```text
tasks = 354
actualDevice 分布：
  cpu              146
  gpu:d3d11va      120
  gpu:directcompute 21
  gpu               17
  gpu:dml           13
  cpu:compose        4
  cpu:numpy          4
  cpu:ffmpeg         2
  cpu:ffprobe        2
```

读法：d3d11va 多为解码探测/批量帧任务；真正进入产品工作流的
`asset.face`（DML）、`asr.whisper-gpu`（DirectCompute）、`render.export`（AMF）
在 `coverage_audit.json` 中有单独记录。

## 6. 本轮未执行（为避免破坏/耗时）

| 项目 | 原因 | 下一步 |
|---|---|---|
| 60 min 全片导出 | 耗时且会写大文件 | 第 100 轮验收脚本 |
| 1–3 h 导入 | 本机无 3 h 素材 | 需要真实素材 |
| 人工真值评分 | 第 98 轮明确 BLOCKED | 人工标注完成后单独跑 |
| 剪映双向全属性 | 需要剪映工程 | 第 102 轮 |

## 7. 结论

- 工程稳定性：第 97 轮 115 项 + 核心 30 项全绿。
- 第 98 轮 B/C 保持 BLOCKED，未被本轮修改。
- 本轮没有改任何核心算法，只新增审计文档。
