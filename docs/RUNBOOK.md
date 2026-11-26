# VARIATION BOOK运行手册

更换班次或复算派单时使用。先确认 `/health` 返回 `ok`，再检查以下入口和凭证中的 `run_id`。

| 文档或路由 | 用途 |
|---|---|
| `sample_data/variation_forms_sample.json` | 同时提供拟合、校准、回放和当班的样例 |
| `GET /api/scopebill/overview` | 默认额度和样例处置 |
| `POST /api/scopebill/run` | 用 `capacity` 和 `strategy` 调整派单，也可同时提供 `records` 与 `as_of` |
| `GET /api/scopebill/stages/<环节>` | 样例的分环节核对，可传相同额度、策略 |

导入 JSON 对象时 `records` 为 1–2500 条单据，`as_of` 为整数工日；默认第 96 日。额度接受 1–60，策略接受 `balanced` 或 `focus`。入站异常保留于第一环节。整批缺少成熟窗口时响应 422 并给出原因。

可随请求附 `receipts` 数组做收班回执登记，每项含 `key`、`outcome`（0/1）、`result_day`。`result_day` 晚于 `as_of` 记为迟到，只登记不进校准；未中签单的回执标记 `NOT_SAMPLED`，不当作正常实绩。响应顶层返回 `shift_id`、`draw_seed` 与 `shift_calibration`，每行单据带 `inclusion`（入选概率）、`channel`（规则复量/加权抽查）和 `receipt`（回执状态）。第 7 环节的抽查凭证可逐单核对入选概率、工位用量与回执。

```sh
docker compose exec -T app python -m scopebill.entry evaluate --input sample_data/variation_forms_sample.json --capacity 9
docker compose exec -T app python -m scopebill.entry evaluate --input sample_data/variation_forms_sample.json --capacity 9 --receipts receipts.json
```

同班重跑以 `shift_id` 标识：相同作业区、策略、额度和当班单号的重跑会锁定已中签单与已占工位，结果与首次完全一致；新增候选单只能补剩余工位。

在网页筛选单号、作业区或原因，点击结果中的单号查看完整字段与处置证据。下载 JSON 可检视结果、对照原始资料摘要和模型特征版本。
