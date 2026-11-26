# 物业修缮增项复核

物业维修合同审核员用这套工作台处理修缮合同增项评分与造价复核。进入工作台可调整本班复核额度，查看每张增项签单的预测、命中规则和处置，导出单班可复算记录。复量预算在工位约束下做加权抽查：硬规则复量单优先占位，高风险单更易中签，余位放得下的低分单也有机会，处置凭证可核对每张单的入选概率、工位与回执；收班按实际入选机会纠正样本偏差，同班重跑锁定已中签单和已占工位。

## 本地运行

```sh
docker compose up -d --build
```

访问 `http://127.0.0.1:18652`。样例是可复算的模拟班次，涵盖正常历史、较迟回执、最新冲突版、缺测单和临时分区。

```sh
docker compose exec -T app python -m scopebill.entry evaluate --capacity 8 --strategy focus
docker compose exec -T app pytest -q
docker compose down --remove-orphans
```

[字段和时间窗](docs/SPEC.md) · [模块与回归表](docs/DEPTH.md) · [HTTP 与自备数据](docs/RUNBOOK.md)
