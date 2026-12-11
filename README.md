# 农田托管调度台

农技员编排托管田块、分配农机与作业时序，各方签收农事后按统一作业计划执行。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 田块登记 | `field` | 田块 | 田块编号、面积亩、土壤类型 |
| 农时编排 | `season` | 农时 | 农时名称、起止日期、作物类型 |
| 农机调度 | `machine` | 农机 | 农机编号、农机类型、驾驶员 |
| 作业通知 | `task` | 作业单 | 作业日期、作业类型、田块编号 |
| 耕耘记录 | `tillage` | 耕耘记录 | 作业日期、耕地深度、旋耕次数 |
| 播种记录 | `seed` | 播种记录 | 播种日期、种子品种、播种量斤 |
| 灌溉安排 | `irrigate` | 灌溉安排 | 灌溉日期、灌溉方式、水量方 |
| 施肥记录 | `fertilize` | 施肥记录 | 施肥日期、肥料种类、用量公斤 |
| 植保记录 | `pesticide` | 植保记录 | 施药日期、药剂名称、用量毫升 |
| 收获安排 | `harvest` | 收获安排 | 收获日期、预计产量、收割方式 |
| 烘干批次 | `drying` | 烘干批次 | 批次编号、进粮日期、水分率 |
| 仓储记录 | `storage` | 仓储记录 | 入库日期、仓号柜号、入库重量 |
| 品质检测 | `quality` | 品质检测 | 检测日期、样本编号、检测项目 |
| 变更签收 | `change` | 变更单 | 变更事项、影响田块、生效日期 |
| 田管进度 | `progress` | 田管进度 | 田块编号、当前阶段、完成率 |
| 农事笔记 | `note` | 农事笔记 | 记录日期、田块编号、观察内容 |
| 农技交接 | `handover` | 交接单 | 交出人员、接班农技、遗留事项 |
| 季末计划 | `seasonplan` | 季末计划 | 季度名称、耕种方案、植保方案 |
| 产量记录 | `cropyield` | 产量记录 | 田块编号、实收产量、亩产公斤 |
| 测土配方 | `soil` | 测土配方 | 采样日期、氮含量、磷含量 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
- `已撤回` 是终态：已撤回的记录不能再执行其它动作改回在用状态。

## 撤派核验与派工办理

作业单撤回后不再允许重新发送，改为在原单上留下撤派核验凭据，供农机调度
承接后续核验和下一张作业单的派工办理。相关逻辑在
`app/services/dispatch.py`（凭据与占用账本）以及 `task.py` / `machine.py`。

| 接口 | 说明 |
| --- | --- |
| `GET /api/business/task-withdrawal/{task_id}` | 通知工作台查看已撤回原单的凭据、原联事实与下一张可派作业单 |
| `POST /api/business/task-driver-fact/{task_id}` | 按原联登记司机实际接单/到场事实（撤回前后都可回查） |
| `GET /api/business/machine-credential/{credential}` | 农机调度凭撤派核验凭据关联原通知并区分可派单 |
| `POST /api/business/machine-old-link-fact/{link}` | 司机拿旧联在农机工作台登记此前已到场的事实 |
| `GET /api/business/machine-old-link/{link}` | 按原联回查司机已实际接单/到场的事实 |
| `POST /api/business/machine-dispatch/{credential}` | 凭凭据实际办理下一张作业单的派工占用（按 `request_id` 幂等） |
| `GET /api/business/machine-state/{machine}` | 本机仍可派的单、待核占用在等哪笔现场应答、何时可交机 |

规则：

- 同一时段、同一台机器只能有一笔有效派工；第二笔会被记为「冲突」，不会生效。
- 占用先记为「待核」，等原联司机实际到场或接单应答后再转「有效」并拍清可交机时点。
- 撤回、司机事实与派工占用在同一事务内写入；断线重连重放同一 `request_id` 会回到同一笔办理。

回归测试：`cd backend && .venv/bin/python -m unittest discover -s tests -v`
